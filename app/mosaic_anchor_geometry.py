"""L-anchored mosaic geometry: exact ordered maps, no scientific resampling.

An already audited band-to-L homography precedes its panel's SIP WCS. A
projective H and SIP cannot in general be collapsed into a finite SIP model.
"""
from pathlib import Path
import hashlib
import json
import math
import re
import shlex
import numpy as np
from astropy.io import fits
from astropy.wcs import WCS, NoConvergence
from mosaic_domains import _bound_json

POLICY = 'l-anchor-full-sip-chain-v1'
ROUNDTRIP_PIXEL_LIMIT = 1e-4  # Numerical inversion screen, not stellar accuracy.


def text_record(path, limit=4*1024*1024):
    path = Path(path)
    raw = path.read_bytes()
    if len(raw) > limit:
        raise ValueError('Anchor evidence exceeds its bounded size')
    return raw.decode(), hashlib.sha256(raw).hexdigest()


def _native_receipt(path, expected_script=None):
    d, sha = _bound_json(path)
    drain = d.get('descendant_drain', {})
    if (d.get('returncode') != 0 or drain.get('inspection_status') != 'verified'
            or drain.get('remaining_members') or not d.get('argv')
            or 'Siril-1.4.4.app/' not in str(d['argv'][0])):
        raise ValueError('Anchor needs a completed, drained Siril 1.4.4 operation')
    if expected_script is not None:
        argv = d['argv']
        script = Path(expected_script).resolve(strict=True)
        if (argv.count('-s') != 1 or Path(argv[argv.index('-s')+1]).resolve() != script
                or Path(d.get('cwd', '')).resolve() != script.parent):
            raise ValueError('Native receipt is not tied to the retained script/cwd')
    return sha


