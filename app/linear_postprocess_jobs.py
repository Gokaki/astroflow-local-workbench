"""Isolated typed saved-linear-RGB task; no import-time I/O or native work.

HTTP owns durable request UUID/review-token dispatch. The normal Job owns the
heavy permit, all-registry admission, source auditing, cancellation and drain.
Root provides linear_rgb_input and the compact GX owned-crop receipt variant.
"""
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import math
import re

LINEAR_POSTPROCESS_READY = True
LINEAR_MONO_POSTPROCESS_READY = True
POLICY = 'saved-linear-rgb-postprocess-v1'
VERSION = 'linear-rgb-v1'
MONO_VERSION = 'linear-mono-v1'
MONO_POLICY = 'saved-linear-mono-postprocess-v1'
STF = 'AutoSTFHistogramTransformation'
ALLOWED_FINISHING = (STF, 'SCNR')
RESERVE = 6 * 1024**3


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def _object(value, keys, label):
    if not isinstance(value, dict) or set(value) - set(keys):
        raise ValueError(label + ' contains unsupported fields')
    return deepcopy(value)


def _number(value, low, high, label, integer=False):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(label + ' is outside its supported finite range')
    if integer and int(value) != value:
        raise ValueError(label + ' must be an integer')
    return int(value) if integer else float(value)


def _boolean(value, label):
    if type(value) is not bool:
        raise ValueError(label + ' must be true or false')
    return value


def _text(value, label, maximum=3000, empty=False):
    if not isinstance(value, str) or '\x00' in value or len(value) > maximum or (not empty and not value.strip()):
        raise ValueError(label + ' must be bounded text')
    return value.strip()


