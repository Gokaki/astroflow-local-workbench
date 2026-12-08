"""Measurement-only four-band affine refinement; no final SCI interpolation.

Caller owns the normal heavy/all-seven admission. Native execution is exclusively
Job.siril (registered command/private config/drain). No import-time filesystem IO.
"""
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import math
import re
import shlex
import time
import numpy as np
from astropy.io import fits
from astropy.wcs import WCS
from mosaic_output import valid_rectangle
from provenance import atomic_json, utc_now
from resources import require_disk

POLICY = 'common-plane-four-band-affine-v1'
BANDS = tuple('LRGB')
KEYS = tuple(f'panel{i}_{b}' for i in (1, 2) for b in BANDS)
_SHA = re.compile(r'[0-9a-f]{64}\Z')
QUALIFICATIONS = [
    'Affine fits use already interpolated, independently supported measurement proxies only; final SCI must be sampled from original donors once.',
    'Six-DOF same-band fits extrapolate beyond their overlap; fresh unchanged same-band and cross-color geometry gates remain required.',
    'Native fitting stars are not asserted to be held out from subsequent independent geometry diagnostics.',
    'Serialized six-significant-digit native matrices define this correction; they do not recover internal native double precision.'
]


def _same(a, b):
    return json.dumps(a, sort_keys=True, allow_nan=False) == json.dumps(b, sort_keys=True, allow_nan=False)


def _identity(path, check):
    path = Path(path).absolute()
    resolved = path.resolve(strict=True)
    before = path.stat()
    anchor = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while True:
            check()
            block = stream.read(4 * 1024**2)
            if not block:
                break
            digest.update(block)
    after = path.stat()
    if anchor != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
        raise ValueError('Affine input changed while hashing')
    return dict(path=str(path), resolved_path=str(resolved), device=anchor[0], inode=anchor[1], bytes=anchor[2],
                mtime_ns=anchor[3], sha256=digest.hexdigest())


def _affine(value):
    m = np.asarray(value, dtype=np.float64)
    if m.shape != (3, 3) or not np.isfinite(m).all() or not np.array_equal(m[2, :2], [0., 0.]) or m[2, 2] == 0:
        raise ValueError('Finite affine homogeneous matrix required')
    with np.errstate(over='raise', invalid='raise', divide='raise'):
        m = m / m[2, 2]
        determinant = float(np.linalg.det(m[:2, :2]))
    if not math.isfinite(determinant) or determinant <= 0:
        raise ValueError('Singular or reflecting affine is unsupported')
    return m


def parse_affine_sequence(text, name):
    """Strict regular mono SEQ6, original conversion order, actual chosen ref."""
    if not isinstance(text, str) or len(text.encode()) > 1024**2:
        raise ValueError('Bounded native sequence required')
    lines = [shlex.split(s) for s in text.splitlines() if s.strip() and not s.lstrip().startswith('#')]
    ss = [r for r in lines if r[0] == 'S']
    if len(ss) != 1 or len(ss[0]) != 11 or ss[0][1] != name + '_':
        raise ValueError('Wrong original affine sequence')
    start, number, selected, fixed, ref, version, variable, fz, drizzle = map(int, ss[0][2:])
    if (start, number, selected, fixed, version, variable, fz, drizzle) != (1, 2, 2, 5, 6, 0, 0, 0) or ref not in (0, 1):
        raise ValueError('Affine sequence selection/reference/encoding unsupported')
    if [r for r in lines if r[0] == 'L'] != [['L', '1']]:
        raise ValueError('Mono measurement sequence required')
    if [r for r in lines if r[0] == 'I'] != [['I', '1', '1'], ['I', '2', '1']]:
        raise ValueError('Two selected proxies in exact P1/P2 order required')
    rr = [r for r in lines if r[0] == 'R0']
    if len(rr) != 2:
        raise ValueError('Both affine registration records required')
    stats_seen = set()
    for r in lines:
        if r[0] in {'S', 'L', 'I', 'R0'}:
            continue
        # Optional ordinary mono per-frame statistics, never interpreted as fits.
        if r[0] not in {'M0-0', 'M0-1'} or r[0] in stats_seen or len(r) != 15:
            raise ValueError('Unsupported distortion/container/statistics sequence record')
        stats_seen.add(r[0])
        vals = [float(x) for x in r[1:]]
        if not all(math.isfinite(x) for x in vals):
            raise ValueError('Nonfinite optional native statistics')
    matrices = []
    for r in rr:
        if len(r) != 17 or r[7] != 'H' or not all(math.isfinite(float(x)) for x in r[1:6]) or int(r[6]) < 0:
            raise ValueError('Malformed native affine registration record')
        matrices.append(_affine(np.array([float(v) for v in r[8:]]).reshape(3, 3)))
    if not np.array_equal(matrices[ref], np.eye(3)):
        raise ValueError('Actual chosen reference does not carry identity')
    return {'reference_index': ref, 'matrices': [m.tolist() for m in matrices],
            'matrix_tokens': [r[8:] for r in rr], 'registration_rows': rr,
            'star_count_scope': 'detected stars, not a matched/inlier count'}


