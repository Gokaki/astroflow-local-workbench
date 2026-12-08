"""One cross-process heavy-stage permit; no source cleanup or system changes.

All native hosts and large Python array stages share this gate. Lightweight UI
and metadata remain independent. Serial execution is a conservative baseline,
not a claim of optimal M5 throughput.
"""
from workbench_config import configured_path, configured_registries
from contextlib import contextmanager
from pathlib import Path
import fcntl
import os
import shutil
import subprocess
import threading
import time

PROJECT = configured_path('WORKSPACE', '.local')
LOCK_PATH = PROJECT / 'diagnostics' / 'heavy-stage.lock'
_LOCAL = threading.RLock()
_DEPTH = threading.local()

# Explicit retained diagnostics for this local installation. Unknown ownership
# in any of them must block new source-view native work, just like production.
RETAINED_NATIVE_REGISTRIES = configured_registries()


def retained_native_admission(receipt_path, *, project=PROJECT):
    """Require the existing permit and persist each retained registry result.

    Callers supply an owned run receipt path, never a browser destination. This
    observes recorded private native groups only; it never signals a process.
    """
    from native_ownership import unresolved_native_records
    from provenance import atomic_json, utc_now
    if not getattr(_DEPTH, 'value', 0):
        raise RuntimeError('Retained native admission requires the shared heavy permit')
    project = Path(project)
    roots = [project/'runs', *[Path(p) for p in RETAINED_NATIVE_REGISTRIES]]
    receipt = {'status': 'checking', 'created_at': utc_now(), 'registries': [],
               'permit_held': True, 'signals_sent': False}
    try:
        if not RETAINED_NATIVE_REGISTRIES:
            raise RuntimeError('Explicit retained native registry configuration is required before native admission')
        for root in roots:
            entry = {'path': str(root), 'status': 'checking'}
            receipt['registries'].append(entry)
            if not root.is_dir():
                raise RuntimeError('Required retained native registry is unavailable: '+str(root))
            blockers = unresolved_native_records(root, permit_held=True)
            if blockers:
                entry.update(status='blocked', blockers=blockers)
                raise RuntimeError('Recorded native groups remain live or unknown: '+str(root))
            entry['status'] = 'clear'
        receipt['status'] = 'passed'
    except Exception as exc:
        receipt.update(status='failed', error=str(exc))
        raise
    finally:
        # Failure to persist admission also prevents subsequent payload work.
        atomic_json(receipt_path, receipt, immutable=True)
    return receipt


class ResourceCancelled(RuntimeError):
    pass


def _check_cancel(cancel_event):
    if cancel_event is not None and cancel_event.is_set():
        raise ResourceCancelled('Cancellation confirmed while waiting for resources')


@contextmanager
def heavy_stage(*, cancel_event=None, on_wait=None, label='Native processing'):
    """Serialize memory-heavy work across threads, diagnostics and app processes.

    Reentrant within one thread. Callback fires once on first wait. Lock file
    persists; it is never deleted. Callers must reconcile owned native children
    after service interruption before starting another attempt.
    """
    _check_cancel(cancel_event)
    waiting = False
    while not _LOCAL.acquire(timeout=.2):
        _check_cancel(cancel_event)
        if not waiting and on_wait:
            on_wait(label)
        waiting = True
    try:
        depth = getattr(_DEPTH, 'value', 0)
        if depth:
            _DEPTH.value = depth + 1
            try:
                yield {'waiting': False, 'lock': str(LOCK_PATH)}
            finally:
                _DEPTH.value -= 1
            return
        LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        start = time.monotonic()
        with LOCK_PATH.open('a+b') as stream:
            while True:
                _check_cancel(cancel_event)
                try:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if not waiting and on_wait:
                        on_wait(label)
                    waiting = True
                    if cancel_event is not None:
                        cancel_event.wait(.2)
                    else:
                        time.sleep(.2)
            _DEPTH.value = 1
            try:
                _check_cancel(cancel_event)
                from native_ownership import unresolved_native_records
                # Once this process holds the shared permit, a live service
                # owner cannot justify another remaining native process group.
                unresolved=unresolved_native_records(permit_held=True)
                if unresolved:
                    raise RuntimeError('A recorded native process group has not stopped; no new heavy work was started. Job '+unresolved[0]['job_id'])
                yield {'waiting': waiting, 'wait_seconds': time.monotonic()-start,
                       'lock': str(LOCK_PATH), 'policy': 'one shared heavy stage'}
            finally:
                _DEPTH.value = 0
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
    finally:
        _LOCAL.release()


