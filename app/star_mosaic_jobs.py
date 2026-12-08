"""Explicit native SA / Siril-overlap mosaic family from supplied masters.

The normal Job task owns its heavy permit, retained-registry admission and
initial source audit. No native process, source inspection or work is performed
by importing this module. Geometry screens are never converted into a physical
photometry, independent support, or celestial-WCS claim.
"""
from pathlib import Path
from copy import deepcopy
import hashlib
import json
import re

from provenance import atomic_json, sha256_file, utc_now

POLICY = 'native-star-alignment-overlap-lrgb-v1'
BANDS = ('L', 'R', 'G', 'B')
SUPPORT = ('Native zero-padding / finite exterior-connectivity inferred support; '
           'not an independent raw-exposure or interpolation-kernel certificate.')
QUALIFICATIONS = [
    'Supplied integration masters retain their upstream calibration and acquisition qualifications; no second calibration or raw restacking is performed.',
    'Native StarAlignment uses explicit per-band references. Original targets are sampled once at this stage; subsequent assembled RGB layer alignment adds another documented resampling.',
    SUPPORT,
    'This native family requires nonnegative [0,1] input and working values. Native SA targets and Siril Float32 stacking can clamp samples; no unclipped numeric-preservation claim is made.',
    'Siril overlap additive-with-scaling is scene-statistic normalization, not stellar photometric throughput or absolute background subtraction.',
    'When selected for L, native gradient-domain merging uses nonpositive transparency and edge shrink/feather settings; stellar-edge halos or pinching must be inspected, not treated as accepted background removal.',
    'The common canvas is an image-coordinate grid. No verified celestial WCS, uniform mosaic exposure, physical color calibration or luminance fusion is asserted.',
    'No DBE, SPCC or permanent stretch is performed. Later DBE requires its own verified valid-field crop.',
]


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':'), allow_nan=False)


def normalize_settings(value):
    keys = {'per_band_reference', 'rgb_feather', 'luminance_merge',
            'luminance_gmm', 'purpose'}
    if type(value) is not dict or set(value) != keys:
        raise ValueError('Choose all star-alignment, merge and purpose settings explicitly')
    refs = value['per_band_reference']
    if type(refs) is not dict or set(refs) != {'R', 'G', 'B'}:
        raise ValueError('Choose the reference for each R/G/B band')
    if any(type(v) is not str or v not in ('common_luminance', 'same_filter')
           for v in refs.values()):
        raise ValueError('Band reference must be common_luminance or same_filter')
    if type(value['rgb_feather']) is not int or not 0 <= value['rgb_feather'] <= 2000:
        raise ValueError('RGB feather must be an integer from 0 to 2000 pixels')
    if type(value['luminance_merge']) is not str or value['luminance_merge'] not in ('gradient_domain', 'overlap_feather'):
        raise ValueError('Choose gradient_domain or overlap_feather for luminance')
    if type(value['purpose']) is not str or value['purpose'] not in ('strict', 'inspection'):
        raise ValueError('Choose strict or explicit inspection purpose')
    gmm = value['luminance_gmm']
    if type(gmm) is not dict or set(gmm) != {'combination', 'shrink', 'feather'}:
        raise ValueError('Choose the luminance GMM combination, shrink and feather')
    if type(gmm['combination']) is not str or gmm['combination'] not in ('Average', 'Overlay'):
        raise ValueError('Choose Average or Overlay')
    for key, low, high in (('shrink', 1, 64), ('feather', 1, 256)):
        if type(gmm[key]) is not int or not low <= gmm[key] <= high:
            raise ValueError('Luminance GMM '+key+' is outside its supported integer range')
    return deepcopy(value)


def review_digest(config):
    return hashlib.sha256(_canonical({k: config[k] for k in (
        'mosaic_request', 'source_bindings', 'mosaic_parents',
        'mosaic_band_units', 'native_star_settings', 'native_star_policy')}).encode()).hexdigest()


