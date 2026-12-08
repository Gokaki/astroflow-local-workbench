"""Exact, bounded ZIP/XISF payload copies into a fresh owned namespace.

Caller owns the shared heavy permit, operation persistence, idempotency and
catalog publication. This module never decodes science arrays or launches apps.
All created files, including partial and invalidated copies, remain on failure.
"""
from pathlib import Path
import base64
import hashlib
import json
import math
import os
import shutil
import stat
import struct
import time
import uuid
import zipfile
import zlib

import archive_headers as headers


CAPS = {'max_selected': 64, 'max_member_bytes': 16*1024**3,
        'max_total_bytes': 64*1024**3, 'chunk_bytes': 1024**2,
        'max_elapsed_seconds': 3600.0}
DISK_RESERVE_BYTES = 2*1024**3


class PreparationError(ValueError):
    pass


class PreparationCancelled(PreparationError):
    pass


class SourceChanged(PreparationError):
    pass


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _limits(overrides):
    result = dict(CAPS)
    if overrides is None:
        return result
    if not isinstance(overrides, dict) or set(overrides)-set(CAPS):
        raise PreparationError('Unsupported preparation limit fields')
    for key, value in overrides.items():
        valid = type(value) in (int, float) if key == 'max_elapsed_seconds' else type(value) is int
        if not valid or not math.isfinite(value) or not 0 < value <= CAPS[key]:
            raise PreparationError('Invalid or increased preparation limit: '+key)
        result[key] = value
    return result


def _identity(value):
    return headers._identity(value)


def _check_source(requested, canonical, expected, stream=None):
    try:
        same = (requested.resolve(strict=True) == canonical
                and _identity(requested.stat()) == expected
                and (stream is None or _identity(os.fstat(stream.fileno())) == expected))
    except OSError as exc:
        raise SourceChanged('Archive source/path is no longer inspectable: '+str(exc)) from exc
    if not same:
        raise SourceChanged('Archive source/path changed; selected set cannot be imported')


def _observation(observation, names, bounds):
    if (not isinstance(observation, dict) or observation.get('status') not in ('inspected', 'partial')
            or not isinstance(observation.get('archive'), dict)
            or not isinstance(observation.get('members'), list)):
        raise PreparationError('A successful saved header observation is required')
    if (not isinstance(names, (list, tuple)) or not names or len(names) > bounds['max_selected']
            or any(not headers._safe_member(n) or Path(n).suffix.lower() != '.xisf' for n in names)
            or len(set(names)) != len(names)):
        raise PreparationError('Select unique bounded safe exact XISF member names')
    archive = observation['archive']
    expected = headers._expected_identity(archive.get('before'))
    if (expected is None or set(expected) != set(headers.IDENTITY_FIELDS)
            or _json(expected) != _json(archive.get('after'))):
        raise PreparationError('Saved archive needs stable full typed before/after identity')
    for field in ('requested_path', 'canonical_path'):
        if not isinstance(archive.get(field), str) or not archive[field]:
            raise PreparationError('Saved archive path is missing')
    selected = []
    for name in names:
        matches = [m for m in observation['members'] if isinstance(m, dict) and m.get('member') == name]
        if len(matches) != 1 or matches[0].get('status') != 'inspected':
            raise PreparationError('Selected member was not successfully and uniquely inspected: '+name)
        item = matches[0]
        if not isinstance(item.get('zip_member'), dict) or item['zip_member'].get('name') != name:
            raise PreparationError('Saved exact member identity is missing: '+name)
        size = item['zip_member'].get('bytes')
        if type(size) is not int or size <= 0 or size > bounds['max_member_bytes']:
            raise PreparationError('Selected member exceeds the positive per-member byte limit: '+name)
        raw = base64.b64decode(item.get('xml_base64', ''), validate=True)
        if (type(item.get('xml_bytes')) is not int or not 0 < len(raw) <= headers.CAPS['max_xml_bytes']
                or item['xml_bytes'] != len(raw)
                or item.get('xml_sha256') != hashlib.sha256(raw).hexdigest()
                or type(item.get('requested_member_prefix_bytes')) is not int
                or item['requested_member_prefix_bytes'] != 16+len(raw)
                or 16+len(raw) > size):
            raise PreparationError('Saved XML byte/digest/prefix identity is invalid: '+name)
        selected.append(item)
    if sum(m['zip_member']['bytes'] for m in selected) > bounds['max_total_bytes']:
        raise PreparationError('Selected set exceeds total uncompressed byte limit')
    return archive, expected, selected