def array_correction(parsed, rectangle):
    if (not isinstance(rectangle, (list, tuple)) or len(rectangle) != 4
            or any(type(v) is not int for v in rectangle)):
        raise ValueError('Integer proxy rectangle required')
    x, y, width, height = rectangle
    if min(x, y) < 0 or min(width, height) < 1:
        raise ValueError('Invalid proxy rectangle')
    h1, h2 = [_affine(v) for v in parsed['matrices']]
    f = np.array([[1., 0., 0.], [0., -1., height - 1.], [0., 0., 1.]])
    c = np.array([[1., 0., x], [0., 1., y], [0., 0., 1.]])
    return _affine(c @ f @ np.linalg.inv(h1) @ h2 @ f @ np.linalg.inv(c))


def _grid_header(header):
    wcs = WCS(header, naxis=2)
    if list(wcs.wcs.ctype) != ['RA---TAN', 'DEC--TAN'] or wcs.has_distortion:
        raise ValueError('Static common TAN measurement grid required')
    out = wcs.to_header(relax=True)
    for key in ('DATE-OBS', 'MJD-OBS', 'DATE-AVG', 'MJD-AVG'):
        out.pop(key, None)
    return out


def _header(path, shape, grid, mask=False):
    h = fits.getheader(path, 0)
    if (h.get('NAXIS') != 2 or [h.get('NAXIS2'), h.get('NAXIS1')] != shape
            or h.get('BITPIX') != (8 if mask else -32)
            or h.get('BSCALE', 1) != 1 or h.get('BZERO', 0) != 0):
        raise ValueError('Measurement requires unscaled common-grid mono F32 / UInt8 mask')
    if not _same(dict(_grid_header(h)), dict(_grid_header(fits.Header(grid['wcs_header'])))):
        raise ValueError('Measurement grid WCS differs')


def _proxy(job, source, destination, rectangle, grid):
    x, y, width, height = rectangle
    header = fits.Header({'SIMPLE': True, 'BITPIX': -32, 'NAXIS': 2, 'NAXIS1': width, 'NAXIS2': height})
    clean = _grid_header(fits.Header(grid['wcs_header']))
    clean['CRPIX1'] -= x
    clean['CRPIX2'] -= y
    header.extend(clean)
    source_header = fits.getheader(source, 0)
    if 'BUNIT' in source_header:
        header['BUNIT'] = source_header['BUNIT']
    header['HISTORY'] = 'Measurement-only unchanged common-support crop; no scaling, clipping or SCI resampling.'
    minimum, maximum, count = math.inf, -math.inf, 0
    writer = fits.StreamingHDU(str(destination), header)
    try:
        with fits.open(source, memmap=True) as hdus:
            for yy in range(y, y + height, 128):
                job.check_cancel()
                block = np.asarray(hdus[0].section[yy:min(yy + 128, y + height), x:x + width], dtype=np.float32)
                if not np.isfinite(block).all() or float(block.max()) > 10:
                    raise ValueError('Measurement proxy requires finite native-supported F32 samples <=10; no automatic scaling')
                minimum = min(minimum, float(block.min())); maximum = max(maximum, float(block.max())); count += block.size
                writer.write(block)
        if not writer.writecomplete:
            raise ValueError('Incomplete measurement proxy')
    finally:
        writer.close()
    return {'minimum': minimum, 'maximum': maximum, 'sample_count': count}


