"""Ordered L/SIP + relative-H projection with one analytic Lanczos sampling.

This module is staged; callers must bind the exact reviewed canonical evidence.
It does not claim bitwise equivalence with Siril/OpenCV's phase-table kernel.
"""
from pathlib import Path
import hashlib
import json
import time
import numpy as np
from astropy.io import fits
from astropy.wcs import WCS
from provenance import atomic_json, sha256_file, utc_now
from resources import heavy_stage, retained_native_admission, require_disk
from mosaic_projection import identity, clean_header
from mosaic_anchor_geometry import (POLICY, bind_band_to_l, bind_retained_l_solution,
                                    array_homography, inverse_anchor, projective, union_grid)


def project_anchored_union(job, images, source_domains, *, baseline_only=False, _basis=None):
    from analytic_sampler import AnalyticSampler, POLICY as sampler_policy
    project = job.dir.parent.parent
    parents = job.config['mosaic_parents']
    expected_relative = job.config['mosaic_relative_bindings']
    relative = {}
    for i, parent in enumerate(parents, 1):
        for band, binding in bind_band_to_l(project, parent).items():
            relative[f'panel{i}_{band}'] = {**binding, 'panel': f'panel{i}'}
    if relative != expected_relative:
        raise ValueError('Within-panel geometry changed after mosaic review')
    expected = job.config['mosaic_anchor_basis']
    if expected.get('mode') == 'retained_verified_l_component':
        basis = bind_retained_l_solution(project, parents, job.config['source_bindings'], candidate_id=expected['run_id'])
        if basis != expected:
            raise ValueError('Retained L component changed after mosaic review')
    elif expected.get('mode') == 'fresh_owned_l_solve':
        # Internal recursion may reuse this invocation's just-acquired basis.
        # There is no HTTP/client-provided basis override.
        basis = _basis if _basis is not None else solve_new_l_basis(job, images)
    else:
        raise ValueError('Unknown reviewed L-anchor acquisition policy')
    grid = union_grid(basis['base_grid_header'], basis['anchors'], relative)
    sampler_dir = Path(__file__).parent/'native'
    library = sampler_dir/'libanalytic_lanczos4.dylib'
    build = json.loads((sampler_dir/'analytic-build.json').read_text())
    if sha256_file(library) != build['library_sha256']:
        raise ValueError('Reviewed analytic sampler library changed')
    component = job.config.get('mosaic_projection_component')
    refinement = None
    if job.config.get('mosaic_alignment_spec') is not None and not baseline_only:
        from mosaic_affine_refinement import estimate_common_plane_affines
        from mosaic_affine_geometry import refined_grid, POLICY as refined_policy
        baseline = project_anchored_union(job, images, source_domains, baseline_only=True, _basis=basis)
        job.log('Estimating the same affine model for all four bands from overlap stars', 'Mosaic stellar refinement')
        with heavy_stage(cancel_event=job.cancel_event, label='Mosaic overlap-star refinement'):
            retained_native_admission(job.dir/'mosaic-affine-admission.json', project=project)
            refinement = estimate_common_plane_affines(job, baseline)
        grid = refined_grid(grid, refinement['transforms_by_key'])
        projection_policy = refined_policy
    else:
        projection_policy = POLICY
    if component is not None and refinement is None:
        from mosaic_projection_reuse import reuse_projection
        job.log('Verifying the saved projection; all four bands will be checked again', 'Mosaic projection reuse')
        return reuse_projection(job, component, images, source_domains, basis, relative, grid, build)
    wout = WCS(fits.Header(grid['wcs_header']), naxis=2)
    stage = job.dir/('mosaic_refined_projection' if refinement else 'mosaic_anchor_projection')
    stage.mkdir(exist_ok=False)
    receipt = {'policy': projection_policy, 'sampler': sampler_policy, 'started': utc_now(),
               'status': 'preparing', 'anchors': basis, 'relative_geometry': relative,
               'grid': grid, 'sources': {}, 'panels': {}, 'timing': {},
               'scientific_interpolation_passes': 1,
               'qualifications': ['Retained decimal native H precision; anchor/relative mapping still needs actual stellar QA.',
                                  'Analytic Lanczos4 F64 accumulation to F32, not Siril/OpenCV bitwise-equivalent.',
                                  'Resampling is not area-flux-conserving and introduces correlated noise.',
                                  'Independent original geometric domains do not certify calibration or absence of detector defects.']}
    receipt['sampler_build'] = build
    if refinement:
        receipt['refinement'] = {'receipt': refinement['receipt'],
                                 'receipt_sha256': sha256_file(refinement['receipt']),
                                 'transforms_by_key': refinement['transforms_by_key']}
        receipt['qualifications'].extend([
            'The native affine fit uses once-projected measurement proxies; final science is sampled from the original masters.',
            'Overlap-derived affine correction extrapolates across unique panel area; geometry and PSF checks remain necessary.',
            'Independent QA is not a declared held-out star experiment.'])
    sampler = AnalyticSampler(library)
    h, width = grid['shape']
    require_disk(h*width*5*len(images)+64*width*64, path=stage)
    failure = None
    started = time.perf_counter()
    mapping_seconds = sampling_seconds = 0.
    skipped_tiles = 0
    with heavy_stage(cancel_event=job.cancel_event, label='L-anchored mosaic sampling'):
        try:
            retained_native_admission(stage/'admission.json', project=project)
            for key, path in images.items():
                job.check_cancel()
                if key not in relative or source_domains.get(key, {}).get('kind') != 'binary_mask':
                    raise ValueError('Every anchored source needs its own independent mask')
                receipt['sources'][key] = {'before': identity(path),
                                            'domain_before': identity(source_domains[key]['path'])}
                if receipt['sources'][key]['before']['sha256'] != job.config['source_bindings'][key]['expected_sha256']:
                    raise ValueError('Anchored scientific source changed after review')
                spec = source_domains[key]
                if receipt['sources'][key]['domain_before']['sha256'] != spec.get('sha256'):
                    raise ValueError('Independent source domain differs from its generated proof')
                raw_receipt = Path(spec['receipt_path']).read_bytes()
                if hashlib.sha256(raw_receipt).hexdigest() != spec.get('receipt_sha256'):
                    raise ValueError('Independent domain proof changed')
                proof = json.loads(raw_receipt)
                if (proof.get('domain_sha256') != spec['sha256']
                        or Path(proof.get('domain_path', '')).resolve() != Path(spec['path']).resolve()
                        or proof.get('image_sha256', proof.get('cropped_image_sha256')) != job.config['source_bindings'][key]['expected_sha256']):
                    raise ValueError('Independent source domain is not bound to this scientific source')
            for panel in basis['anchors']:
                keys = [key for key in images if relative[key]['panel'] == panel]
                handles, writers = {}, {}
                wanchor = WCS(fits.Header(basis['anchors'][panel]['wcs_header']), naxis=2)
                inverses = {k: np.linalg.inv(array_homography(relative[k])) for k in keys}
                # Equal maps share the expensive SIP inversion. The fixed first
                # panel retains one map for all four bands; distinct fitted
                # second-panel maps must never incorrectly share that result.
                groups = {}
                if refinement:
                    from mosaic_affine_geometry import inverse_refined_points
                    for key in keys:
                        matrix = np.asarray(refinement['transforms_by_key'][key], dtype=np.float64)
                        groups.setdefault(tuple(matrix.ravel()), []).append(key)
                else:
                    groups[tuple(np.eye(3).ravel())] = keys
                group_maps = [(np.linalg.inv(np.asarray(coefficients).reshape(3, 3)), members)
                              for coefficients, members in groups.items()]
                boxes = [grid['source_bounds_on_base_grid'][k] for k in keys]
                bx = [min(b[0][0] for b in boxes)-grid['origin_xy'][0], max(b[0][1] for b in boxes)-grid['origin_xy'][0]]
                by = [min(b[1][0] for b in boxes)-grid['origin_xy'][1], max(b[1][1] for b in boxes)-grid['origin_xy'][1]]
                last_notice = -1
                try:
                    for key in keys:
                        src = fits.open(images[key], memmap=True, do_not_scale_image_data=True)
                        domain = fits.open(source_domains[key]['path'], memmap=True, do_not_scale_image_data=True)
                        handles[key] = (src, domain)
                        if (src[0].data.dtype.kind != 'f' or src[0].data.dtype.itemsize != 4
                                or src[0].shape != domain[0].shape or domain[0].data.dtype != np.dtype('uint8')
                                or list(src[0].shape) != relative[key]['source_shape']):
                            raise ValueError('Anchored SCI/domain dimensions or encoding differ')
                        header = clean_header(src[0].header, (h, width))
                        # Remove obsolete per-source WCS/distortion. Preserve units/filter,
                        # but never source exposure as uniform mosaic exposure metadata.
                        for card in list(header):
                            if (card.startswith(('CTYPE','CRPIX','CRVAL','CDELT','CUNIT','PC','CD','A_','B_','AP_','BP_'))
                                    or card in {'LONPOLE','LATPOLE','WCSAXES','PLTSOLVD','EXPTIME','EXPOSURE','LIVETIME','NCOMBINE','STACKCNT'}):
                                del header[card]
                        header.extend(fits.Header(grid['wcs_header']), update=True)
                        header['HISTORY'] = ('AstroFlow L-anchor/SIP, relative-H and stellar affine; original donors sampled once'
                                             if refinement else 'AstroFlow exact L-anchor/SIP and relative-H chain; one analytic Lanczos4 sampling')
                        sci_path, mask_path = stage/(key+'.fit'), stage/(key+'_domain.fit')
                        mask_header = fits.Header({'SIMPLE':True,'BITPIX':8,'NAXIS':2,'NAXIS1':width,'NAXIS2':h})
                        mask_header.extend(fits.Header(grid['wcs_header']), update=True)
                        writers[key] = (fits.StreamingHDU(str(sci_path), header), fits.StreamingHDU(str(mask_path), mask_header))
                        receipt['panels'][key] = {'image': str(sci_path), 'valid_mask': str(mask_path),
                                                  'source_sha256': receipt['sources'][key]['before']['sha256'],
                                                  'support_policy': 'All 64 original-source Lanczos4 donors lie in the independent source domain',
                                                  'placement_xy': [0, 0]}
                    for y0 in range(0, h, 64):
                        job.check_cancel()
                        nrows = min(64, h-y0)
                        output = {k: np.zeros((nrows, width), np.float32) for k in keys}
                        valid = {k: np.zeros((nrows, width), np.uint8) for k in keys}
                        for x0 in range(0, width, 1024):
                            job.check_cancel()
                            ncols = min(1024, width-x0)
                            if x0+ncols-1 < bx[0] or x0 > bx[1] or y0+nrows-1 < by[0] or y0 > by[1]:
                                skipped_tiles += 1
                                continue  # Conservative full-source bounds prove no valid donor here.
                            yy, xx = np.mgrid[y0:y0+nrows, x0:x0+ncols]
                            points = np.column_stack([xx.ravel(), yy.ravel()]).astype(np.float64)
                            for inverse_correction, group_keys in group_maps:
                                tm = time.perf_counter()
                                query = (inverse_refined_points(points, grid, inverse_correction)
                                         if refinement else points)
                                lpoints = inverse_anchor(wout, wanchor, query)
                                mapping_seconds += time.perf_counter()-tm
                                for key in group_keys:
                                    original = projective(inverses[key], lpoints)
                                    tx = np.ascontiguousarray(original[:, 0]);ty = np.ascontiguousarray(original[:, 1])
                                    tm = time.perf_counter()
                                    sampled, supported = sampler.sample(handles[key][0][0].data, handles[key][1][0].data,
                                                                        tx, ty, output_rows=nrows)
                                    sampling_seconds += time.perf_counter()-tm
                                    output[key][:, x0:x0+ncols] = sampled.reshape(nrows, ncols)
                                    valid[key][:, x0:x0+ncols] = supported.reshape(nrows, ncols)
                        for key in keys:
                            writers[key][0].write(output[key]);writers[key][1].write(valid[key])
                        notice = min(4, (y0+nrows)*4//h)
                        if notice != last_notice:
                            job.log(panel+': '+str(y0+nrows)+'/'+str(h)+' destination rows sampled', 'Mosaic anchored sampling')
                            last_notice = notice
                    for key, pair in writers.items():
                        if any(not writer.writecomplete for writer in pair):
                            raise ValueError('Incomplete anchored projection output')
                finally:
                    for pair in writers.values():
                        for writer in pair:writer.close()
                    for pair in handles.values():
                        for handle in pair:handle.close()
            for key, item in receipt['panels'].items():
                job.check_cancel()
                item['image_sha256'] = sha256_file(item['image'])
                item['mask_sha256'] = sha256_file(item['valid_mask'])
            receipt['status'] = 'projected_pending_independent_geometry'
        except BaseException as exc:
            failure = exc
            receipt.update(status='failed', error=str(exc), error_type=type(exc).__name__)
        finally:
            for key, record in receipt['sources'].items():
                try:
                    record['after'] = identity(images[key]);record['domain_after'] = identity(source_domains[key]['path'])
                    record['unchanged'] = record['before'] == record['after']
                    record['domain_unchanged'] = record['domain_before'] == record['domain_after']
                    if not record['unchanged'] or not record['domain_unchanged']:
                        raise ValueError('Anchored SCI or domain changed during sampling')
                except BaseException as exc:
                    failure = exc;receipt.update(status='failed', error=str(exc), error_type=type(exc).__name__)
            receipt['timing'] = {'wall_seconds':time.perf_counter()-started,
                                 'full_sip_maps_seconds':mapping_seconds,'analytic_sampling_seconds':sampling_seconds,'provably_empty_tiles_skipped':skipped_tiles}
            receipt['finished'] = utc_now()
            atomic_json(stage/'receipt.json', receipt, immutable=True)
    if failure:
        raise failure
    return {'grid':grid,'panels':receipt['panels'],'receipt':str(stage/'receipt.json')}


def solve_new_l_basis(job, images):
    """Read existing local L-anchor WCS; no source solve is performed."""
    from astrometric_registration import _wcs_record
    stage=job.dir/'mosaic_anchor_solve'
    stage.mkdir(exist_ok=False)
    keys=['panel1_L','panel2_L']
    evidence={'policy':'already-local-two-l-wcs-v1','started':utc_now(),'source_before':{},'anchors':{}}
    failure=None
    try:
        for i,key in enumerate(keys,1):
            path=Path(images[key])
            evidence['source_before'][key]=identity(path)
            with fits.open(path,memmap=True) as source:
                w=WCS(source[0].header,naxis=2)
                if w.sip is None or not 2<=w.sip.a_order<=5:
                    raise ValueError('Supply already-calibrated local L images with complete SIP WCS; no solving is performed')
                _wcs_record(path,sip_order=w.sip.a_order)
                header=dict(w.to_header(relax=True))
                evidence['anchors'][f'panel{i}']={'source_key':key,'source_sha256':evidence['source_before'][key]['sha256'],
                    'wcs_header':header,'metadata_path':str(path),'metadata_sha256':sha256_file(path),
                    'spatial_shape':list(source[0].shape)}
        first=WCS(fits.Header(evidence['anchors']['panel1']['wcs_header']),naxis=2)
        core=WCS(first.wcs.to_header(),naxis=2);core.wcs.ctype=['RA---TAN','DEC--TAN']
        evidence.update(mode='fresh_owned_l_solve',input_basis='already-local calibrated WCS; legacy mode key retained',base_grid_header=dict(core.to_header(relax=True)),status='local_wcs_validated_pending_geometry')
    except BaseException as exc:
        failure = exc
        evidence.update(status='failed',error=str(exc),error_type=type(exc).__name__)
    finally:
        for key, before in evidence['source_before'].items():
            try:
                after=identity(images[key]);evidence.setdefault('source_after',{})[key]=after
                if before!=after:raise ValueError('L scientific source changed during owned solve')
            except BaseException as exc:
                evidence.setdefault('after_audit_errors', []).append({'source':key,'error':str(exc),'error_type':type(exc).__name__})
                evidence['status']='failed'
                if failure is None:
                    failure=exc;evidence.update(error=str(exc),error_type=type(exc).__name__)
        evidence['finished']=utc_now();atomic_json(stage/'receipt.json',evidence,immutable=True)
    if failure:
        raise failure
    return evidence