def bind_band_to_l(project, parent):
    """Review only canonical retained pair registrations; never client Hs."""
    run = Path(project) / 'runs' / parent['job_id']
    crop, crop_sha = _bound_json(run / 'common-crop.json')
    if crop_sha != parent['crop_sha256'] or crop.get('reference') != 'L':
        raise ValueError('Anchor currently requires the saved L reference panel')
    result = {}
    lsource = parent['sources']['L']
    for band, source in parent['sources'].items():
        if band == 'L':
            result[band] = {'H_siril': np.eye(3).tolist(), 'source_shape': source['spatial_shape'],
                            'anchor_shape': lsource['spatial_shape'], 'role': 'identity'}
            continue
        pair = run / ('align_' + band) / 'inputs'
        expected = [run / lsource['relative'], run / source['relative']]
        if any((pair / f'input_{i:05d}.fit').resolve(strict=True) != path.resolve(strict=True)
               or (pair / 'seq' / f'pair_{i:05d}.fit').resolve(strict=True) != path.resolve(strict=True)
               for i, path in enumerate(expected, 1)):
            raise ValueError('Saved pair does not resolve to these exact coverage masters')
        text, seq_sha = text_record(pair / 'seq' / 'pair_.seq')
        rows = [shlex.split(line) for line in text.splitlines() if line and not line.startswith('#')]
        summaries = [r for r in rows if r[0] == 'S']
        if (len(summaries) != 1 or summaries[0][1] != 'pair_'
                or list(map(int, summaries[0][2:7])) != [1, 2, 2, 5, 0]
                or [r[1:] for r in rows if r[0] == 'I'] != [
                    ['1', '1', f'{lsource["spatial_shape"][1]},{lsource["spatial_shape"][0]}'],
                    ['2', '1', f'{source["spatial_shape"][1]},{source["spatial_shape"][0]}']]):
            raise ValueError('Pair order, dimensions or reference changed')
        regs = [r for r in rows if r[0] == 'R0']
        if len(regs) != 2 or any(r.count('H') != 1 for r in regs):
            raise ValueError('Pair has no unique homography')
        hs = [np.array(list(map(float, r[r.index('H')+1:]))).reshape(3, 3) for r in regs]
        if (not np.array_equal(hs[0], np.eye(3)) or not np.isfinite(hs[1]).all()
                or abs(np.linalg.det(hs[1])) < 1e-20):
            raise ValueError('Invalid band-to-L geometry')
        script = run / ('align_' + band + '_to_L') / ('align_' + band + '_to_L.ssf')
        script_text, script_sha = text_record(script, 1024*1024)
        commands = [shlex.split(x) for x in script_text.splitlines() if x.strip()]
        cwd_rows = [r for r in commands if r[0] == 'cd']
        if len(cwd_rows) != 1 or len(cwd_rows[0]) != 2 or Path(cwd_rows[0][1]).resolve() != (pair/'seq').resolve():
            raise ValueError('Registration script addresses another sequence directory')
        if ([r for r in commands if r[0] == 'setref'] != [['setref', 'pair', '1']]
                or [r for r in commands if r[0] == 'register'] != [[
                    'register', 'pair', '-transf=homography', '-minpairs=8', '-maxstars=2000', '-interp=lanczos4']]):
            raise ValueError('Pair geometry was not the supported native registration')
        native_sha = _native_receipt(script.parent / 'siril.log.runner.json', script)
        qa, qa_sha = _bound_json(run / ('registration_qa_' + band) / 'registration-qa.json')
        if qa.get('status') != 'passed' or qa.get('acceptable') is not True:
            raise ValueError(band + ' has no accepted within-panel L registration')
        # QA was on final equal crops. Bind its before/after scientific hashes
        # to the actual publications, not to a client's scalar quality claim.
        state, _ = _bound_json(run / 'status.json')
        pub = {p['relative']: p for p in state.get('products', [])}
        for b, role in [('L', 'reference'), (band, 'target')]:
            relative = 'channels/' + b + '_aligned.fit'
            published = pub.get(relative, {})
            exact = str((run / relative).resolve(strict=True))
            if (not re.fullmatch(r'[0-9a-f]{64}', str(published.get('sha256', '')))
                    or str(Path(qa.get(role, '')).resolve()) != exact
                    or qa.get('source_sha256_before', {}).get(exact) != published.get('sha256')
                    or qa.get('source_sha256_after', {}).get(exact) != published.get('sha256')):
                raise ValueError('Saved relative QA is not bound to the published aligned channels')
        result[band] = {'H_siril': hs[1].tolist(), 'source_shape': source['spatial_shape'],
                        'anchor_shape': lsource['spatial_shape'], 'sequence_path': str(pair/'seq'/'pair_.seq'),
                        'sequence_sha256': seq_sha, 'native_script_sha256': script_sha,
                        'native_receipt_sha256': native_sha, 'qa_sha256': qa_sha,
                        'qa_median_px': qa['median_px'], 'qa_p95_px': qa['p95_px'],
                        'precision': 'Retained decimal-serialized native H, not original in-memory doubles.'}
    return result


def array_homography(binding):
    h, _ = binding['source_shape']
    ah, _ = binding['anchor_shape']
    def flip(height):
        return np.array([[1., 0., 0.], [0., -1., height-1.], [0., 0., 1.]])
    return flip(ah) @ np.array(binding['H_siril']) @ flip(h)


def projective(h, points):
    points = np.asarray(points, dtype=np.float64)
    d = points[:, 0]*h[2, 0] + points[:, 1]*h[2, 1] + h[2, 2]
    out = np.full_like(points, np.nan)
    good = np.isfinite(points).all(axis=1) & np.isfinite(d) & (np.abs(d) > 1e-14)
    out[good] = (points[good] @ h[:2, :2].T + h[:2, 2]) / d[good, None]
    return out


def inverse_anchor(wout, wanchor, points):
    """Numerical nonconvergence is fatal, never an unnoticed invalid fringe."""
    sky = wout.all_pix2world(np.asarray(points, dtype=np.float64), 0)
    if not np.isfinite(sky).all():
        raise ValueError('Output TAN map has a nonfinite sky coordinate')
    try:
        p = wanchor.all_world2pix(sky, 0, tolerance=1e-8, maxiter=60,
                                  adaptive=False, detect_divergence=True, quiet=False)
    except NoConvergence as exc:
        raise ValueError('Full SIP inverse did not converge; geometry remains unaccepted') from exc
    if not np.isfinite(p).all():
        raise ValueError('Full SIP inverse has nonfinite coordinates')
    # Check in pixel units of the same output grid (not degrees near RA wrap).
    roundtrip = wout.all_world2pix(wanchor.all_pix2world(p, 0), 0)
    err = np.linalg.norm(roundtrip - points, axis=1)
    if not np.isfinite(err).all() or np.max(err, initial=0) > ROUNDTRIP_PIXEL_LIMIT:
        raise ValueError('Full SIP inverse failed its numerical roundtrip screen')
    return p