def normalize_request(value):
    """Deterministic customer wire; no source, capability or process inspection."""
    from pixinsight_adapter import normalize_parameters
    v = _object(value, ('version', 'source', 'crop', 'background', 'spcc', 'finishing',
                        'resources', 'finishing_range_policy'), 'Linear postprocessing')
    if v.get('version') not in (VERSION, MONO_VERSION):
        raise ValueError('Choose a supported saved-linear RGB or monochrome task version')
    source = _object(v.get('source'), ('kind', 'job_id', 'relative'), 'Source')
    if set(source) != {'kind', 'job_id', 'relative'} or source['kind'] != 'product':
        raise ValueError('Select one saved published product')
    if not isinstance(source['job_id'], str) or re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{6}', source['job_id']) is None:
        raise ValueError('Select a canonical saved run')
    rel = _text(source['relative'], 'Published relative path', 4096)
    if Path(rel).is_absolute() or '..' in Path(rel).parts or '\\' in rel:
        raise ValueError('Select a run-relative published product')
    source['relative'] = rel
    crop = _object(v.get('crop', {}), ('array_rect', 'margin_px', 'minimum_retained_fraction'), 'Crop')
    rect = crop.get('array_rect')
    if rect is not None:
        if not isinstance(rect, list) or len(rect) != 4:
            raise ValueError('Crop rectangle needs x, y, width and height')
        rect = [_number(n, 0 if i < 2 else 1, 10**7, 'Crop coordinate', True) for i, n in enumerate(rect)]
    margin = _number(crop.get('margin_px', 0), 0, 4096, 'Crop margin', True)
    if rect is not None and margin:
        raise ValueError('Choose either an explicit rectangle or automatic crop margin')
    crop = dict(array_rect=rect, margin_px=margin, minimum_retained_fraction=_number(
        crop.get('minimum_retained_fraction', .5), .01, 1, 'Minimum retained fraction'))
    bg = _object(v.get('background', {}), ('enabled', 'backend', 'model', 'smoothing', 'provider'), 'Background')
    bg = dict(enabled=_boolean(bg.get('enabled', False), 'Background enabled'),
              backend=bg.get('backend', 'graxpert'), model=bg.get('model', '1.0.1'),
              smoothing=_number(bg.get('smoothing', .9), 0, 1, 'Background smoothing'),
              provider=bg.get('provider', 'cpu'))
    if bg['backend'] != 'graxpert' or bg['provider'] != 'cpu' or not isinstance(bg['model'], str) or re.fullmatch(r'\d+\.\d+\.\d+', bg['model']) is None:
        raise ValueError('Choose the supported compact GraXpert CPU background model')
    sp = _object(v.get('spcc', {}), ('enabled', 'backend', 'response_basis', 'response_evidence', 'sensor',
        'white_reference', 'responses', 'coordinates', 'catalog_policy', 'limit_magnitude', 'timeout_seconds'), 'SPCC')
    responses = _object(sp.get('responses', {}), ('red_filter', 'green_filter', 'blue_filter'), 'RGB responses')
    responses = {k: (None if responses.get(k) is None else _text(responses[k], k, 300))
                 for k in ('red_filter', 'green_filter', 'blue_filter')}
    coords = sp.get('coordinates')
    if coords is not None:
        coords = _object(coords, ('ra_deg', 'dec_deg', 'focal_mm', 'pixel_um'), 'Solve coordinates')
        if set(coords) != {'ra_deg', 'dec_deg', 'focal_mm', 'pixel_um'}:
            raise ValueError('Provide all four source-specific solve hints')
        coords = {k: _number(coords[k], *bounds, k) for k, bounds in {
            'ra_deg': (0, 360), 'dec_deg': (-90, 90), 'focal_mm': (1, 30000), 'pixel_um': (.1, 100)}.items()}
    sp = dict(enabled=_boolean(sp.get('enabled', False), 'SPCC enabled'), backend=sp.get('backend', 'siril'),
        response_basis=sp.get('response_basis', 'unrecorded'),
        response_evidence=_text(sp.get('response_evidence', ''), 'Response evidence', empty=True),
        sensor=None if sp.get('sensor') is None else _text(sp['sensor'], 'Sensor response', 300),
        white_reference=_text(sp.get('white_reference', 'Average Spiral Galaxy'), 'White reference', 300),
        responses=responses, coordinates=coords, catalog_policy=sp.get('catalog_policy', 'verified_local'),
        limit_magnitude=None if sp.get('limit_magnitude') is None else _number(sp['limit_magnitude'], 3, 20, 'Magnitude limit'),
        timeout_seconds=_number(sp.get('timeout_seconds', 900), 30, 7200, 'SPCC timeout', True))
    if sp['backend'] != 'siril' or sp['response_basis'] not in ('unrecorded', 'documented', 'assumed') or sp['catalog_policy'] not in ('verified_local',):
        raise ValueError('Choose supported SPCC response evidence, backend and catalogue policy')
    if v['version'] == MONO_VERSION and sp['enabled']:
        raise ValueError('SPCC requires three broadband color channels; a monochrome source cannot use color calibration')
    if sp['enabled'] and (sp['response_basis'] == 'unrecorded' or not sp['response_evidence'] or not sp['sensor'] or any(not p for p in responses.values())):
        raise ValueError('SPCC requires the selected sensor and three filter responses plus documented or explicitly assumed evidence')
    ops = v.get('finishing', [])
    if not isinstance(ops, list) or len(ops) > 8:
        raise ValueError('Choose at most eight explicit finishing steps')
    finishing, ids, predicted = [], set(), 'linear'
    for raw in ops:
        op = _object(raw, ('id', 'process', 'enabled', 'target', 'parameters'), 'Finishing step')
        ident = _text(op.get('id'), 'Operation identity', 200)
        process = op.get('process')
        if ident in ids or process not in ALLOWED_FINISHING or op.get('target', 'main') != 'main':
            raise ValueError('Use unique operation IDs and supported main-RGB AutoSTF/SCNR steps')
        ids.add(ident)
        enabled = _boolean(op.get('enabled', True), 'Operation enabled')
        if v['version'] == MONO_VERSION and enabled and process == 'SCNR':
            raise ValueError('SCNR requires RGB color channels; choose AutoSTF or leave the monochrome endpoint linear')
        params = op.get('parameters', {})
        if not isinstance(params, dict):
            raise ValueError('Finishing parameters must be an object')
        if enabled and process == STF and predicted != 'linear':
            raise ValueError('AutoSTF needs a linear input; move or remove the duplicate stretch')
        finishing.append(dict(id=ident, process=process, enabled=enabled, target='main',
                              parameters=normalize_parameters(process, params)))
        if enabled and process == STF:
            predicted = 'nonlinear'
    resources = _object(v.get('resources', {}), ('siril_memory_ratio',), 'Resources')
    out = dict(version=v['version'], source=source, crop=crop, background=bg, spcc=sp, finishing=finishing,
               resources=dict(siril_memory_ratio=_number(resources.get('siril_memory_ratio', .5), .1, .9, 'Siril memory ratio')))
    if 'finishing_range_policy' in v:
        if v['finishing_range_policy'] != {'mode': 'reversible_power2', 'version': 'f32-v1'}:
            raise ValueError('Range policy must be absent/strict or the explicit reversible Float32 policy')
        out['finishing_range_policy'] = deepcopy(v['finishing_range_policy'])
    return out


def request_digest(request):
    return hashlib.sha256(canonical(normalize_request(request)).encode()).hexdigest()


