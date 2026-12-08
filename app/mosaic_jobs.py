"""Typed, source-bound two-panel mosaics; no import-time processing.

The HTTP layer owns persistent requests. Job owns admission, source auditing,
native process ownership and cancellation. New L-anchored projection is staged and separately validated before deployment.
"""
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import re
import math

from catalog import describe, bounded_header_identity, image_header
from product_library import product_source, parent_qualifications
from provenance import sha256_file

MOSAIC_READY = True
SHARED_MOSAIC_READY = True  # Enable only after integration/source checks, then ordinary UI acceptance.
POLICY = 'two-panel-linear-mosaic-l-anchor-affine-v3'
BANDS = ('L', 'R', 'G', 'B')


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':'), allow_nan=False)


def request_digest(request):
    return hashlib.sha256(canonical(request).encode()).hexdigest()


def review_digest(config):
    if config.get('shared_geometry_resume'):
        from shared_geometry_resume import review_digest as resume_review_digest
        return resume_review_digest(config)
    if config.get('retained_shared_policy'):
        from retained_shared_result import review_digest as retained_review_digest
        return retained_review_digest(config)
    if config.get('shared_mosaic_policy'):
        from shared_mosaic_jobs import review_digest as shared_review_digest
        return shared_review_digest(config)
    if config.get('native_star_policy'):
        from star_mosaic_jobs import review_digest as star_review_digest
        return star_review_digest(config)
    if config.get('native_mosaic_policy'):
        from native_mosaic_jobs import review_digest as native_review_digest
        return native_review_digest(config)
    return request_digest({'request': config['mosaic_request'],
                           'bindings': config['source_bindings'],
                           'parents': config['mosaic_parents'], 'policy': POLICY,
                           'anchor_basis': config['mosaic_anchor_basis'],
                           'relative_geometry': config['mosaic_relative_bindings'],
                           'projection_component': config['mosaic_projection_component'],
                           'alignment_spec': config.get('mosaic_alignment_spec'),
                           'inspection_projection': config.get('mosaic_inspection_projection')})


