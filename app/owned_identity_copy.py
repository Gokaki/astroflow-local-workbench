"""Fresh owned whole-file identity copy, optionally using Darwin CoW.

Caller owns canonical source authority, full source SHA before AND after this
call, task heavy/native admission, and publication. No import-time IO or ctypes
binding. This helper verifies destination bytes; it never hashes source bytes.
"""
from pathlib import Path
import errno
import hashlib
import os
import stat
import sys
import time

POLICY = 'owned-whole-file-identity-clone-or-exclusive-copy-v1'
RESERVE = 6 * 1024**3
SLACK = 128 * 1024**2
BLOCK = 4 * 1024**2
CLONE_NOOWNERCOPY = 0x0002
UNSUPPORTED = frozenset((errno.ENOSYS, errno.ENOTSUP, errno.EXDEV))


def _identity(st):
    return dict(device=st.st_dev, inode=st.st_ino, bytes=st.st_size,
                mtime_ns=st.st_mtime_ns, ctime_ns=st.st_ctime_ns,
                mode=stat.S_IMODE(st.st_mode), regular=stat.S_ISREG(st.st_mode))


def _structure(value):
    return tuple(value[k] for k in ('device', 'inode', 'bytes', 'mtime_ns'))


def _note(failure, message):
    if failure is not None:
        failure.add_note(message)


def _clone(source_fd, parent_fd, basename):
    """One syscall or a specifically unsupported result; no implicit fallback."""
    if sys.platform != 'darwin':
        return dict(cloned=False, reason='platform_has_no_selected_clone_backend')
    import ctypes
    library = ctypes.CDLL(None, use_errno=True)
    try:
        operation = library.fclonefileat
    except AttributeError:
        return dict(cloned=False, reason='fclonefileat_symbol_unavailable', errno=errno.ENOSYS)
    operation.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32)
    operation.restype = ctypes.c_int
    ctypes.set_errno(0)
    result = operation(source_fd, parent_fd, os.fsencode(basename), CLONE_NOOWNERCOPY)
    if result == 0:
        return dict(cloned=True, syscall='fclonefileat', flags=CLONE_NOOWNERCOPY)
    number = ctypes.get_errno()
    if result != -1 or number == 0:
        raise RuntimeError('Native clone returned an invalid result/errno')
    if number in UNSUPPORTED:
        return dict(cloned=False, reason='unsupported_clone', errno=number,
                    errno_name=errno.errorcode.get(number))
    raise OSError(number, os.strerror(number), basename)