def review_digest(config):
    return hashlib.sha256(canonical(dict(policy=config.get('linear_postprocess_policy', POLICY), request=config['linear_postprocess_request'],
        bindings=config['source_bindings'], artifact=config['linear_postprocess_artifact'],
        lineage=config['linear_postprocess_lineage'], hints=config['linear_postprocess_hints'])).encode()).hexdigest()


def _record(path, limit=8 * 1024**2):
    raw = Path(path).read_bytes()
    if len(raw) > limit:
        raise ValueError('Saved source record exceeds its bounded size')
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError('Saved source record is unreadable')
    return value, hashlib.sha256(raw).hexdigest()


def _stamp(path):
    s = Path(path).stat()
    return dict(device=s.st_dev, inode=s.st_ino, bytes=s.st_size, mtime_ns=s.st_mtime_ns, ctime_ns=s.st_ctime_ns)


def _continuable_run(state):
    # A later external/native failure does not invalidate an audited earlier artifact.
    return state.get('status') in ('completed', 'completed_with_warnings') or (
        state.get('status') == 'failed' and state.get('job_kind') == 'linear_postprocess')


def _qualifications(state, product):
    from product_library import parent_qualifications
    out = []
    for raw in list(parent_qualifications(state)) + list(product.get('scientific_qualifications', [])):
        q = deepcopy(raw) if isinstance(raw, dict) else dict(message=str(raw))
        if not isinstance(q.get('message'), str) or not q['message'].strip():
            raise ValueError('Canonical parent qualification is malformed')
        if canonical(q) not in {canonical(v) for v in out}:
            out.append(q)
    return out


def _saved_product_ancestors(project, state, source_ref, *, monochrome=False):
    """Follow only existing typed saved_run_product input proofs, metadata only."""
    from recovery import parent_run
    root = Path(project)/'runs'; active = set(); seen = set(); evidence = []; bindings = {}

    def walk(current, key, depth):
        if key in active:
            raise ValueError('Saved product provenance contains a cycle')
        if key in seen: return
        if depth > 8 or len(seen) >= 16:
            raise ValueError('Saved product provenance exceeds this bounded continuation depth/count')
        seen.add(key); active.add(key)
        recipe = current.get('public_recipe') or {}
        if not isinstance(recipe, dict):
            raise ValueError('Saved source recipe is malformed')
        if not monochrome and recipe.get('composition', {}).get('mode') in ('HOO', 'SHO'):
            raise ValueError('A canonical saved-product ancestor is an HOO/SHO line map; broadband SPCC is not applicable')
        inputs = recipe.get('inputs', [])
        if not isinstance(inputs, list) or len(inputs) > 8:
            raise ValueError('Saved input provenance is outside the bounded product contract')
        for item in inputs:
            if not isinstance(item, dict) or not isinstance(item.get('provenance', {}), dict):
                raise ValueError('Saved input provenance is malformed')
            provenance = item.get('provenance', {})
            if 'saved_run_product' not in provenance: continue
            proof = provenance['saved_run_product']
            if (not isinstance(proof, dict) or set(proof) != {'id', 'relative', 'sha256'}
                    or not isinstance(proof['id'], str) or re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{6}', proof['id']) is None
                    or not isinstance(proof['sha256'], str) or re.fullmatch('[0-9a-f]{64}', proof['sha256']) is None
                    or not isinstance(proof['relative'], str) or not proof['relative'] or '\x00' in proof['relative']
                    or '\\' in proof['relative'] or Path(proof['relative']).is_absolute() or '..' in Path(proof['relative']).parts):
                raise ValueError('Saved input product proof is malformed')
            ancestor_key = (proof['id'], proof['relative'])
            if ancestor_key in active:
                raise ValueError('Saved product provenance contains a cycle')
            folder = parent_run(root, proof['id']); status_path = folder/'status.json'
            if not status_path.resolve(strict=True).is_relative_to(folder):
                raise ValueError('Ancestor status escapes its canonical saved run')
            ancestor, status_sha = _record(status_path)
            if ancestor.get('id') != proof['id'] or not _continuable_run(ancestor):
                raise ValueError('A saved product ancestor lacks completed canonical publication')
            matches = [p for p in ancestor.get('products', []) if isinstance(p, dict) and p.get('relative') == proof['relative']]
            if (len(matches) != 1 or matches[0].get('sha256') != proof['sha256']
                    or matches[0].get('validation_status') != 'technical_valid'
                    or matches[0].get('source_integrity') != 'all selected original source hashes unchanged'
                    or not (folder/proof['relative']).resolve().is_relative_to(folder)):
                raise ValueError('Saved input proof differs from its canonical published product')
            if ancestor_key not in seen:
                evidence.append(dict(saved_run_product=deepcopy(proof), status_path=str(status_path), status_sha256=status_sha,
                    scope='Canonical saved membership and provenance only; ancestor pixels are not re-read or rehashed'))
                bindings['ancestor_status_'+str(len(evidence))] = dict(path=str(status_path), expected_sha256=status_sha, **_stamp(status_path))
            walk(ancestor, ancestor_key, depth+1)
        active.remove(key)

    walk(state, (source_ref['job_id'], source_ref['relative']), 0)
    return evidence, bindings


