"""Isolated Siril 1.4.4 affine fit and fixed-ROI native interpolation.

Caller owns heavy/all-seven admission, disk budget and canonical source binding.
Only job.siril executes native work. No import-time IO; no ROI command invented.
"""
from pathlib import Path
import hashlib
import json
import math
import shlex
import time
import numpy as np
from astropy.io import fits
from mosaic_affine_refinement import parse_affine_sequence, array_correction as lift_array_correction
from provenance import atomic_json, utc_now

POLICY = 'native-affine-current-variable-reference-roi-v1'
QUALIFICATIONS = [
    'Affine fitting uses retained common-plane measurement proxies, not independent held-out stars or QA residuals.',
    'Serialized native matrices do not recover internal fitting precision; fit extrapolation requires fresh regional diagnostics.',
    'ROI results are native Lanczos4/noclamp diagnostics, not an independent support or astrometry certificate.',
    'The complete target is loaded by native interpolation; only output storage and downstream inspection are ROI bounded.',
    'Source hashes bind bytes at checkpoints; this is not filesystem snapshot isolation.'
]


def _quote(path):
    s = str(Path(path).resolve(strict=True))
    if any(c in s for c in ('"', '\n', '\r', '\x00')):
        raise ValueError('Unsupported native path character')
    return '"' + s + '"'


def _identity(path, check):
    path = Path(path).absolute()
    resolved = path.resolve(strict=True)
    before = path.stat()
    structural = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while True:
            check()
            block = stream.read(4 * 1024**2)
            if not block:
                break
            digest.update(block)
    after = path.stat()
    if structural != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) or path.resolve(strict=True) != resolved:
        raise ValueError('Artifact changed while hashing: ' + str(path))
    return {'path': str(path), 'resolved_path': str(resolved), 'device': structural[0], 'inode': structural[1],
            'bytes': structural[2], 'mtime_ns': structural[3], 'observed_ctime_ns': after.st_ctime_ns,
            'sha256': digest.hexdigest()}


def _same_content(a, b):
    return all(a[k] == b[k] for k in ('path', 'resolved_path', 'device', 'inode', 'bytes', 'mtime_ns', 'sha256'))


def _metadata(path):
    h = fits.getheader(path, 0)
    if (h.get('NAXIS') != 2 or h.get('BITPIX') != -32 or h.get('BSCALE', 1) != 1
            or h.get('BZERO', 0) != 0 or any(type(h.get(k)) is not int or h[k] <= 0 for k in ('NAXIS1', 'NAXIS2'))):
        raise ValueError('Unscaled mono Float32 primary FITS required')
    return {'shape': [h['NAXIS2'], h['NAXIS1']], 'unit': h.get('BUNIT'), 'filter': h.get('FILTER')}


def _rectangle(value):
    if not isinstance(value, (list, tuple)) or len(value) != 4 or any(type(v) is not int for v in value):
        raise ValueError('Rectangle must contain four integer array coordinates')
    x, y, w, h = value
    if min(x, y) < 0 or min(w, h) < 1:
        raise ValueError('Invalid rectangle')
    return [x, y, w, h]


def _affine(value):
    a = np.asarray(value, dtype=np.float64)
    if a.shape != (3, 3) or not np.isfinite(a).all() or not np.array_equal(a[2], [0., 0., 1.]):
        raise ValueError('Finite affine matrix with homogeneous row [0,0,1] required')
    determinant = float(np.linalg.det(a[:2, :2]))
    if not math.isfinite(determinant) or determinant <= 0:
        raise ValueError('Singular or reflecting affine unsupported')
    return a


def _new_work(job, work):
    p = Path(work).absolute()
    parent = p.parent.resolve(strict=True)
    if not parent.is_relative_to(Path(job.dir).resolve(strict=True)):
        raise ValueError('Fresh work must be inside the owned job directory')
    p = parent / p.name
    p.mkdir(exist_ok=False)
    return p


def _runner(work):
    p = work / 'siril.log.runner.json'
    r = json.loads(p.read_bytes())
    drain = r.get('descendant_drain', {})
    if type(r.get('returncode')) is not int or r['returncode'] != 0 or drain.get('inspection_status') != 'verified' or drain.get('remaining_members') != []:
        raise ValueError('Native runner did not verify success and private group drain')
    return r


