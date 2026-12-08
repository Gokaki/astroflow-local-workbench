"""Native PI mosaics from original supplied masters, independent of old alignment.

Customer controls select recorded source bundles, not arbitrary paths or code.
Failed downstream panel processing does not invalidate its sealed source inputs.
"""
from pathlib import Path
from copy import deepcopy
import hashlib
import json
import re

from catalog import describe, image_header, bounded_header_identity, ARCHIVE
from archive_sources import bound_archive_source
from provenance import atomic_json, sha256_file, utc_now

POLICY = 'pixinsight-original-astrometry-gmm-v1'
BANDS = ('L', 'R', 'G', 'B')


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':'), allow_nan=False)


def _record(path):
    raw = Path(path).read_bytes()
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError('Source bundle record exceeds capacity')
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def _stamp(path):
    s = path.stat()
    return dict(device=s.st_dev, inode=s.st_ino, bytes=s.st_size,
                mtime_ns=s.st_mtime_ns, ctime_ns=s.st_ctime_ns)


def settings(value):
    if not isinstance(value, dict) or set(value) != {'combination', 'shrink', 'feather'}:
        raise ValueError('Choose the PixInsight mosaic combination and edge settings')
    if value['combination'] not in ('Average', 'Overlay'):
        raise ValueError('Choose Average or Overlay')
    for key, low, high in [('shrink', 1, 64), ('feather', 1, 256)]:
        if type(value[key]) is not int or not low <= value[key] <= high:
            raise ValueError(key + ' must be an integer between ' + str(low) + ' and ' + str(high))
    return deepcopy(value)


def review_digest(config):
    return hashlib.sha256(canonical({k: config[k] for k in
        ('mosaic_request', 'source_bindings', 'mosaic_parents', 'native_mosaic_settings',
         'native_mosaic_policy')}).encode()).hexdigest()


