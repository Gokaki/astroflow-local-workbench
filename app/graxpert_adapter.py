"""Run the installed GraXpert AI background extractor with auditable FITS products.

No approximation or native-app/source patch is used. The selected model must
already be installed. Native GraXpert may save its own model preference; a copy
of the pre-run preferences is retained, never restored or manually changed.
"""
from workbench_config import configured_path
from pathlib import Path
import hashlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import time
import warnings
from contextlib import ExitStack
from functools import wraps
from datetime import datetime

import numpy as np
from astropy.io import fits
try:
    from .resources import heavy_stage, require_disk
    from .provenance import image_statistics, difference_statistics
except ImportError:
    from resources import heavy_stage, require_disk
    from provenance import image_statistics, difference_statistics

GRAXPERT = configured_path('GRAXPERT', 'unconfigured/GraXpert')
ARCHIVE = configured_path('ARCHIVE', 'inputs')
PROJECT = configured_path('WORKSPACE', '.local')
MEAN_PYTHON = configured_path('GX_MEAN_PYTHON', 'unconfigured/gx-mean-python')
NUMERIC_POLICY = 'gx302-numpy1243-hwc-f32-global-mean-v2'
MEAN_CODE = '''import sys,json,hashlib,platform
import numpy as np
import numpy.core._multiarray_umath as core
if np.__version__ != "1.24.3": raise RuntimeError("Expected pinned NumPy1.24.3")
a=np.load(sys.argv[1],mmap_mode="r")
if a.dtype!=np.float32 or a.ndim!=3 or not a.flags.c_contiguous: raise RuntimeError("Expected native-order float32 HWC")
v=np.mean(a,dtype=np.float32)
if not np.isfinite(v): raise RuntimeError("Nonfinite native background mean")
r={"mean":float(v),"dtype":"float32","order":"C-HWC","shape":list(a.shape),"numpy_version":np.__version__,"python_version":sys.version,"machine":platform.machine(),"numpy_core_sha256":hashlib.sha256(open(core.__file__,"rb").read()).hexdigest()}
with open(sys.argv[2],"x") as f: json.dump(r,f,indent=2,allow_nan=False)
print("Validated GraXpert native-order NumPy1.24.3 float32 global reduction")
'''
TIMEOUT = 3600
DRAIN_TIMEOUT = 10.0
DRAIN_POLL_SECONDS = .1


class GraXpertError(RuntimeError):
    """The real native result failed verification; logs and partial files remain."""


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _model_path(model):
    support = configured_path('GRAXPERT_SUPPORT', 'unconfigured/application-support')
    for appname in ('GraXpert', 'graxpert'):
        candidate = support / appname / 'bge-ai-models' / model / 'model.onnx'
        if candidate.is_file():
            return candidate.resolve()
    raise GraXpertError(f'GraXpert background model {model} is not installed locally. '
                       'Install the selected model in GraXpert before starting this job.')


def _preferences_path():
    support = configured_path('GRAXPERT_SUPPORT', 'unconfigured/application-support')
    for appname in ('GraXpert', 'graxpert'):
        candidate = support / appname / 'preferences.json'
        if candidate.is_file():
            return candidate.resolve()
    return None


def _write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False))


def numeric_backend_readiness():
    """Read-only readiness for the exact installed GraXpert reduction contract."""
    metadata = GRAXPERT.parent.parent / 'Resources/numpy-1.24.3.dist-info/METADATA'
    package = configured_path('GX_MEAN_PACKAGES', 'unconfigured/gx-site-packages')
    installed = package / 'numpy-1.24.3.dist-info/METADATA'
    core = package / 'numpy/core/_multiarray_umath.cpython-311-darwin.so'
    reason = None
    if not MEAN_PYTHON.is_file() or not os.access(MEAN_PYTHON, os.X_OK):
        reason = 'The project-only GraXpert NumPy1.24.3 validation runtime is unavailable.'
    elif not metadata.is_file() or '\nVersion: 1.24.3\n' not in metadata.read_text(errors='replace'):
        reason = 'Installed GraXpert numeric backend changed; its new reduction contract requires verification.'
    elif not installed.is_file() or '\nVersion: 1.24.3\n' not in installed.read_text(errors='replace') or not core.is_file():
        reason = 'The project-only validation runtime does not contain the pinned NumPy1.24.3 backend.'
    return {'ready': reason is None, 'status': 'ready' if reason is None else 'blocked',
            'reason': reason, 'policy': NUMERIC_POLICY, 'numpy_version': '1.24.3',
            'python': str(MEAN_PYTHON), 'numpy_core': str(core),
            'helper_code_sha256': hashlib.sha256(MEAN_CODE.encode()).hexdigest()}