class _PayloadReader:
    """Keep classic-directory admission caps; separately budget selected payload I/O."""
    def __init__(self, stream, size, budget, bounds, check):
        self.stream, self.size, self.budget = stream, size, budget
        self.bytes_read, self.check = 0, check
        self.single = max(headers.CAPS['max_central_bytes'], bounds['chunk_bytes'], 65557)

    def read(self, size=-1):
        self.check()
        if size is None or size < 0:
            size = max(0, self.size-self.tell())
        if size > self.single or self.bytes_read+size > self.budget:
            raise PreparationError('Encoded archive read budget exceeded')
        value = self.stream.read(size)
        self.bytes_read += len(value)
        self.check()
        return value

    def seek(self, offset, whence=0):
        self.check()
        return self.stream.seek(offset, whence)

    def tell(self):
        return self.stream.tell()

    def seekable(self):
        return True


def _directory(parent_fd, name):
    try:
        os.mkdir(name, 0o700, dir_fd=parent_fd)
    except FileExistsError:
        pass
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    if not stat.S_ISDIR(os.fstat(fd).st_mode):
        os.close(fd)
        raise PreparationError('Output hierarchy is not an owned regular directory')
    return fd


def _destination(namespace_fd, archive_name, member):
    current = os.dup(namespace_fd)
    try:
        parts = [archive_name]+member.split('/')
        for name in parts[:-1]:
            next_fd = _directory(current, name)
            os.close(current)
            current = next_fd
        fd = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=current)
        return os.fdopen(fd, 'wb')
    finally:
        os.close(current)


def _payload_chunks(source_zip, info, reader, bounds, check):
    """Use ZipInfo/local admission, then bound *actual* decompressed bytes.

    ZipExtFile truncates to its declared uncompressed length before CRC. Its
    installed-runtime private compressed-start position is used only to locate
    the admitted data, not to infer payload completeness. Unknown runtime fails.
    """
    reader.seek(info.header_offset)
    raw = reader.read(30)
    if len(raw) != 30:
        raise PreparationError('Truncated selected ZIP local header')
    local = struct.unpack('<4s5H3I2H', raw)
    if local[0] != b'PK\x03\x04':
        raise PreparationError('Invalid selected ZIP local header signature')
    if local[2] != info.flag_bits or local[3] != info.compress_type:
        raise PreparationError('Selected ZIP local flags/method contradict central directory')
    # With bit3, CRC and sizes can be provisional/zero in the local header;
    # the authoritative central values are checked against the full payload.
    if not local[2] & 8 and (local[6], local[7], local[8]) != (info.CRC, info.compress_size, info.file_size):
        raise PreparationError('Selected ZIP local CRC/sizes contradict central directory')
    expected_start = info.header_offset+30+local[9]+local[10]
    with source_zip.open(info, 'r') as member:
        start = getattr(member, '_orig_compress_start', None)
        if type(start) is not int or start != expected_start:
            raise PreparationError('ZIP runtime lacks a verified compressed-data position')
        reader.seek(start)
        remaining = info.compress_size
        if info.compress_type == zipfile.ZIP_STORED:
            if remaining != info.file_size:
                raise PreparationError('Stored compressed/uncompressed lengths disagree')
            while remaining:
                check()
                block = reader.read(min(remaining, bounds['chunk_bytes']))
                if not block:
                    raise PreparationError('Truncated stored member data')
                remaining -= len(block)
                yield block
            return
        decompressor = zlib.decompressobj(-15)
        while remaining:
            check()
            block = reader.read(min(remaining, bounds['chunk_bytes']))
            if not block:
                raise PreparationError('Truncated deflated member data')
            remaining -= len(block)
            pending = block
            while pending:
                check()
                decoded = decompressor.decompress(pending, bounds['chunk_bytes'])
                pending = decompressor.unconsumed_tail
                if decompressor.unused_data:
                    raise PreparationError('Trailing bytes inside declared deflated member data')
                if decoded:
                    yield decoded
        while True:
            check()
            decoded = decompressor.decompress(b'', bounds['chunk_bytes'])
            if not decoded:
                break
            yield decoded
        if not decompressor.eof or decompressor.unused_data:
            raise PreparationError('Deflated member did not finish at its declared compressed boundary')