def prepare_mosaic(request, project):
    """Metadata-only review of canonical completed panel bundles.

    No client paths, fabricated domain masks, exposure totals or fit coefficients
    are admitted. Execution must independently establish the input domains;
    the old parent's exterior-zero crop is not native coverage evidence.
    """
    if isinstance(request, dict) and request.get('method') == 'shared_panel_photometric_gmm':
        from photometric_mosaic import PHOTOMETRIC_GMM_READY, prepare_photometric_mosaic
        if not PHOTOMETRIC_GMM_READY:
            raise ValueError('Photometric gradient merge is not enabled yet')
        return prepare_photometric_mosaic(request, project)
    if isinstance(request, dict) and request.get('method') == 'retained_shared_result':
        from retained_shared_result import RETAINED_SHARED_RESULT_READY, prepare_retained_shared_result
        if not RETAINED_SHARED_RESULT_READY:
            raise ValueError('Saved-result publication is not enabled yet')
        return prepare_retained_shared_result(request, project)
    if isinstance(request,dict) and request.get('method')=='shared_panel_astrometry_overlap':
        if not SHARED_MOSAIC_READY:raise ValueError('Shared-panel method is not enabled yet')
        from shared_mosaic_jobs import prepare_shared_mosaic
        return prepare_shared_mosaic(request,project)
    if isinstance(request, dict) and request.get('method') == 'star_alignment_overlap':
        from star_mosaic_jobs import prepare_star_mosaic
        return prepare_star_mosaic(request, project)
    if isinstance(request, dict) and request.get('method') == 'pixinsight_gmm':
        from native_mosaic_jobs import prepare_native_mosaic
        return prepare_native_mosaic(request, project)
    from mosaic_blend import normalize_blend_request
    if not isinstance(request, dict) or set(request) - {'panel_job_ids', 'blend', 'band_settings', 'alignment', 'inspection_of', 'inspection_ack'}:
        raise ValueError('Select two completed panels and mosaic settings')
    inspection = request.get('inspection_of')
    if inspection is not None and request.get('inspection_ack') is not True:
        raise ValueError('Choose the unaccepted inspection copy explicitly')
    if inspection is None and 'inspection_ack' in request:
        raise ValueError('Inspection acknowledgement requires its failed parent')
    ids = request.get('panel_job_ids')
    if (not isinstance(ids, list) or len(ids) != 2
            or any(not isinstance(i, str) or not re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{6}', i) for i in ids)
            or len(set(ids)) != 2):
        raise ValueError('Choose two different completed panel runs')
    base = normalize_blend_request(request.get('blend'))
    alignment = request.get('alignment', 'astrometric')
    if not isinstance(alignment, str) or alignment not in {'astrometric', 'stellar_affine'}:
        raise ValueError('Choose astrometric alignment or stellar affine refinement')
    overrides = request.get('band_settings', {})
    if not isinstance(overrides, dict) or set(overrides) - set(BANDS):
        raise ValueError('Band settings must refer to L, R, G or B')
    settings = {b: normalize_blend_request(overrides.get(b, base)) for b in BANDS}
    if any((s['matching']['mode'] != 'none' or s['matching']['gain'] != 1)
           and not s['matching']['review']['accepted'] for s in settings.values()):
        raise ValueError('Review and explicitly choose relative matching or brightness multipliers before starting')
    normalized = {'panel_job_ids': ids, 'blend': base,
                  'band_settings': {b: settings[b] for b in overrides}}
    if alignment == 'stellar_affine':
        normalized['alignment'] = alignment
    if inspection is not None:
        normalized.update(inspection_of=inspection, inspection_ack=True)
    project = Path(project).resolve()
    records, bindings, parents, channels, qualifications = {}, {}, [], [], []
    band_units = {}
    for index, ident in enumerate(ids):
        # Resolve the bundle via actual immutable publications, not names in
        # a catalog rescan or a client's claim that four files are co-registered.
        first_path, _, state = product_source(project / 'runs', ident, 'channels/L_aligned.fit')
        mapping = state.get('mixing_sources', {})
        if set(mapping) != set(BANDS):
            raise ValueError('Each panel must publish its registered L/R/G/B bundle')
        recipe = state.get('public_recipe') or {}
        if (recipe.get('composition', {}).get('mode') != 'LRGB'
                or recipe.get('acquisition_mode') not in {'mono_filters', 'supplied_channels'}
                or not recipe.get('inputs')
                or any(i.get('declared_state', {}).get('channel_layout') != 'mono'
                       for i in recipe['inputs'])):
            raise ValueError('This mosaic entry requires mono-filter L/R/G/B panels')
        crop_path = first_path.parent.parent / 'common-crop.json'
        crop_raw = crop_path.read_bytes()
        if len(crop_raw) > 1024 * 1024:
            raise ValueError('Panel crop record exceeds capacity')
        crop = json.loads(crop_raw)
        parent = {'job_id': ident, 'name': state.get('name'),
                  'target': recipe.get('target'), 'crop': crop,
                  'crop_sha256': hashlib.sha256(crop_raw).hexdigest(), 'sources': {}}
        qualifications.extend(parent_qualifications(state))
        from mosaic_domains import _bound_json
        producer, producer_sha = _bound_json(first_path.parent.parent / 'execution.json')
        producer_channels = {c['name']: c for c in producer['channels']}
        for band in BANDS:
            supplied = producer_channels.get(band, {}).get('input_stage') == 'integrated'
            relative = 'channels/' + band + ('_integrated.fit' if supplied else '_coverage_cropped.fit')
            path, product, _ = product_source(project / 'runs', ident, relative)
            if (product.get('signal_linearity') != 'linear'
                    or ('input' if supplied else 'exposure_coverage_crop') not in product.get('stages', [])):
                raise ValueError('Each panel must publish its four canonical integrated channel inputs or exposure-coverage crops')
            maximum = product.get('stats', {}).get('maximum')
            if type(maximum) not in (int, float) or not math.isfinite(maximum) or maximum > 10:
                raise ValueError(band + ' exceeds the verified native projection intensity range. This Siril reader can rescale values above 10; the original is preserved. Choose a compatible scientific master; no clipping or hidden rescaling is applied.')
            # Use the pre-cross-band-registration master: all eight inputs
            # will get their own solved mapping onto the new union grid.
            coverage_path = first_path.parent.parent / ('execution.json' if supplied else band + '_integration_crop.json')
            coverage_raw = coverage_path.read_bytes()
            if len(coverage_raw) > 2 * 1024 * 1024:
                raise ValueError('Exposure crop evidence exceeds capacity')
            coverage = json.loads(coverage_raw)
            if not supplied and (coverage.get('cropped_sha256') != product['sha256']
                    or Path(coverage.get('cropped_output', '')).resolve() != path):
                raise ValueError('Published band does not match its canonical exposure crop')
            header = image_header(path)
            unit = str(header.get('BUNIT') or '').strip() or None
            if band in band_units and unit != band_units[band]:
                raise ValueError(band + ' panel intensity units differ or are incompletely declared')
            band_units[band] = unit
            current_shape = [header.get('NAXIS2'), header.get('NAXIS1')]
            if header.get('NAXIS') != 2 or header.get('BITPIX') != -32:
                raise ValueError('Mosaic channels require mono float32 images')
            before = path.stat()
            row = describe(path)
            key = f'panel{index + 1}_{band}'
            binding = {'path': str(path), 'device': before.st_dev,
                       'inode': before.st_ino, 'bytes': before.st_size,
                       'mtime_ns': before.st_mtime_ns,
                       'header_identity': bounded_header_identity(path),
                       'expected_sha256': product['sha256']}
            after = path.stat()
            if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                    after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
                raise ValueError('Panel metadata changed during review')
            records[str(path)] = row
            bindings[key] = binding
            parent['sources'][band] = {'relative': relative,
                                       'sha256': product['sha256'], 'key': key,
                                       'spatial_shape': current_shape,
                                       'coverage_receipt': str(coverage_path),
                                       'coverage_receipt_sha256': hashlib.sha256(coverage_raw).hexdigest(),
                                       'domain_status': ('Supplied-master available-array rectangle; upstream all-exposure coverage is unknown' if supplied else 'Independent selected-exposure geometry still required; observed nonzero support is not a native footprint proof')}
            from mosaic_domains import bind_parent_domain
            parent['sources'][band]['domain_binding'] = bind_parent_domain(
                project, ident, band, hashlib.sha256(coverage_raw).hexdigest(), product['sha256'])
            if supplied:
                qualifications.append(parent['sources'][band]['domain_binding']['original_domain_assumption'])
                qualifications.append('Original supplied XISF astrometry/history are retained; working FITS conversion does not certify preservation of PCL spline properties. Fresh L-anchor solutions and stellar checks are required.')
            channels.append({'name': key, 'lights': [str(path)],
                             'input_stage': 'integrated',
                             **{role: {'files': []} for role in ('bias', 'dark', 'flat', 'darkflat')}})
        parents.append(parent)
    if len({band_units[b] for b in ('R', 'G', 'B')}) != 1:
        raise ValueError('RGB mosaic bands have incompatible or incompletely declared intensity units')
    for band in BANDS:
        leaves = [{m['source_sha256'] for m in p['sources'][band]['domain_binding']['members']} | {p['sources'][band]['domain_binding'].get('source_sha256', p['sources'][band]['sha256'])} for p in parents]
        if leaves[0] & leaves[1]:
            raise ValueError(band + ' contains byte-identical original files across both panels; independent acquisition is unresolved. Review the panel sources before assigning them separate weight.')
        for parent in parents:
            domain = parent['sources'][band]['domain_binding']
            if domain.get('policy') == 'supplied-integrated-array-rectangle-v1':
                parent['sources'][band]['exposure'] = {'retained_members': None, 'known_seconds': None, 'complete': False, 'scope': 'Supplied integrated master; upstream exposure declarations remain in the original XISF history and are not re-audited acquisition totals.'}
                continue
            members = domain['members']
            known = [m['exposure_seconds'] for m in members if m['exposure_seconds'] is not None]
            parent['sources'][band]['exposure'] = {'retained_members': len(members),
                                                  'known_seconds': sum(known),
                                                  'complete': len(known) == len(members),
                                                  'scope': 'Retained acquisition time for this panel and band; not uniform whole-mosaic exposure.'}
    qualifications.extend([
        'Mosaic preserves inherited calibration and response limitations; panel matching is not flat-field or photometric calibration.',
        'Linear L and RGB are separate outputs. Final luminance fusion, stretch and aesthetic color are separate user choices.',
        'Single-panel depth and overlap depth differ. Do not sum both panels as exposure time at every sky position.',
        'No absolute sky subtraction is requested. Every later DBE requires its own verified valid-field crop.',
    ])
    config = {'job_kind': 'mosaic', 'workflow': 'mosaic', 'mode': 'LRGB',
              'name': 'Two-panel LRGB mosaic', 'channels': channels,
              'mosaic_request': normalized, 'mosaic_parents': parents,
              'mosaic_band_settings': settings, 'source_bindings': bindings,
              'mosaic_band_units': band_units,
              'recipe_hash': request_digest(normalized), 'retry_policy': 'fresh_run',
              'options': {'memory_ratio': .5},
              'scientific_qualifications': [
                  {'code': 'mosaic_source_qualification', 'field': 'source', 'message': q}
                  for q in dict.fromkeys(qualifications)],
              'public_recipe': {'workflow': 'linear', 'acquisition_mode': 'mono_filters',
                                'target': parents[0]['target'] or 'Mosaic',
                                'composition': {'mode': 'LRGB'},
                                'output_intent': {'signal_linearity': 'linear', 'separate_l_rgb': True},
                                'mosaic': normalized}}
    from mosaic_anchor_geometry import bind_band_to_l, bind_retained_l_solution, union_grid
    relative = {}
    for index, parent in enumerate(parents, 1):
        for band, binding in bind_band_to_l(project, parent).items():
            relative[f'panel{index}_{band}'] = {**binding, 'panel': f'panel{index}'}
    config['mosaic_relative_bindings'] = relative
    config['mosaic_anchor_basis'] = bind_retained_l_solution(project, parents, bindings)
    config['mosaic_projection_component'] = None
    if config['mosaic_anchor_basis']['mode'] == 'retained_verified_l_component':
        from mosaic_projection_reuse import bind_reusable_projection
        basis = config['mosaic_anchor_basis']
        grid = union_grid(basis['base_grid_header'], basis['anchors'], relative)
        build = json.loads((Path(__file__).parent / 'native/analytic-build.json').read_text())
        config['mosaic_projection_component'] = bind_reusable_projection(
            project, config, basis, relative, grid, build)
    component = config['mosaic_projection_component']
    config['mosaic_alignment_spec'] = None
    if alignment == 'stellar_affine':
        config['mosaic_alignment_spec'] = {
            'policy': 'common-plane-native-affine-fit-v1', 'model': 'affine',
            'native_version': '1.4.4', 'minpairs': 20, 'maxstars': 2000,
            'layer': 0, 'star_detection': 'reset', 'two_pass': True,
            'bands': list(BANDS), 'fixed_panel': 'panel1',
            'proxy_domain': 'identical-common-valid-rectangle',
            'final_sampling': 'original-donors-once',
            'baseline_component_sha256': component['semantic_sha256'] if component else None}
        config['scientific_qualifications'].append({
            'code': 'mosaic_affine_extrapolation', 'field': 'geometry',
            'message': 'Stellar affine refinement is measured on the overlap and extrapolated across the second panel; independent geometry checks still apply.'})
    if component:
        retained_messages = {q['message'] for q in config['scientific_qualifications']}
        for message in component['qualifications']:
            if message not in retained_messages:
                config['scientific_qualifications'].append(
                    {'code': 'projection_component_qualification', 'field': 'geometry', 'message': message})
                retained_messages.add(message)
    config['mosaic_inspection_projection'] = None
    if inspection is not None:
        from mosaic_inspection_copy import bind_inspection_copy
        config['mosaic_inspection_projection'] = bind_inspection_copy(project, inspection, config)
        config['name'] = 'Mosaic inspection copy — alignment not accepted'
        config['public_recipe']['output_intent'].update(purpose='quality_review_copy', geometry_acceptance='not_accepted', accepted_mosaic=False)
        def metric(value):
            return format(value,'.3f')+' px' if type(value) in (int,float) and math.isfinite(value) else 'not measured'
        rejected = [q['mosaic_overlap']['band']+' (median '+metric(q.get('median_px'))+'; P95 '+metric(q.get('p95_px'))+'; '+q.get('reason','quality not accepted')+')'
                    for q in config['mosaic_inspection_projection']['geometry_qa'] if not q['acceptable']]
        config['scientific_qualifications'].append({'code':'mosaic_geometry_not_accepted','field':'geometry',
            'message':'Inspection copy only — '+', '.join(rejected)+' alignment check not passed in '+inspection+'. Inspect overlap stars and color edges; this is not an accepted mosaic.'})
    evidence = {'records': records, 'source_identity': bindings,
                'recipe_hash': config['recipe_hash'],
                'steps': ['Verify both panel bundles and independent support',
                          ('Reuse verified L geometry from '+config['mosaic_anchor_basis']['run_id'] if config['mosaic_anchor_basis']['mode']=='retained_verified_l_component' else 'Solve two L anchors with the owned Siril runner'),
                          ('Reuse the complete saved projection from ' + component['origin_run_id']
                           if component else 'Project each original channel once through its verified L-relative mapping onto a common union grid'),
                          *(['Estimate four native affine maps from the overlap; sample the original channels once onto the refined union']
                            if config['mosaic_alignment_spec'] else []),
                          'Independently check all four bands before blending; previous failed checks remain on record',
                          'Blend each band with the reviewed settings',
                          'Save linear mosaics, coverage, RGB and separate L']}
    if inspection is not None:
        evidence['steps'] = ['Verify the complete saved refined projection and independent support',
                             'Retain the four original overlap results, including failed checks; no fit or projection is repeated',
                             'Blend each band using the reviewed settings',
                             'Measure the three newly assembled color channels against L; keep failed quality checks visible',
                             'Save full-resolution linear inspection copies with geometry marked not accepted']
    canonical(config)
    return config, evidence


def check_panel_overlaps(job, projection, domains, blend_grid):
    """Report every band's geometric screen before any photometric blending.

    An unacceptable measurement is retained and does not prevent measuring
    the remaining bands. Operational errors and cancellation still stop work.
    """
    from mosaic_overlap_qa import verify_overlap
    from provenance import atomic_json

    panel_pairs, results = {}, {}
    for band in BANDS:
        job.check_cancel()
        panels = []
        for index, parent in enumerate(job.config['mosaic_parents'], 1):
            key = f'panel{index}_{band}'
            projected = projection['panels'][key]
            panels.append({'id': parent['job_id'], 'channel': band,
                           'image_path': projected['image'], 'image_sha256': projected['image_sha256'],
                           'mask_path': projected['valid_mask'], 'mask_sha256': projected['mask_sha256'],
                           'array_offset': [0, 0], 'grid_sha256': projection['grid']['grid_sha256'],
                           'source_crop_receipt': domains[key]['evidence'],
                           'projection_receipt': projection['receipt']})
        panel_pairs[band] = panels
        qa = verify_overlap(job, panels, band, blend_grid)
        job.geometry_qa.append(qa)
        results[band] = qa
        job.log(band + (' overlap geometry passed' if qa.get('acceptable') else
                        ' overlap geometry was not accepted'),
                'Mosaic geometry')
    failed = [band for band in BANDS if not results[band].get('acceptable')]
    atomic_json(job.dir / 'mosaic-geometry-summary.json',
                {'policy': 'all-four-panel-overlaps-before-blending-v1',
                 'projection_receipt': str(Path(projection['receipt']).relative_to(job.dir)),
                 'bands': results, 'unacceptable_bands': failed,
                 'acceptable': not failed}, immutable=True)
    job.check_cancel()
    if failed:
        reasons = [band + ': ' + results[band].get('reason', 'insufficient evidence') for band in failed]
        raise RuntimeError('Mosaic overlap geometry was not accepted — ' + '; '.join(reasons))
    return panel_pairs


def run_mosaic(job):
    """Execute under Job's shared permit; each result keeps its coverage.

    Independent parent-domain reconstruction and the native coordinate probe
    are required before the feature can be enabled. Neither a filename nor
    the parent's zero-inferred crop can satisfy that requirement.
    """
    if job.config.get('shared_geometry_resume'):
        from shared_geometry_resume import run_shared_geometry_resume
        return run_shared_geometry_resume(job)
    if job.config.get('retained_shared_policy'):
        from retained_shared_result import run_retained_shared_result
        return run_retained_shared_result(job)
    if job.config.get('shared_mosaic_policy'):
        from shared_mosaic_jobs import run_shared_mosaic
        return run_shared_mosaic(job)
    if job.config.get('native_star_policy'):
        from star_mosaic_jobs import run_star_mosaic
        return run_star_mosaic(job)
    if job.config.get('native_mosaic_policy'):
        from native_mosaic_jobs import run_native_mosaic
        return run_native_mosaic(job)
    if not MOSAIC_READY:
        raise RuntimeError('Mosaic projection is not enabled; inputs are preserved')
    from mosaic_domains import parent_domains
    from mosaic_anchor_projection import project_anchored_union
    from mosaic_blend import blend_projected_pair
    from mosaic_output import export_rgb_l
    from provenance import atomic_json, utc_now
    from astropy.wcs import WCS
    from astropy.io import fits

    if job.config.get('job_kind') != 'mosaic':
        raise ValueError('Typed mosaic job required')
    started = utc_now()
    # This resolves canonical native transforms and source support locally.
    # No agent or client-supplied domain declaration participates.
    domains = parent_domains(job)
    images = {key: Path(binding['path']) for key, binding in job.config['source_bindings'].items()}
    inspection = job.config.get('mosaic_inspection_projection') is not None
    job.log('Verifying the saved union projection' if job.config.get('mosaic_projection_component')
            else 'Projecting both panels onto one union sky grid', 'Mosaic projection')
    if inspection:
        from mosaic_inspection_copy import reuse_inspection_copy
        projection = reuse_inspection_copy(job, domains)
    else:
        projection = project_anchored_union(job, images, domains)
    grid = projection['grid']
    # Pass celestial WCS only. Native headers also contain structural cards
    # and first-source exposure fields, which must not leak into auxiliaries.
    blend_grid = {'shape': grid['shape'], 'sha256': grid['grid_sha256'],
                  'wcs_header': dict(WCS(fits.Header(grid['wcs_header']), naxis=2).to_header(relax=True)),
                  'unit': None, 'signal_linearity': 'linear'}
    if inspection:
        panel_pairs = {b: [{'id':job.config['mosaic_parents'][i-1]['job_id'], 'channel':b,
                             'array_offset':[0, 0], 'grid_sha256':grid['grid_sha256'],
                             'source_crop_receipt':domains[f'panel{i}_{b}']['evidence'],
                             'projection_receipt':projection['receipt'],
                             'image_path':projection['panels'][f'panel{i}_{b}']['image'],
                             'image_sha256':projection['panels'][f'panel{i}_{b}']['image_sha256'],
                             'mask_path':projection['panels'][f'panel{i}_{b}']['valid_mask'],
                             'mask_sha256':projection['panels'][f'panel{i}_{b}']['mask_sha256']}
                            for i in (1, 2)] for b in BANDS}
    else:
        panel_pairs = check_panel_overlaps(job, projection, domains, blend_grid)
    outputs, masks, reports = {}, {}, {}
    for band in BANDS:
        job.check_cancel()
        panels = panel_pairs[band]
        band_grid = dict(blend_grid, unit=job.config['mosaic_band_units'][band])
        if inspection: band_grid['geometry_acceptance'] = 'not_accepted'
        job.log('Blending ' + band + ' with independent coverage', 'Mosaic ' + band)
        work = job.dir / 'mosaic_bands' / band
        result = blend_projected_pair(panels, band_grid, work / (band + '_union_linear.fit'), work,
                                     request=job.config['mosaic_band_settings'][band], cancel_event=job.cancel_event)
        outputs[band] = work / (band + '_union_linear.fit')
        masks[band] = work / 'union.fit'
        reports[band] = result
        job.quality_warnings.extend(q for q in result['qualifications'] if q not in job.quality_warnings)
        job.add_product(outputs[band], band + (' inspection union — geometry not accepted' if inspection else ' linear union mosaic — retain its coverage mask'), stage='mosaic_inspection' if inspection else 'mosaic_union')
    # The new ordered mapping must also preserve color-channel coincidence,
    # not only agreement of the two tiles within each individual band.
    from mosaic_overlap_qa import verify_overlap
    for color in ('R', 'G', 'B'):
        job.check_cancel()
        job.log('Checking the assembled '+color+' channel against luminance', 'Mosaic color geometry')
        combined = []
        for band in ('L', color):
            artifacts = reports[band]['artifacts']
            combined.append({'image_path': str(outputs[band]),
                             'image_sha256': artifacts[outputs[band].name]['sha256'],
                             'mask_path': str(masks[band]),
                             'mask_sha256': artifacts['union.fit']['sha256']})
        qa = verify_overlap(job, combined, 'L_to_'+color, blend_grid)
        job.geometry_qa.append(qa)
        if not qa.get('acceptable'):
            message = 'Assembled '+color+' relative to L did not pass geometry: '+qa.get('reason', 'insufficient evidence')
            if not inspection: raise RuntimeError(message)
            job.quality_warnings.append(message+'; inspection copy remains unaccepted.')
    products, crop = export_rgb_l(job, outputs, masks, grid, band_units=job.config['mosaic_band_units'])
    job.add_product(products['RGB'], 'RGB inspection copy — alignment not accepted' if inspection else 'Common valid-field RGB mosaic — no SPCC or stretch', stage='mosaic_inspection' if inspection else 'mosaic_color')
    job.add_product(products['L'], 'Separate linear luminance inspection copy' if inspection else 'Separate linear luminance mosaic', stage='mosaic_inspection' if inspection else 'mosaic_luminance')
    job.verify_sources()
    report = {'policy': POLICY, 'job_id': job.id, 'started': started, 'finished': utc_now(),
              'request': job.config['mosaic_request'], 'parents': job.config['mosaic_parents'],
              'projection_receipt': str(Path(projection['receipt']).relative_to(job.dir)),
              'projection_reuse': ({'origin_run_id': job.config['mosaic_projection_component']['origin_run_id'],
                                    'origin_receipt_sha256': job.config['mosaic_projection_component']['origin_receipt_sha256'],
                                    'scope': ('Measurement baseline only' if job.config.get('mosaic_alignment_spec') else 'Final unrefined projection'),
                                    'new_interpolation_passes': (1 if job.config.get('mosaic_alignment_spec') else 0)}
                                   if job.config.get('mosaic_projection_component') and not inspection else None),
              'stellar_refinement': ({'policy': job.config['mosaic_alignment_spec']['policy'],
                                      'receipt': 'mosaic_affine_refinement/receipt.json',
                                      'receipt_sha256': sha256_file(job.dir/'mosaic_affine_refinement/receipt.json')}
                                     if job.config.get('mosaic_alignment_spec') and not inspection else None),
              'purpose': 'quality_review_copy' if inspection else 'strict_mosaic',
              'geometry_acceptance': 'not_accepted' if inspection else 'accepted',
              'accepted_mosaic': not inspection,
              'inspection_origin': job.config['mosaic_request'].get('inspection_of'),
              'geometry_qa': job.geometry_qa,
              'grid': grid, 'bands': reports, 'product_crop': crop,
              'qualifications': list(dict.fromkeys(job.quality_warnings)),
              'absolute_background_removed': False, 'spcc_performed': False,
              'luminance_fused': False, 'permanent_stretch': False}
    path = job.dir / 'mosaic-report.json'
    atomic_json(path, report, immutable=True)
    with job.state_lock:
        job.check_cancel()
        job.mosaic_report = {'relative': 'mosaic-report.json', 'sha256': sha256_file(path),
                             'bands': {b: {'image': str(outputs[b].relative_to(job.dir)),
                                           'coverage': str((outputs[b].parent / 'coverage.fit').relative_to(job.dir)),
                                           'union_mask': str(masks[b].relative_to(job.dir)),
                                           'overlap_pixels': reports[b]['overlap_pixels']}
                                       for b in BANDS}}
        job.status = 'completed_with_warnings' if job.quality_warnings else 'completed'
        job.log('Inspection copy saved; geometry remains not accepted' if inspection else 'Linear mosaics, coverage and separate L/RGB saved', 'Inspection copy — not accepted' if inspection else 'Mosaic completed')
    return report