def _native_background_mean(path, work, shape, run_command=None):
    """Reproduce native dtype, version and HWC reduction order without full RAM copies."""
    ready = numeric_backend_readiness()
    if not ready['ready']:
        raise GraXpertError(ready['reason'])
    hwc_shape = (shape[-2], shape[-1], 1 if len(shape) == 2 else shape[0])
    scratch = np.lib.format.open_memmap(work/'native_background_hwc.npy', mode='w+',
                                       dtype=np.float32, shape=hwc_shape)
    with fits.open(path, memmap=True) as h:
        for y in range(0, shape[-2], 128):
            sl = (slice(y, y+128), slice(None))
            if len(shape) == 3:
                block = np.asarray(h[0].section[(slice(None),)+sl], dtype=np.float32)
                scratch[y:y+128] = np.moveaxis(block, 0, -1)
            else:
                scratch[y:y+128, :, 0] = h[0].section[sl]
    scratch.flush()
    del scratch
    result_path = work/'native_mean.json'
    argv = [str(MEAN_PYTHON), '-I', '-c', MEAN_CODE,
            str(work/'native_background_hwc.npy'), str(result_path)]
    (run_command or _run_command)(argv, work, work/'native_mean.log', timeout=120)
    result = json.loads(result_path.read_text())
    if result.get('numpy_version') != '1.24.3' or result.get('shape') != list(hwc_shape) or result.get('order') != 'C-HWC' or result.get('dtype') != 'float32':
        raise GraXpertError('The native numeric helper did not verify its exact reduction layout/version')
    if result.get('numpy_core_sha256') != _sha256(ready['numpy_core']):
        raise GraXpertError('Numeric validation backend changed during reduction')
    value = result.get('mean')
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
        raise GraXpertError('Numeric helper produced no finite native background mean')
    result.update(policy=NUMERIC_POLICY, helper_code_sha256=ready['helper_code_sha256'],
                  helper_python_sha256=_sha256(MEAN_PYTHON), helper_python_bytes=MEAN_PYTHON.stat().st_size,
                  numpy_core_bytes=Path(ready['numpy_core']).stat().st_size)
    return np.float32(value), result


def _normalised_native_argv(argv):
    if not isinstance(argv, list) or any(not isinstance(x, str) for x in argv) or argv.count('-output') != 1:
        raise ValueError('No exact native argument receipt')
    result = list(argv)
    result[1] = '<verified-input>'
    result[result.index('-output')+1] = '<new-output-stem>'
    return result