def prepare_zip_xisf_members(observation, member_names, allowed_roots, cache_root, *,
                             cancel_event=None, on_progress=None, limits=None):
    """Stream a complete selected set, returning importable files ONLY on success.

    Limits can only lower CAPS. Disk admission reserves a fixed2GiB. Source SHA
    means copied member content; no whole-archive SHA is computed. Deadline and
    cancellation are cooperative and cannot interrupt a blocked filesystem call.
    """
    started = time.monotonic()
    report = {'status': 'failed', 'archive': {}, 'selected_members': [], 'output_dir': None,
              'files': [], 'retained_partial_files': [], 'errors': [],
              'qualifications': ['Preparation verifies selected file content, not scientific state, physical calibration or image quality.',
                  'No science arrays decoded; source archive whole-content SHA not computed.',
                  'Deadline and cancellation checks are cooperative, not a hard I/O timeout.'],
              'selected_bytes': 0, 'completed_bytes': 0, 'completed_members': 0,
              'encoded_container_bytes_read': 0, 'disk_reserve_bytes': DISK_RESERVE_BYTES}
    stream = None
    namespace_fd = None
    source_expected = requested = canonical = None
    namespace_identity = None
    created = []
    reader = None
    try:
        bounds = _limits(limits)
        report['limits'] = bounds
        archive, source_expected, selected = _observation(observation, member_names, bounds)
        report['archive'] = {'requested_path': archive['requested_path'],
            'canonical_path': archive['canonical_path'], 'before': source_expected}
        report['selected_members'] = list(member_names)
        report['selected_bytes'] = sum(m['zip_member']['bytes'] for m in selected)
        requested = Path(archive['requested_path']).absolute()
        canonical = Path(archive['canonical_path'])

        def check():
            if cancel_event is not None and cancel_event.is_set():
                raise PreparationCancelled('Preparation cancelled; all partial files retained')
            if time.monotonic()-started > bounds['max_elapsed_seconds']:
                raise PreparationError('Cooperative preparation deadline exceeded')

        def progress():
            check()
            if on_progress is not None:
                on_progress({'selected_members': len(selected), 'completed_members': report['completed_members'],
                    'selected_bytes': report['selected_bytes'], 'completed_bytes': report['completed_bytes']})
            check()

        check()
        _check_source(requested, canonical, source_expected)
        fresh = headers.inspect_zip_xisf_headers(requested, list(member_names), allowed_roots,
                                                expected_identity=source_expected)
        check()
        _check_source(requested, canonical, source_expected)
        if fresh['status'] == 'source_changed':
            raise SourceChanged('Archive changed while rechecking primary headers')
        if fresh['status'] != 'inspected':
            details = fresh.get('errors', [])+[m.get('error', '') for m in fresh.get('members', [])]
            raise PreparationError('Fresh selected header admission failed: '+'; '.join(details))
        if (_json(fresh['archive']['central_directory']) != _json(archive.get('central_directory'))
                or fresh['archive']['canonical_path'] != str(canonical)):
            raise SourceChanged('Current central directory/canonical source differs from saved inspection')
        for old, new in zip(selected, fresh['members']):
            if old['member'] != new['member'] or any(_json(old.get(k)) != _json(new.get(k))
                for k in ('zip_member', 'xml_bytes', 'xml_sha256', 'xml_base64', 'facts')):
                raise SourceChanged('Current member/header facts differ from saved inspection: '+old['member'])

        cache = Path(cache_root).absolute()
        cache.mkdir(parents=True, exist_ok=True)
        if cache.is_symlink():
            raise PreparationError('Cache root must not itself be a symlink')
        cache = cache.resolve(strict=True)
        if shutil.disk_usage(cache).free < report['selected_bytes']+DISK_RESERVE_BYTES:
            raise PreparationError('Insufficient free disk for selected bytes plus2GiB reserve')
        archive_name = canonical.name
        if not headers._safe_member(archive_name):
            raise PreparationError('Archive basename cannot form a safe preserved output hierarchy')
        root_fd = os.open(cache, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            name = uuid.uuid4().hex
            os.mkdir(name, 0o700, dir_fd=root_fd)  # Exclusive namespace; never reuse.
            namespace_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
        finally:
            os.close(root_fd)
        namespace = cache/name
        report['output_dir'] = str(namespace)
        namespace_identity = os.fstat(namespace_fd)
        progress()
        stream = open(os.open(canonical, os.O_RDONLY | os.O_NOFOLLOW), 'rb', closefd=True)
        _check_source(requested, canonical, source_expected, stream)
        # Two bounded central/end reads, selected local-header name/extra bytes,
        # and exact selected compressed lengths. No whole-archive read budget.
        compressed = sum(m['zip_member']['compressed_bytes'] for m in selected)
        budget = compressed+2*headers.CAPS['max_central_bytes']+2*65557+len(selected)*(60+2*65535)
        reader = _PayloadReader(stream, source_expected['bytes'], budget, bounds, check)
        central, records = headers._central_directory(reader, headers.CAPS)
        if _json(central) != _json(archive['central_directory']):
            raise SourceChanged('Archive central metadata changed before payload copy')
        with zipfile.ZipFile(reader, 'r', allowZip64=False) as source_zip:
            infos = source_zip.infolist()
            if len(infos) != len(records):
                raise PreparationError('ZIP parsers disagree on directory membership')
            mapped = {}
            for record, info in zip(records, infos):
                mapped.setdefault(record['name'], []).append((record, info))
            for item in selected:
                check()
                name = item['member']
                pairs = mapped.get(name, [])
                if len(pairs) != 1 or _json(pairs[0][0]) != _json(item['zip_member']):
                    raise SourceChanged('Exact selected central member changed: '+name)
                record, info = pairs[0]
                if (info.filename != name or info.orig_filename != name
                        or info.header_offset != record['header_offset'] or info.file_size != record['bytes']
                        or info.compress_size != record['compressed_bytes'] or info.flag_bits != record['flags']
                        or info.compress_type != record['method']):
                    raise PreparationError('ZIP parser selected-member identity disagreement')
                destination = namespace/archive_name/Path(name)
                retained = {'member': name, 'path': str(destination), 'bytes': 0, 'status': 'partial'}
                digest = hashlib.sha256()
                crc = 0
                prefix = bytearray()
                with _destination(namespace_fd, archive_name, name) as output:
                    created.append(retained)
                    for chunk in _payload_chunks(source_zip, info, reader, bounds, check):
                        check()
                        count = len(chunk)
                        if (retained['bytes']+count > record['bytes']
                                or report['completed_bytes']+count > bounds['max_total_bytes']):
                            raise PreparationError('Actual member/selected bytes exceed declared or bounded lengths')
                        if output.write(chunk) != count:
                            raise PreparationError('Short output write')
                        digest.update(chunk)
                        crc = zlib.crc32(chunk, crc)
                        need = item['requested_member_prefix_bytes']-len(prefix)
                        if need > 0:
                            prefix.extend(chunk[:need])
                        retained['bytes'] += count
                        report['completed_bytes'] += count
                        progress()
                    if retained['bytes'] != record['bytes']:
                        raise PreparationError('Copied member length differs from declared uncompressed length')
                    if f'{crc & 0xffffffff:08x}' != record['crc32_documentary']:
                        raise PreparationError('Complete copied member CRC32 differs from central metadata')
                    expected_prefix = b'XISF0100'+struct.pack('<II', item['xml_bytes'], 0)
                    if prefix[:16] != expected_prefix or hashlib.sha256(prefix[16:]).hexdigest() != item['xml_sha256']:
                        raise SourceChanged('Copied member primary XML differs from inspected header')
                    output.flush()
                    os.fsync(output.fileno())
                    retained['output_identity'] = _identity(os.fstat(output.fileno()))
                retained.update(status='verified_payload', sha256=digest.hexdigest(),
                    header_sha256=item['xml_sha256'], crc32_verified=True)
                report['completed_members'] += 1
                _check_source(requested, canonical, source_expected, stream)
                progress()
        check()
        _check_source(requested, canonical, source_expected, stream)
        for item in created:
            path = Path(item['path'])
            if (not path.resolve(strict=True).is_relative_to(namespace)
                    or path.is_symlink() or _identity(path.stat()) != item['output_identity']):
                raise PreparationError('Prepared output path/content identity changed before completion')
        current_namespace = namespace.stat()
        if (current_namespace.st_dev, current_namespace.st_ino) != (namespace_identity.st_dev, namespace_identity.st_ino):
            raise PreparationError('Prepared output namespace identity changed')
        check()
        report['status'] = 'completed'
    except PreparationCancelled as exc:
        report['status'] = 'cancelled'
        report['errors'].append(str(exc))
    except SourceChanged as exc:
        report['status'] = 'source_changed'
        report['errors'].append(str(exc))
    except Exception as exc:
        report['errors'].append(str(exc))
    finally:
        if reader is not None:
            report['encoded_container_bytes_read'] = reader.bytes_read
        if stream is not None:
            try:
                _check_source(requested, canonical, source_expected, stream)
                report['archive']['after'] = _identity(os.fstat(stream.fileno()))
            except SourceChanged as exc:
                report['status'] = 'source_changed'
                report['errors'].append(str(exc))
            stream.close()
        if namespace_fd is not None:
            os.close(namespace_fd)
        if report['status'] == 'completed':
            report['files'] = created
        else:
            report['retained_partial_files'] = created
        report['elapsed_seconds'] = time.monotonic()-started
    return report
