"""Explicit inspection of a complete projection whose geometry was rejected.

This does not make a failed component eligible for strict scientific acceptance.
No fit, warp, or original overlap measurement is repeated here.
"""
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import re
import time
from provenance import atomic_json, utc_now
from mosaic_affine_geometry import POLICY as PROJECTION_POLICY, refined_grid, KEYS
from mosaic_anchor_geometry import union_grid
from mosaic_projection_reuse import _header

POLICY = 'explicit-unaccepted-mosaic-inspection-v1'


def _same(a, b):
    return json.dumps(a, sort_keys=True, allow_nan=False) == json.dumps(b, sort_keys=True, allow_nan=False)


def _record(path):
    raw = path.read_bytes()
    if len(raw) > 16*1024**2:
        raise ValueError('Inspection component evidence exceeds capacity')
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError('Inspection component evidence must be an object')
    return value, hashlib.sha256(raw).hexdigest()


def bind_inspection_copy(project, owner, config):
    if not isinstance(owner, str) or not re.fullmatch(r'\d{8}-\d{6}-[a-f0-9]{6}', owner):
        raise ValueError('Choose the failed mosaic to inspect')
    project = Path(project).resolve()
    run = project/'runs'/owner
    if run.resolve() != run:
        raise ValueError('Inspection owner must be a canonical run')
    sealed = {}
    def read(relative):
        p = run/relative
        if p.resolve() != p or not p.is_file():
            raise ValueError('Missing canonical inspection evidence: '+relative)
        value, sealed[relative] = _record(p)
        return value
    status = read('status.json'); original = read('execution.json')
    if (status.get('status') != 'failed' or original.get('job_kind') != 'mosaic'
            or not str(status.get('error', '')).startswith('Mosaic overlap geometry was not accepted')):
        raise ValueError('Inspection copies require a complete mosaic rejected only by overlap quality')
    for key in ('source_bindings', 'mosaic_parents', 'mosaic_anchor_basis',
                'mosaic_relative_bindings', 'mosaic_alignment_spec', 'mosaic_band_units'):
        if not _same(original.get(key), config.get(key)):
            raise ValueError('Inspection source or geometry differs from the selected failed run')
    if not config.get('mosaic_alignment_spec'):
        raise ValueError('This inspection entry requires a complete stellar-refined projection')
    projection = read('mosaic_refined_projection/receipt.json')
    fit = read('mosaic_affine_refinement/receipt.json')
    qa = read('mosaic-geometry-summary.json')
    if (projection.get('status') != 'projected_pending_independent_geometry'
            or projection.get('policy') != PROJECTION_POLICY
            or fit.get('status') != 'estimated_pending_independent_geometry'
            or projection.get('refinement', {}).get('receipt_sha256') != sealed['mosaic_affine_refinement/receipt.json']
            or not _same(projection['refinement']['transforms_by_key'], fit.get('transforms_by_key'))
            or not _same(fit.get('reviewed_spec'), config['mosaic_alignment_spec'])):
        raise ValueError('Inspection projection or affine evidence is incomplete')
    build = json.loads((Path(__file__).parent/'native/analytic-build.json').read_text())
    if not _same(build, projection.get('sampler_build')):
        raise ValueError('Inspection sampler identity differs')
    basis = config['mosaic_anchor_basis']
    grid = union_grid(basis['base_grid_header'], basis['anchors'], config['mosaic_relative_bindings'])
    grid = refined_grid(grid, fit['transforms_by_key'])
    if not _same(grid, projection.get('grid')) or set(projection.get('panels', {})) != set(KEYS):
        raise ValueError('Inspection projection does not match its source geometry')
    sources = projection.get('sources', {})
    if set(sources) != set(KEYS) or not all(s.get('unchanged') is True and s.get('domain_unchanged') is True for s in sources.values()):
        raise ValueError('Inspection source integrity was not established')
    panels = deepcopy(projection['panels'])
    for key, panel in panels.items():
        for field, suffix in (('image', '.fit'), ('valid_mask', '_domain.fit')):
            expected = run/'mosaic_refined_projection'/(key+suffix)
            if Path(panel[field]).resolve() != expected or expected.resolve() != expected:
                raise ValueError('Inspection pixels are outside their canonical owner')
        if (panel.get('source_sha256') != config['source_bindings'][key]['expected_sha256']
                or sources[key]['before']['sha256'] != panel['source_sha256']):
            raise ValueError('Inspection source binding differs')
    # Individual immutable records, rather than the summary's display numbers,
    # remain the authority for inherited diagnostics.
    results = []
    for band in 'LRGB':
        item = read('mosaic_overlap/'+band+'/overlap-qa.json')
        if item.get('mosaic_overlap', {}).get('band') != band or type(item.get('acceptable')) is not bool:
            raise ValueError('All four original overlap measurements are required')
        results.append(item)
    if not any(item['acceptable'] is False for item in results):
        raise ValueError('The selected run has no rejected overlap to inspect')
    if (not _same(qa.get('bands'), {item['mosaic_overlap']['band']: item for item in results})
            or qa.get('acceptable') is not False):
        raise ValueError('Inspection summary and original measurements differ')
    return {'policy': POLICY, 'origin_run_id': owner, 'seals': sealed,
            'grid': grid, 'panels': panels, 'sources': sources,
            'geometry_qa': results, 'geometry_acceptance': 'not_accepted',
            'accepted_mosaic': False}