def _try_resume_native(prior_work, *, source, source_hash, model_hash, model,
                       smoothing, clean_input, native_input, shape, work, argv,
                       diagnostics):
    """Revalidate only the identified old mean-check failure, never trust scratch as a product."""
    if prior_work is None:
        return None
    attempt = {'requested': str(prior_work), 'accepted_for_revalidation': False,
               'native_inference_rerun': False, 'scientific_acceptance': False}
    diagnostics['native_resume'] = attempt
    try:
        prior = Path(prior_work).resolve(strict=True)
        if prior == work or not prior.is_dir() or prior.is_relative_to(ARCHIVE.resolve()):
            raise ValueError('Resume must identify an existing generated native work directory')
        diag_path = prior/'diagnostics.json'
        old = json.loads(diag_path.read_text())
        expected_error = 'GraXpertError: GraXpert output is inconsistent with its saved subtraction model'
        if old.get('ok') is not False or old.get('error') != expected_error:
            raise ValueError('Prior scratch is not the recognized subtraction-mean validation failure')
        if old.get('numeric_validation_policy') not in {None, 'gx302-streamed64-cast32-v1'}:
            raise ValueError('Prior failure was not produced by the superseded mean policy')
        if not (old.get('source_sha256_before') == source_hash and old.get('model_sha256') == model_hash
                and old.get('model') == model and old.get('smoothing') == smoothing
                and old.get('correction') == 'Subtraction' and old.get('gpu') is False
                and old.get('native_clipped_pixels') == 0 and old.get('operation') == 'background-extraction'):
            raise ValueError('Prior native source/model/parameters/clipping do not match')
        if _sha256(Path(old['source']).resolve(strict=True)) != source_hash:
            raise ValueError('Prior native source content changed')
        native_log = prior/'native.log'
        runner_path = prior/'native.log.runner.json'
        runner = json.loads(runner_path.read_text())
        drain = runner.get('descendant_drain', {})
        if runner.get('returncode') != 0 or drain.get('inspection_status') != 'verified' or drain.get('remaining_members'):
            raise ValueError('Prior native exit/owned-group teardown was not verified')
        if _normalised_native_argv(old.get('argv')) != _normalised_native_argv(argv) or runner.get('argv') != old.get('argv'):
            raise ValueError('Prior exact native argv differs from this request')
        if not re.search(r'Starting GraXpert CLI, Background-Extraction, version: 3\.0\.2\b', native_log.read_text(errors='replace')):
            raise ValueError('Prior native application version is not the verified GraXpert3.0.2')
        old_input = Path(old['argv'][1]).resolve(strict=True)
        if old_input.parent != prior or old_input.name != 'input_linear.fit':
            raise ValueError('Prior input identity is outside its native work directory')
        old_header, new_header = fits.getheader(old_input), fits.getheader(clean_input)
        for card in new_header.cards:
            if card.keyword in {'CHECKSUM', 'DATASUM', 'HISTORY', 'COMMENT', 'DATE', ''}:
                continue
            if old_header.get(card.keyword) != card.value:
                raise ValueError('Prior native input header differs: ' + card.keyword)
        if tuple(old_header.get('NAXIS'+str(i), 0) for i in range(old_header.get('NAXIS', 0), 0, -1)) != shape:
            raise ValueError('Prior native input geometry differs')
        with fits.open(old_input, memmap=True) as hdus:
            for sl in _tiles(shape):
                previous = np.asarray(hdus[0].section[sl], dtype=np.float32)
                if not np.array_equal(previous, native_input[sl]):
                    raise ValueError('Prior native pixels do not equal the freshly reconstructed affine input')
        old_stem = prior/'native_corrected'
        corrected, background = _discover(old_stem), _discover(old_stem, background=True)
        ended = datetime.fromisoformat(runner['end']).timestamp()
        started = datetime.fromisoformat(runner['start']).timestamp()
        for artifact in [old_input, corrected, background]:
            if artifact.resolve().parent != prior or not started-1 <= artifact.stat().st_mtime <= ended+1:
                # Input is written BEFORE the native launch; it is validated by
                # full reconstructed pixels instead of this output-time check.
                if artifact != old_input:
                    raise ValueError('Prior native artifact was changed outside its recorded execution interval')
        identities = {name: {'path': str(path), 'sha256': _sha256(path), 'bytes': path.stat().st_size}
                      for name, path in [('input', old_input), ('corrected', corrected), ('background', background),
                                         ('native_log', native_log), ('runner', runner_path), ('diagnostics', diag_path)]}
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError,
            json.JSONDecodeError, fits.verify.VerifyError, GraXpertError) as exc:
        attempt['fallback_reason'] = str(exc)
        return None
    # All prerequisites passed. New exclusive copies cannot overwrite any old
    # product; errors during copying fail rather than launching over partials.
    copied = {}
    for name, path in [('corrected', corrected), ('background', background), ('native_log', native_log)]:
        dest = work/({'corrected': 'revalidated_native_corrected.fits',
                      'background': 'revalidated_native_background.fits', 'native_log': 'native.log'}[name])
        with path.open('rb') as src, dest.open('xb') as out:
            shutil.copyfileobj(src, out, 1024*1024)
        if _sha256(dest) != identities[name]['sha256'] or _sha256(path) != identities[name]['sha256']:
            raise GraXpertError('Prior native artifact changed during its exclusive revalidation copy')
        copied[name] = dest
    attempt.update(accepted_for_revalidation=True, prior_work=str(prior), prior_artifacts=identities,
                   prior_numeric_policy=old.get('numeric_validation_policy', 'legacy streamed64/cast32 mean'),
                   new_numeric_policy=NUMERIC_POLICY,
                   input_pixel_equality='full image against freshly reconstructed source affine mapping',
                   native_execution='Previous GraXpert inference; no inference rerun. Full new scientific QA still required.',
                   provenance_limit='Prior native output hashes were not recorded before the old failed QA; current copies are content-bound and independently revalidated.')
    _write_json(work/'native-revalidation.json', attempt)
    return copied['corrected'], copied['background']