def _scan(job, path, shape):
    if _metadata(path)['shape'] != shape:
        raise ValueError('Native output geometry differs from ROI')
    count = negative = zero = 0
    lo, hi = math.inf, -math.inf
    with fits.open(path, mode='readonly', memmap=True) as hdus:
        for y in range(0, shape[0], 128):
            job.check_cancel()
            a = np.asarray(hdus[0].section[y:min(y + 128, shape[0]), :], dtype=np.float32)
            if not np.isfinite(a).all():
                raise ValueError('Nonfinite native output')
            count += a.size; negative += int(np.count_nonzero(a < 0)); zero += int(np.count_nonzero(a == 0))
            lo = min(lo, float(a.min())); hi = max(hi, float(a.max()))
    return {'sample_count': count, 'minimum': lo, 'maximum': hi, 'negative_count': negative, 'zero_count': zero}


def _copy_roi(job, source, destination, rectangle):
    x, y, w, h = rectangle
    meta = _metadata(source)
    header = fits.Header({'SIMPLE': True, 'BITPIX': -32, 'NAXIS': 2, 'NAXIS1': w, 'NAXIS2': h})
    for key, name in (('unit', 'BUNIT'), ('filter', 'FILTER')):
        if meta[key] is not None:
            header[name] = meta[key]
    header['HISTORY'] = 'Exact array ROI reference; no interpolation, normalization or celestial WCS assertion.'
    writer = fits.StreamingHDU(str(destination), header)
    try:
        with fits.open(source, mode='readonly', memmap=True) as hdus:
            for yy in range(y, y + h, 128):
                job.check_cancel()
                block = np.asarray(hdus[0].section[yy:min(yy + 128, y + h), x:x + w], dtype=np.float32)
                if not np.isfinite(block).all():
                    raise ValueError('Nonfinite reference ROI')
                writer.write(block)
        if not writer.writecomplete:
            raise ValueError('Incomplete ROI reference')
    finally:
        writer.close()


def _bits(job, source, other, rectangle):
    x, y, w, h = rectangle
    if _metadata(other)['shape'] != [h, w]:
        raise ValueError('Reference output changed shape')
    with fits.open(source, memmap=True) as aa, fits.open(other, memmap=True) as bb:
        for row in range(0, h, 128):
            job.check_cancel(); end = min(row + 128, h)
            a = np.asarray(aa[0].section[y + row:y + end, x:x + w], dtype=np.float32)
            b = np.asarray(bb[0].section[row:end, :], dtype=np.float32)
            if not np.array_equal(a.view(np.uint32), b.view(np.uint32)):
                raise ValueError('Reference ROI sample bits changed')
    return {'sample_count': w * h, 'bit_mismatches': 0}


def _finish(job, work, record, tracked, failure, started):
    for token, before in tracked.items():
        try:
            after = _identity(before['path'], lambda: None)
            same = _same_content(before, after)
            record['audits'][token].update(after=after, unchanged=same)
            if not same:
                raise ValueError('Input changed: ' + token)
        except BaseException as exc:
            record.setdefault('after_audit_errors', []).append({'artifact': token, 'type': type(exc).__name__, 'error': str(exc)})
            if failure is None:
                failure = exc
    for p in sorted(work.iterdir()):
        if p.is_file() and not p.is_symlink() and p.name != 'receipt.json':
            try:
                record.setdefault('artifacts', {})[p.name] = _identity(p, lambda: None)
            except BaseException as exc:
                record.setdefault('artifact_errors', []).append({'path': str(p), 'error': str(exc)})
                if failure is None:
                    failure = exc
    if failure is None:
        try:
            job.check_cancel()
        except BaseException as exc:
            failure = exc
    record.update(status='failed' if failure else 'completed_pending_independent_geometry',
                  finished=utc_now(), wall_seconds=time.perf_counter() - started)
    if failure is not None:
        record.update(error_type=type(failure).__name__, error=str(failure))
    try:
        atomic_json(work / 'receipt.json', record, immutable=True)
    except BaseException as seal_error:
        record['receipt_write_error'] = {'type': type(seal_error).__name__, 'error': str(seal_error)}
        record['status'] = 'failed'
        if failure is None:
            record.update(error_type=type(seal_error).__name__, error=str(seal_error))
        try:
            atomic_json(work / 'receipt-write-failure.json', record, immutable=True)
        except BaseException as fallback_error:
            seal_error.add_note('Secondary receipt retention also failed: ' + str(fallback_error))
        if failure is not None:
            failure.add_note('Receipt writing failed: ' + str(seal_error))
            raise failure from seal_error
        raise
    if failure is not None:
        raise failure
    return _identity(work / 'receipt.json', lambda: None)['sha256']