def _header_hints(header):
    """Only complete canonical WCS + physical pixel size; otherwise ask user."""
    try:
        from astropy.wcs import WCS
        if not all(k in header for k in ('CTYPE1', 'CTYPE2', 'CRVAL1', 'CRVAL2', 'CRPIX1', 'CRPIX2')):
            return None
        if not str(header['CTYPE1']).startswith('RA---') or not str(header['CTYPE2']).startswith('DEC--'):
            return None
        wc = WCS(header, naxis=2)
        center = wc.all_pix2world([[(header['NAXIS1']-1)/2, (header['NAXIS2']-1)/2]], 0)[0]
        matrix = wc.pixel_scale_matrix
        scale = abs(float(matrix[0, 0]*matrix[1, 1]-matrix[0, 1]*matrix[1, 0]))**.5
        pixel = header.get('XPIXSZ', header.get('PIXSIZE'))
        if type(pixel) not in (int, float) or not math.isfinite(pixel) or pixel <= 0 or not math.isfinite(scale) or scale <= 0:
            return None
        hints = dict(ra_deg=float(center[0]) % 360, dec_deg=float(center[1]),
                     focal_mm=float(pixel)/scale*.18/math.pi, pixel_um=float(pixel))
        for k, bounds in {'ra_deg':(0,360), 'dec_deg':(-90,90), 'focal_mm':(1,30000), 'pixel_um':(.1,100)}.items():
            _number(hints[k], *bounds, k)
        return hints
    except (ValueError, TypeError, KeyError, ArithmeticError):
        return None