def finishing_lrgb_capacity(config, *, path):
    """Observe the existing paired-finishing budget, never reserve/discount it.

    Canonical execution paths only. Dynamic capacity is not scientific intent
    and must not enter recipe/plan/source hashes. Runtime admission is separate.
    """
    from schema import needs_lrgb2
    import stat
    if config.get('workflow') != 'finishing' or not needs_lrgb2(config):
        return None
    channels = config.get('channels')
    if not isinstance(channels, list) or not channels:
        raise ValueError('Finishing capacity requires the prepared input channels')
    size = 0
    for channel in channels:
        files = channel.get('lights')
        if not isinstance(files, list) or len(files) != 1:
            raise ValueError('Finishing requires one canonical image per input')
        info = Path(files[0]).stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size <= 0:
            raise ValueError('Finishing capacity requires readable regular image files')
        size += info.st_size
    estimate = size*12+256*1024**2
    reserve = 6*1024**3
    free = shutil.disk_usage(path).free
    return dict(policy='finishing-lrgb-existing-12x-v1', input_bytes=size,
                next_stage_bytes=estimate, reserve_bytes=reserve,
                required_bytes=estimate+reserve, available_bytes=free,
                ok=free >= estimate+reserve, observed_at_unix=time.time(),
                estimate_not_peak_guarantee=True)


def require_disk(next_stage_bytes, *, path=PROJECT, reserve_bytes=2*1024**3):
    """Check capacity without filling the disk or deleting existing files."""
    estimate = int(next_stage_bytes)
    if estimate < 0:
        raise ValueError('Disk estimate must be nonnegative')
    free = shutil.disk_usage(path).free
    if estimate + reserve_bytes > free:
        raise RuntimeError('Insufficient free space for the next stage: '
                           f'{estimate/1024**3:.2f} GiB estimated plus '
                           f'{reserve_bytes/1024**3:.2f} GiB reserve; '
                           f'{free/1024**3:.2f} GiB available. All files were retained.')
    return {'available_bytes': free, 'next_stage_estimate_bytes': estimate,
            'reserve_bytes': reserve_bytes, 'estimate_not_peak_guarantee': True}


def process_tree_rss(pid):
    """Sample owned PID and descendants; RSS sum may count shared pages twice.

    This does not measure GPU/ANE allocation or system-wide memory pressure.
    Full process names/arguments are neither returned nor retained.
    """
    try:
        result = subprocess.run(['/bin/ps', '-axo', 'pid=,ppid=,rss='],
                                capture_output=True, text=True, timeout=3)
        rows = []
        for line in result.stdout.splitlines():
            fields = line.split()
            if len(fields) == 3:
                rows.append(tuple(map(int, fields)))
        owned = {int(pid)}
        while True:
            expanded = owned | {p for p, parent, _ in rows if parent in owned}
            if expanded == owned:
                break
            owned = expanded
        selected = [{'pid': p, 'rss_bytes': rss*1024}
                    for p, _, rss in rows if p in owned]
        return {'rss_sum_bytes': sum(r['rss_bytes'] for r in selected),
                'processes': selected, 'method': 'ps descendant RSS sum',
                'includes_shared_page_double_counting': True,
                'device_allocations_measured': False}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {'rss_sum_bytes': None, 'method': 'unavailable',
                'device_allocations_measured': False}