def _validate_geometry_wire(before, after_text):
    """Allow only native writer's exact numeric %g representation, no tolerance.

    Tagged registration.c writes the loaded sequence after successful apply;
    tagged seqfile.c writes every registration float/double with default %g.
    The input .17g H is retained separately and is never rounded before use.
    """
    after = [shlex.split(r) for r in after_text.splitlines()
             if r.strip() and not r.lstrip().startswith('#')]
    allowed = {'S', 'L', 'I', 'R0', 'M0-0', 'M0-1'}
    if any(r[0] not in allowed for r in after):
        raise ValueError('Unexpected native sequence geometry/container record')
    for kind in ('S', 'L', 'I'):
        if [r for r in before if r[0] == kind] != [r for r in after if r[0] == kind]:
            raise ValueError('Native sequence membership/reference/dimensions changed')
    original_rows = [r for r in before if r[0] == 'R0']
    actual_rows = [r for r in after if r[0] == 'R0']
    if len(original_rows) != 2 or len(actual_rows) != 2:
        raise ValueError('Exactly two native registration rows required')
    modes = []
    for original, actual in zip(original_rows, actual_rows):
        if len(actual) != 17 or actual[7] != 'H' or actual[6] != original[6]:
            raise ValueError('Native registration row shape/count changed')
        positions = list(range(1, 6)) + list(range(8, 17))
        prior = [float(original[i]) for i in positions]
        observed = [float(actual[i]) for i in positions]
        if not all(math.isfinite(v) for v in observed):
            raise ValueError('Nonfinite native registration wire')
        canonical = [float(format(v, '.6g')) for v in prior]
        if observed == prior:
            modes.append('unchanged_numeric_values')
        elif observed == canonical:
            modes.append('exact_native_percent_g_six_significant_digits')
        else:
            raise ValueError('Native registration matrix/statistics differ from unchanged or exact %g serialization')
    for kind in ('M0-0', 'M0-1'):
        rows = [r for r in after if r[0] == kind]
        if len(rows) > 1 or any(len(r) != 15 or not all(math.isfinite(float(v)) for v in r[1:]) for r in rows):
            raise ValueError('Malformed optional native mono statistics')
    return {'rows': modes, 'comparison': 'exact binary64 parsed numbers; unchanged or C default %g numeric serialization',
            'input_matrix_was_prerounded': False}


def _begin(job, work, stage):
    work = _new_work(job, work)
    return work, {'policy': POLICY, 'stage': stage, 'started': utc_now(), 'audits': {},
                  'qualifications': list(QUALIFICATIONS), 'source_binding_scope': 'Caller binds canonical expected hashes; helper records full before/after identities.'}, {}, time.perf_counter()


def _track(job, record, tracked, key, path):
    ident = _identity(path, job.check_cancel)
    tracked[key] = ident; record['audits'][key] = {'before': ident}
    return ident


def fit_native_pair(job, proxy_paths, proxy_rectangle, work):
    """Fit two retained proxies; return full-array target->reference affine."""
    work, record, tracked, started = _begin(job, work, 'native_affine_pair_fit')
    failure = None; result = None
    try:
        rectangle = _rectangle(proxy_rectangle)
        if not isinstance(proxy_paths, (list, tuple)) or len(proxy_paths) != 2:
            raise ValueError('Exactly two original proxies required')
        if Path(proxy_paths[0]).resolve() == Path(proxy_paths[1]).resolve():
            raise ValueError('Distinct P1/P2 proxies required')
        for i, p in enumerate(proxy_paths, 1):
            ident = _track(job, record, tracked, f'proxy{i}', p)
            meta = _metadata(p)
            if meta['shape'] != [rectangle[3], rectangle[2]]:
                raise ValueError('Proxy dimensions differ from declared identical rectangle')
            _scan(job, p, meta['shape'])
            (work / f'fit_{i:05d}.fit').symlink_to(ident['resolved_path'])
        sequence = work / 'fit_.seq'
        sequence.write_text("S 'fit_' 1 2 2 5 0 6 0 0 0\nL 1\nI 1 1\nI 2 1\n")
        record['input_sequence'] = sequence.read_text()
        commands = ['cd ' + _quote(work), 'setref fit 1', 'setfindstar reset',
                    'register fit -2pass -transf=affine -minpairs=20 -maxstars=2000 -layer=0', 'close']
        record.update(proxy_rectangle=rectangle, commands=commands)
        job.siril('native_affine_pair_fit', commands, cwd=work)
        record['native_runner'] = _runner(work)
        parsed = parse_affine_sequence(sequence.read_text(), 'fit')
        correction = lift_array_correction(parsed, rectangle)
        record.update(parsed=parsed, array_correction=correction.tolist())
        result = {'array_correction': correction.tolist(), 'proxy_rectangle': rectangle,
                  'native_sequence': str(sequence), 'reference_index': parsed['reference_index']}
    except BaseException as exc:
        failure = exc
    digest = _finish(job, work, record, tracked, failure, started)
    return {**result, 'receipt': str(work / 'receipt.json'), 'receipt_sha256': digest}


