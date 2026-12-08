"""Completed shared-result publication, not a projection cache or science retry.

Review reads bounded saved JSON only. The normal Job owns fresh all7 admission,
initial/final content audits and cancellation. Old originals/tools are historical
metadata, never fresh payload dependencies. Importing this module performs no IO.
"""
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import math
import re
import stat
import time

RETAINED_SHARED_RESULT_READY = True
METHOD = 'retained_shared_result'
POLICY = 'completed-shared-linear-result-publication-v1'
RESERVE = 6 * 1024**3
KEYS = {f'panel{p}_{b}' for p in (1, 2) for b in 'LRGB'}
RUN = re.compile(r'\d{8}-\d{6}-[0-9a-f]{6}')
SHA = re.compile(r'[0-9a-f]{64}')
LIMIT = 16 * 1024**2


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def normalize_request(value):
    if (type(value) is not dict or set(value) != {'method', 'origin_job_id', 'stage', 'purpose'}
            or value['method'] != METHOD or value['stage'] != 'merged_linear'
            or value['purpose'] != 'inspection' or type(value['origin_job_id']) is not str
            or RUN.fullmatch(value['origin_job_id']) is None):
        raise ValueError('Choose one completed shared linear result for inspection')
    return deepcopy(value)


def request_digest(request):
    return hashlib.sha256(canonical(normalize_request(request)).encode()).hexdigest()


def review_digest(config):
    return hashlib.sha256(canonical(dict(policy=POLICY, request=config['mosaic_request'],
        descriptor=config['retained_shared_result'], bindings=config['source_bindings'],
        qualifications=config['scientific_qualifications'])).encode()).hexdigest()


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _sha(value):
    _require(type(value) is str and SHA.fullmatch(value) is not None, 'Missing exact recorded SHA256')
    return value


def _pairs(items):
    result = {}
    for key, value in items:
        _require(key not in result, 'Duplicate saved metadata field')
        result[key] = value
    return result


def _run(project, ident):
    _require(type(ident) is str and RUN.fullmatch(ident) is not None, 'Canonical run identity required')
    root = (Path(project)/'runs').resolve(strict=True)
    run = root/ident
    _require(not run.is_symlink() and run.resolve(strict=True).parent == root, 'Run escapes canonical ownership')
    return run


def _owned(run, path):
    p = Path(path)
    if not p.is_absolute():
        p = run/p
    _require(not p.is_symlink() and p.resolve().is_relative_to(run.resolve())
             and p.resolve() != run.resolve(), 'Saved artifact escapes its owner')
    return p.resolve()


def _stamp(path):
    s = Path(path).stat()
    _require(stat.S_ISREG(s.st_mode), 'A regular saved artifact is required')
    return dict(bytes=s.st_size, mtime_ns=s.st_mtime_ns, device=s.st_dev, inode=s.st_ino)


