"""Read-only bounded FITS patch sampling for a caller-owned quality Job.

Caller holds the shared heavy permit/all-registry admission, audits the complete
source before this call, and verifies it again before report publication. This
sampler never launches native tools, writes science images or authenticates sky
from appearance. Its results are JSON data for the caller to seal/persist.
"""
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import math
import os
import re
import time

import astropy
from astropy.io import fits
import numpy as np

from poststack_background import diagnose_background
from candidate_color_field import prepare_color_patch, summarize_color_patches, POLICY as COLOR_POLICY
from scipy import __version__ as scipy_version

POLICY = 'bounded_fits_background_and_color_patches_v2'
STRUCTURAL = ('device', 'inode', 'bytes', 'mtime_ns')


class SamplingError(ValueError):
    pass


def _integer(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise SamplingError(name + ' must be an integer in ' + str((low, high)))
    return value


def _text(value, name, maximum=4096, empty=False):
    if not isinstance(value, str) or len(value) > maximum or '\x00' in value or (not empty and not value.strip()):
        raise SamplingError(name + ' must be bounded text')
    return value


def normalize_background_request(request):
    """Pure preflight normalizer; no paths, measured scalars or hidden defaults.

    Rectangle coordinates are zero-based FITS array x/y, half-open extents.
    Any intersection excludes the whole candidate patch, not selected pixels.
    Canvas bounds and duplicate patch geometry are checked at sampling time.
    """
    if request is None:
        request = {}
    if not isinstance(request, dict) or set(request) - {'grid_size', 'patch_size', 'excluded_ids', 'excluded_rectangles', 'review'}:
        raise SamplingError('Unsupported background request field')
    grid = _integer(request.get('grid_size', 5), 'grid_size', 3, 9)
    patch = _integer(request.get('patch_size', 32), 'patch_size', 8, 128)
    ids = request.get('excluded_ids', [])
    possible = {f'r{r}c{c}' for r in range(grid) for c in range(grid)}
    if not isinstance(ids, list) or len(ids) > grid * grid or any(type(i) is not str or i not in possible for i in ids) or len(set(ids)) != len(ids):
        raise SamplingError('excluded_ids must contain distinct IDs in this grid')
    rectangles = request.get('excluded_rectangles', [])
    if not isinstance(rectangles, list) or len(rectangles) > 128:
        raise SamplingError('At most 128 exclusion rectangles')
    rects = []
    for rect in rectangles:
        if not isinstance(rect, dict) or set(rect) != {'x', 'y', 'width', 'height'}:
            raise SamplingError('Rectangle requires x, y, width, height only')
        rects.append({k: _integer(rect[k], 'rectangle.' + k, 0 if k in ('x', 'y') else 1, 2**31-1)
                      for k in ('x', 'y', 'width', 'height')})
    review = request.get('review', {})
    if not isinstance(review, dict) or set(review) - {'background', 'diffuse_emission', 'note'}:
        raise SamplingError('Unsupported background review field')
    background = review.get('background', 'automatic_candidates')
    diffuse = review.get('diffuse_emission', 'unknown')
    if type(background) is not str or background not in {'automatic_candidates', 'user_reviewed'}:
        raise SamplingError('Choose automatic_candidates or user_reviewed')
    if type(diffuse) is not str or diffuse not in {'unknown', 'possible', 'excluded_from_support'}:
        raise SamplingError('Choose a diffuse_emission state')
    note = _text(review.get('note', ''), 'review.note', 2000, empty=True)
    return {'grid_size': grid, 'patch_size': patch, 'excluded_ids': sorted(ids),
            'excluded_rectangles': rects, 'review': {'background': background, 'diffuse_emission': diffuse, 'note': note}}


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def _identity(stat):
    return dict(device=stat.st_dev, inode=stat.st_ino, bytes=stat.st_size,
                mtime_ns=stat.st_mtime_ns, observed_ctime_ns=stat.st_ctime_ns)


def _same(a, b):
    return all(type(a.get(k)) is int and a[k] == b[k] for k in STRUCTURAL)


def _source(job, artifact):
    if not isinstance(artifact, dict):
        raise SamplingError('Canonical artifact required')
    for key in ('id', 'path', 'sha256', 'signal_linearity', 'layout'):
        _text(artifact.get(key), 'artifact.' + key)
    if not re.fullmatch('[0-9a-f]{64}', artifact['sha256']):
        raise SamplingError('Complete current source audit SHA required')
    if artifact['signal_linearity'] not in {'linear', 'nonlinear', 'unknown'} or artifact['layout'] not in {'mono', 'RGB'}:
        raise SamplingError('Only canonical mono or RGB scientific primaries are sampled')
    shape = artifact.get('spatial_shape')
    if not isinstance(shape, list) or len(shape) != 2:
        raise SamplingError('spatial_shape [height,width] required')
    for n in shape:
        _integer(n, 'canvas dimension', 2, 2**31-1)
    path = Path(artifact['path'])
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise SamplingError('Use the canonical audited path, not an alias')
    audit_path = Path(job.dir) / 'source-content-before.json'
    with audit_path.open('rb') as stream:
        raw = stream.read(8 * 1024 * 1024 + 1)
    if len(raw) > 8 * 1024 * 1024:
        raise SamplingError('Current source audit exceeds supported size')
    audit = json.loads(raw)
    if not isinstance(audit, list):
        raise SamplingError('Current Job source audit list required')
    matches = [r for r in audit if isinstance(r, dict) and r.get('path') == str(path)]
    if len(matches) != 1 or matches[0].get('sha256') != artifact['sha256']:
        raise SamplingError('Artifact does not match current complete source audit')
    before = _identity(path.stat())
    if not path.is_file() or not _same(matches[0], before):
        raise SamplingError('Source identity changed after current audit')
    return path, before, hashlib.sha256(raw).hexdigest()


def _patches(shape, request):
    height, width = shape
    size, grid = request['patch_size'], request['grid_size']
    if min(height, width) - size < grid - 1:
        raise SamplingError('Choose a smaller patch/grid for distinct patches on this canvas')
    for rect in request['excluded_rectangles']:
        if rect['x'] + rect['width'] > width or rect['y'] + rect['height'] > height:
            raise SamplingError('Exclusion rectangle outside this source canvas')
    out = []
    for r in range(grid):
        for c in range(grid):
            # Integer nearest-lower tie, no float coordinate rounding drift.
            x = (2 * c * (width-size) + grid-2) // (2 * (grid-1))
            y = (2 * r * (height-size) + grid-2) // (2 * (grid-1))
            pid = f'r{r}c{c}'
            reasons = ['user_excluded_id'] if pid in request['excluded_ids'] else []
            for rect in request['excluded_rectangles']:
                if x < rect['x']+rect['width'] and rect['x'] < x+size and y < rect['y']+rect['height'] and rect['y'] < y+size:
                    reasons.append('user_excluded_rectangle'); break
            out.append({'id': pid, 'bounds': {'x': x, 'y': y, 'width': size, 'height': size},
                        'center': [x+(size-1)/2, y+(size-1)/2], 'rejection_reasons': reasons})
    return out


def _descriptive(samples, unit):
    out = {'status': 'unavailable', 'count': len(samples), 'unit': unit, 'minimum': None, 'maximum': None,
           'range': None, 'p95_minus_p5': None, 'definition': 'Unweighted distribution of accepted finite patch medians; not gradient-model amplitude, significance or uncertainty'}
    if not samples:
        return out
    values = np.asarray([s['median'] for s in samples], dtype=np.float64)
    with np.errstate(all='ignore'):
        lo, hi = np.quantile(values, [.05, .95], method='linear')
        span = float(values.max()) - float(values.min())
        percentile_span = float(hi) - float(lo)
    out.update(minimum=float(values.min()), maximum=float(values.max()))
    if math.isfinite(span) and math.isfinite(percentile_span):
        out.update(status='measured', range=span, p95_minus_p5=percentile_span)
    else:
        out['reason'] = 'Derived difference exceeds representable finite range'
    return out


def sample_background(job, artifact, request, rows=128):
    """Return per-component {samples, context, overlay, assessment, descriptive}.

    No report is published here. Caller re-audits full source bytes and seals the
    returned receipt with its report. Rows bound contiguous patch reads, not a
    full-width image scan. At most 81*128**2 samples per component are visited.
    RGB also retains at most81*128**2*3 F64 selected samples (30.375MiB),
    released before returning scalar JSON; no whole-image buffer or second scan.
    """
    start = time.perf_counter(); cpu = time.process_time()
    rows = _integer(rows, 'rows', 1, 128)
    req = normalize_background_request(request)
    job.check_cancel()
    path, before, audit_sha = _source(job, artifact)
    patches = _patches(artifact['spatial_shape'], req)
    request_sha = hashlib.sha256(_json({'source_sha256': artifact['sha256'], 'request': req}).encode()).hexdigest()
    unit = _text(artifact.get('unit', 'native_intensity'), 'canonical unit')
    qualifications = deepcopy(artifact.get('qualifications', []))
    if not isinstance(qualifications, list) or any(not isinstance(x, str) or not x.strip() for x in qualifications):
        raise SamplingError('Artifact qualifications must be nonempty strings')
    qualifications += ['Automatic grid locations are candidate support, not detected sky or a star mask.',
                       'Zero and negative finite values remain valid samples; no zero-as-padding inference.',
                       'Patch pixel MAD is descriptive spread, not uncertainty of the patch median.',
                       'No validated spatial-correlation model or patch-median uncertainty is available; the uncertainty-based gradient assessment remains inconclusive.']
    components = []; read_seconds = 0.; statistic_seconds = 0.; visited = 0
    color_seconds = 0.; color_summary = None; prepared_color = []
    color_descriptor = dict(artifact_id=artifact['id'], sha256=artifact['sha256'],
        spatial_shape=list(artifact['spatial_shape']), signal_linearity=artifact['signal_linearity'],
        unit=unit, request_sha256=request_sha, coordinate_system='zero-based array x right/y down; half-open rectangle bounds')
    with path.open('rb') as raw:
        opened = _identity(os.fstat(raw.fileno()))
        if not _same(before, opened): raise SamplingError('Source changed before FITS open')
        with fits.open(raw, mode='readonly', memmap=False, lazy_load_hdus=True) as hdus:
            hdu = hdus[0]; header = hdu.header
            actual_shape = list(hdu.shape); height, width = artifact['spatial_shape']
            expected = [3, height, width] if artifact['layout'] == 'RGB' else [height, width]
            if actual_shape != expected and not (artifact['layout'] == 'mono' and actual_shape == [1, height, width]):
                raise SamplingError('Current primary layout/canvas differs from canonical artifact')
            if header.get('BITPIX') not in (8, 16, 32, 64, -32, -64) or header.get('GROUPS', False):
                raise SamplingError('Unsupported FITS primary sample encoding')
            documentary_header = {k: header.get(k) for k in ('BITPIX', 'BSCALE', 'BZERO', 'BUNIT', 'BAYERPAT', 'BAYPAT', 'CFA')}
            header_sha = hashlib.sha256(header.tostring().encode('ascii')).hexdigest()
            channels = ['R', 'G', 'B'] if artifact['layout'] == 'RGB' else ['Mono']
            samples_by_channel = [[] for _ in channels]; overlays_by_channel = [[] for _ in channels]
            # Patch-first RGB reads share bounded decoded pixels only. The old
            # independent-channel statistics/acceptance below remain unmasked.
            for template in patches:
                rgb = None
                if artifact['layout'] == 'RGB' and not template['rejection_reasons']:
                    size = template['bounds']['width']; rgb = np.empty((3,size,size),dtype=np.float64)
                for plane, channel in enumerate(channels):
                    samples = samples_by_channel[plane]; overlay = overlays_by_channel[plane]
                    job.check_cancel(); patch = deepcopy(template)
                    patch.update(finite_count=None, nonfinite_count=None, zero_count=None, negative_count=None, median=None, pixel_mad=None)
                    if not patch['rejection_reasons']:
                        bounds = patch['bounds']; size = bounds['width']; x, y = bounds['x'], bounds['y']
                        pixels = rgb[plane] if rgb is not None else np.empty((size, size), dtype=np.float64)
                        for offset in range(0, size, rows):
                            job.check_cancel(); end = min(size, offset+rows); tick = time.perf_counter()
                            selection = (slice(y+offset, y+end), slice(x, x+size))
                            if len(actual_shape) == 3: selection = (plane,) + selection
                            pixels[offset:end] = hdu.section[selection]
                            read_seconds += time.perf_counter()-tick
                        tick = time.perf_counter(); finite = np.isfinite(pixels); valid = pixels[finite]
                        visited += pixels.size
                        patch.update(finite_count=int(valid.size), nonfinite_count=int(pixels.size-valid.size),
                                     zero_count=int(np.count_nonzero(valid == 0)), negative_count=int(np.count_nonzero(valid < 0)))
                        if valid.size:
                            with np.errstate(all='ignore'):
                                median = float(np.median(valid)); mad = float(np.median(np.abs(valid-median)))
                            if math.isfinite(median): patch['median'] = median
                            else: patch['rejection_reasons'].append('nonrepresentable_patch_median')
                            if math.isfinite(mad): patch['pixel_mad'] = mad
                        if patch['nonfinite_count']:
                            patch['rejection_reasons'].append('nonfinite_pixels_in_patch')
                        if not patch['rejection_reasons']:
                            samples.append({'id': patch['id'], 'x': patch['center'][0], 'y': patch['center'][1],
                                'median': patch['median'], 'valid_count': patch['finite_count'], 'uncertainty': None,
                                'evidence': [f'Actual readonly FITS {channel} patch {patch["id"]}; source {artifact["sha256"]}; request {request_sha}'], 'unit': unit})
                        statistic_seconds += time.perf_counter()-tick
                    patch['accepted'] = not patch['rejection_reasons']; overlay.append(patch)
                if rgb is not None:
                    tick = time.perf_counter()
                    prepared_color.append(prepare_color_patch(rgb, patch_id=template['id'],
                        bounds=template['bounds'], descriptor=color_descriptor, check_cancel=job.check_cancel))
                    color_seconds += time.perf_counter()-tick
                # prepare_color_patch owns its retained copy. Do not keep every
                # raw patch as well as every retained vector.
                pixels = None; rgb = None
            if artifact['layout'] == 'RGB':
                tick = time.perf_counter()
                color_summary = summarize_color_patches(prepared_color, descriptor=color_descriptor, check_cancel=job.check_cancel)
                prepared_color.clear()
                _json(color_summary)
                color_seconds += time.perf_counter()-tick
            for plane, channel in enumerate(channels):
                samples = samples_by_channel[plane]; overlay = overlays_by_channel[plane]
                review = req['review']
                context = {'artifact_sha256': artifact['sha256'],
                    'coverage': {'id': request_sha+'-'+channel, 'accepted_centers_valid': bool(samples),
                        'evidence': ['Accepted patches contain only observed finite decoded samples; not a native footprint or exposure-coverage proof.']},
                    'source_mask': {'id': request_sha, 'evidence': ['Explicit user exclusions only; any rectangle intersection rejects a whole patch. No automatic source detection.']},
                    'background_review': {'basis': review['background'], 'diffuse_emission': review['diffuse_emission'],
                        'evidence': ['Recorded review controls '+request_sha+'; background='+review['background']+'; diffuse_emission='+review['diffuse_emission']]
                                    + (['User review note: '+review['note']] if review['note'].strip() else [])},
                    'uncertainty': {'kind': 'unknown', 'correlation_handling': 'unknown', 'evidence': []},
                    'qualifications': qualifications}
                kernel_artifact = {k: artifact[k] for k in ('id', 'sha256', 'spatial_shape', 'signal_linearity')}
                kernel_artifact.update(unit=unit, channel=channel)
                assessment = diagnose_background(artifact=kernel_artifact, samples=samples, context=context,
                    cancel_event=getattr(job, 'cancel_event', None))
                components.append({'artifact': kernel_artifact, 'channel': channel, 'samples': samples, 'context': context, 'overlay': overlay,
                    'descriptive_medians': _descriptive(samples, unit), 'assessment': assessment})
            closed = _identity(os.fstat(raw.fileno()))
    job.check_cancel(); after = _identity(path.stat())
    if not _same(before, closed) or not _same(before, after):
        raise SamplingError('Source structural identity changed during sampling; no report may publish')
    receipt = {'policy': POLICY, 'source': {'id': artifact['id'], 'path': str(path), 'sha256': artifact['sha256'],
        'audit_json_sha256': audit_sha, 'before': before, 'opened': opened, 'after_fd': closed, 'after_path': after,
        'primary_header_sha256': header_sha, 'header_declarations': documentary_header,
        'shape': actual_shape, 'unit': unit, 'unit_scope': 'Decoded stored intensity; no inferred electrons, calibration, normalization or conversion'},
        'request': req, 'request_sha256': request_sha, 'coordinate_system': 'zero-based array x right/y down; half-open rectangle bounds',
        'rows': rows, 'sample_visits_all_components': visited, 'science_pixels_modified': False,
        'source_integrity_scope': 'Reuses current complete source audit; structural guards are not snapshot isolation. Caller full after-audit required before publication.',
        'timing_seconds': {'wall': time.perf_counter()-start, 'cpu': time.process_time()-cpu,
                           'patch_read': read_seconds, 'statistics': statistic_seconds, 'candidate_color': color_seconds},
        'versions': {'astropy': astropy.__version__, 'numpy': np.__version__, 'scipy': scipy_version}}
    result = {'policy': POLICY, 'request': req, 'request_sha256': request_sha, 'components': components,
              'sampling_receipt': receipt, 'qualifications': qualifications}
    if color_summary is not None:
        result['candidate_color_field'] = color_summary
    _json(result)
    return result