def apply_native_roi(job, reference, target, array_correction, roi, work):
    """Apply the frozen full-array affine once to a native current-frame ROI."""
    work, record, tracked, started = _begin(job, work, 'native_affine_roi_apply')
    failure = None; result = None
    try:
        roi = _rectangle(roi); x, y, w, h = roi
        a = _affine(array_correction)
        metas = []
        for key, p in (('reference', reference), ('target', target)):
            _track(job, record, tracked, key, p); metas.append(_metadata(p))
        if metas[0]['shape'] != metas[1]['shape']:
            raise ValueError('Reference and target must share the original common canvas')
        height, width = metas[0]['shape']
        if x + w > width or y + h > height:
            raise ValueError('ROI lies outside reference canvas')
        if metas[0]['unit'] != metas[1]['unit']:
            raise ValueError('Known/unknown unit mismatch between same-band inputs')
        f_out = np.array([[1., 0., 0.], [0., -1., h - 1.], [0., 0., 1.]])
        c_inv = np.array([[1., 0., -x], [0., 1., -y], [0., 0., 1.]])
        f_in = np.array([[1., 0., 0.], [0., -1., height - 1.], [0., 0., 1.]])
        native = _affine(f_out @ c_inv @ a @ f_in)
        if np.array_equal(native, np.eye(3)):
            raise ValueError('All-identity registration is rejected by native applyreg; no artificial shift added')
        refcopy = work / 'roi_00001.fit'
        _copy_roi(job, reference, refcopy, roi)
        record['reference_copy_bits'] = _bits(job, reference, refcopy, roi)
        _track(job, record, tracked, 'reference_copy', refcopy)
        link = work / 'roi_00002.fit'; link.symlink_to(Path(target).resolve(strict=True))
        rows = ["S 'roi_' 1 2 2 5 0 6 1 0 0", 'L 1', f'I 1 1 {w},{h}', f'I 2 1 {width},{height}']
        for matrix in (np.eye(3), native):
            rows.append('R0 0 0 0 0 0 0 H ' + ' '.join(format(float(v), '.17g') for v in matrix.ravel()))
        sequence = work / 'roi_.seq'; sequence.write_text('\n'.join(rows) + '\n')
        before_geometry = [shlex.split(r) for r in rows]
        record.update(input_sequence=sequence.read_text(), source_metadata=metas, roi=roi,
                      shape=[h, w], array_correction=a.tolist(), native_matrix=native.tolist(),
                      array_origin_xy=[x, y], interpolation='lanczos4', clamp=False)
        # Reference index is already fixed to zero in the immutable input wire.
        # Avoid an unnecessary setref rewrite/precision round trip before loading it.
        commands = ['cd ' + _quote(work),
                    'seqapplyreg roi -framing=current -interp=lanczos4 -noclamp -prefix=r_ -filter-included', 'close']
        record['commands'] = commands
        job.siril('native_affine_roi_apply', commands, cwd=work)
        record['native_runner'] = _runner(work)
        after_text = sequence.read_text()
        record['post_native_sequence'] = after_text
        record['sequence_wire_validation'] = _validate_geometry_wire(before_geometry, after_text)
        outputs = [work / f'r_roi_{i:05d}.fit' for i in (1, 2)]
        record['outputs'] = [{'path': str(p), 'statistics': _scan(job, p, [h, w])} for p in outputs]
        record['reference_output_bits'] = _bits(job, reference, outputs[0], roi)
        result = {'reference': str(outputs[0]), 'target': str(outputs[1]), 'paths': [str(p) for p in outputs],
                  'roi': roi, 'shape': [h, w], 'array_correction': a.tolist(), 'native_matrix': native.tolist()}
    except BaseException as exc:
        failure = exc
    digest = _finish(job, work, record, tracked, failure, started)
    return {**result, 'receipt': str(work / 'receipt.json'), 'receipt_sha256': digest}