def _tan_basis(w):
    if w.sip is not None or list(w.wcs.ctype) != ['RA---TAN', 'DEC--TAN']:
        raise ValueError('A core celestial TAN grid is required')
    if (not math.isclose(float(w.wcs.lonpole), 180., abs_tol=1e-12)
            or w.wcs.get_pv() or w.wcs.get_ps()
            or any(getattr(w, k, None) is not None for k in ['cpdis1', 'cpdis2', 'det2im1', 'det2im2'])
            or any(str(u) != 'deg' for u in w.wcs.cunit)):
        raise ValueError('TAN bounds require the supported standard celestial pole/degree convention')
    a, d = np.deg2rad(w.wcs.crval)
    center = np.array([math.cos(d)*math.cos(a), math.cos(d)*math.sin(a), math.sin(d)])
    east = np.array([-math.sin(a), math.cos(a), 0.])
    north = np.array([-math.sin(d)*math.cos(a), -math.sin(d)*math.sin(a), math.cos(d)])
    cd = np.array(w.pixel_scale_matrix, dtype=float)
    if not np.isfinite(cd).all() or abs(np.linalg.det(cd)) < 1e-20:
        raise ValueError('Invalid TAN pixel basis')
    return center, east, north, cd


def tan_plane_homography(anchor, output):
    """Core TAN-plane change via unnormalised 3-D direction vectors.

    SIP is evaluated before this H. This is not a fit to four sample points.
    Pixel coordinates here and in Astropy are origin=0, top-down array axes.
    """
    acore = WCS(anchor.wcs.to_header(), naxis=2)
    acore.wcs.ctype = ['RA---TAN', 'DEC--TAN']
    center, east, north, cd = _tan_basis(acore)
    oc, oe, on, ocd = _tan_basis(output)
    if (str(acore.wcs.radesys) != str(output.wcs.radesys)
            or (math.isfinite(acore.wcs.equinox) != math.isfinite(output.wcs.equinox))
            or (math.isfinite(acore.wcs.equinox) and acore.wcs.equinox != output.wcs.equinox)):
        raise ValueError('Anchor and output celestial frames differ')
    cols = np.column_stack([east, north]) @ (np.pi/180*cd)
    m = np.column_stack([cols, center - cols @ (acore.wcs.crpix-1)])
    pix = np.linalg.inv(ocd)*180/np.pi
    rows = pix @ np.vstack([oe, on]) + (output.wcs.crpix-1)[:, None]*oc
    return np.vstack([rows, oc]) @ m


# Scalar interval arithmetic with outward rounding for the bounding calculation.
def _ival(v):
    return float(v), float(v)


def _add(a, b):
    return np.nextafter(a[0]+b[0], -np.inf), np.nextafter(a[1]+b[1], np.inf)


def _mul(a, b):
    vals = [a[0]*b[0], a[0]*b[1], a[1]*b[0], a[1]*b[1]]
    return np.nextafter(min(vals), -np.inf), np.nextafter(max(vals), np.inf)


def _power(a, n):
    if n == 0:
        return (1., 1.)
    if n % 2 == 0:
        lo = 0. if a[0] <= 0 <= a[1] else min(a[0]**n, a[1]**n)
        hi = max(a[0]**n, a[1]**n)
    else:
        lo, hi = a[0]**n, a[1]**n
    return np.nextafter(lo, -np.inf), np.nextafter(hi, np.inf)