def prepare_linear_postprocess(request, project):
    """Review canonical metadata only; Job performs the full source hash audit."""
    from recovery import parent_run
    from image_representation import image_representation
    from provenance import select_image_hdu
    from astropy.io import fits
    req = normalize_request(request)
    mono = req['version'] == MONO_VERSION
    if mono and not LINEAR_MONO_POSTPROCESS_READY:
        raise ValueError('Monochrome linear processing is not enabled yet')
    layout = 'mono' if mono else 'RGB'
    label = 'monochrome' if mono else 'RGB'
    project = Path(project).resolve(strict=True)
    ref = req['source']; run = parent_run(project/'runs', ref['job_id'])
    status_path = run/'status.json'; state, state_sha = _record(status_path)
    if state.get('id') != ref['job_id'] or not _continuable_run(state):
        raise ValueError('Choose a terminal scientific image with final source checks')
    products = [p for p in state.get('products', []) if isinstance(p, dict) and p.get('relative') == ref['relative']]
    if len(products) != 1:
        raise ValueError('Choose one exact published scientific image')
    product = products[0]; prior = state.get('public_recipe') or {}
    if product.get('artifact_role') == 'background_model' or 'background_model' in product.get('stages', []):
        raise ValueError('Select the corrected science image or baseline; a saved background model is not a science RGB input')
    if (product.get('validation_status') != 'technical_valid' or product.get('source_integrity') != 'all selected original source hashes unchanged'
            or re.fullmatch('[0-9a-f]{64}', str(product.get('sha256', ''))) is None):
        raise ValueError('The selected product lacks completed technical/source evidence')
    if (state.get('job_kind') == 'source_inspection' or product.get('operation_class') == 'representation_only'
            or product.get('processing_family') == 'rendered_rgb' or prior.get('processing_family') == 'rendered_rgb'
            or (not mono and prior.get('composition', {}).get('mode') in ('HOO', 'SHO'))):
        raise ValueError('Choose a scientific broadband linear RGB, not a rendered, line-map or source-inspection view')
    ancestors, ancestor_bindings = _saved_product_ancestors(project, state, ref, monochrome=mono)
    stats = product.get('stats', {}); shape = stats.get('shape')
    shape_ok = isinstance(shape, list) and (len(shape) == 2 if mono else len(shape) == 3 and shape[0] == 3)
    if (not shape_ok or any(type(n) is not int or n < 1 for n in shape)
            or stats.get('bitpix') != -32 or stats.get('nonfinite_count') != 0
            or stats.get('finite_count') != math.prod(shape) or product.get('signal_linearity') != 'linear'
            or product.get('channel_layout') not in (None, 'unknown', layout)):
        raise ValueError('Choose a fully finite Float32 '+label+' product with canonical linear state and matching layout')
    path = (run/ref['relative']).resolve(strict=True)
    if not path.is_relative_to(run) or not path.is_file():
        raise ValueError('The exact published source must remain inside its completed run')
    index = product.get('image_hdu_index', 0); representation = image_representation(path, index)
    with fits.open(path, mode='readonly', memmap=False, lazy_load_hdus=True) as hdus:
        hdu = select_image_hdu(hdus, index); header = hdu.header.copy(); current_shape = list(hdu.shape)
    if current_shape != shape or header.get('BITPIX') != -32 or header.get('BSCALE',1) != 1 or header.get('BZERO',0) != 0:
        raise ValueError('Current image header contradicts its published shape/storage')
    if mono and any(header.get(k) for k in ('BAYERPAT','BAYPAT','CFA')):
        raise ValueError('Select an extracted monochrome channel, not an undeveloped CFA sensor mosaic')
    af = header.get('AF_LIN')
    if header.get('AF_FAM') == 'rendered_rgb' or header.get('LINEAR') is False or af is not True:
        raise ValueError('Current scientific header contradicts the published linear state')
    rect = req['crop']['array_rect']
    if rect and (rect[0]+rect[2] > shape[-1] or rect[1]+rect[3] > shape[-2]):
        raise ValueError('The explicit crop lies outside the source array; valid-field verification also runs before copying')
    hints = req['spcc']['coordinates'] or _header_hints(header)
    hint_basis = None
    if req['spcc']['enabled'] and hints is None:
        from retained_shared_result import retained_solver_hint_basis, hints_for_array_crop
        hint_basis = retained_solver_hint_basis(project, ref, state, product)
        if hint_basis is not None:
            hints = hints_for_array_crop(hint_basis['frame'], rect)
    if req['spcc']['enabled'] and hints is None:
        raise ValueError('SPCC needs source-specific RA, Dec, focal length and pixel size; the source has no complete canonical hint set')
    response_path = project/'docs/spcc-responses.json'; response_sha = None
    if req['spcc']['enabled']:
        responses, response_sha = _record(response_path)
        for value, category in [(req['spcc']['sensor'],'monosensor'), (req['spcc']['white_reference'],'whiteref')] + [
                (req['spcc']['responses'][key], category) for key, category in (
                    ('red_filter','redfilter'), ('green_filter','greenfilter'), ('blue_filter','bluefilter'))]:
            if value not in responses.get(category, []):
                raise ValueError('Select a current exact '+category+' response')
    binding = dict(path=str(path), expected_sha256=product['sha256'], **_stamp(path))
    bindings = {'image': binding, 'parent_status': dict(path=str(status_path), expected_sha256=state_sha, **_stamp(status_path))}
    bindings.update(ancestor_bindings)
    if hint_basis is not None:
        bindings.update(hint_basis['bindings'])
    if response_sha:
        bindings['responses'] = dict(path=str(response_path), expected_sha256=response_sha, **_stamp(response_path))
    quals = _qualifications(state, product)
    if state.get('status') == 'failed':
        quals.append(dict(message='Continuing a technically checked linear artifact from a failed parent task. Its original-source comparison passed; the later failed stage is not completed or reused. Parent failure remains saved: '+str(state.get('error') or 'See parent run')[:400]))
    if hint_basis is not None:
        quals.extend(hint_basis['qualifications'])
    if req['spcc']['enabled'] and req['spcc']['response_basis'] == 'assumed':
        quals.append(dict(message='Assumed SPCC sensor/filter model, not validated physical acquisition responses. '+req['spcc']['response_evidence']))
    if req['background']['enabled']:
        quals.append(dict(message='Automatic background subtraction can remove real extended structure; inspect baseline, model and result.'))
    if req.get('finishing_range_policy'):
        quals.append(dict(message='Explicit reversible working-copy scaling does not preserve an identical AutoSTF rendition; fresh statistics/fixed white point change its mechanical result.'))
    lineage = {k:deepcopy(product.get(k, prior.get(k))) for k in
               ('accepted_mosaic','geometry_acceptance','purpose','inspection_origin','support_scope')}
    artifact = dict(source=deepcopy(ref), path=str(path), sha256=product['sha256'], **representation,
                    stats=deepcopy(stats), signal_linearity='linear', channel_layout=layout, bunit=header.get('BUNIT'),
                    saved_product_ancestors=ancestors)
    sp = req['spcc']; coords = hints or {}
    opts = dict(memory_ratio=req['resources']['siril_memory_ratio'], minimum_retained_fraction=req['crop']['minimum_retained_fraction'],
        ra=coords.get('ra_deg'), dec=coords.get('dec_deg'), focal=coords.get('focal_mm'), pixel_size=coords.get('pixel_um'),
        sensor=sp['sensor'], white_reference=sp['white_reference'], **sp['responses'], response_basis=sp['response_basis'],
        response_evidence=sp['response_evidence'], catalog_policy=sp['catalog_policy'], limit_magnitude=sp['limit_magnitude'], spcc_timeout=sp['timeout_seconds'])
    config = dict(name=(state.get('name') or 'Saved image')+' · linear '+label+' processing', mode='Mono' if mono else 'RGB', job_kind='linear_postprocess',
        options=opts, source_bindings=bindings, linear_postprocess_request=req, linear_postprocess_artifact=artifact,
        linear_postprocess_lineage=lineage, linear_postprocess_hints=dict(values=hints,
            basis='user' if sp['coordinates'] else ('bound_retained_grid' if hint_basis else 'canonical_source_WCS'),
            **({'retained':hint_basis} if hint_basis else {})),
        linear_postprocess_policy=MONO_POLICY if mono else POLICY, scientific_qualifications=quals,
        channels=[dict(name='Mono' if mono else 'RGB', input_stage='integrated', lights=[str(path)], input_state=dict(signal_linearity='linear',channel_layout=layout))],
        public_recipe=dict(task='linear_postprocess', policy=MONO_POLICY if mono else POLICY, **deepcopy(req), output_intent=dict(signal_linearity=
            'nonlinear' if any(o['enabled'] and o['process']==STF for o in req['finishing']) else 'linear', separate_l_rgb=False),
            inherited_geometry=deepcopy(lineage)))
    config['recipe_hash'] = review_digest(config)
    steps = ['Verify current source and measure black-border crop (or validate the explicit rectangle)']
    if req['background']['enabled']: steps += ['Compact GraXpert subtraction; preserve baseline and background model']
    if sp['enabled']: steps += ['Exact primary representation if necessary', 'Fresh solve and SPCC on this image']
    steps += ['Preserve linear endpoint'] + [o['process'] for o in req['finishing'] if o['enabled']]
    evidence = dict(ok=True, errors=[], warnings=[q['message'] for q in quals], records={b['path']:{} for b in bindings.values()},
        steps=steps, source_evidence=artifact, normalized_postprocess=req, output_intent=config['public_recipe']['output_intent'],
        crop_scope='Measured black-border validity is not a raw-exposure or kernel-support certificate',
        solve_hints=deepcopy(config['linear_postprocess_hints']),
        predicted_state_qualification='AutoSTF no-effect remains linear; actual native states override this prediction')
    return config, evidence