class _Metadata:
    """Finite known-schema graph, not arbitrary recursive provenance traversal."""
    def __init__(self):
        self.bindings = {}
        self.values = {}
        self.total = 0

    def read(self, run, path, expected=None, object_only=True):
        p = _owned(run, path); key = str(p)
        if key not in self.values:
            _require(len(self.bindings) < 40, 'Saved result exceeds supported evidence count')
            before = _stamp(p)
            with p.open('rb') as stream:
                raw = stream.read(LIMIT+1)
            self.total += len(raw)
            _require(len(raw) <= LIMIT and self.total <= 64*1024**2, 'Saved result metadata exceeds capacity')
            _require(before == _stamp(p), 'Saved metadata changed while reading')
            value = json.loads(raw, object_pairs_hook=_pairs,
                parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Nonfinite saved JSON')))
            canonical(value)
            self.values[key] = value
            self.bindings[key] = dict(path=key, expected_sha256=hashlib.sha256(raw).hexdigest(), **before)
        value = self.values[key]
        _require(not object_only or type(value) is dict, 'Saved evidence must be an object')
        if expected is not None:
            _require(self.bindings[key]['expected_sha256'] == _sha(expected), 'Saved evidence differs from its recorded binding')
        return deepcopy(value)

    def owner(self, run, report_name):
        state = self.read(run, 'status.json'); execution = self.read(run, 'execution.json')
        report = self.read(run, report_name)
        _require(state.get('id') == run.name and state.get('status') in ('completed', 'completed_with_warnings')
                 and state.get('error') is None and report.get('job_id') == run.name
                 and report.get('ok') is True and report.get('sources_unchanged') is True
                 and report.get('accepted_mosaic') is False, 'Saved producer did not complete with intact sources')
        _require(report.get('recipe') == execution.get('public_recipe'), 'Saved report and execution recipe differ')
        after = self.read(run, 'source-content-after.json', object_only=False)
        _require(type(after) is list and after and all(type(v) is dict and v.get('unchanged') is True for v in after),
                 'Saved producer lacks its completed source-after audit')
        for binding in execution.get('source_bindings', {}).values():
            _require(type(binding) is dict and type(binding.get('path')) is str, 'Malformed historical source binding')
            if binding.get('expected_sha256'):
                _require(any(v.get('path') == binding['path'] and v.get('sha256') == binding['expected_sha256']
                             for v in after), 'Historical selected source is absent from its after audit')
        # These are saved task receipts, not a fresh probe or authority over a PID.
        for name in ('admission-before.json', 'admission-after.json'):
            value = self.read(run, name)
            _require(value.get('status') == 'passed' and value.get('permit_held') is True
                     and type(value.get('registries')) is list and len(value['registries']) == 7,
                     'Saved producer lacks its seven-registry admission record')
        return state, execution, report

    def linked(self, execution, run, path):
        matches = [b for b in execution['source_bindings'].values() if b.get('path') == str(path)]
        _require(len(matches) == 1, 'Saved parent report lacks an exact execution binding')
        return self.read(run, path, matches[0].get('expected_sha256'))


def _descriptor(project, origin):
    run = _run(project, origin); m = _Metadata()
    state, execution, report = m.owner(run, 'inspection-shared-merge-gx-report.json')
    export = report['export']; crop = m.read(run, export['own_crop_receipt'], export['own_crop_receipt_sha256'])
    _require(crop.get('policy') == 'compressed-native-merges-inferred-common-crop-export-v1'
             and crop.get('status') == 'completed_with_qualifications' and crop.get('accepted_mosaic') is False
             and crop.get('array_crop') == export.get('array_crop'), 'Unsupported or incomplete own-crop record')
    domain = report['independent_crop_domain']; rect = export['array_crop']
    _require(type(rect) is list and len(rect) == 4 and all(type(n) is int and n >= (1 if i > 1 else 0) for i,n in enumerate(rect))
             and domain.get('full_resolution_union_valid') is True and domain.get('array_crop') == rect
             and domain.get('verified_pixels') == rect[2]*rect[3], 'Independent final crop-domain verification is incomplete')
    roles = {}
    for role, shape in [('RGB', [3,rect[3],rect[2]]), ('L', [rect[3],rect[2]])]:
        item = crop['outputs'][role]; saved = export[role]
        _require(all(saved.get(k) == item.get(k) for k in item), 'Report/export role differs from the own-crop receipt')
        seal = item['serialization_seal']; path = _owned(run, item['path']); digest = _sha(item['sha256'])
        _require(item.get('shape') == shape and item.get('image_hdu_index') == 1
                 and item.get('signal_linearity') == 'linear' and item.get('accepted_mosaic') is False
                 and item.get('geometry_accepted') is False and item.get('AFQUAL') == 'NOT_ACCEPTED'
                 and seal.get('path') == str(path) and seal.get('sha256') == digest
                 and type(seal.get('bytes')) is int and seal['bytes'] > 0, 'Unsupported recorded RGB/L role or representation')
        _require(path.name.endswith(('.fit.fz','.fits.fz','.fts.fz')), 'Expected explicit known-q0 result')
        roles[role] = dict(path=str(path), sha256=digest, shape=shape, bytes=seal['bytes'], image_hdu_index=1,
                           qualifications=deepcopy(item['qualifications']))
    shift_path = Path(report['recipe']['geometry_report']); shift_run = _run(project, shift_path.parent.name)
    _require(shift_path == shift_run/'shared-shift-apply-report.json', 'Unsupported shared-application report role')
    m.linked(execution, shift_run, shift_path)
    _, shift_exec, shift = m.owner(shift_run, 'shared-shift-apply-report.json')
    application = m.read(shift_run, shift['application']['receipt'], shift['application']['receipt_sha256'])
    _require(application.get('policy') == 'shared-panel-native-shift-current-q0-v1'
             and application.get('status') == 'completed_pending_independent_geometry'
             and application.get('outputs') == shift.get('outputs') == shift['application'].get('outputs')
             and application.get('array_correction') == shift['recipe'].get('array_correction'), 'Shared application binding differs')
    _require(set(shift['outputs']) == KEYS and type(shift.get('qa')) is dict, 'Shared output/QA membership incomplete')
    _require(crop['canvas_shape'] == shift['grid']['shape'] == report['recipe']['canvas_shape'],
             'Final crop and shared canvas differ')
    _require(domain.get('mask_sha256') == {f'panel{i}_L':shift['outputs'][f'panel{i}_L']['mask_sha256'] for i in (1,2)}
             and all(shift['outputs'][f'panel{i}_{b}']['mask_sha256'] == shift['outputs'][f'panel{i}_L']['mask_sha256']
                     for i in (1,2) for b in 'RGB'), 'Final union is not bound to common per-panel domains')
    for band in 'LRGB':
        wanted = [shift['outputs'][f'panel{i}_{band}'] for i in (1,2)]
        _require(report['recipe']['sources'][band] == [{k:r[k] for k in ('path','sha256','kind','mask_path','mask_sha256')} for r in wanted],
                 'Merge source SCI/domain differs from shared application')
        merge = report['merges'][band]; receipt = m.read(run, merge['receipt'], merge['receipt_sha256'])
        _require(receipt.get('policy') == 'siril144-independent-domain-trim-q0-overlap-v1'
                 and receipt.get('status') == 'completed_with_qualifications'
                 and receipt['output']['sha256'] == merge['output_sha256'] == crop['sources'][band]['sha256']
                 and receipt['output']['path'] == merge['output'] == crop['sources'][band]['path']
                 and receipt.get('mapping') == merge.get('mapping'), 'Incomplete or edited merge/crop binding')
        _require(len(receipt['sources']) == 2 and all(a.get('unchanged') is True for a in receipt['after_audits']), 'Merge source audit failed')
        for actual, expected in zip(receipt['sources'], wanted):
            _require(actual['before']['path'] == expected['path'] and actual['before']['sha256'] == expected['sha256']
                     and actual['mask_before']['path'] == expected['mask_path'] and actual['mask_before']['sha256'] == expected['mask_sha256'],
                     'Merge receipt is not bound to the selected SCI/domain pair')
    for role, bands in [('RGB', 'RGB'), ('L', 'L')]:
        item = crop['outputs'][role]
        _require(item.get('source_sha256') == {b:report['merges'][b]['output_sha256'] for b in bands}
                 and item['own_crop']['output_sha256'] == item['sha256']
                 and item['own_crop']['array_crop'] == rect, 'Final role is not bound to the selected merge/crop')
    _require(len(crop.get('source_after', [])) == 4 and all(v.get('unchanged') is True for v in crop['source_after']),
             'Own-crop source audit is incomplete')
    basis_path = Path(shift['recipe']['geometry_report']); basis_run = _run(project, basis_path.parent.name)
    fit_path = Path(shift['recipe']['fit_report']); fit_run = _run(project, fit_path.parent.name)
    _require(basis_path == basis_run/'shared-panel-report.json' and fit_path == fit_run/'shared-L-shift-fit-report.json',
             'Unsupported native/fit report roles')
    m.linked(shift_exec, basis_run, basis_path); m.linked(shift_exec, fit_run, fit_path)
    _, _, basis = m.owner(basis_run, 'shared-panel-report.json')
    _, _, fit = m.owner(fit_run, 'shared-L-shift-fit-report.json')
    fit_receipt = m.read(fit_run, fit['fit']['receipt'], fit['fit']['receipt_sha256'])
    _require(fit['recipe']['geometry_report'] == str(basis_path)
             and fit['fit']['array_correction'] == application['array_correction']
             and fit_receipt.get('policy') == 'native-siril144-L-only-shift-fit-v1'
             and fit_receipt.get('status') == 'completed_pending_independent_geometry'
             and fit_receipt.get('array_correction') == application['array_correction']
             and application['sources'] == basis['outputs'], 'Fit/native shared geometry lineage differs')
    native = m.read(basis_run, 'shared_geometry/native-receipt.json')
    _require(native.get('policy') == 'two-fresh-L-solves-shared-panel-astrometry-native-warp-v1'
             and native.get('ok') is True and native.get('executed_native_L_solves') == 2
             and native.get('inputs') == basis['recipe']['items']
             and {r.get('key') for r in native['inputs']} == KEYS
             and len(native.get('outputs', [])) == 8 and all(v.get('ok') is True for v in native['outputs']),
             'Saved result is not the complete two-fresh-L native family')
    native_by_key = {r['key']:r for r in native['outputs']}
    _require(set(native_by_key) == KEYS and basis['grid']['shape'] == shift['grid']['shape'], 'Native output membership/grid differs')
    for item in native['inputs']:
        row = native_by_key[item['key']]; output = basis['outputs'][item['key']]
        _require(row['source'] == item['path'] and row['source_sha256_declared'] == item['sha256']
                 and row['science_path'] == output['path'] and row['domain_path'] == output['mask_path'],
                 'Saved native original/output role differs')
    for role in roles.values(): _sha(role['sha256'])
    qualifications = []
    def qualify(values):
        for value in values:
            q = deepcopy(value) if type(value) is dict else dict(message=value)
            _require(type(q.get('message')) is str and bool(q['message'].strip()), 'Malformed historical qualification')
            if canonical(q) not in {canonical(v) for v in qualifications}: qualifications.append(q)
    for source in (native, application, crop): qualify(source.get('qualifications', []))
    for role in roles.values(): qualify(role['qualifications'])
    qualify(['Inspection copy, not an accepted mosaic: all recorded geometry failures and upstream qualifications remain.',
             'This task copies two completed linear outputs only. No new native solve, projection, merge, DBE, SPCC or interpolation is performed.',
             'Eight original inputs and vendor/solver provenance are historical recorded evidence, not fresh source audits in this task.'])
    descriptor = dict(policy=POLICY, origin_job_id=origin, roles=roles, crop=deepcopy(rect),
        independent_crop_domain=deepcopy(domain), historical_originals=deepcopy(native['inputs']),
        historical_native=dict(policy=native['policy'], solves=deepcopy(native['solves']), source_manifest=deepcopy(native['source_manifest']),
                               qualifications=deepcopy(native.get('qualifications', []))),
        historical_geometry=dict(initial=deepcopy(basis['qa']), shared=deepcopy(shift['qa']),
                                 inherited_left=deepcopy(shift.get('reused_P1_left_qa', {}))),
        historical_producer_recipe=deepcopy(report['recipe']), historical_downstream=deepcopy(report.get('graxpert', {})),
        purpose='inspection', accepted_mosaic=False,
        fresh_audit_scope='Two retained final SCI files and listed canonical JSON metadata only; original8 and tools remain historical')
    return state, descriptor, m.bindings, qualifications


def list_retained_shared_results(project, job_ids):
    """No global run scan, SCI open or image-header read."""
    _require(type(job_ids) is list and len(job_ids) <= 512
             and all(type(v) is str and RUN.fullmatch(v) for v in job_ids), 'Provide bounded canonical saved run IDs')
    choices = []
    for ident in dict.fromkeys(job_ids):
        try:
            run = _run(project, ident)
            if not (run/'inspection-shared-merge-gx-report.json').is_file(): continue
            state, descriptor, _, _ = _descriptor(project, ident)
            choices.append(dict(id=ident, origin_job_id=ident, name=state.get('name') or ident, stage='merged_linear', purpose='inspection',
                accepted_mosaic=False, shapes={k:v['shape'] for k,v in descriptor['roles'].items()},
                saved_bytes=sum(v['bytes'] for v in descriptor['roles'].values())))
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            continue
    return choices


def prepare_retained_shared_result(request, project):
    req = normalize_request(request)
    state, descriptor, metadata, quals = _descriptor(project, req['origin_job_id'])
    bindings = {'metadata_'+str(i):v for i,v in enumerate(metadata.values())}
    for role, item in descriptor['roles'].items():
        stamp = _stamp(item['path'])
        _require(stamp['bytes'] == item['bytes'], 'Retained result size changed since serialization')
        bindings[role] = dict(path=item['path'], expected_sha256=item['sha256'], **stamp)
    intent = dict(signal_linearity='linear', separate_l_rgb=True, purpose='inspection', accepted_mosaic=False)
    config = dict(name=(state.get('name') or req['origin_job_id'])+' · saved linear outputs', job_kind='mosaic', mode='LRGB',
        options={}, mosaic_parents=[], mosaic_request=req, retained_shared_policy=POLICY, retained_shared_result=descriptor,
        source_bindings=bindings, scientific_qualifications=quals, output_signal_linearity='linear',
        channels=[dict(name=role, lights=[v['path']], input_stage='integrated', input_state=dict(
            signal_linearity='linear', channel_layout='RGB' if role=='RGB' else 'mono')) for role,v in descriptor['roles'].items()],
        public_recipe=dict(workflow='linear', method=METHOD, origin_job_id=req['origin_job_id'], stage='merged_linear',
            purpose='inspection', accepted_mosaic=False, composition=dict(mode='LRGB'), output_intent=intent))
    config['recipe_hash'] = review_digest(config)
    evidence = dict(records={v['path']:deepcopy(v) for v in bindings.values()}, panels=[], qualifications=deepcopy(quals),
        steps=['Verify retained RGB/L and saved evidence', 'Copy RGB and independent L into this new task',
               'Measure and publish known-q0 files with inherited inspection flags'], output_intent=intent,
        source_evidence=deepcopy(descriptor))
    return config, evidence


def hints_for_array_crop(frame, array_rect=None):
    """Initial hints only; array top origin differs from the recorded FITS grid."""
    from astropy.wcs import WCS
    h, w = frame['canvas_shape']; x, y, width, height = frame['export_crop']
    rect = [0, 0, width, height] if array_rect is None else array_rect
    _require(type(rect) is list and len(rect) == 4 and all(type(v) is int and v >= (0 if i < 2 else 1)
             for i,v in enumerate(rect)) and rect[0]+rect[2] <= width and rect[1]+rect[3] <= height,
             'Solve hint crop lies outside the retained source')
    cx = x + rect[0] + (rect[2]-1)/2
    cy = y + rect[1] + (rect[3]-1)/2
    wc = WCS(frame['wcs_header'], naxis=2)
    center = wc.all_pix2world([[cx, h-1-cy]], 0)[0]
    matrix = wc.pixel_scale_matrix
    scale = abs(float(matrix[0,0]*matrix[1,1]-matrix[0,1]*matrix[1,0]))**.5
    _require(math.isfinite(scale) and scale > 0, 'Historical solve scale is singular or nonfinite')
    pixel = frame['pixel_um']
    values = dict(ra_deg=float(center[0]) % 360, dec_deg=float(center[1]),
                  focal_mm=pixel/scale*.18/math.pi, pixel_um=pixel)
    for key, bounds in {'ra_deg':(0,360), 'dec_deg':(-90,90), 'focal_mm':(1,30000), 'pixel_um':(.1,100)}.items():
        _require(type(values[key]) in (int,float) and math.isfinite(values[key]) and bounds[0] <= values[key] <= bounds[1],
                 'Historical '+key+' cannot supply a supported initial solve hint')
    return values


def retained_solver_hint_basis(project, source_ref, canonical_state, canonical_product):
    """Consume only the retained parent's already-bound metadata, never SCI."""
    state, product = canonical_state, canonical_product
    if 'retained_shared_origin' not in product:
        return None
    origin = product['retained_shared_origin']
    run = _run(project, source_ref['job_id']); m = _Metadata()
    execution = m.read(run, 'execution.json')
    _require(state.get('id') == run.name and state.get('status') in ('completed','completed_with_warnings')
             and state.get('error') is None and product.get('relative') == source_ref['relative']
             and product.get('validation_status') == 'technical_valid'
             and product.get('source_integrity') == 'all selected original source hashes unchanged'
             and product.get('signal_linearity') == 'linear' and product.get('channel_layout') == 'RGB'
             and product.get('purpose') == 'quality_review_copy' and product.get('accepted_mosaic') is False
             and product.get('geometry_acceptance') == 'not_accepted', 'Retained RGB lacks canonical completed inspection publication')
    _require(execution.get('retained_shared_policy') == POLICY and execution.get('mosaic_request',{}).get('method') == METHOD
             and execution.get('recipe_hash') == state.get('recipe_hash') == review_digest(execution)
             and execution.get('public_recipe') == state.get('public_recipe'), 'Retained parent review or recipe changed')
    descriptor = execution['retained_shared_result']; role = descriptor['roles']['RGB']
    _require(type(origin) is dict and origin == dict(job_id=descriptor['origin_job_id'],role='RGB',sha256=role['sha256'])
             and product.get('sha256') == role['sha256'] and product.get('stats',{}).get('shape') == role['shape']
             and product.get('inspection_origin') == dict(job_id=descriptor['origin_job_id'],stage='merged_linear')
             and descriptor.get('purpose') == 'inspection' and descriptor.get('accepted_mosaic') is False,
             'Selected RGB differs from the retained parent origin')
    origin_run = _run(project, descriptor['origin_job_id'])

    def bound(owner, path):
        # linked() compares bytes against the OLD expected hash from execution.
        return m.linked(execution, owner, _owned(owner,path))

    report = bound(origin_run, 'inspection-shared-merge-gx-report.json')
    crop = bound(origin_run, report['export']['own_crop_receipt'])
    rect = crop.get('array_crop'); shape = crop.get('canvas_shape')
    _require(crop.get('policy') == 'compressed-native-merges-inferred-common-crop-export-v1'
             and crop.get('status') == 'completed_with_qualifications' and crop.get('accepted_mosaic') is False
             and crop['outputs']['RGB']['sha256'] == role['sha256'] and crop['outputs']['RGB']['path'] == role['path']
             and crop['outputs']['RGB']['shape'] == role['shape'] and rect == descriptor['crop'] == report['export']['array_crop']
             and type(rect) is list and len(rect) == 4 and all(type(v) is int and v >= (0 if i < 2 else 1) for i,v in enumerate(rect))
             and type(shape) is list and len(shape) == 2 and all(type(v) is int and v > 0 for v in shape)
             and rect[0]+rect[2] <= shape[1] and rect[1]+rect[3] <= shape[0]
             and role['shape'] == [3,rect[3],rect[2]], 'Retained RGB crop/grid roles disagree')
    shift_path = Path(report['recipe']['geometry_report']); shift_run = _run(project, shift_path.parent.name)
    _require(shift_path == shift_run/'shared-shift-apply-report.json', 'Unsupported retained shared grid role')
    shift = bound(shift_run,shift_path)
    basis_path = Path(shift['recipe']['geometry_report']); basis_run = _run(project,basis_path.parent.name)
    _require(basis_path == basis_run/'shared-panel-report.json', 'Unsupported retained native grid role')
    basis = bound(basis_run,basis_path); native = bound(basis_run,'shared_geometry/native-receipt.json')
    _require(report.get('ok') is True and shift.get('ok') is True and basis.get('ok') is True
             and shape == shift['grid']['shape'] == basis['grid']['shape']
             and shift['grid']['wcs_header'] == basis['grid']['wcs_header']
             and native.get('policy') == 'two-fresh-L-solves-shared-panel-astrometry-native-warp-v1'
             and native.get('ok') is True and native.get('executed_native_L_solves') == 2
             and native['inputs'] == descriptor['historical_originals'] == basis['recipe']['items']
             and native['solves'] == descriptor['historical_native']['solves'], 'Historical native solve/grid basis changed')
    solves = native['solves']
    _require(type(solves) is list and len(solves) == 2 and {v.get('panel') for v in solves} == {'panel1','panel2'},
             'Retained initial hints require the supported two-panel solve family')
    pixels = [v.get('hint',{}).get('xpixsz_um') for v in solves]
    _require(all(type(v) in (int,float) and math.isfinite(v) and .1 <= v <= 100 for v in pixels)
             and math.isclose(pixels[0],pixels[1],rel_tol=1e-12,abs_tol=0),
             'Recorded pixel sizes are missing or conflicting; enter explicit manual solve hints')
    header = basis['grid']['wcs_header']
    _require(header.get('CTYPE1') == 'RA---TAN' and header.get('CTYPE2') == 'DEC--TAN'
             and header.get('RADESYS') == 'ICRS' and header.get('CUNIT1') == header.get('CUNIT2') == 'deg',
             'Retained solve hints require the recorded TAN/ICRS degree grid')
    frame = dict(policy='retained-grid-initial-hints-v1', canvas_shape=shape, export_crop=rect,
                 wcs_header=deepcopy(header), pixel_um=float(pixels[0]),
                 coordinates='Retained array top origin; original shared FITS grid uses H-1-y')
    qualification = 'Initial solve hints come from the bound historical shared grid; they are not newly verified astrometry or verified physical optics. Effective focal length is derived from its scale and recorded pixel-size hint. Fresh solve is required; all upstream calibration, response and geometry qualifications remain.'
    return dict(frame=frame, values=hints_for_array_crop(frame),
        bindings={'retained_hint_'+str(i):v for i,v in enumerate(m.bindings.values())},
        evidence=dict(parent_job_id=run.name, source=deepcopy(source_ref), origin=deepcopy(origin),
                      metadata_hashes={p:b['expected_sha256'] for p,b in m.bindings.items()}),
        qualifications=[dict(message=qualification)])


def run_retained_shared_result(job):
    from provenance import atomic_json, utc_now
    from resources import require_disk, retained_native_admission
    from owned_identity_copy import copy_owned_identity
    descriptor = job.config['retained_shared_result']
    _require(job.config.get('retained_shared_policy') == POLICY and descriptor.get('policy') == POLICY
             and job.config.get('recipe_hash') == review_digest(job.config), 'Retained result review is stale')
    root = job.dir/'retained_shared_result'; root.mkdir(exist_ok=False)
    (job.dir/'products').mkdir(exist_ok=False)
    report = dict(policy=POLICY, started=utc_now(), status='running', origin=deepcopy(descriptor),
        purpose='inspection', accepted_mosaic=False, new_native_calls=0, new_merge_calls=0,
        new_GX_calls=0, new_interpolation_passes=0, copies={}, outputs={}, qualifications=deepcopy(job.config['scientific_qualifications']))
    candidates = []; failure = None; verified = False
    started_wall = time.monotonic(); report['publication_timings'] = {}
    try:
        for q in job.config['scientific_qualifications']:
            if q['message'] not in job.quality_warnings: job.quality_warnings.append(q['message'])
        job.geometry_qa.extend(deepcopy(list(descriptor['historical_geometry']['shared'].values())))
        sizes = [_stamp(v['path'])['bytes'] for v in descriptor['roles'].values()]
        _require(sizes == [v['bytes'] for v in descriptor['roles'].values()], 'Retained source sizes changed')
        report['capacity'] = require_disk(sum(sizes)+256*1024**2, path=job.dir, reserve_bytes=RESERVE)
        for role, source in descriptor['roles'].items():
            job.check_cancel(); job.log('Copying saved linear '+role+' with inspection qualifications', 'Saved results')
            dest = job.dir/'products'/(role+'_retained_linear_review.fit.fz')
            report['copies'][role] = copy_owned_identity(job, Path(source['path']), dest, source['sha256'])
            publish_started = time.monotonic()
            p = job.add_product(dest, role+' linear · retained inspection copy', stage='retained_linear',
                                image_hdu=1, signal_linearity='linear', publish=False)
            report['publication_timings'][role] = dict(wall_seconds=time.monotonic()-publish_started, scope='Existing full integrity, preview, SHA and QA-tile publication; excludes identity copy')
            _require(p['sha256'] == source['sha256'] and p['stats']['shape'] == source['shape'], 'Published copy differs from its retained role')
            p.update(purpose='quality_review_copy', accepted_mosaic=False, geometry_acceptance='not_accepted',
                inspection_origin=dict(job_id=descriptor['origin_job_id'], stage='merged_linear'),
                retained_shared_origin=dict(job_id=descriptor['origin_job_id'], role=role, sha256=source['sha256']),
                fresh_source_scope=descriptor['fresh_audit_scope'],
                processing_stage='composed' if role=='RGB' else 'integrated', channel_layout='RGB' if role=='RGB' else 'mono')
            candidates.append(p); report['outputs'][role] = dict(relative=p['relative'], sha256=p['sha256'], image_hdu_index=1)
        audit_started = time.monotonic()
        job.verify_sources(); verified = True; job.check_cancel()
        report['final_source_audit_seconds'] = time.monotonic()-audit_started
        retained_native_admission(root/'admission-after.json', project=job.dir.parent.parent)
        job.check_cancel()
        for p in candidates: p['source_integrity'] = 'all selected original source hashes unchanged'
        report.update(status='publication_ready', sources_unchanged=True,
            fresh_source_scope=descriptor['fresh_audit_scope'])
    except BaseException as exc:
        failure = exc; report.update(status='failed', error=str(exc), error_type=type(exc).__name__)
    finally:
        if not verified:
            try: job.verify_sources(cancellable=False); report['sources_unchanged'] = True
            except BaseException as exc:
                report['source_after_error'] = str(exc)
                if failure is None: failure = exc; report.update(status='failed', error=str(exc))
                else: failure.add_note('Retained result final audit also failed: '+str(exc))
        report['finished'] = utc_now()
        report['wall_seconds'] = time.monotonic()-started_wall
        report['timing_scope'] = 'Retained publication body only; excludes ordinary Job initial audit, queue and final state write'
        if failure is not None: report['error_notes'] = list(getattr(failure, '__notes__', []))
        try:
            path = root/'report.json'; atomic_json(path, report, immutable=True)
            job.mosaic_report = dict(relative=str(path.relative_to(job.dir)), sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        except BaseException as exc:
            if failure is None: failure = exc
            else: failure.add_note('Retained result report retention also failed: '+str(exc))
    if failure is not None: raise failure
    with job.state_lock:
        job.check_cancel(); previous = list(job.products); job.products.extend(candidates)
        try:
            job.status = 'completed_with_warnings'
            job.log('Saved linear RGB and independent L published; inherited quality failures remain', 'Completed')
        except BaseException:
            job.products[:] = previous
            raise
    return report