def _absent(parent_fd, basename):
    try:
        os.stat(basename, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise FileExistsError(errno.EEXIST, 'Fresh destination must not exist, including a symlink', basename)


def _parent_observation(parent_fd, parent, root, anchor):
    fd = os.fstat(parent_fd); path = os.stat(parent, follow_symlinks=False)
    if (not stat.S_ISDIR(fd.st_mode) or not stat.S_ISDIR(path.st_mode)
            or (fd.st_dev, fd.st_ino) != anchor or (path.st_dev, path.st_ino) != anchor
            or not parent.resolve(strict=True).is_relative_to(root)):
        raise RuntimeError('Owned destination parent descriptor/path binding changed')
    return dict(device=fd.st_dev, inode=fd.st_ino, directory=True)


def _source_observation(source_fd, source, anchor):
    fd = _identity(os.fstat(source_fd))
    path = _identity(os.stat(source, follow_symlinks=False))
    if (not fd['regular'] or not path['regular'] or
            _structure(fd) != _structure(anchor) or _structure(path) != _structure(anchor)):
        raise RuntimeError('Pinned source descriptor/path structural identity changed')
    return dict(descriptor=fd, path=path,
                ctime_changed=fd['ctime_ns'] != anchor['ctime_ns'] or path['ctime_ns'] != anchor['ctime_ns'],
                scope='Descriptor/path structure only; caller must verify expected whole-source SHA before and after')


def _destination_hash(fd, parent_fd, name, source_identity, check):
    before = _identity(os.fstat(fd))
    path = _identity(os.stat(name, dir_fd=parent_fd, follow_symlinks=False))
    if (not before['regular'] or not path['regular'] or _structure(before) != _structure(path)
            or before['bytes'] != source_identity['bytes'] or
            (before['device'], before['inode']) == (source_identity['device'], source_identity['inode'])):
        raise RuntimeError('Destination is not an independent same-size regular file')
    os.lseek(fd, 0, os.SEEK_SET)
    digest = hashlib.sha256(); count = 0
    while count < before['bytes']:
        check(); block = os.read(fd, min(BLOCK, before['bytes']-count))
        if not block: raise RuntimeError('Destination became shorter during full SHA verification')
        digest.update(block); count += len(block)
    check()
    after = _identity(os.fstat(fd))
    path_after = _identity(os.stat(name, dir_fd=parent_fd, follow_symlinks=False))
    if (_structure(after) != _structure(before) or _structure(path_after) != _structure(before)
            or count != before['bytes'] or not after['regular'] or not path_after['regular']):
        raise RuntimeError('Destination changed during cancellable full SHA verification')
    return dict(sha256=digest.hexdigest(), bytes_read=count, before=before, after=after,
                path_after=path_after, ctime_changed=after['ctime_ns'] != before['ctime_ns'],
                source_full_hash_performed_by_helper=False)


def copy_owned_identity(job, source, destination, expected_sha256):
    """Copy exact serialized bytes; no crop, format conversion or pixel mapping.

    The existing caller must bind source bytes before and after this function.
    Internal fstat/path checks never replace those full expected-content checks.
    Partial outputs/receipts are preserved on cancel or failure, never removed.
    """
    from provenance import atomic_json, utc_now
    from resources import require_disk
    import re
    if type(expected_sha256) is not str or re.fullmatch('[0-9a-f]{64}', expected_sha256) is None:
        raise ValueError('Previously sealed complete expected source SHA256 required')
    source, destination = Path(source), Path(destination)
    if (not source.is_absolute() or not destination.is_absolute() or
            '..' in source.parts or '..' in destination.parts or
            '\x00' in str(source) or '\x00' in str(destination)):
        raise ValueError('Canonical absolute source and destination paths required')
    root = Path(job.dir).resolve(strict=True)
    parent = destination.parent.resolve(strict=True)
    if not parent.is_relative_to(root):
        raise ValueError('Destination parent must be inside this owned Job')
    if source.resolve(strict=True) != source or source.is_symlink():
        raise ValueError('Source must be the canonical regular path, not a symlink')
    destination = parent/destination.name
    receipt = destination.with_name(destination.name+'.copy.json')
    if source == destination or os.path.lexists(destination) or os.path.lexists(receipt):
        raise FileExistsError('Identity destination and adjacent receipt must be fresh and distinct')
    record = dict(policy=POLICY, started=utc_now(), status='preparing', ok=False,
        source=str(source), destination=str(destination), expected_sha256=expected_sha256,
        receipt=str(receipt), capacity={}, logical_bytes=None, unique_physical_bytes=None,
        source_full_sha_responsibility='Caller performs authoritative whole-source SHA before and after; helper performs no source hash',
        physical_scope='CoW sharing is not a backup, unique allocation estimate, or reserved capacity for future writes',
        source_identity_before=None, source_identity_after=None, destination_verification=None)
    failure = None; source_fd = parent_fd = dest_fd = None
    method = None; copy_wall = verify_wall = None; anchor = parent_anchor = None
    nofollow = getattr(os, 'O_NOFOLLOW', 0)
    cloexec = getattr(os, 'O_CLOEXEC', 0)
    try:
        job.check_cancel()
        source_fd = os.open(source, os.O_RDONLY | nofollow | cloexec)
        anchor = _identity(os.fstat(source_fd))
        if not anchor['regular']:
            raise ValueError('Only a regular source file is eligible for identity copying')
        record['source_identity_before'] = anchor
        record['logical_bytes'] = anchor['bytes']
        record['source_open_binding'] = _source_observation(source_fd, source, anchor)
        parent_fd = os.open(parent, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | cloexec)
        parent_stat = os.fstat(parent_fd); parent_anchor = (parent_stat.st_dev, parent_stat.st_ino)
        record['destination_parent'] = _parent_observation(parent_fd,parent,root,parent_anchor)
        _absent(parent_fd, destination.name); _absent(parent_fd, receipt.name)
        begin = time.monotonic()
        same_fs = anchor['device'] == os.fstat(parent_fd).st_dev
        if sys.platform == 'darwin' and same_fs:
            record['capacity']['clone_before'] = require_disk(SLACK, path=parent, reserve_bytes=RESERVE)
            job.check_cancel()
            record['clone_attempt'] = _clone(source_fd, parent_fd, destination.name)
            job.check_cancel()  # One kernel call has no cooperative mid-call cancellation.
        else:
            record['clone_attempt'] = dict(cloned=False,
                reason='different_filesystem' if not same_fs else 'unsupported_platform',
                **({'errno':errno.EXDEV} if not same_fs else {}))
        if record['clone_attempt']['cloned']:
            method = 'darwin_fclonefileat'
        else:
            # Unsupported only; a failed syscall may never cause replacement.
            _absent(parent_fd, destination.name)
            record['capacity']['fallback_before'] = require_disk(anchor['bytes']+SLACK, path=parent, reserve_bytes=RESERVE)
            job.check_cancel()
            dest_fd = os.open(destination.name, os.O_RDWR | os.O_CREAT | os.O_EXCL | nofollow | cloexec,
                              0o666, dir_fd=parent_fd)
            os.lseek(source_fd, 0, os.SEEK_SET)
            remaining = anchor['bytes']
            while remaining:
                job.check_cancel(); block = os.read(source_fd, min(BLOCK, remaining))
                if not block: raise RuntimeError('Pinned source became shorter during identity fallback')
                remaining -= len(block)
                pending = memoryview(block)
                while pending:
                    job.check_cancel(); count = os.write(dest_fd, pending)
                    if count <= 0: raise OSError(errno.EIO, 'Identity fallback made no write progress')
                    pending = pending[count:]
            os.fsync(dest_fd)
            method = 'exclusive_stream_copy'
        copy_wall = time.monotonic()-begin
        record.update(method=method, copy_wall_seconds=copy_wall)
        record['capacity']['after_copy'] = require_disk(0, path=parent, reserve_bytes=RESERVE)
        record['source_identity_after_copy'] = _source_observation(source_fd, source, anchor)
        job.check_cancel()
        record['destination_parent_before_verification'] = _parent_observation(parent_fd,parent,root,parent_anchor)
        if dest_fd is None:
            dest_fd = os.open(destination.name, os.O_RDONLY | nofollow | cloexec, dir_fd=parent_fd)
        begin = time.monotonic()
        verified = _destination_hash(dest_fd, parent_fd, destination.name, anchor, job.check_cancel)
        verify_wall = time.monotonic()-begin
        record.update(destination_verification=verified, verification_wall_seconds=verify_wall)
        if verified['sha256'] != expected_sha256:
            raise RuntimeError('Owned identity destination differs from caller-sealed source content')
        job.check_cancel(); record.update(ok=True, status='validated')
    except BaseException as exc:
        failure = exc
        record.update(status='failed', ok=False, error=str(exc), error_type=type(exc).__name__)
    finally:
        if source_fd is not None and anchor is not None:
            try:
                record['source_identity_after'] = _source_observation(source_fd, source, anchor)
            except BaseException as exc:
                record['source_after_error'] = str(exc)
                if failure is None: failure = exc
                else: _note(failure, 'Identity source-after inspection also failed: '+str(exc))
        if parent_fd is not None and parent_anchor is not None:
            try: record['destination_parent_after'] = _parent_observation(parent_fd,parent,root,parent_anchor)
            except BaseException as exc:
                record['parent_after_error'] = str(exc)
                if failure is None: failure = exc
                else: _note(failure, 'Identity parent-after inspection also failed: '+str(exc))
        for name, fd in [('destination', dest_fd), ('source', source_fd), ('parent', parent_fd)]:
            if fd is None: continue
            try: os.close(fd)
            except BaseException as exc:
                record.setdefault('close_errors', []).append(dict(role=name, error=str(exc)))
                if failure is None: failure = exc
                else: _note(failure, 'Identity '+name+' close also failed: '+str(exc))
        if failure is None:
            try: job.check_cancel()
            except BaseException as exc: failure = exc
        if failure is not None:
            event = getattr(job, 'cancel_event', None)
            record.update(ok=False, status='cancelled' if event is not None and event.is_set() else 'failed',
                          error=str(failure), error_type=type(failure).__name__,
                          error_notes=list(getattr(failure, '__notes__', [])))
        record['finished'] = utc_now()
        try: atomic_json(receipt, record, immutable=True)
        except BaseException as exc:
            if failure is None: failure = exc
            else: _note(failure, 'Identity adjacent receipt retention also failed: '+str(exc))
    if failure is not None:
        raise failure
    return dict(path=str(destination), sha256=expected_sha256, method=method,
        logical_bytes=record['logical_bytes'], copy_wall_seconds=copy_wall,
        verification_wall_seconds=verify_wall, capacity=record['capacity'], receipt=str(receipt),
        source_identity=record['source_identity_after'], destination_identity=record['destination_verification']['after'],
        unique_physical_bytes=None, caller_source_full_sha_required=True)