def _bits_equal(job, a, b, rectangle=None):
    with fits.open(a, memmap=True) as aa, fits.open(b, memmap=True) as bb:
        hb = bb[0].header
        if hb.get('NAXIS') != 2 or hb.get('BITPIX') != -32 or hb.get('BSCALE', 1) != 1 or hb.get('BZERO', 0) != 0:
            raise ValueError('Converted measurement is not unscaled mono F32')
        if rectangle is None:
            x, y = 0, 0; height, width = aa[0].shape
        else:
            x, y, width, height = rectangle
        if bb[0].shape != (height, width):
            raise ValueError('Converted measurement changed geometry')
        count = 0
        for row in range(0, height, 128):
            job.check_cancel(); end = min(row + 128, height)
            av = np.asarray(aa[0].section[y + row:y + end, x:x + width], dtype=np.float32)
            bv = np.asarray(bb[0].section[row:end, :], dtype=np.float32)
            if not np.isfinite(bv).all() or not np.array_equal(av.view(np.uint32), bv.view(np.uint32)):
                raise ValueError('Native conversion or proxy serialization altered measurement sample bits')
            count += bv.size
        return {'sample_count': count, 'bit_mismatches': 0}


def _quote(path):
    text = str(Path(path).resolve())
    if any(c in text for c in ('"', '\n', '\r', '\x00')):
        raise ValueError('Unsupported native path character')
    return '"' + text + '"'