def projective_bounds(h, box, *, positive_denominator=False):
    """Bound each rational-linear coordinate over a rectangle via intervals."""
    x, y = box
    rows = []
    for r in h:
        rows.append(_add(_add(_mul(_ival(r[0]), x), _mul(_ival(r[1]), y)), _ival(r[2])))
    den = rows[2]
    if positive_denominator and den[0] <= 0:
        raise ValueError('TAN footprint reaches the unsupported back hemisphere')
    if den[0] <= 0 <= den[1]:
        raise ValueError('Anchor footprint approaches a projective pole')
    inv = (np.nextafter(1/den[1], -np.inf), np.nextafter(1/den[0], np.inf))
    result = tuple(_mul(r, inv) for r in rows[:2])
    if not all(np.isfinite(a).all() for a in result):
        raise ValueError('Unbounded anchored footprint')
    return result


def sip_bounds(w, box):
    if w.sip is None:
        return box
    u = _add(box[0], _ival(1-w.wcs.crpix[0]))
    v = _add(box[1], _ival(1-w.wcs.crpix[1]))
    result = []
    for axis, coefficients in enumerate([w.sip.a, w.sip.b]):
        delta = (0., 0.)
        if coefficients.shape[0] > 6:
            raise ValueError('Unsupported SIP degree for conservative footprint bound')
        for i in range(coefficients.shape[0]):
            for j in range(coefficients.shape[1]):
                c = float(coefficients[i, j])
                if not math.isfinite(c):
                    raise ValueError('Nonfinite SIP coefficient')
                if c:
                    delta = _add(delta, _mul(_ival(c), _mul(_power(u, i), _power(v, j))))
        result.append(_add(box[axis], delta))
    return tuple(result)


def union_grid(base_header, anchors, relative):
    """Conservatively enclose full source rectangles, including SIP edges."""
    base = WCS(fits.Header(base_header), naxis=2)
    _tan_basis(base)
    boxes = {}
    for key, binding in relative.items():
        anchor = WCS(fits.Header(anchors[binding['panel']]['wcs_header']), naxis=2)
        h, width = binding['source_shape']
        box = ((0., width-1.), (0., h-1.))
        box = projective_bounds(array_homography(binding), box)
        box = sip_bounds(anchor, box)
        box = projective_bounds(tan_plane_homography(anchor, base), box, positive_denominator=True)
        boxes[key] = [list(a) for a in box]
    # Two pixels cover machine-level TAN-basis evaluation differences; not a
    # substitute for the outward polynomial/projective footprint enclosure.
    x0 = math.floor(min(b[0][0] for b in boxes.values()))-2
    y0 = math.floor(min(b[1][0] for b in boxes.values()))-2
    x1 = math.ceil(max(b[0][1] for b in boxes.values()))+2
    y1 = math.ceil(max(b[1][1] for b in boxes.values()))+2
    shape = [y1-y0+1, x1-x0+1]
    if min(shape) < 1 or math.prod(shape) > 600_000_000:
        raise ValueError('Anchored union exceeds the 600M-pixel engineering cap')
    header = fits.Header(base_header)
    header['CRPIX1'] -= x0
    header['CRPIX2'] -= y0
    grid = {'shape': shape, 'wcs_header': dict(header), 'origin_xy': [x0, y0],
            'bounds_policy': 'outward interval H→full SIP polynomial→TAN projective rectangle enclosure',
            'source_bounds_on_base_grid': boxes, 'numerical_edge_guard_pixels': 2}
    grid['grid_sha256'] = hashlib.sha256(json.dumps(grid, sort_keys=True, allow_nan=False).encode()).hexdigest()
    return grid