def bind_supplied_bundle_sources(ids, project):
    """Canonical original source selection, without a backend geometry claim."""
    if not isinstance(ids, list) or len(ids) != 2 or len(set(ids)) != 2 or any(
            not isinstance(i, str) or not re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{6}', i) for i in ids):
        raise ValueError('Select two different recorded L/R/G/B source bundles')
    project = Path(project).resolve(strict=True)
    roots = [project, ARCHIVE.resolve()]
    roots_file = project / 'diagnostics/imported-roots.json'
    if roots_file.exists():
        roots += [Path(p).resolve() for p in json.loads(roots_file.read_text())]
    records, bindings, channels, parents, qualifications = {}, {}, [], [], []
    seen_content, units = {}, {}
    for index, ident in enumerate(ids, 1):
        folder = project / 'runs' / ident
        state, _ = _record(folder / 'status.json')
        if state.get('id') != ident or state.get('status') not in {
                'completed', 'completed_with_warnings', 'failed', 'cancelled', 'interrupted'}:
            raise ValueError('Select a terminal run with sealed original supplied-master inputs')
        producer, producer_sha = _record(folder / 'execution.json')
        recipe = producer.get('public_recipe', {})
        inputs = producer.get('channels', [])
        if (producer.get('job_kind') or recipe.get('composition', {}).get('mode') != 'LRGB'
                or len(inputs) != 4 or {c.get('name') for c in inputs} != set(BANDS)):
            raise ValueError('Each source bundle must contain four supplied mono L/R/G/B masters')
        source_audit, _ = _record(folder / 'source-content-before.json')
        audited = {a['path']: a['sha256'] for a in source_audit}
        original_bindings = producer.get('source_bindings', {})
        parent = dict(job_id=ident, name=state.get('name'), target=recipe.get('target'),
                      producer_sha256=producer_sha, source_kind='supplied_original_xisf', sources={})
        for band in BANDS:
            c = next(c for c in inputs if c['name'] == band)
            if (c.get('input_stage') != 'integrated' or len(c.get('lights', [])) != 1
                    or c.get('input_state', {}).get('signal_linearity') != 'linear'
                    or c.get('input_state', {}).get('channel_layout') != 'mono'):
                raise ValueError('Native astrometric mosaics require declared linear mono integrated inputs')
            path = Path(c['lights'][0]).resolve(strict=True)
            if path.suffix.lower() != '.xisf' or not any(path.is_relative_to(root) for root in roots):
                raise ValueError('Select original supplied XISF masters within the imported roots')
            originals = [b for b in original_bindings.values() if b.get('path') == str(path)]
            if len(originals) != 1 or audited.get(str(path)) != originals[0].get('expected_sha256'):
                raise ValueError('Original supplied master lacks a sealed full source-content identity')
            before = _stamp(path)
            header_id = bounded_header_identity(path)
            if originals[0].get('header_identity') != header_id:
                raise ValueError('Original source header changed; inspect the current material again')
            h = image_header(path)
            row = describe(path, primary_header=h)
            observed_filter = str(h.get('FILTER') or '').strip().upper()
            aliases = {'L': {'L', 'LUM', 'LUMINANCE'}, 'R': {'R', 'RED'},
                       'G': {'G', 'GREEN'}, 'B': {'B', 'BLUE'}}
            if observed_filter and observed_filter not in aliases[band]:
                raise ValueError('Known source FILTER does not match the selected '+band+' channel')
            if (h.get('NAXIS3', 1) != 1 or h.get('_AF_SAMPLE_FORMAT') != 'Float32'
                    or re.search(r'rejection|mask|weight|background', str(h.get('_AF_PRIMARY_IMAGE', '')), re.I)):
                raise ValueError('Select the primary mono Float32 integration, not its rejection maps')
            if row.get('signal_linearity') == 'nonlinear':
                raise ValueError('A source now records nonlinear processing; linear mosaic is not applicable')
            archived = bound_archive_source(project, path, header_id)
            if archived and archived['sha256'] != audited[str(path)]:
                raise ValueError('Supplied source identities disagree')
            unit = str(h.get('BUNIT') or '').strip() or None
            if band in units and unit != units[band]:
                raise ValueError(band + ' intensity units differ across the two panels')
            units[band] = unit
            digest = audited[str(path)]
            if digest in seen_content:
                raise ValueError('Identical supplied masters cannot be counted as independent panels or filters')
            seen_content[digest] = str(path)
            if before != _stamp(path) or header_id != bounded_header_identity(path):
                raise ValueError('Source metadata changed during review')
            key = f'panel{index}_{band}'
            bindings[key] = dict(path=str(path), **before, header_identity=header_id,
                                 expected_sha256=digest)
            records[str(path)] = row
            channels.append(dict(name=key, lights=[str(path)], input_stage='integrated',
                                 input_state=deepcopy(c['input_state']),
                                 **{r: {'files': []} for r in ('bias', 'dark', 'flat', 'darkflat')}))
            parent['sources'][band] = dict(key=key, path=str(path), sha256=digest,
                exposure=dict(known_seconds=None, complete=False, retained_members=None,
                              scope='Upstream integration; original history retained, not a uniform whole-mosaic exposure.'))
            qualifications += c.get('state_provenance', {}).get('upstream_qualifications', [])
            declaration = c.get('state_provenance', {}).get('signal_linearity', {})
            if declaration.get('reason'): qualifications.append(declaration['reason'])
        parents.append(parent)
    if len({units[b] for b in ('R', 'G', 'B')}) != 1:
        raise ValueError('RGB bands have incompatible declared intensity units')
    return dict(records=records, bindings=bindings, channels=channels, parents=parents,
                qualifications=qualifications, units=units)


def prepare_native_mosaic(request, project):
    if not isinstance(request, dict) or set(request) != {'method', 'panel_job_ids', 'native_settings'} or request['method'] != 'pixinsight_gmm':
        raise ValueError('Choose two supplied-master source bundles and PixInsight settings')
    ids = request['panel_job_ids']
    if not isinstance(ids, list) or len(ids) != 2 or len(set(ids)) != 2 or any(
            not isinstance(i, str) or not re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{6}', i) for i in ids):
        raise ValueError('Select two different recorded L/R/G/B source bundles')
    params = settings(request['native_settings'])
    selected = bind_supplied_bundle_sources(ids, project)
    records, bindings, channels, parents, qualifications, units = (
        selected[k] for k in ('records', 'bindings', 'channels', 'parents', 'qualifications', 'units'))
    qualifications += [
        'Supplied WBPP integration masters: upstream calibration identities and physical adequacy are not independently authenticated. No second calibration or restacking is requested.',
        'Each original full PCL astrometric solution is used directly; earlier panel alignment outcomes remain on record and are not inherited as a new pass.',
        'PixInsight GradientMergeMosaic is a gradient-domain blend, not PhotometricMosaic or stellar photometric scaling. Inspect stellar brightness and residual background differences.',
        'Independent masks describe available supplied-master rectangles with an interpolation margin, not all original exposures or detector bad-pixel coverage.',
        'No DBE, SPCC, permanent stretch or luminance fusion is performed. Any later DBE requires its own verified valid-field crop.',
    ]
    normalized = dict(method='pixinsight_gmm', panel_job_ids=ids, native_settings=params)
    config = dict(job_kind='mosaic', workflow='mosaic', mode='LRGB', name='Native PixInsight LRGB mosaic',
        native_mosaic_policy=POLICY, native_mosaic_settings=params, mosaic_request=normalized,
        mosaic_parents=parents, source_bindings=bindings, channels=channels,
        mosaic_band_units=units, options={'memory_ratio': .5}, retry_policy='fresh_run',
        mosaic_projection_component=None, mosaic_alignment_spec=None, mosaic_inspection_projection=None,
        recipe_hash=hashlib.sha256(canonical(normalized).encode()).hexdigest(),
        scientific_qualifications=[dict(code='native_mosaic_qualification', field='source', message=q)
                                   for q in dict.fromkeys(qualifications)],
        public_recipe=dict(workflow='linear', target=parents[0]['target'] or 'Mosaic',
            acquisition_mode='supplied_channels', composition={'mode': 'LRGB'}, mosaic=normalized,
            output_intent={'signal_linearity': 'linear', 'separate_l_rgb': True}))
    evidence = dict(records=records, source_identity=bindings, recipe_hash=config['recipe_hash'], steps=[
        'Verify the eight original supplied XISF integrations',
        'Use full PixInsight astrometry and one shared native-resolution output grid',
        'Check four same-filter overlaps before merging',
        'Run native GradientMergeMosaic per filter with recorded edge settings',
        'Check color geometry and save common-cropped linear RGB and separate L'])
    return config, evidence


def _native(job, folder, script_text, *, receipt, timeout=3600):
    from pixinsight_adapter import PI
    folder.mkdir(parents=True, exist_ok=False)
    script = folder / 'process.js'
    script.write_text(script_text)
    job.command([PI, '--new', '--automation-mode', '--no-startup-scripts',
        '--no-startup-check-updates', '--no-startup-gui-messages', '--no-splash',
        '--run=' + str(script), '--force-exit'], folder, folder / 'stdout.log', timeout=timeout)
    result, _ = _record(receipt)
    if result.get('ok') is not True:
        raise RuntimeError('PixInsight: ' + str(result.get('error', 'native completion failed')))
    return result


def _native_grid(geometry):
    """Transport the authoritative native common grid to FITS, without refitting.

    Uses the exact MBC FITS-to-native-image convention. Original vendor keyword
    helpers may retain old source cards; those cards are not the grid authority.
    """
    import numpy as np
    from astropy.wcs import WCS
    width, height = geometry['width'], geometry['height']
    if (type(width) is not int or type(height) is not int or min(width, height) < 32
            or width * height > 250_000_000 or geometry.get('projection_code') != 'TAN'):
        raise ValueError('This native FITS transport requires a bounded common Gnomonic grid')
    image_to_plane = np.asarray(geometry['ref_I_G'], dtype=np.float64)
    if image_to_plane.shape != (3, 3) or not np.isfinite(image_to_plane).all():
        raise ValueError('Invalid native common-grid matrix')
    fits_to_image = np.array([[1., 0., -.5], [0., -1., height+.5], [0., 0., 1.]])
    fits_to_plane = image_to_plane @ fits_to_image
    if not np.allclose(fits_to_plane[2], [0, 0, 1], rtol=0, atol=1e-12):
        raise ValueError('Unexpected homogeneous common-grid matrix')
    cd = fits_to_plane[:2, :2]
    crpix = np.linalg.solve(cd, -fits_to_plane[:2, 2])
    crval = [geometry['projection_ra0_deg'], geometry['projection_dec0_deg']]
    if not np.isfinite(crval).all() or not np.isfinite(crpix).all():
        raise ValueError('Invalid native celestial reference')
    wcs = WCS(naxis=2)
    wcs.wcs.ctype = ['RA---TAN', 'DEC--TAN']
    wcs.wcs.cunit = ['deg', 'deg']
    wcs.wcs.crval, wcs.wcs.crpix, wcs.wcs.cd = crval, crpix, cd
    landmarks = geometry.get('reference_samples', [])
    if len(landmarks) != 5:
        raise ValueError('Native common-grid coordinate checks are missing')
    errors = []
    for point in landmarks:
        ra, dec = wcs.pixel_to_world_values(point['fits_x']-1, point['fits_y']-1)
        dra = ((float(ra)-point['ra_deg']+180) % 360)-180
        error = max(abs(dra), abs(float(dec)-point['dec_deg']))
        errors.append(error)
    if max(errors) > 1e-7:
        raise ValueError('Native/FITS common-grid celestial coordinates disagree')
    header = dict(wcs.to_header(relax=True))
    grid = dict(shape=[height, width], wcs_header=header,
        coordinate_checks={'native_landmarks': landmarks, 'max_error_deg': max(errors),
            'scope':'Metadata transport on this native common grid, not independent stellar accuracy.'})
    grid['sha256'] = hashlib.sha256(canonical({'shape':grid['shape'], 'wcs':header}).encode()).hexdigest()
    grid['grid_sha256'] = grid['sha256']
    return grid


def _domain(job, entry, grid, out):
    """Validate native independent F32 domain and emit exact binary U8.

    Does not infer coverage from SCI zeros. Records valid SCI <=0 separately
    because the selected GMM has an explicit <=0 transparency convention.
    """
    import numpy as np
    from astropy.io import fits
    from astropy.wcs import WCS
    source, mask = Path(entry['fits']), Path(entry['mask_fits'])
    expected = grid['shape']
    header = WCS(fits.Header(grid['wcs_header']), naxis=2).to_header(relax=True)
    h = fits.Header({'SIMPLE': True, 'BITPIX': 8, 'NAXIS': 2,
                     'NAXIS1': expected[1], 'NAXIS2': expected[0]})
    h.extend(header)
    h['HISTORY'] = 'Independent supplied-master array interior eroded 4 source pixels; native NN reprojection.'
    count, nonpositive, minimum, maximum = 0, 0, None, None
    writer = fits.StreamingHDU(str(out), h)
    try:
        with fits.open(source, memmap=True) as sci, fits.open(mask, memmap=True) as domain:
            if list(sci[0].shape) != expected or list(domain[0].shape) != expected:
                raise ValueError('Native projection and mask do not match their shared grid')
            if sci[0].header.get('BITPIX') != -32:
                raise ValueError('Native projection is not Float32')
            actual = WCS(sci[0].header, naxis=2).to_header(relax=True)
            if dict(actual) != dict(header):
                raise ValueError('Native projected bands do not share one WCS')
            for y in range(0, expected[0], 128):
                job.check_cancel()
                stop = min(y + 128, expected[0])
                m = np.asarray(domain[0].section[y:stop, :])
                a = np.asarray(sci[0].section[y:stop, :])
                if not np.isfinite(a).all() or not np.isin(m, [0, 1]).all():
                    raise ValueError('Native science/domain contains invalid samples')
                low, high = float(a.min()), float(a.max())
                minimum = low if minimum is None else min(minimum, low)
                maximum = high if maximum is None else max(maximum, high)
                selected = m == 1
                count += int(np.count_nonzero(selected))
                nonpositive += int(np.count_nonzero(selected & (a <= 0)))
                writer.write(m.astype(np.uint8))
        if not writer.writecomplete or not count:
            raise ValueError('Independent projected domain is incomplete or empty')
    finally:
        writer.close()
    return dict(image_path=str(source), image_sha256=sha256_file(source),
        mask_path=str(out), mask_sha256=sha256_file(out), supported_pixels=count,
        nonpositive_supported_pixels=nonpositive,
        minimum=minimum, maximum=maximum,
        support_scope='Supplied-master array interior + source margin/native NN, not all-raw-exposure coverage.')


def _common_header_copy(job, source, dest, grid, band, *, stage='Stock PixInsight GradientMergeMosaic'):
    """Retain the native output; write new F32 copy with canonical common WCS."""
    import numpy as np
    from astropy.io import fits
    from astropy.wcs import WCS
    height, width = grid['shape']
    h = fits.Header({'SIMPLE': True, 'BITPIX': -32, 'NAXIS': 2,
                     'NAXIS1': width, 'NAXIS2': height, 'FILTER': band, 'AF_LIN': True})
    h.extend(WCS(fits.Header(grid['wcs_header']), naxis=2).to_header(relax=True))
    unit = job.config.get('mosaic_band_units', {}).get(band)
    if unit:
        h['BUNIT'] = unit
    h['HISTORY'] = stage + '; canonical common MBC WCS attached to an unchanged sample copy.'
    writer = fits.StreamingHDU(str(dest), h)
    try:
        with fits.open(source, memmap=True) as hdus:
            if list(hdus[0].shape) != [height, width] or hdus[0].header.get('BITPIX') != -32:
                raise ValueError('Native merge output geometry or encoding differs')
            for y in range(0, height, 128):
                job.check_cancel()
                block = np.asarray(hdus[0].section[y:min(y + 128, height), :], dtype=np.float32)
                if not np.isfinite(block).all():
                    raise ValueError('Native merge contains nonfinite samples')
                writer.write(block)
        if not writer.writecomplete:
            raise ValueError('Incomplete merged sample copy')
    finally:
        writer.close()


def _union_mask(job, pair, grid, out, erosion):
    import numpy as np
    from astropy.io import fits
    from astropy.wcs import WCS
    from scipy.ndimage import binary_erosion
    h, w = grid['shape']
    header = fits.Header({'SIMPLE': True, 'BITPIX': 8, 'NAXIS': 2, 'NAXIS1': w, 'NAXIS2': h})
    header.extend(WCS(fits.Header(grid['wcs_header']), naxis=2).to_header(relax=True))
    # Blockwise erosion includes its halo, so seams between blocks are exact.
    writer = fits.StreamingHDU(str(out), header)
    union_count = 0
    try:
        with fits.open(pair[0]['mask_path'], memmap=True) as a, fits.open(pair[1]['mask_path'], memmap=True) as b:
            for y in range(0, h, 128):
                job.check_cancel()
                end, lo, hi = min(y + 128, h), max(0, y - erosion), min(h, y + 128 + erosion)
                union = np.zeros((end - y, w), bool)
                for hdus in (a, b):
                    block = np.asarray(hdus[0].section[lo:hi, :], dtype=bool)
                    trimmed = binary_erosion(block, iterations=erosion, border_value=0)
                    union |= trimmed[y-lo:end-lo, :]
                union_count += int(np.count_nonzero(union))
                writer.write(union.astype(np.uint8))
        if not writer.writecomplete or not union_count:
            raise ValueError('No complete supported mosaic union')
    finally:
        writer.close()
    return union_count


def run_native_mosaic(job):
    """Standard original-PCL geometry, then explicitly named stock GMM."""
    from native_mosaic_projection import render_native_mbc
    from native_mosaic_merge import render_native_merge
    from resources import require_disk
    from mosaic_overlap_qa import verify_overlap
    from mosaic_output import export_rgb_l
    from astropy.io import fits
    from astropy.wcs import WCS
    started = utc_now()
    root = job.dir / 'native_mosaic'
    root.mkdir(exist_ok=False)
    # Upper bound covers retained XISF/FITS/masks/merges plus QA and exports.
    atomic_json(root / 'capacity.json', require_disk(250_000_000 * 160, path=root,
                reserve_bytes=6 * 1024**3), immutable=True)
    items = []
    for key, binding in job.config['source_bindings'].items():
        h = image_header(binding['path'])
        items.append(dict(key=key, path=binding['path'], source_sha256=binding['expected_sha256'],
                          width=h['NAXIS1'], height=h['NAXIS2']))
    out = root / 'projection'
    packet = render_native_mbc(dict(items=items, output_dir=str(out)))
    atomic_json(root / 'projection-manifest.json', packet['manifest'], immutable=True)
    job.log('Using the eight original PCL solutions on one PixInsight grid', 'Native mosaic geometry')
    result = _native(job, root / 'mbc-call', packet['script'], receipt=out/'native-receipt.json')
    entries = result.get('outputs', [])
    if (len(entries) != 8 or {e.get('key') for e in entries} != set(job.config['source_bindings'])
            or any(e.get('ok') is not True for e in entries)):
        raise RuntimeError('Native common-grid projection is incomplete; partial files retained')
    grid = _native_grid(result['geometry'])
    atomic_json(root/'canonical-grid.json', grid, immutable=True)
    projected = {}
    for entry in entries:
        key = entry['key']
        if entry.get('source') != job.config['source_bindings'][key]['path']:
            raise RuntimeError('Native source identity differs from the reviewed original')
        for field in ('fits', 'xisf', 'mask_fits'):
            expected = out / (key + {'fits':'_ra.fit','xisf':'_ra.xisf','mask_fits':'_domain_F32.fit'}[field])
            if Path(entry[field]) != expected or not expected.is_file():
                raise RuntimeError('Native projection path differs from its owned artifact')
        # Preserve native exports; explicitly attach the shared authoritative
        # WCS to a new unchanged-sample working copy, never trust old source cards.
        canonical_fits = out/(key+'_common.fit')
        _common_header_copy(job, Path(entry['fits']), canonical_fits, grid, key[-1], stage='Native PixInsight astrometric reprojection')
        projected[key] = _domain(job, dict(entry, fits=str(canonical_fits)), grid, out/(key+'_domain.fit'))
        product = job.add_product(canonical_fits, key.replace('_', ' ')+' native projection — not a final mosaic',
                                  stage='native_astrometric_projection')
        product['geometry_acceptance'] = 'pending'
    atomic_json(root / 'projection-artifacts.json', projected, immutable=True)
    pairs = {band: [projected[f'panel{i}_{band}'] for i in (1, 2)] for band in BANDS}
    for band, pair in pairs.items():
        job.log('Checking the new '+band+' overlap', 'Native mosaic alignment')
        qa = verify_overlap(job, pair, band, grid)
        job.geometry_qa.append(qa)
        for i in (1, 2):
            relative = str(Path(projected[f'panel{i}_{band}']['image_path']).relative_to(job.dir))
            for product in job.products:
                if product['relative'] == relative:
                    product['geometry_acceptance'] = 'accepted_overlap' if qa.get('acceptable') else 'not_accepted'
        job.write_state()
    atomic_json(root/'geometry-checks.json', job.geometry_qa, immutable=True)
    if any(not q.get('acceptable') for q in job.geometry_qa):
        raise RuntimeError('Native original-astrometry mosaic geometry was not accepted; all eight projections and checks are retained')
    if any(p['nonpositive_supported_pixels'] for p in projected.values()):
        raise RuntimeError('The projected valid field includes zero/negative signal; native GMM treats these as transparent. Original projections retained; select a signed-data blend rather than silently discarding samples.')
    if any(p['minimum'] < 0 or p['maximum'] > 1 for p in projected.values()):
        raise RuntimeError('Projected FITS values are outside the verified native reader range [0,1]. Original projections retained; choose a signed-data blend rather than silently normalizing or clipping.')
    outputs, masks, band_receipts = {}, {}, {}
    params = job.config['native_mosaic_settings']
    for band, pair in pairs.items():
        work = root / ('merge_'+band)
        native_output, diagnostic = work/'native.fit', work/'native-mask.fit'
        request = dict(inputs=[dict(path=p['image_path'], sha256=p['image_sha256'], signal_linearity='linear', grid_sha256=grid['sha256']) for p in pair],
            shape=grid['shape'], band=band, output=str(native_output), mask_output=str(diagnostic), receipt=str(work/'native-receipt.json'),
            parameters=dict(combination=params['combination'].lower(), shrink_radius=params['shrink'], feather_radius=params['feather']),
            qualifications=list(job.quality_warnings))
        job.log('PixInsight gradient-domain merge · '+band, 'Native mosaic '+band)
        merged = _native(job, work, render_native_merge(request), receipt=work/'native-receipt.json')
        for p in pair:
            if sha256_file(p['image_path']) != p['image_sha256']:
                raise RuntimeError('Native merge input changed during processing')
        outputs[band], masks[band] = work/(band+'_union_linear.fit'), work/'union.fit'
        _common_header_copy(job, native_output, outputs[band], grid, band)
        supported = _union_mask(job, pair, grid, masks[band], params['shrink']+1)
        band_receipts[band] = dict(native=merged, supported_union_pixels=supported,
            image_sha256=sha256_file(outputs[band]), mask_sha256=sha256_file(masks[band]))
        job.add_product(outputs[band], band+' native linear union mosaic', stage='mosaic_union')
    for color in ('R', 'G', 'B'):
        job.log('Checking merged '+color+' against luminance', 'Mosaic color alignment')
        pair = [dict(image_path=str(outputs[b]), image_sha256=band_receipts[b]['image_sha256'],
                     mask_path=str(masks[b]), mask_sha256=band_receipts[b]['mask_sha256']) for b in ('L', color)]
        qa = verify_overlap(job, pair, 'L_to_'+color, grid)
        job.geometry_qa.append(qa)
        job.write_state()
    if any(not q.get('acceptable') for q in job.geometry_qa):
        atomic_json(root/'color-checks.json', job.geometry_qa[-3:], immutable=True)
        raise RuntimeError('Merged color geometry was not accepted; separate full-resolution bands are retained')
    products, crop = export_rgb_l(job, outputs, masks, grid, band_units=job.config['mosaic_band_units'])
    job.add_product(products['RGB'], 'Complete native RGB mosaic — linear, no SPCC or stretch', stage='mosaic_color')
    job.add_product(products['L'], 'Complete native luminance mosaic — linear', stage='mosaic_luminance')
    job.verify_sources()
    report = dict(policy=POLICY, started=started, finished=utc_now(), request=job.config['mosaic_request'],
        geometry=grid, geometry_qa=job.geometry_qa, source_parents=job.config['mosaic_parents'],
        native_projection_receipt=str(out/'native-receipt.json'), bands=band_receipts, crop=crop,
        qualifications=list(job.quality_warnings), accepted_mosaic=True,
        absolute_background_removed=False, spcc_performed=False, luminance_fused=False, permanent_stretch=False)
    atomic_json(job.dir/'mosaic-report.json', report, immutable=True)
    job.mosaic_report=dict(relative='mosaic-report.json', sha256=sha256_file(job.dir/'mosaic-report.json'))
    job.status='completed_with_warnings' if job.quality_warnings else 'completed'
    job.log('Native mosaics, complete RGB and separate L saved', 'Mosaic completed')
    return report