def estimate_common_plane_affines(job, baseline):
    """Return all eight old-common-array P2->fixed-P1 maps plus owned receipt.

    Baseline and source seals are execution inputs from reviewed projection, not
    client measurements. Caller must use matrices only in original-donor inverse
    composition and must run unchanged independent geometry acceptance afterward.
    """
    stage = Path(job.dir) / 'mosaic_affine_refinement'
    stage.mkdir(exist_ok=False)
    started = time.perf_counter(); failure = None; tracked = {}; proxy_jobs = {}
    record = {'policy': POLICY, 'status': 'estimating', 'started': utc_now(),
              'bands': {}, 'audits': {}, 'qualifications': list(QUALIFICATIONS),
              'model': 'six-DOF affine; four uniform independent same-band fits',
              'native_options': '-2pass -transf=affine -minpairs=20 -maxstars=2000 -layer=0',
              'new_scientific_interpolation_passes': 0,
              'matrix_wire': 'SEQ6 %g six significant digits interpreted in binary64'}
    def track(token, path, expected=None):
        ident = _identity(path, job.check_cancel)
        tracked[token] = ident; record['audits'][token] = {'before': ident}
        if expected is not None and (not isinstance(expected, str) or not _SHA.fullmatch(expected) or ident['sha256'] != expected):
            raise ValueError('Bound affine artifact SHA differs: ' + token)
        return ident
    try:
        job.check_cancel()
        grid = deepcopy(baseline['grid']); panels = baseline['panels']
        shape = grid['shape']
        if (set(panels) != set(KEYS) or not isinstance(shape, list) or len(shape) != 2
                or any(type(v) is not int or v <= 0 for v in shape)
                or not isinstance(grid.get('grid_sha256'), str) or not _SHA.fullmatch(grid['grid_sha256'])):
            raise ValueError('Exact eight common-grid projection sources required')
        component = job.config.get('mosaic_projection_component')
        expected_spec = {'policy': 'common-plane-native-affine-fit-v1', 'model': 'affine',
                         'native_version': '1.4.4', 'minpairs': 20, 'maxstars': 2000,
                         'layer': 0, 'star_detection': 'reset', 'two_pass': True,
                         'bands': list(BANDS), 'fixed_panel': 'panel1',
                         'proxy_domain': 'identical-common-valid-rectangle',
                         'final_sampling': 'original-donors-once',
                         'baseline_component_sha256': component['semantic_sha256'] if component else None}
        if not _same(job.config.get('mosaic_alignment_spec'), expected_spec):
            raise ValueError('Reviewed affine specification differs')
        record.update(grid=grid, reviewed_spec=deepcopy(expected_spec))
        receipt_ident = track('baseline_receipt', baseline['receipt'])
        if receipt_ident['bytes'] > 16 * 1024**2:
            raise ValueError('Baseline evidence exceeds supported capacity')
        prior = json.loads(Path(baseline['receipt']).read_bytes())
        if (prior.get('status') not in {'projected_pending_independent_geometry', 'reused_pending_independent_geometry'}
                or not _same(prior.get('grid'), grid) or not _same(prior.get('panels'), panels)
                or (component is not None and prior.get('semantic_sha256') != component['semantic_sha256'])):
            raise ValueError('Baseline receipt and reviewed projection differ')
        for key in KEYS:
            spec = panels[key]
            for role, field, sha in (('image', 'image', 'image_sha256'), ('mask', 'valid_mask', 'mask_sha256')):
                track(key + ':' + role, spec[field], spec[sha]); _header(spec[field], shape, grid, role == 'mask')
        # Two retained proxies and two conversion copies per band, plus padding.
        require_disk(16 * math.prod(shape) * 4 + 128 * 1024**2, path=stage)
        commands = []
        for band in BANDS:
            pair = [panels[f'panel{i}_{band}'] for i in (1, 2)]
            crop = valid_rectangle([p['valid_mask'] for p in pair], job.check_cancel)
            rectangle = crop['array_rectangle']; inputs = stage / band / 'inputs'; seq = stage / band / 'seq'
            inputs.mkdir(parents=True); seq.mkdir()
            record['bands'][band] = {'crop': crop, 'proxies': [], 'sequence_name': 'refine_' + band}
            for i, spec in enumerate(pair, 1):
                path = inputs / f'input_{i:05d}.fit'
                stats = _proxy(job, spec['image'], path, rectangle, grid)
                ident = track(f'{band}:proxy{i}', path)
                bits = _bits_equal(job, spec['image'], path, rectangle)
                record['bands'][band]['proxies'].append({**ident, **stats, 'serialization': bits})
            name = 'refine_' + band
            _quote(seq)  # Validate the path before constructing the single -out option.
            commands += ['cd ' + _quote(inputs), 'convert ' + name + ' \"-out=' + str(seq.resolve()) + '\"',
                         'cd ' + _quote(seq), 'setref ' + name + ' 1', 'setfindstar reset',
                         'register ' + name + ' ' + record['native_options'], 'close']
            proxy_jobs[band] = (inputs, seq, name, rectangle)
        record['commands'] = commands
        native = stage / 'native'
        job.siril('mosaic_affine_fit', commands, cwd=native)
        runner = json.loads((native / 'siril.log.runner.json').read_bytes())
        if (type(runner.get('returncode')) is not int or runner['returncode'] != 0
                or runner.get('descendant_drain', {}).get('inspection_status') != 'verified'
                or runner['descendant_drain'].get('remaining_members') != []):
            raise ValueError('Owned native runner did not verify success and drain')
        transforms = {f'panel1_{b}': np.eye(3).tolist() for b in BANDS}
        for band, (inputs, seq, name, rectangle) in proxy_jobs.items():
            record['bands'][band]['sequence'] = track(band + ':sequence', seq / (name + '_.seq'))
            parsed = parse_affine_sequence((seq / (name + '_.seq')).read_text(), name)
            record['bands'][band]['parsed'] = parsed
            checks = []
            for i in (1, 2):
                converted = seq / f'{name}_{i:05d}.fit'
                track(f'{band}:converted{i}', converted)
                checks.append(_bits_equal(job, inputs / f'input_{i:05d}.fit', converted))
            correction = array_correction(parsed, rectangle)
            transforms[f'panel2_{band}'] = correction.tolist()
            record['bands'][band].update(converted_bits=checks, array_correction=correction.tolist())
        record.update(status='estimated_pending_independent_geometry', transforms_by_key=transforms)
    except BaseException as exc:
        failure = exc; record.update(status='failed', error=str(exc), error_type=type(exc).__name__)
    finally:
        # Do not let cancellation suppress closeout; preserve the first exception.
        for token, before in tracked.items():
            try:
                after = _identity(before['path'], lambda: None)
                record['audits'][token].update(after=after, unchanged=_same(before, after))
                if not _same(before, after):
                    raise ValueError('Affine source/proxy/sequence changed: ' + token)
            except BaseException as exc:
                record.setdefault('after_audit_errors', []).append({'artifact': token, 'error': str(exc), 'error_type': type(exc).__name__})
                record['status'] = 'failed'
                if failure is None:
                    failure = exc; record.update(error=str(exc), error_type=type(exc).__name__)
        for filename in ('mosaic_affine_fit.ssf', 'siril.log', 'siril.log.runner.json'):
            path = stage / 'native' / filename
            if path.is_file():
                try:
                    record.setdefault('native_artifacts', {})[filename] = _identity(path, lambda: None)
                except BaseException as exc:
                    record.setdefault('after_audit_errors', []).append({'artifact': filename, 'error': str(exc)})
                    if failure is None:
                        failure = exc; record.update(status='failed', error=str(exc), error_type=type(exc).__name__)
        if failure is None:
            try:
                job.check_cancel()
            except BaseException as exc:
                failure = exc; record.update(status='failed', error=str(exc), error_type=type(exc).__name__)
        record.update(finished=utc_now(), wall_seconds=time.perf_counter() - started)
        atomic_json(stage / 'receipt.json', record, immutable=True)
    if failure is not None:
        raise failure
    return {'transforms_by_key': transforms, 'receipt': str(stage / 'receipt.json')}