def bind_retained_l_solution(project, parents, source_bindings, *, candidate_id=None):
    """Reuse a verified component of a failed/completed run, never its success.

    Only current canonical original publications and a passed L overlap screen
    qualify. Private solved headers were not previously published SHA assets:
    bind their current exact WCS now, with the prior owned-solver provenance.
    """
    project = Path(project).resolve()
    wanted_ids = [p['job_id'] for p in parents]
    for run in sorted((project/'runs').iterdir(), reverse=True):
        if not run.is_dir() or not re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{6}', run.name):
            continue
        if candidate_id is not None and run.name != candidate_id:
            continue
        try:
            status, status_sha = _bound_json(run/'status.json')
            request = (status.get('public_recipe') or {}).get('mosaic', {})
            if request.get('panel_job_ids') != wanted_ids or status.get('status') not in {
                    'completed', 'completed_with_warnings', 'failed', 'cancelled'}:
                continue
            config, _ = _bound_json(run/'execution.json')
            if config.get('job_kind') != 'mosaic':
                continue
            old_bindings = config.get('source_bindings', {})
            if set(old_bindings) != set(source_bindings) or any(
                    old_bindings[k].get('path') != source_bindings[k]['path']
                    or old_bindings[k].get('expected_sha256') != source_bindings[k]['expected_sha256']
                    for k in source_bindings):
                continue
            stage = run/'mosaic_projection'
            projection, projection_sha = _bound_json(stage/'receipt.json')
            if projection.get('status') != 'projected_pending_independent_geometry':
                continue
            lqa, lqa_sha = _bound_json(run/'mosaic_overlap/L/overlap-qa.json')
            if lqa.get('status') != 'passed' or lqa.get('acceptable') is not True:
                continue
            for key, binding in source_bindings.items():
                saved = projection['sources'][key]
                if (saved.get('unchanged') is not True
                        or saved['before']['sha256'] != binding['expected_sha256']
                        or saved['after'] != saved['before']):
                    raise ValueError('Retained geometry sources do not match current publications')
            native_sha = _native_receipt(stage/'solve_command/siril.log.runner.json', stage/'solve_command/mosaic_solve.ssf')
            for operation, script_name in [('sequence_command', 'mosaic_sequence'), ('apply_science', 'mosaic_apply_science'), ('apply_domain', 'mosaic_apply_domain')]:
                _native_receipt(stage/operation/'siril.log.runner.json', stage/operation/(script_name+'.ssf'))
            order = projection['order']
            anchors = {}
            for number, parent in enumerate(parents, 1):
                key = f'panel{number}_L'
                n = order.index(key)+1
                path = stage/'science'/f'panels_{n:05d}.fit'
                before = path.stat()
                hdr = fits.getheader(path, 0)
                shape = [int(hdr['NAXIS2']), int(hdr['NAXIS1'])]
                if shape != parent['sources']['L']['spatial_shape']:
                    raise ValueError('Retained L solution has the wrong source geometry')
                w = WCS(hdr, naxis=2)
                if w.sip is None or not 2 <= w.sip.a_order <= 5:
                    raise ValueError('Retained full L distortion model is unavailable')
                wcs_header = dict(w.to_header(relax=True))
                after = path.stat()
                if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                        after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
                    raise ValueError('Retained L metadata changed during review')
                anchors[f'panel{number}'] = {
                    'source_key': key, 'source_sha256': source_bindings[key]['expected_sha256'],
                    'metadata_path': str(path), 'wcs_header': wcs_header,
                    'wcs_sha256': hashlib.sha256(json.dumps(wcs_header, sort_keys=True).encode()).hexdigest(),
                    'metadata_identity': {'device': before.st_dev, 'inode': before.st_ino,
                                          'bytes': before.st_size, 'mtime_ns': before.st_mtime_ns},
                    'spatial_shape': shape,
                    'trust_scope': 'Current exact WCS bound at review from retained owned solver; not a historically published header SHA.'}
            return {'mode': 'retained_verified_l_component', 'run_id': run.name,
                    'status_sha256': status_sha, 'projection_receipt_sha256': projection_sha,
                    'owned_solver_receipt_sha256': native_sha, 'l_overlap_qa_sha256': lqa_sha,
                    'l_overlap_median_px': lqa['median_px'], 'l_overlap_p95_px': lqa['p95_px'],
                    'base_grid_header': projection['grid']['wcs_header'], 'anchors': anchors,
                    'scope': 'Reuse two L solutions only. Prior failed B/whole mosaic stays failed; new ordered mapping and stellar QA required.'}
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            # An unrelated/unusable prior run is not an execution fallback.
            # A fresh owned L solve remains possible; no metadata fabrication.
            continue
    return {'mode': 'fresh_owned_l_solve', 'scope': 'No reusable accepted L component; obtain two owned native L solutions.'}