def _owned_group_snapshot(pgid, *, exited=None, timeout_seconds=3):
    """Strict ps snapshot: inspection failure must never look like an empty group."""
    try:
        result = subprocess.run(['/bin/ps', '-axo', 'pid=,pgid=,lstart=,stat=,comm='],
                                capture_output=True, text=True, timeout=timeout_seconds)
        if result.returncode or not result.stdout.strip():
            raise GraXpertError('Cannot inspect the owned native process group (ps failed)')
        found = []
        for line in result.stdout.splitlines():
            fields = line.split(None, 8)
            if len(fields) < 2:
                continue
            if int(fields[1]) != pgid:
                continue
            if len(fields) != 9:
                raise GraXpertError('Cannot establish an exact owned descendant identity')
            identity = {'pid': int(fields[0]), 'started': ' '.join(fields[2:7]),
                        'executable': fields[8]}
            if fields[7].startswith('Z'):
                if exited is not None:
                    exited.append(dict(identity, process_state=fields[7]))
                continue  # A zombie has exited and cannot still process pixels.
            found.append(identity)
        return found
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise GraXpertError('Owned process-group inspection is unavailable; no successful drain is asserted') from exc


def _drain_owned_group(pgid, *, deadline, receipt):
    """Wait only for this newly created session; never signal discovered members."""
    start = time.monotonic()
    zombies = []
    initial = _owned_group_snapshot(pgid, exited=zombies,
        timeout_seconds=min(3, max(.001, deadline - time.monotonic())))
    known = {item['pid']: item for item in initial}
    receipt['descendant_drain'] = {'initial_members': initial, 'observed_members': list(initial),
        'remaining_members': initial, 'timeout_seconds': DRAIN_TIMEOUT,
        'status': 'waiting' if initial else 'empty', 'signals_sent_to_descendants': False,
        'exited_zombie_members': zombies, 'executable_transitions': []}
    drain = receipt['descendant_drain']
    current = initial
    try:
        while current:
            if time.monotonic() >= deadline:
                drain['status'] = 'unresolved'
                raise GraXpertError('Owned GraXpert descendants did not stop within the bounded drain interval; '
                                   'exact remaining identities were preserved and no discovered process was killed')
            time.sleep(min(DRAIN_POLL_SECONDS, max(0, deadline - time.monotonic())))
            if time.monotonic() >= deadline:
                continue
            current = _owned_group_snapshot(pgid, exited=zombies,
                timeout_seconds=min(3, max(.001, deadline - time.monotonic())))
            drain['remaining_members'] = current
            for identity in current:
                old = known.get(identity['pid'])
                if old and identity != old:
                    if identity['started'] != old['started']:
                        drain['status'] = 'ownership_uncertain'
                        raise GraXpertError('Owned descendant identity changed during drain; no process was signalled')
                    # A private-session child can exec another helper, or ps
                    # can sample its comm during the transition to zombie.
                    # Same PID/start is still the launched descendant. Keep
                    # both exact executable observations and wait for exit;
                    # no discovered descendant is ever signalled here.
                    drain['executable_transitions'].append({'before': old, 'after': identity})
                    known[identity['pid']] = identity
                if old is None:
                    known[identity['pid']] = identity
                    drain['observed_members'].append(identity)
        drain['status'] = 'drained' if initial else 'empty'
    except BaseException:
        if drain['status'] == 'waiting':
            drain['status'] = 'inspection_or_wait_failed'
        raise
    finally:
        drain['wall_seconds'] = time.monotonic() - start