def run_linear_postprocess(job):
    """Inside Job.run's shared heavy/all-seven/source-audit lifecycle only."""
    from linear_rgb_input import prepare_linear_rgb_input, ensure_primary_rgb, prepare_linear_mono_input, ensure_primary_mono
    from graxpert_compact import run_graxpert_compact
    from provenance import atomic_json, sha256_file, utc_now, difference_statistics
    from engine import verify_image
    from resources import require_disk
    from finishing_range import prepare_range_copy
    from pixinsight_adapter import run_pixinsight
    if job.config.get('job_kind') != 'linear_postprocess' or job.config.get('linear_postprocess_policy') not in (POLICY, MONO_POLICY):
        raise ValueError('A typed saved-linear-RGB Job is required')
    req = normalize_request(job.config['linear_postprocess_request']); artifact = job.config['linear_postprocess_artifact']
    if canonical(req) != canonical(job.config['linear_postprocess_request']):
        raise ValueError('Stored task is not normalized')
    mono = req['version'] == MONO_VERSION
    if (job.config['linear_postprocess_policy'] == MONO_POLICY) != mono or artifact['channel_layout'] != ('mono' if mono else 'RGB'):
        raise ValueError('Stored task policy/source layout differs from the reviewed version')
    layout = artifact['channel_layout']; label = 'monochrome' if mono else 'RGB'
    prepare_input = prepare_linear_mono_input if mono else prepare_linear_rgb_input
    ensure_primary = ensure_primary_mono if mono else ensure_primary_rgb
    root = job.dir/'linear_postprocess'; root.mkdir(exist_ok=False)
    report = dict(policy=job.config['linear_postprocess_policy'], started=utc_now(), request=req, source=deepcopy(artifact),
                  lineage=deepcopy(job.config['linear_postprocess_lineage']), stages=[], status='running', ok=False)
    failure = None

    def capacity(name, amount):
        result = require_disk(amount, path=job.dir, reserve_bytes=RESERVE)
        atomic_json(root/('capacity-'+name+'.json'), result, immutable=True)

    def publish(path, label, stage, index=0, state='linear', extra=None, display_transform=None, allow_constant=False):
        path = Path(path).resolve(strict=True)
        if not path.is_relative_to(job.dir.resolve(strict=True)):
            raise ValueError('New task publications require a real owned output, including identity crops')
        relative = str(path.relative_to(job.dir.resolve(strict=True)))
        prior = next((p for p in job.products if p.get('relative') == relative), None)
        if prior is not None:
            if prior.get('image_hdu_index',0) != index or prior['signal_linearity'] != state:
                raise ValueError('One published file cannot acquire a different representation or signal state')
            prior['label'] = label
            if stage not in prior.setdefault('stages', []): prior['stages'].append(stage)
            if extra: prior.update(extra)
            job.write_state(); return prior
        p = job.add_product(path, label, stage=stage, image_hdu=index, signal_linearity=state,
                            display_transform=display_transform, allow_constant=allow_constant, publish=False)
        for k,v in job.config['linear_postprocess_lineage'].items():
            if v is not None: p[k] = deepcopy(v)
        p['scientific_qualifications'] = deepcopy(job.config['scientific_qualifications'])
        known = {q['message'] for q in p['scientific_qualifications']}
        p['scientific_qualifications'] += [dict(message=q) for q in job.quality_warnings if q not in known]
        if extra: p.update(extra)
        job.products.append(p); job.write_state()
        return p

    try:
        job.check_cancel(); job.log('Measuring this input and its valid crop', 'Crop linear '+label)
        cropped = prepare_input(job, artifact['path'], artifact['image_hdu_index'], artifact['sha256'], root/'crop', **req['crop'])
        current = Path(cropped['path']); index = cropped['image_hdu_index']; digest = cropped['sha256']
        for q in cropped.get('qualifications', []):
            message = q['message'] if isinstance(q, dict) else str(q)
            if message not in job.quality_warnings: job.quality_warnings.append(message)
        report['crop'] = deepcopy(cropped)
        publish(current, 'Cropped linear '+label+' · source baseline', 'crop', index=index)
        lineage = {str(cropped['crop_receipt']): cropped['crop_receipt_sha256']}
        if req['background']['enabled']:
            bg = req['background']; job.log('Compact background subtraction; source baseline retained', 'Background extraction')
            gx = run_graxpert_compact(job, current, digest, cropped['crop_receipt'], cropped['crop_receipt_sha256'],
                root/'background', source_image_hdu=index, smoothing=bg['smoothing'], model=bg['model'])
            current = Path(gx['output']); index = gx['image_hdu_index']; digest = gx['diagnostics']['output']['sha256']
            report['background'] = gx
            publish(Path(gx['background']), 'Background model · inspect extended structure', 'background_model', index=index, allow_constant=True, extra={'artifact_role':'background_model'})
            publish(current, 'Background-corrected linear '+label, 'background', index=index)
            lineage[str(gx['diagnostics_path'])] = sha256_file(gx['diagnostics_path'])
        need_primary = req['spcc']['enabled'] or any(o['enabled'] for o in req['finishing'])
        if need_primary:
            capacity('primary', current.stat().st_size + math.prod(artifact['stats']['shape'])*4 + 128*1024**2)
            primary = ensure_primary(job, current, index, digest, root/('Mono_primary_linear.fit' if mono else 'RGB_primary_linear.fit'), lineage=lineage)
            current = Path(primary['path']); index = 0; digest = primary['sha256']; report['primary'] = primary
        if req['spcc']['enabled']:
            # Auto-hints must follow this actual crop/output WCS, not an old grid.
            if req['spcc']['coordinates'] is None:
                basis = job.config['linear_postprocess_hints']
                if basis['basis'] == 'bound_retained_grid':
                    from retained_shared_result import hints_for_array_crop
                    hints = hints_for_array_crop(basis['retained']['frame'], cropped['crop'])
                    actual = dict(values=hints, basis='bound_retained_grid', actual_array_crop=cropped['crop'],
                        historical_frame=basis['retained']['frame'], evidence=basis['retained']['evidence'],
                        qualification='Initial hints only; fresh solve and all inherited qualifications remain')
                    atomic_json(root/'actual-solve-hints.json', actual, immutable=True)
                    report['solve_hint_receipt'] = dict(path=str(root/'actual-solve-hints.json'),
                        sha256=sha256_file(root/'actual-solve-hints.json'))
                else:
                    from astropy.io import fits
                    with fits.open(current, memmap=False) as hdus: hints = _header_hints(hdus[0].header)
                if hints is None: raise ValueError('The cropped input has no complete solve hints; enter the source-specific hints and review a new task')
                job.options.update(ra=hints['ra_deg'], dec=hints['dec_deg'], focal=hints['focal_mm'], pixel_size=hints['pixel_um'])
                report['actual_crop_solve_hints'] = hints
            capacity('spcc', current.stat().st_size*2 + 768*1024**2)
            job.log('Fresh solve and selected spectral response on the new linear RGB', 'Fresh SPCC')
            before = current; current = Path(job.spcc(current)); index = 0
            diff = difference_statistics(before, job.dir/'products/solved_color_linear.fit')
            if diff['changed_samples']: raise ValueError('Fresh solve changed scientific samples')
            report['solve_pixel_identity'] = diff; report['new_solver_calls'] = 1
            digest = sha256_file(current)
        baseline = publish(current, 'Linear '+label+' endpoint · before optional finishing', 'linear_endpoint', index=index)
        digest = baseline['sha256']
        report['linear_endpoint'] = dict(path=str(current), sha256=baseline['sha256'], image_hdu_index=index)
        state = 'linear'; previous = baseline
        for ordinal, op in enumerate(req['finishing']):
            if not op['enabled']: continue
            job.check_cancel(); stats = verify_image(current, image_hdu=0)
            if sha256_file(current) != digest: raise ValueError('The sealed current finishing input changed')
            if stats['minimum'] < 0: raise ValueError('Native finishing cannot accept negative samples; the linear endpoint is retained without offset or clipping')
            if stats['maximum'] > 1:
                if not req.get('finishing_range_policy') or state != 'linear':
                    raise ValueError('Native finishing needs [0,1]; choose explicit reversible scaling on linear input, then review a new task. Linear endpoint retained')
                capacity('range-'+str(ordinal), current.stat().st_size+128*1024**2)
                working = root/('range_'+str(ordinal)+'.fit')
                prep = prepare_range_copy(current, working, root/('range_'+str(ordinal)), input_state=dict(
                    signal_linearity=state, channel_layout=layout, processing_family='scientific'),
                    cancel_event=job.cancel_event, expected_source_sha256=digest)
                current = working; digest = prep['receipt']['output_sha256']
                previous = publish(current, 'Reversible linear PI working copy', 'range_preparation', extra={'range_preparation':prep['receipt']})
                report['stages'].append(dict(id=op['id'], stage='range_preparation', receipt=prep['receipt']))
            if op['process'] == STF and state != 'linear':
                raise ValueError('Actual current state is not linear; no second automatic stretch was applied')
            capacity('finishing-'+str(ordinal), current.stat().st_size*(4 if op['process']==STF else 3))
            dest = root/('step_'+str(ordinal)+'.fit'); job.log('Running selected '+op['process'], op['process'])
            result = run_pixinsight(current, dest, root/('native_'+str(ordinal)), process=op['process'], parameters=op['parameters'],
                input_state=dict(signal_linearity=state, channel_layout=layout, processing_family='scientific'),
                run_command=job.command, cancel_event=job.cancel_event)
            applied = result.get('applied', True)
            if op['process'] == STF:
                applied = result.get('applied', result.get('receipt', {}).get('applied', False))
                if applied: state = 'nonlinear'
            for message in result.get('receipt', {}).get('warnings', []):
                if message not in job.quality_warnings: job.quality_warnings.append(message)
            current = Path(result['output'])
            digest = result['receipt']['output_sha256']
            report['stages'].append(dict(id=op['id'], process=op['process'], parameters=op['parameters'],
                applied=applied, output=str(current), actual_signal_linearity=state, receipt=result.get('receipt')))
            if applied:
                # SCNR comparison uses the preceding stage's fixed screen basis.
                previous = publish(current, op['process']+' · '+state, 'finishing', state=state,
                    display_transform=previous['display_transform'] if op['process']=='SCNR' else None)
            else:
                job.quality_warnings.append('AutoSTF had no measured effect; actual state remains '+state+'.')
        job.verify_sources(); job.check_cancel()
        report.update(status='completed_with_qualifications', ok=True, source_integrity='all selected original source hashes unchanged',
                      actual_final_signal_linearity=state, final_output=str(current))
    except BaseException as exc:
        failure = exc; report.update(status='failed', error=str(exc), error_type=type(exc).__name__,
                                     error_notes=list(getattr(exc, '__notes__', [])))
    finally:
        report['finished'] = utc_now()
        try: atomic_json(root/'report.json', report, immutable=True)
        except BaseException as exc:
            if failure is None: failure = exc
            else: failure.add_note('Linear postprocess report retention failed: '+str(exc))
    if failure is not None: raise failure
    job.linear_postprocess_report = str(root/'report.json')
    with job.state_lock:
        job.check_cancel(); job.status = 'completed_with_warnings' if job.quality_warnings else 'completed'
        job.log('Requested linear '+label+' processing completed; review qualifications and preserved linear endpoint', 'Completed')
    return report