def reuse_inspection_copy(job, domains):
    from mosaic_projection_reuse import _identity
    component = job.config['mosaic_inspection_projection']
    stage = job.dir/'mosaic_inspection_reuse'; stage.mkdir(exist_ok=False)
    record = {'policy': POLICY, 'started': utc_now(), 'status': 'verifying',
              'origin_run_id': component['origin_run_id'], 'audits': {},
              'accepted_mosaic': False, 'geometry_acceptance': 'not_accepted',
              'new_interpolation_passes': 0, 'original_overlap_checks_repeated': 0,
              'explicit_request': deepcopy(job.config['mosaic_request'])}
    failure = None; tracked = {}; started = time.perf_counter()
    try:
        fresh = bind_inspection_copy(job.dir.parent.parent, component['origin_run_id'], job.config)
        if not _same(fresh, component):
            raise ValueError('Inspection evidence changed; review the copy again')
        for key in KEYS:
            spec = component['panels'][key]
            if domains[key]['sha256'] != component['sources'][key]['domain_before']['sha256']:
                raise ValueError('Current independent source domain differs')
            for role, path, expected in (
                    ('image', spec['image'], spec['image_sha256']),
                    ('mask', spec['valid_mask'], spec['mask_sha256'])):
                token = key+':'+role
                before = _identity(path, job.check_cancel)
                tracked[token] = before; record['audits'][token] = {'before': before}
                if before['sha256'] != expected:
                    raise ValueError('Inspection '+role+' changed after review')
                _header(path, component['grid']['shape'], component['grid'], mask=role=='mask')
        record.update(status='verified_for_unaccepted_inspection', seals=component['seals'])
    except BaseException as exc:
        failure = exc; record.update(status='failed', error=str(exc), error_type=type(exc).__name__)
    finally:
        for token, before in tracked.items():
            try:
                after = _identity(before['path'], lambda: None)
                same = _same(before, after)
                record['audits'][token].update(after=after, unchanged=same)
                if not same: raise ValueError('Inspection input changed during use: '+token)
            except BaseException as exc:
                record.setdefault('after_audit_errors', []).append(str(exc))
                record['status'] = 'failed'
                if failure is None:
                    failure = exc; record.update(error=str(exc), error_type=type(exc).__name__)
        record.update(finished=utc_now(), wall_seconds=time.perf_counter()-started)
        atomic_json(stage/'receipt.json', record, immutable=True)
    if failure is not None: raise failure
    for item in component['geometry_qa']:
        job.geometry_qa.append({**deepcopy(item), 'inherited_inspection': {'origin_run_id': component['origin_run_id']}})
    return {'grid': deepcopy(component['grid']), 'panels': deepcopy(component['panels']),
            'receipt': str(stage/'receipt.json')}