def _run_command(argv, cwd, logpath, timeout=TIMEOUT):
    """Default native runner; injected Job.command owns app cancellation/receipts.

    The surrounding adapter holds the shared heavy permit throughout this call
    and its subsequent scientific QA. A drained process is not an accepted image.
    """
    if isinstance(timeout, bool) or not isinstance(timeout, (float, int)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('Native timeout must be a finite positive number')
    logpath = Path(logpath)
    receipt_path = logpath.with_suffix(logpath.suffix + '.runner.json')
    if receipt_path.exists():
        raise FileExistsError('Native runner receipt already exists: ' + str(receipt_path))
    start = time.monotonic()
    process = None
    receipt = {'runner': 'graxpert_standalone', 'argv': [str(v) for v in argv],
        'cwd': str(cwd), 'timeout_seconds': timeout, 'status': 'starting',
        'scientific_acceptance': False, 'signals': [], 'returncode': None}
    try:
        with logpath.open('x') as log:
            process = subprocess.Popen([str(v) for v in argv], cwd=cwd, stdout=log,
                                       stderr=subprocess.STDOUT, start_new_session=True)
            receipt.update(owned_pid=process.pid, pgid=process.pid, status='running')
            initial = _owned_group_snapshot(process.pid)
            parent = next((i for i in initial if i['pid'] == process.pid), None)
            receipt['host_identity'] = parent
            try:
                code = process.wait(timeout=max(.001, timeout - (time.monotonic() - start)))
            except BaseException:
                # Signal only our directly launched, still-matching host session.
                # A PID discovered later from a receipt never authorizes killing.
                if process.poll() is None:
                    current = _owned_group_snapshot(process.pid)
                    host = next((i for i in current if i['pid'] == process.pid), None)
                    if not parent or host != parent:
                        raise GraXpertError('Cannot establish current owned host identity; no termination signal was sent')
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                        receipt['signals'].append({'signal': 'SIGTERM', 'pgid': process.pid,
                                                   'host_identity': parent, 'scope': 'newly_owned_session'})
                    except ProcessLookupError:
                        pass
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        current = _owned_group_snapshot(process.pid)
                        host = next((i for i in current if i['pid'] == process.pid), None)
                        if host != parent:
                            raise GraXpertError('Owned host identity no longer matches; no force-termination signal was sent')
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                            receipt['signals'].append({'signal': 'SIGKILL', 'pgid': process.pid,
                                                       'host_identity': parent, 'scope': 'newly_owned_session'})
                        except ProcessLookupError:
                            pass
                        process.wait()
                raise
            finally:
                receipt['returncode'] = process.poll()
            receipt['host_wall_seconds'] = time.monotonic() - start
            _drain_owned_group(process.pid, deadline=min(start + timeout, time.monotonic() + DRAIN_TIMEOUT), receipt=receipt)
        if code:
            tail = logpath.read_text(errors='replace')[-2000:]
            raise GraXpertError(f'GraXpert exited {code}; preserved log: {logpath}\n{tail}')
        receipt['status'] = 'host_exited_and_group_drained'
    except BaseException as exc:
        receipt['status'] = 'failed'
        receipt['error'] = type(exc).__name__ + ': ' + str(exc)
        if process is not None:
            # On an early inspection/launch-stage error, do not orphan our
            # direct Popen child. This is the unreaped direct child we created,
            # not a PID discovered from disk or an unrelated application.
            # With uncertain group ownership only this direct child is stopped.
            if process.poll() is None:
                try:
                    process.terminate()
                    receipt['signals'].append({'signal': 'SIGTERM', 'pid': process.pid,
                                               'scope': 'direct_unreaped_child_only'})
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        receipt['signals'].append({'signal': 'SIGKILL', 'pid': process.pid,
                                                   'scope': 'direct_unreaped_child_only'})
                        process.wait()
                except OSError as cleanup_error:
                    receipt['direct_child_cleanup_error'] = str(cleanup_error)
            receipt['returncode'] = process.poll()
            try:
                receipt['remaining_members'] = _owned_group_snapshot(process.pid)
            except Exception as inspect_error:
                receipt['identity_inspection_error'] = str(inspect_error)
        raise
    finally:
        receipt['wall_seconds'] = time.monotonic() - start
        # This is a new work directory: never overwrite an existing receipt.
        with receipt_path.open('x') as stream:
            json.dump(receipt, stream, indent=2, ensure_ascii=False, allow_nan=False)


def _read_pixels(path):
    with fits.open(path, mode='readonly', memmap=False) as hdus:
        if hdus[0].data is None:
            raise GraXpertError(f'FITS primary image is empty: {path}')
        data = np.array(hdus[0].data, dtype=np.float32, copy=True)
        header = hdus[0].header.copy()
    if data.ndim not in (2, 3) or (data.ndim == 3 and data.shape[0] != 3):
        raise GraXpertError('GraXpert requires a 2D mono or three-plane RGB FITS image')
    if min(data.shape[-2:]) < 32:
        raise GraXpertError('GraXpert input must be at least 32 x 32 pixels')
    if not np.isfinite(data).all():
        raise GraXpertError('GraXpert input contains nonfinite pixels')
    if float(data.min()) == float(data.max()):
        raise GraXpertError('GraXpert input is constant; cannot verify meaningful extraction')
    return data, header


def _clean_header(header):
    """Repair only the derived header; save all original cards in provenance."""
    cleaned = fits.Header()
    removed = []
    # Recomputed structural/checksum/scaling cards must not retain stale values.
    structural = {'SIMPLE', 'BITPIX', 'NAXIS', 'EXTEND', 'CHECKSUM', 'DATASUM',
                  'BSCALE', 'BZERO', 'BLANK'}
    for card in header.cards:
        key = card.keyword
        if key in structural or re.fullmatch(r'NAXIS\d+', key):
            continue
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('error', fits.verify.VerifyWarning)
                card.verify('fix')
            cleaned.append(card, end=True)
        except (Exception, Warning) as exc:
            # Siril PSF/NOISE statistics can contain malformed/nonstandard values;
            # no acquisition, geometry or WCS card may be discarded silently.
            if re.match(r'^(?:PSF|NOISE|SNR|MRS)', key, re.I):
                removed.append({'keyword': key, 'reason': str(exc)})
            else:
                raise GraXpertError(f'Cannot safely repair FITS header card {key}: {exc}') from exc
    return cleaned, removed


def _discover(stem, *, background=False):
    suffix = '_background' if background else ''
    candidates = [Path(str(stem) + suffix + ending)
                  for ending in ('.fits', '.fit', '.fts', '.fit.fits', '.fits.fits', '')]
    found = [p for p in candidates if p.is_file()]
    if len(found) != 1:
        kind = 'background model' if background else 'corrected image'
        raise GraXpertError(f'Expected exactly one fresh GraXpert {kind}; found '
                           f'{len(found)} near {stem}. See native log.')
    return found[0]


def _heavy_adapter(fn):
    @wraps(fn)
    def guarded(*args, **kwargs):
        with heavy_stage(label='GraXpert background extraction and full-image validation'):
            return fn(*args, **kwargs)
    return guarded


def _tiles(shape, rows=128):
    for y in range(0, shape[-2], rows):
        yield ((slice(None),) if len(shape) == 3 else ()) + (slice(y, y+rows), slice(None))


def _mapped_scratch(path, shape):
    # mmap is backed by retained derived files; no full-frame float64 heap copy.
    return np.lib.format.open_memmap(path, mode='w+', dtype=np.float32, shape=shape)


@_heavy_adapter
def run_graxpert(input_path, output_path, work_dir, *, smoothing=.9,
                 model='1.0.1', run_command=None, resume_native_work=None):
    """Return ``{'output': Path, 'background': Path, 'diagnostics': dict}``.

    ``work_dir`` must not exist: it is created exclusively and all native
    intermediates are retained there. ``output_path`` must be a new FITS path.
    ``run_command`` follows ``(argv, cwd, logpath, timeout=3600)`` and must raise
    on process failure. Callback exceptions (including cancellation) propagate.
    Only source pixels/headers are read; final output retains original units,
    geometry and WCS. The reversible affine input mapping is not a stretch.
    """
    source = Path(input_path).resolve(strict=True)
    output = Path(output_path).resolve()
    work = Path(work_dir).resolve()
    if not source.is_file() or source.suffix.lower() not in {'.fit', '.fits', '.fts'}:
        raise ValueError('GraXpert adapter input must be an existing FITS file')
    if output == source or output.exists():
        raise FileExistsError('GraXpert output must be a new file, different from its source')
    if output.suffix.lower() not in {'.fit', '.fits', '.fts'}:
        raise ValueError('GraXpert adapter output must use a FITS suffix')
    archive = ARCHIVE.resolve()
    if output.is_relative_to(archive) or work.is_relative_to(archive):
        raise ValueError('GraXpert must never write into the original astronomy archive')
    smoothing = float(smoothing)
    if not math.isfinite(smoothing) or not 0 <= smoothing <= 1:
        raise ValueError('GraXpert smoothing must be finite and between 0 and 1')
    if not isinstance(model, str) or not re.fullmatch(r'\d+\.\d+\.\d+', model):
        raise ValueError('GraXpert model must be an explicit installed n.n.n version')
    if not GRAXPERT.is_file() or not os.access(GRAXPERT, os.X_OK):
        raise GraXpertError(f'Installed GraXpert executable is unavailable: {GRAXPERT}')
    numeric_ready = numeric_backend_readiness()
    if not numeric_ready['ready']:
        raise GraXpertError(numeric_ready['reason'])
    model_path = _model_path(model)
    # Reject stale/duplicate work before any image processing or preference save.
    work.mkdir(parents=True, exist_ok=False)
    receipt = work / 'diagnostics.json'
    diagnostics = {'ok': False, 'operation': 'background-extraction',
                   'application': str(GRAXPERT), 'model': model,
                   'model_path': str(model_path), 'smoothing': smoothing,
                   'correction': 'Subtraction', 'gpu': False,
                   'source': str(source), 'output': str(output),
                   'work_directory': str(work),
                   'numeric_validation_policy': NUMERIC_POLICY,
                   'native_preferences_side_effect':
                       'GraXpert may save its own AI selection in its normal preferences; '
                       'the adapter snapshots but never edits/restores those preferences.'}
    started = time.monotonic()
    try:
        source_hash = _sha256(source)
        diagnostics['source_sha256_before'] = source_hash
        diagnostics['model_sha256'] = _sha256(model_path)
        prefs = _preferences_path()
        if prefs:
            snapshot = work / 'preferences_before.json'
            shutil.copyfile(prefs, snapshot)
            diagnostics['preferences_snapshot'] = str(snapshot)
            diagnostics['preferences_sha256_before'] = _sha256(prefs)
        source_stats = image_statistics(source)
        shape = tuple(source_stats['shape'])
        if len(shape) == 3 and shape[0] != 3:
            raise GraXpertError('GraXpert requires a 2D mono or three-plane RGB FITS image')
        if min(shape[-2:]) < 32:
            raise GraXpertError('GraXpert input must be at least 32 x 32 pixels')
        original_header = fits.getheader(source)
        if len(shape) == 2 and original_header.get('BAYERPAT'):
            raise GraXpertError('CFA data must be debayered or channels extracted before background extraction')
        (work / 'input_header.txt').write_text(original_header.tostring(sep='\n'))
        header, removed = _clean_header(original_header)
        diagnostics['header_cards_removed_from_derived_copy'] = removed
        low, high = source_stats['minimum'], source_stats['maximum']
        # GraXpert rescales out-of-range floats and clips corrected output. An
        # explicit invertible affine map preserves units and leaves headroom.
        scale = (high - low) / .8
        require_disk(int(math.prod(shape))*4*12, path=work)
        native_input = _mapped_scratch(work/'native_input_scratch.npy', shape)
        with fits.open(source, mode='readonly', memmap=True) as h:
            for sl in _tiles(shape):
                native_input[sl] = ((np.asarray(h[0].section[sl], dtype=np.float64)-low)/scale+.1).astype(np.float32)
        native_input.flush()
        clean_input = work / 'input_linear.fit'
        header.add_history('AstroFlow: reversible affine GraXpert input range [0.1,0.9]; no stretch')
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            fits.writeto(clean_input, native_input, header, overwrite=False,
                         output_verify='fix', checksum=True)
        diagnostics['header_verification_warnings'] = [str(w.message) for w in caught]
        diagnostics['input_range'] = {'minimum': low, 'maximum': high,
                                      'inverse_scale': scale, 'native_offset': .1}
        diagnostics['resource_strategy'] = {'validation':'full image in128-row blocks',
                                            'scratch':'retained float32 disk mmap',
                                            'source_statistics':source_stats,
                                            'native_provider_request':'CPUExecutionProvider'}
        stem = work / 'native_corrected'
        argv = [str(GRAXPERT), str(clean_input), '-cli', '-cmd', 'background-extraction',
                '-ai_version', model, '-correction', 'Subtraction',
                '-smoothing', format(smoothing, '.8g'), '-gpu', 'false',
                '-output', str(stem), '-bg']
        diagnostics['argv'] = argv
        _write_json(receipt, diagnostics)
        resumed = _try_resume_native(resume_native_work, source=source, source_hash=source_hash,
            model_hash=diagnostics['model_sha256'], model=model, smoothing=smoothing,
            clean_input=clean_input, native_input=native_input, shape=shape,
            work=work, argv=argv, diagnostics=diagnostics)
        if resumed is None:
            (run_command or _run_command)(argv, work, work / 'native.log', timeout=TIMEOUT)
            native_output = _discover(stem)
            native_background = _discover(stem, background=True)
            diagnostics['native_execution'] = 'Fresh GraXpert inference in this run'
        else:
            native_output, native_background = resumed
            diagnostics['native_execution'] = 'Revalidated previous GraXpert inference; no inference rerun'
        diagnostics['native_artifact_sha256'] = {'corrected': _sha256(native_output),
            'background': _sha256(native_background), 'input': _sha256(clean_input)}
        corrected_stats = image_statistics(native_output, allow_constant=True)
        background_stats = image_statistics(native_background, allow_constant=True)
        if tuple(corrected_stats['shape']) != shape or tuple(background_stats['shape']) != shape:
            raise GraXpertError('GraXpert output/model geometry differs from its input')
        restored = _mapped_scratch(work/'restored_scratch.npy', shape)
        restored_background = _mapped_scratch(work/'background_scratch.npy', shape)
        clipped = 0; residual = 0.; native_changed = 0
        # Reproduce the actual GraXpert3.0.2 NumPy1.24.3 global float32
        # reduction in native HWC order. Casting a streamed float64 mean is a
        # DIFFERENT algorithm; on60M values it caused a false residual failure.
        bgmean, mean_receipt = _native_background_mean(native_background, work, shape, run_command)
        mean_receipt['float64_reference_mean'] = background_stats['mean']
        mean_receipt['native_minus_float64_mean'] = float(bgmean)-background_stats['mean']
        mean_receipt['original_unit_uniform_rounding_offset'] = (float(bgmean)-background_stats['mean'])*scale
        diagnostics['native_mean_validation'] = mean_receipt
        with ExitStack() as stack:
            corrected_h = stack.enter_context(fits.open(native_output, memmap=True))
            background_h = stack.enter_context(fits.open(native_background, memmap=True))
            for sl in _tiles(shape):
                c = np.asarray(corrected_h[0].section[sl], dtype=np.float32)
                b = np.asarray(background_h[0].section[sl], dtype=np.float32)
                clipped += int(np.count_nonzero((c <= 0) | (c >= 1)))
                native_changed += int(np.count_nonzero(c != native_input[sl]))
                expected = native_input[sl]-b+bgmean
                residual = max(residual, float(np.max(np.abs(expected.astype(np.float64)-c))))
                restored[sl] = ((c.astype(np.float64)-.1)*scale+low).astype(np.float32)
                restored_background[sl] = ((b.astype(np.float64)-.1)*scale+low).astype(np.float32)
                if not np.isfinite(restored[sl]).all() or not np.isfinite(restored_background[sl]).all():
                    raise GraXpertError('Restored GraXpert output/model is nonfinite')
        restored.flush(); restored_background.flush()
        diagnostics['native_clipped_pixels'] = clipped
        if clipped:
            raise GraXpertError(f'GraXpert clipped {clipped} pixels; refusing a lossy linear output')
        # Verify the native Subtraction contract using its saved actual AI model.
        diagnostics['subtraction_contract_max_abs_residual'] = residual
        if residual > 5e-6:
            raise GraXpertError('GraXpert output is inconsistent with its saved subtraction model')
        diagnostics.update({'shape': list(shape), 'output_dtype': 'float32',
                            'native_changed_samples':native_changed,
                            'native_output': str(native_output),
                            'native_background': str(native_background)})
        diagnostics['effect_status'] = 'changed' if native_changed else 'qualified_identity'
        if not native_changed:
            diagnostics['quality_warning'] = 'Native correction is pixel-identical; model/shape/finite checks passed, no background change measured.'
        final_header = header.copy()
        final_header.add_history('AstroFlow: GraXpert AI '+model+'; Subtraction; smoothing='+str(smoothing))
        final_header.add_history('AstroFlow: affine input mapping inverted; original pixel units restored')
        final_header['BG-EXTR'] = ('GraXpert', 'Native AI background extraction, before stretch')
        final_header['GXMODEL'] = model
        final_header['GXSMOOTH'] = smoothing
        background_output = work / 'background_original_units.fit'
        fits.writeto(background_output, restored_background, final_header,
                     overwrite=False, output_verify='fix', checksum=True)
        if _sha256(source) != source_hash:
            raise GraXpertError('Source bytes changed during GraXpert processing')
        # Publish only after successful validation, without replacing an existing path.
        output.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'wb') as stream:
            fits.PrimaryHDU(restored, header=final_header).writeto(
                stream, output_verify='fix', checksum=True)
        diagnostics['source_sha256_after'] = source_hash
        diagnostics['background'] = str(background_output)
        diagnostics['output_statistics'] = image_statistics(output, allow_constant=True)
        diagnostics['difference_statistics'] = difference_statistics(source, output)
        diagnostics['max_abs_difference'] = diagnostics['difference_statistics']['max_abs_difference']
        diagnostics['mean_difference'] = diagnostics['output_statistics']['mean']-source_stats['mean']
        logtext = (work/'native.log').read_text(errors='replace') if (work/'native.log').exists() else ''
        provider_match = re.search(r'Used providers\s*:\s*(\[[^\n]+\])', logtext)
        diagnostics['native_used_providers'] = provider_match.group(1) if provider_match else None
        diagnostics['provider_evidence'] = 'native log' if provider_match else 'not reported in callback log'
        diagnostics['output_sha256'] = _sha256(output)
        if prefs and prefs.exists():
            diagnostics['preferences_sha256_after'] = _sha256(prefs)
        diagnostics['ok'] = True
        diagnostics['elapsed_seconds'] = round(time.monotonic() - started, 3)
        _write_json(receipt, diagnostics)
        return {'output': output, 'background': background_output, 'diagnostics': diagnostics}
    except BaseException as exc:
        diagnostics['error'] = f'{type(exc).__name__}: {exc}'
        diagnostics['elapsed_seconds'] = round(time.monotonic() - started, 3)
        _write_json(receipt, diagnostics)
        raise