def prepare_star_mosaic(request, project):
    from native_mosaic_jobs import bind_supplied_bundle_sources
    if (type(request) is not dict or set(request) != {'method', 'panel_job_ids', 'settings'}
            or request['method'] != 'star_alignment_overlap'):
        raise ValueError('Choose two supplied-master bundles and explicit star mosaic settings')
    ids = request['panel_job_ids']
    if (type(ids) is not list or len(ids) != 2 or any(type(i) is not str or
            not re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{6}', i) for i in ids)
            or len(set(ids)) != 2):
        raise ValueError('Select two different recorded supplied-master source bundles')
    params = normalize_settings(request['settings'])
    selected = bind_supplied_bundle_sources(ids, project)
    normalized = dict(method='star_alignment_overlap',
                      panel_job_ids=deepcopy(request['panel_job_ids']), settings=params)
    inherited = selected['qualifications']
    messages = list(dict.fromkeys(inherited + QUALIFICATIONS + ([
        'Explicit inspection purpose permits recorded stellar-screen failures; structural, source, finite and native-ownership failures remain fatal. Inspection outputs are not accepted mosaics.'
    ] if params['purpose'] == 'inspection' else [])))
    recipe_hash = hashlib.sha256(_canonical(normalized).encode()).hexdigest()
    config = dict(job_kind='mosaic', workflow='mosaic', mode='LRGB',
        name='Star-aligned overlap-normalized LRGB mosaic',
        native_star_policy=POLICY, native_star_settings=params, mosaic_request=normalized,
        mosaic_parents=selected['parents'], source_bindings=selected['bindings'],
        channels=selected['channels'], mosaic_band_units=selected['units'],
        options={'memory_ratio': .5}, retry_policy='fresh_run', recipe_hash=recipe_hash,
        scientific_qualifications=[dict(code='star_mosaic_qualification', field='source', message=q) for q in messages],
        public_recipe=dict(workflow='linear', target=selected['parents'][0].get('target') or 'Mosaic',
            acquisition_mode='supplied_channels', composition={'mode': 'LRGB'}, mosaic=normalized,
            output_intent={'signal_linearity': 'linear', 'separate_l_rgb': True,
                           'purpose': params['purpose']}))
    evidence = dict(records=selected['records'], source_identity=selected['bindings'],
        recipe_hash=recipe_hash, steps=[
            'Verify eight original supplied mono integrations',
            'Native L union and explicit per-band StarAlignment references',
            'Collect all four independent same-filter overlap screens',
            'Explicit luminance merge and Siril overlap normalization for RGB',
            'Align assembled RGB layers to luminance; common crop and three final screens',
            'Save linear RGB and separate L with actual acceptance and support qualifications'])
    return config, evidence


def _quality_gate(checks, purpose):
    if len(checks) not in (3, 4) or any(type(q.get('acceptable')) is not bool for q in checks):
        raise RuntimeError('Geometry screen did not provide explicit acceptance evidence')
    accepted = all(q['acceptable'] for q in checks)
    if not accepted and purpose == 'strict':
        raise RuntimeError('Geometry screen not accepted; strict mosaic stopped with all checks retained')
    return accepted


def _owned(path, folder):
    path = Path(path).resolve(strict=True)
    if not path.is_relative_to(folder.resolve(strict=True)) or not path.is_file():
        raise RuntimeError('Native artifact is outside its owned stage')
    return path


def _stats(path, shape=None):
    from engine import verify_image
    stats = verify_image(path)
    if (stats['bitpix'] != -32 or len(stats['shape']) != 2
            or (shape is not None and stats['shape'] != shape)
            or stats['minimum'] < 0 or stats['maximum'] > 1):
        raise RuntimeError('Native working image has unsupported Float32 geometry/range; no rescale or clip is added')
    return stats


def _crop_copy(job, source, dest, crop, band):
    import numpy as np
    from astropy.io import fits
    x, bottom, width, height = crop
    with fits.open(source, memmap=True) as hdus:
        top = hdus[0].shape[-2] - bottom - height
        if (hdus[0].header.get('BITPIX') != -32 or len(hdus[0].shape) != 2
                or min(x, top) < 0 or x+width > hdus[0].shape[1]
                or top+height > hdus[0].shape[0]):
            raise ValueError('Invalid mono Float32 exact crop')
        head = fits.Header(dict(SIMPLE=True, BITPIX=-32, NAXIS=2,
            NAXIS1=width, NAXIS2=height, FILTER=band, AF_LIN=True))
        unit = job.config['mosaic_band_units'][band]
        if unit: head['BUNIT'] = unit
        head['HISTORY'] = 'Unchanged Float32 crop; inferred native padding support; no celestial WCS assertion.'
        writer = fits.StreamingHDU(str(dest), head)
        try:
            for y in range(top, top+height, 128):
                job.check_cancel()
                block = np.asarray(hdus[0].section[y:min(y+128, top+height), x:x+width], dtype=np.float32)
                if not np.isfinite(block).all(): raise ValueError('Nonfinite crop samples')
                writer.write(block)
            if not writer.writecomplete: raise RuntimeError('Incomplete cropped image')
        finally: writer.close()


def _native(job, call, script, receipt):
    from native_mosaic_jobs import _native as execute
    result = execute(job, call, script, receipt=receipt)
    if result.get('error'): raise RuntimeError('Native capture failed: '+str(result['error']))
    return result


def _candidate(job, path, label, accepted=False):
    # Candidate metadata is complete before it becomes a public product.
    product = job.add_product(path, label, stage='star_mosaic', publish=False)
    inspection = job.config['native_star_settings']['purpose'] == 'inspection'
    product.update(purpose='quality_review_copy' if inspection else 'strict',
        accepted_mosaic=bool(accepted and not inspection),
        geometry_acceptance='accepted_engineering_screen' if accepted else 'not_accepted',
        support_scope=SUPPORT, celestial_wcs='not_established',
        scientific_qualifications=deepcopy(job.config['scientific_qualifications']))
    known = {q.get('message') for q in product['scientific_qualifications']}
    for warning in job.quality_warnings:
        if warning not in known:
            product['scientific_qualifications'].append(dict(
                code='star_mosaic_runtime_qualification', field='quality', message=warning))
            known.add(warning)
    return product


def run_star_mosaic(job):
    """Called inside the ordinary Job heavy/admission/source-audit lifecycle."""
    from engine import common_crop, Cancelled
    from resources import require_disk, ResourceCancelled
    from generic_sa import render_generic_sa
    from native_mosaic_merge import render_native_merge
    from native_layer_match import render_layer_match
    from siril_overlap import prepare_overlap_pair
    from registration_qa import verify_registration
    from astropy.io import fits
    import numpy as np
    if job.config.get('job_kind') != 'mosaic' or job.config.get('native_star_policy') != POLICY:
        raise ValueError('Typed star mosaic job required')
    params = normalize_settings(job.config['native_star_settings'])
    root = job.dir/'star_mosaic'
    root.mkdir(exist_ok=False)
    record = dict(policy=POLICY, started=utc_now(), status='running',
        request=deepcopy(job.config['mosaic_request']), stages=[], geometry_qa=[],
        qualifications=list(job.quality_warnings), accepted_mosaic=False,
        support_scope=SUPPORT, celestial_wcs='not_established',
        absolute_background_removed=False, spcc_performed=False,
        luminance_fused=False, permanent_stretch=False)
    failure = None
    sources_verified = False
    try:
        atomic_json(root/'capacity.json', require_disk(250_000_000*200,
            path=root, reserve_bytes=6*1024**3), immutable=True)
        keys = {f'panel{i}_{b}' for i in (1, 2) for b in BANDS}
        if set(job.config['source_bindings']) != keys:
            raise ValueError('Exactly eight canonical original source bindings required')
        out = root/'registration'
        packet = dict(inputs=[dict(key=k, path=v['path'], sha256=v['expected_sha256'])
                       for k, v in job.config['source_bindings'].items()],
            output_dir=str(out), receipt=str(out/'native-receipt.json'),
            qualifications=list(job.quality_warnings), per_band_reference=params['per_band_reference'])
        job.log('Registering original panels with explicit band references', 'Star mosaic registration')
        native = _native(job, root/'registration-call', render_generic_sa(packet), out/'native-receipt.json')
        canvas = native['fixed_canvas']
        shape = [canvas['height'], canvas['width']]
        if any(type(n) is not int or n < 32 for n in shape) or shape[0]*shape[1] > 250_000_000:
            raise ValueError('Native union exceeds supported geometry/capacity')
        if set(native.get('science', {})) != keys: raise RuntimeError('Incomplete native SCI capture')
        rows = {k: _owned(v['fits'], out) for k, v in native['science'].items()}
        if len(set(rows.values())) != 8: raise RuntimeError('Native SCI captures are not distinct')
        statistics = {k: _stats(p, shape) for k, p in rows.items()}
        seals = {k: sha256_file(p) for k, p in rows.items()}
        record['registration'] = dict(receipt=str(out/'native-receipt.json'),
            receipt_sha256=sha256_file(out/'native-receipt.json'), canvas=canvas,
            images={k:dict(path=str(p), sha256=seals[k], statistics=statistics[k]) for k,p in rows.items()})
        qa_root = root/'same_band'; qa_root.mkdir()
        prechecks = []
        for band in BANDS:
            job.log('Checking both '+band+' panels', 'Star mosaic overlap '+band)
            pair = [rows[f'panel{i}_{band}'] for i in (1, 2)]
            crop = common_crop(pair, margin=16, minimum_retained_fraction=.001)
            work = qa_root/band; work.mkdir()
            proxies = []
            for i, p in enumerate(pair, 1):
                proxy = work/f'panel{i}.fit'; _crop_copy(job, p, proxy, crop, band); proxies.append(proxy)
            qa = verify_registration(*proxies, work/'stellar', cancel_event=job.cancel_event)
            qa['comparison'] = band
            qa['mosaic_overlap'] = dict(band=band, support_scope=SUPPORT)
            qa['inferred_overlap'] = dict(bottom_origin_crop=crop, support_scope=SUPPORT)
            atomic_json(work/'qa.json', qa, immutable=True)
            prechecks.append(qa); job.geometry_qa.append(qa); job.write_state()
        record['same_band_qa'] = prechecks
        atomic_json(root/'same-band-checks.json', prechecks, immutable=True)
        pre_accepted = _quality_gate(prechecks, params['purpose'])
        if not pre_accepted: job.quality_warnings.append('Same-band geometry not accepted; explicit inspection copy remains unaccepted.')
        merged, merge_records = {}, {}
        record['merges'] = merge_records
        canvas_sha = hashlib.sha256(_canonical(canvas).encode()).hexdigest()
        for band in BANDS:
            pair = [rows[f'panel{i}_{band}'] for i in (1, 2)]
            if band == 'L' and params['luminance_merge'] == 'gradient_domain':
                work = root/'merge_L'; work.mkdir()
                output = work/'native_linear.fit'; g = params['luminance_gmm']
                request = dict(inputs=[dict(path=str(p), sha256=seals[f'panel{i}_{band}'],
                        signal_linearity='linear', grid_sha256=canvas_sha) for i,p in enumerate(pair,1)],
                    shape=shape, band=band, output=str(output), mask_output=str(work/'native_mask.fit'),
                    receipt=str(work/'native-receipt.json'), parameters=dict(combination=g['combination'].lower(),
                        shrink_radius=g['shrink'], feather_radius=g['feather']), qualifications=list(job.quality_warnings))
                result = _native(job, root/'merge-L-call', render_native_merge(request), work/'native-receipt.json')
                merged[band] = _owned(result['output'], work)
                if merged[band] != output.resolve(): raise RuntimeError('Native L output identity differs')
                _stats(merged[band], shape)
                merge_records[band] = dict(method='gradient_domain', receipt=str(work/'native-receipt.json'),
                    receipt_sha256=sha256_file(work/'native-receipt.json'))
            else:
                result = prepare_overlap_pair(job, pair, root/('overlap_'+band), feather=params['rgb_feather'])
                merged[band] = Path(result['output'])
                merge_records[band] = dict(method='overlap_feather', **result)
                for q in result['qualifications']:
                    if q not in job.quality_warnings: job.quality_warnings.append(q)
            for i,p in enumerate(pair,1):
                if sha256_file(p) != seals[f'panel{i}_{band}']: raise RuntimeError('Registered merge source changed')
        record['merges'] = merge_records
        lshape = _stats(merged['L'])['shape']
        layer_out = root/'aligned_layers'
        layer_packet = dict(reference=dict(path=str(merged['L']), sha256=sha256_file(merged['L'])),
            layers={b:dict(path=str(merged[b]), sha256=sha256_file(merged[b])) for b in 'RGB'},
            shape=lshape, output_dir=str(layer_out), receipt=str(layer_out/'native-receipt.json'),
            qualifications=list(job.quality_warnings))
        layer_seals = {b: sha256_file(p) for b,p in merged.items()}
        job.log('Aligning assembled RGB layers to luminance', 'Star mosaic final layers')
        aligned_native = _native(job, root/'layer-call', render_layer_match(layer_packet), layer_out/'native-receipt.json')
        if set(aligned_native.get('science', {})) != {'R','G','B'}: raise RuntimeError('Incomplete final native layers')
        aligned = {b:_owned(aligned_native['science'][b]['fits'], layer_out) for b in 'RGB'}
        aligned['L'] = merged['L']
        for band,p in aligned.items(): _stats(p, lshape)
        for b,p in merged.items():
            if sha256_file(p) != layer_seals[b]: raise RuntimeError('Layer registration input changed')
        record['final_layer_receipt'] = dict(path=str(layer_out/'native-receipt.json'), sha256=sha256_file(layer_out/'native-receipt.json'))
        crop = common_crop(list(aligned.values()), margin=16, minimum_retained_fraction=.5)
        cropped = {}; channels = root/'channels'; channels.mkdir()
        for band,p in aligned.items():
            dest = channels/(band+'_linear.fit'); _crop_copy(job, p, dest, crop, band); cropped[band] = dest
        final = []
        for band in 'RGB':
            job.log('Checking final '+band+' against luminance', 'Star mosaic final geometry '+band)
            qa = verify_registration(cropped['L'], cropped[band], root/('final_'+band), cancel_event=job.cancel_event)
            qa['comparison'] = 'L_to_'+band; final.append(qa); job.geometry_qa.append(qa); job.write_state()
        record['final_geometry_qa'] = final
        atomic_json(root/'final-checks.json', final, immutable=True)
        final_accepted = _quality_gate(final, params['purpose'])
        accepted = pre_accepted and final_accepted and params['purpose'] == 'strict'
        if not final_accepted: job.quality_warnings.append('Final RGB-to-L geometry not accepted; explicit inspection output remains unaccepted.')
        products = job.dir/'products'; products.mkdir(exist_ok=True)
        x,bottom,width,height = crop
        header = fits.Header(dict(SIMPLE=True, BITPIX=-32, NAXIS=3, NAXIS1=width,
                                 NAXIS2=height, NAXIS3=3, AF_LIN=True, FILTER='RGB'))
        unit = job.config['mosaic_band_units']['R']
        if unit: header['BUNIT'] = unit
        header['HISTORY'] = 'Explicit native star/overlap mosaic; channels copied unchanged; no celestial WCS/SPCC/stretch assertion.'
        if not accepted: header['AFQUAL'] = 'NOT_ACCEPTED'
        rgb = products/'RGB_linear.fit'; writer = fits.StreamingHDU(str(rgb), header)
        try:
            for band in 'RGB':
                with fits.open(cropped[band], memmap=True) as hdus:
                    for y in range(0,height,128):
                        job.check_cancel(); block = np.asarray(hdus[0].section[y:min(y+128,height),:], dtype=np.float32)
                        if not np.isfinite(block).all(): raise ValueError('Nonfinite RGB export')
                        writer.write(block)
            if not writer.writecomplete: raise RuntimeError('Incomplete RGB export')
        finally: writer.close()
        # L also receives a fresh minimal header and explicit unaccepted marker.
        lum = products/'L_linear.fit'
        _crop_copy(job, cropped['L'], lum, [0,0,width,height], 'L')
        if not accepted:
            with fits.open(lum, mode='update', memmap=False) as hdus: hdus[0].header['AFQUAL'] = 'NOT_ACCEPTED'
        candidates = [
            _candidate(job, rgb, 'Linear RGB star mosaic' if accepted else 'Linear RGB inspection — not accepted', accepted),
            _candidate(job, lum, 'Separate linear luminance' if accepted else 'Separate linear luminance inspection', accepted)]
        job.verify_sources(cancellable=False)
        sources_verified = True
        for product in candidates:
            if sha256_file(job.dir/product['relative']) != product['sha256']:
                raise RuntimeError('Mosaic output changed during publication preparation')
            product['source_integrity'] = 'all selected original source hashes unchanged'
        with job.state_lock:
            job.check_cancel()
            job.products.extend(candidates)
            job.write_state()
        record.update(status='completed_with_qualifications', accepted_mosaic=accepted,
            geometry_accepted=pre_accepted and final_accepted,
            crop=dict(bottom_origin=crop, support_scope=SUPPORT),
            outputs={k:dict(path=str(p),sha256=sha256_file(p)) for k,p in [('RGB',rgb),('L',lum)]})
    except BaseException as exc:
        failure = exc
        record.update(status='cancelled' if isinstance(exc, (Cancelled, ResourceCancelled)) else 'failed',
                      error=str(exc), error_type=type(exc).__name__)
    finally:
        try:
            if not sources_verified: job.verify_sources(cancellable=False)
            record['sources_unchanged'] = True
        except BaseException as exc:
            record['source_after_error'] = str(exc)
            if failure is None:
                failure = exc; record.update(status='failed', error=str(exc), error_type=type(exc).__name__)
        record.update(finished=utc_now(), geometry_qa=list(job.geometry_qa), qualifications=list(job.quality_warnings))
        try:
            atomic_json(job.dir/'mosaic-report.json', record, immutable=True)
            job.mosaic_report = dict(relative='mosaic-report.json', sha256=sha256_file(job.dir/'mosaic-report.json'))
        except BaseException as exc:
            if failure is None: failure = exc
    if failure is not None: raise failure
    with job.state_lock:
        job.check_cancel()
        job.status = 'completed_with_warnings' if job.quality_warnings else 'completed'
        job.log('Linear RGB and separate L saved; inspect actual quality and upstream qualifications', 'Star mosaic completed')
    return record
