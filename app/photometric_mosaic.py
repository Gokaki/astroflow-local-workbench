"""Versioned photometric GMM wire and existing shared-workflow integration.

Root supplies the actual public Siril normalize_settings callable. No client
paths, scalar fit results, runtime/native actions, dependency lookup or IO here.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re

PHOTOMETRIC_GMM_READY = True
METHOD = 'shared_panel_photometric_gmm'
VERSION = 'shared-photometric-gmm-v1'
POLICY = 'shared-public-siril-photometry-relative-constant-gmm-v1'
BANDS = ('L', 'R', 'G', 'B')
ALIGNMENT_KEYS = {'purpose', 'common_shift', 'solver_hint_overrides'}
ROW_KEYS = {'path', 'sha256', 'kind', 'mask_path', 'mask_sha256'}


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':'), allow_nan=False)


def request_digest(request):
    # Match mosaic_jobs.request_digest: preserve the submitted UUID identity.
    # Normalization belongs to fresh Review/Start preparation, not recovery.
    return hashlib.sha256(canonical(request).encode()).hexdigest()


def normalize_request(request, *, normalize_photometry):
    """Return normalized new wire and the existing geometry-only request.

    The second value is internal prepare_shared_mosaic compatibility, never the
    public recipe or request-ledger input. Its feather64 is unused by the GMM
    merge branch; old Siril shared recipes keep their actual feather unchanged.
    """
    from shared_mosaic_jobs import normalize_settings as normalize_alignment
    from native_mosaic_jobs import settings as normalize_native
    if (type(request) is not dict
            or set(request) not in ({'method','version','panel_job_ids','settings'},
                                    {'method','version','panel_job_ids','settings','resume_geometry_from'})
            or request['method'] != METHOD or request['version'] != VERSION):
        raise ValueError('Choose the supported versioned photometric GMM method')
    ids = request['panel_job_ids']
    if (type(ids) is not list or len(ids) != 2
            or any(type(v) is not str or re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{6}', v) is None for v in ids)
            or ids[0] == ids[1]):
        raise ValueError('Choose two different recorded supplied L/R/G/B bundles')
    params = request['settings']
    if type(params) is not dict or set(params) != {'alignment', 'gmm', 'photometry', 'relative_offset'}:
        raise ValueError('Choose alignment, native blending, aperture and relative-level settings')
    alignment = params['alignment']
    if type(alignment) is not dict or set(alignment) != ALIGNMENT_KEYS:
        raise ValueError('Choose explicit alignment checks, panel positioning and solver hints')
    old = normalize_alignment(dict(feather=64, **deepcopy(alignment)))
    gmm = params['gmm']
    if type(gmm) is not dict or type(gmm.get('combination')) is not str:
        raise ValueError('Choose a native GMM combination')
    gmm = normalize_native(gmm)
    # Pass through the SAME production public estimator validator. No copied
    # numeric rules/defaults or different browser/server interpretation.
    if type(params['photometry']) is not dict:
        raise ValueError('Choose explicit aperture settings')
    photometry = normalize_photometry(deepcopy(params['photometry']))
    offset = params['relative_offset']
    if type(offset) is not str or offset not in ('none', 'reviewed_overlap_constant'):
        raise ValueError('Choose no offset or one measured relative overlap level')
    clean_alignment = {key: deepcopy(old[key]) for key in sorted(ALIGNMENT_KEYS)}
    normalized = dict(method=METHOD, version=VERSION, panel_job_ids=list(ids),
        settings=dict(alignment=clean_alignment, gmm=gmm, photometry=photometry, relative_offset=offset))
    if 'resume_geometry_from' in request:
        resume = request['resume_geometry_from']
        if type(resume) is not str or re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{6}',resume) is None:
            raise ValueError('Choose one recorded shared alignment to continue')
        normalized['resume_geometry_from'] = resume
    geometry_request = dict(method='shared_panel_astrometry_overlap',
        panel_job_ids=list(ids), settings=old)
    return normalized, geometry_request


def canonical_band_pair(rows, band):
    """Select one ordered pair from CURRENT verified shared projection rows.

    Server-only input, immediately after shared projection/optional common
    shift. This does not resolve cached reports, certify shape/domain samples,
    hash content, or replace the caller's current source/domain audits.
    Existing pair helper validates the actual samples/formats/support again.
    """
    from masked_siril_overlap import _sources
    if type(band) is not str or band not in BANDS or type(rows) is not dict:
        raise ValueError('Choose one canonical mosaic band')
    pair = []
    for panel in (1, 2):
        row = rows.get('panel'+str(panel)+'_'+band)
        if type(row) is not dict or not ROW_KEYS <= set(row):
            raise ValueError('Current shared SCI/domain record is incomplete')
        pair.append({key: deepcopy(row[key]) for key in ROW_KEYS})
    pair = _sources(pair)
    paths = [row['path'] for row in pair]
    masks = [row['mask_path'] for row in pair]
    if paths[0] == paths[1] or masks[0] == masks[1] or set(paths) & set(masks):
        raise ValueError('Independent ordered SCI/domain sources are required')
    # Require already-canonical paths without resolving/stating original files
    # at this pure handoff. Normal source authority stays with the caller.
    if any(str(Path(p)) != p for p in paths+masks):
        raise ValueError('Use canonical source records, not path aliases')
    return pair


QUALIFICATIONS = [
    'Public Siril aperture photometry measures one relative stellar scale per band in the overlap; no private PhotometricMosaic code is used.',
    'Optional overlap-level matching subtracts one measured constant after the F32 multiplier store; it is not absolute sky or a spatial gradient model.',
    'Native GradientMergeMosaic requires positive supported inputs; common reversible power-of-two input preparation is verified, without clipping or pedestal.',
    'Native output gauge, including its inter-band relationship, is unverified; no guessed input-scale inverse is applied to the output.',
]


def extra_dependencies():
    import importlib.util
    names = ('photometric_mosaic', 'stellar_photometry', 'shared_radiometry', 'aperture_recovery',
             'native_gmm_pair', 'gmm_primary_export', 'native_mosaic_merge',
             'native_mosaic_jobs', 'engine', 'resources', 'pixinsight_adapter', 'shared_geometry_resume')
    result = {}
    for name in names:
        spec = importlib.util.find_spec(name)
        if spec is None or spec.origin is None:
            raise ValueError('Photometric mosaic dependency unavailable: '+name)
        path = Path(spec.origin).resolve()
        result[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def prepare_photometric_mosaic(request, project):
    from stellar_photometry import normalize_settings
    from shared_mosaic_jobs import prepare_shared_mosaic, QUALIFICATIONS as old_qualifications
    clean, geometry_request = normalize_request(request, normalize_photometry=normalize_settings)
    # A server-only description override keeps every real ancestor warning.
    current_quals = [q for i,q in enumerate(old_qualifications) if i not in (4,5)]+QUALIFICATIONS
    config, evidence = prepare_shared_mosaic(geometry_request, project,
                                            processing_qualifications=current_quals)
    quals = [q['message'] for q in config['scientific_qualifications']]
    config.update(name='Photometric matching + gradient merge',
                  photometric_gmm_policy=POLICY, photometric_gmm_settings=deepcopy(clean['settings']),
                  mosaic_request=clean, recipe_hash=hashlib.sha256(canonical(clean).encode()).hexdigest(),
                  scientific_qualifications=[dict(code='photometric_gmm_qualification',field='source',message=q) for q in quals])
    config['public_recipe']['mosaic'] = deepcopy(clean)
    config['shared_dependencies'].update(extra_dependencies())
    evidence.update(recipe_hash=config['recipe_hash'], steps=evidence['steps'][:4]+[
        'Measure relative star brightness with public Siril aperture photometry on the existing overlap region',
        'Apply the selected relative constant level and verified reversible native input preparation',
        'Native gradient merge; exact all-band independent-domain crop to linear RGB and separate luminance',
        'No DBE, SPCC, permanent stretch or luminance fusion in this job'])
    if clean.get('resume_geometry_from'):
        from shared_geometry_resume import prepare_shared_geometry_resume
        prepare_shared_geometry_resume(clean['resume_geometry_from'],config,evidence,project)
        evidence['steps']=['Reuse saved alignment and its inherited checks; no new solve, projection or alignment measurements']+evidence['steps'][4:]
    return config, evidence


def merge_and_export(job, rows, shape, grid_sha256, geometry, root, report, *, geometry_context=None):
    from shared_radiometry import build_shared_radiometry
    from native_gmm_pair import prepare_native_gmm_pair
    from gmm_primary_export import export_primary_gmm_merges
    from provenance import atomic_json
    if job.config.get('photometric_gmm_policy') != POLICY:
        raise ValueError('Versioned photometric GMM policy required')
    params = job.config['photometric_gmm_settings']
    # Shared translation rows retain documentary HDU/interpolation/quality fields.
    # The measurement/pair/export wire consumes exactly five canonical fields;
    # the enclosing shared report retains the complete original stage records.
    canonical_rows = {}
    for band in BANDS:
        for panel, row in zip(('panel1','panel2'),canonical_band_pair(rows,band)):
            canonical_rows[panel+'_'+band] = row
    rows = canonical_rows
    radiometry = build_shared_radiometry(job, rows, geometry, list(shape), grid_sha256,
        dict(photometry=params['photometry'],relative_offset=params['relative_offset']), root/'radiometry',
        geometry_context=geometry_context)
    report['radiometry'] = radiometry
    for q in radiometry['qualifications']:
        if q not in job.quality_warnings: job.quality_warnings.append(q)
    if radiometry['status'] != 'available_qualified' or set(radiometry['bands']) != set(BANDS):
        if radiometry.get('aperture_recovery') is not None:
            job.aperture_recovery=deepcopy(radiometry['aperture_recovery'])
        raise RuntimeError(radiometry.get('reason') or 'Four complete public stellar measurements are required; inspect the retained radiometry report')
    native = params['gmm']
    native_parameters = dict(combination=native['combination'].lower(),
        shrink_radius=native['shrink'],feather_radius=native['feather'])
    report['merges'] = {}
    for band in BANDS:
        job.check_cancel(); job.log('Public stellar matching and native gradient merge · '+band,'Gradient merge '+band)
        result = prepare_native_gmm_pair(job,canonical_band_pair(rows,band),root/(band+'_native_gmm'),
            shape=list(shape),grid_sha256=grid_sha256,band=band,
            radiometry=radiometry['bands'][band],parameters=native_parameters)
        report['merges'][band] = result
        for q in result['qualifications']:
            if q not in job.quality_warnings: job.quality_warnings.append(q)
        atomic_json(root/('merge-'+band+'.json'),result,immutable=True)
    bands = {b:dict(path=r['output'],sha256=r['output_sha256'],mapping=r['mapping'],
                   image_hdu_index=r['image_hdu_index']) for b,r in report['merges'].items()}
    return export_primary_gmm_merges(job,bands,list(shape),root/'products',
        domain_rows=rows,grid_sha256=grid_sha256,margin=16,minimum_retained_fraction=.5)
