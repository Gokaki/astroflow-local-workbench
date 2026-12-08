"""Isolated ordinary-Job shared-panel mosaic candidate; importing performs no IO.

Only the caller's Job owns task admission, heavy permit and initial full source
checks. This module creates a fresh stage, never replays a diagnostic controller.
"""
from pathlib import Path
from copy import deepcopy
from contextlib import ExitStack
import hashlib
import json
import math
import re
import shutil
import struct
import time
import xml.etree.ElementTree as ET

METHOD = 'shared_panel_astrometry_overlap'
POLICY = 'shared-panel-two-L-native-overlap-v1'
BANDS = ('L', 'R', 'G', 'B')
KEYS = tuple('panel'+str(p)+'_'+b for p in (1, 2) for b in BANDS)
HINT_KEYS = {'ra', 'dec', 'resolution_deg_per_pixel', 'epoch_jd', 'xpixsz_um'}
MEASUREMENT_POLICY = dict(original_corners=4, original_max_side=1280,
    original_edge_fraction=.025, final_field_max_side=1280,
    final_field='panel1 left / panel2 right of largest independently valid rectangle',
    crop_margin=16, minimum_retained_fraction=.5, mask_true=255,
    numerical_qa='unchanged registration_qa detector and engineering screens')
QUALIFICATIONS = [
    'Supplied integrations retain unknown upstream calibration, acquisition membership and physical filter-response qualifications; no recalibration or raw restacking is performed.',
    'Two fresh native L astrometric models are shared within their measured panel pixel grids; finite sparse stellar screens do not certify every star or absolute astrometric accuracy.',
    'Domains are supplied integrated-master rectangles eroded four pixels and projected with nearest neighbor. They do not certify all raw exposures or every native interpolation kernel sample.',
    'Explicit optional common L-only native translation adds one interpolation to all P2 bands; no per-color correction, QA-residual fit, automatic retry or model sweep is performed.',
    'Siril additive-with-scaling overlap normalization and feathering are scene-statistic operations, not stellar throughput calibration, flat correction or absolute background subtraction.',
    'Only independent-domain exterior is zeroed in new bbox donors. Native overlap inputs must be positive and at most one inside that domain; native Float32 stack clamping remains qualified.',
    'Output RGB and independent L remain linear. No DBE, SPCC, permanent stretch, SCNR, luminance fusion or uniform whole-mosaic exposure is asserted.',
    'Compressed export keeps an exact own-crop receipt; final crop is additionally checked pixel by pixel against the bound independent panel-domain union.',
]


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def normalize_settings(value):
    if type(value) is not dict or set(value)-{'feather', 'purpose', 'common_shift', 'solver_hint_overrides'}:
        raise ValueError('Choose shared-panel mosaic settings')
    if not {'feather', 'common_shift'} <= set(value):
        raise ValueError('Choose feather and the common-panel shift policy explicitly')
    if type(value['feather']) is not int or not 0 <= value['feather'] <= 2000:
        raise ValueError('Feather must be an integer from zero to 2000 pixels')
    purpose = value.get('purpose', 'strict')
    if type(purpose) is not str or purpose not in ('strict', 'inspection'):
        raise ValueError('Choose strict or explicit inspection purpose')
    shift = value['common_shift']
    if type(shift) is not str or shift not in ('none', 'native_l_translation'):
        raise ValueError('Choose none or one native L-only common translation')
    overrides = value.get('solver_hint_overrides', {})
    if type(overrides) is not dict or set(overrides)-{'panel1', 'panel2'}:
        raise ValueError('Solver overrides must name panel1 or panel2')
    clean = {}
    for panel in ('panel1', 'panel2'):
        row = overrides.get(panel, {})
        if type(row) is not dict or set(row)-HINT_KEYS:
            raise ValueError('Unknown astrometric hint override')
        if any(type(v) not in (int, float) or not math.isfinite(v) for v in row.values()):
            raise ValueError('Astrometric overrides must be finite numbers')
        clean[panel] = dict(row)
    return dict(feather=value['feather'], purpose=purpose, common_shift=shift,
                solver_hint_overrides=clean)


def _original_profile(path):
    """Header-only admission of the already measured narrow original profile."""
    p = Path(path)
    before = p.stat()
    with p.open('rb') as f:
        prefix = f.read(16)
        if len(prefix) != 16 or prefix[:8] != b'XISF0100':
            raise ValueError('Original primary XISF signature is unsupported')
        size, reserved = struct.unpack('<II', prefix[8:])
        if reserved or not 0 < size <= 4*1024**2:
            raise ValueError('Original XISF primary metadata exceeds this bounded profile')
        raw = f.read(size)
        if len(raw) != size:
            raise ValueError('Truncated original primary metadata')
    root = ET.fromstring(raw)
    images = [e for e in root if e.tag.split('}')[-1] == 'Image']
    if not images:
        raise ValueError('Original primary Image is missing')
    a = images[0].attrib
    if (a.get('sampleFormat') != 'Float32' or a.get('colorSpace') != 'Gray'
            or a.get('compression') or a.get('byteOrder', 'little').casefold() != 'little'
            or a.get('pixelStorage', 'planar').casefold() != 'planar'):
        raise ValueError('Shared-panel original-grid measurement currently needs uncompressed little-endian planar Float32 Gray primary XISF; no conversion or fabricated evidence is substituted')
    try:
        w, h, c = map(int, a['geometry'].split(':'))
        kind, offset, length = a['location'].split(':')
        offset, length = int(offset), int(length)
    except (ValueError, KeyError) as exc:
        raise ValueError('Unsupported original primary attachment geometry') from exc
    if (c != 1 or min(w, h) < 128 or w*h > 250_000_000 or kind != 'attachment'
            or length != w*h*4 or offset < 16+size or offset+length > before.st_size):
        raise ValueError('Original primary attachment geometry is outside this first-family profile')
    after = p.stat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise RuntimeError('Source changed during original profile review')
    return dict(shape=[h, w], offset=offset, bytes=length, image_index=0,
                storage='uncompressed little-endian planar F32 Gray primary attachment',
                orientation='XISF stored top-down rows; narrow native-profile boundary, not every FITS convention',
                primary_xml_sha256=hashlib.sha256(raw).hexdigest())


def _finite(value):
    try:
        if type(value) is bool: return None
        number = float(value)
        return number if math.isfinite(number) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _sexagesimal(raw, hours=False):
    if not isinstance(raw, str): return None
    parts = re.split(r'[:\s]+', raw.strip().strip("'\""))
    if len(parts) != 3: return None
    values = [_finite(p) for p in parts]
    if any(v is None for v in values): return None
    a, m, s = values
    if not 0 <= m < 60 or not 0 <= s < 60: return None
    sign = -1 if parts[0].startswith('-') else 1
    v = sign*(abs(a)+m/60+s/3600)
    return v*15 if hours else v


def _hints(header, overrides):
    """Source cards are hints, never a fresh-solve or focal-calibration claim."""
    evidence = {}; result = {}
    comments = header.get('_AF_FITS_COMMENTS', {})
    for field, key, alt, hours in [('ra', 'RA', 'OBJCTRA', True), ('dec', 'DEC', 'OBJCTDEC', False)]:
        v = _finite(header.get(key))
        if v is not None and re.search(r'\bdeg(?:ree)?s?\b', str(comments.get(key, '')), re.I):
            result[field] = v
            evidence[field] = dict(source='primary_keyword', keyword=key, reported=header.get(key), comment=comments.get(key))
        else:
            v = _sexagesimal(header.get(alt), hours)
            if v is not None:
                result[field] = v
                evidence[field] = dict(source='primary_sexagesimal_keyword', keyword=alt, reported=header.get(alt), unit='hours' if hours else 'degrees')
    pixel = _finite(header.get('XPIXSZ')) if re.search(r'\b(?:um|microns?|micromet(?:er|re)s?)\b', str(comments.get('XPIXSZ', '')), re.I) else None
    focal = _finite(header.get('FOCALLEN')) if re.search(r'\bmm\b', str(comments.get('FOCALLEN', '')), re.I) else None
    if pixel is not None and 0 < pixel < 100:
        result['xpixsz_um'] = pixel
        evidence['xpixsz_um'] = dict(source='primary_keyword', keyword='XPIXSZ', reported=header.get('XPIXSZ'), unit='um')
    if pixel is not None and focal is not None and pixel > 0 and focal > 0:
        result['resolution_deg_per_pixel'] = pixel/focal*.001*180/math.pi
        evidence['resolution_deg_per_pixel'] = dict(source='source_small_angle_hint', keywords=['XPIXSZ', 'FOCALLEN'], reported=[header.get('XPIXSZ'), header.get('FOCALLEN')], formula='pixel_um/focal_mm * .001 * 180/pi; initial hint only, not verified geometry')
    for key in ('DATE-AVG', 'DATE-OBS'):
        raw = header.get(key)
        if not isinstance(raw, str): continue
        try:
            from astropy.time import Time
            declared_utc = str(header.get('TIMESYS', '')).upper() == 'UTC' or bool(re.search(r'\bUTC\b', str(comments.get(key, '')), re.I)) or raw.endswith('Z')
            if not declared_utc: continue
            value = float(Time(raw.strip().strip("'\""), format='isot', scale='utc').jd)
        except (ValueError, TypeError): continue
        result['epoch_jd'] = value
        evidence['epoch_jd'] = dict(source='primary_keyword_representative_epoch', keyword=key, reported=raw,
            scope='Catalog reference epoch derived from this L observation card; no color photon metadata is replaced')
        break
    for key, v in overrides.items():
        evidence[key] = dict(source='explicit_user_hint_override', value=v, source_evidence=evidence.get(key), scope='Initial solver hint; not measured astrometry')
        result[key] = v
    missing = sorted(HINT_KEYS-set(result))
    if missing:
        raise ValueError('Missing or ambiguous L solver hints: '+', '.join(missing)+'; provide explicit numeric overrides in the ordinary controls')
    if not (0 <= result['ra'] < 360 and -90 < result['dec'] < 90
            and 0 < result['resolution_deg_per_pixel'] < 1
            and 2_000_000 < result['epoch_jd'] < 3_000_000 and 0 < result['xpixsz_um'] < 100):
        raise ValueError('Source-derived/overridden hints are outside the native solver contract')
    return dict(values=result, evidence=evidence)


def _dependencies():
    import importlib.util
    from shared_panel_astrometry import _dependencies as vendor_dependencies
    names = ('shared_panel_astrometry', 'native_mbc', 'native_shift_fit', 'native_affine_roi',
             'mosaic_affine_refinement', 'shared_shift_apply', 'masked_siril_overlap',
             'siril_compressed_overlap', 'siril_overlap', 'native_xisf',
             'compressed_merge_export', 'registration_qa', 'mosaic_output')
    sources = {str(Path(__file__).resolve()): hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    for name in names:
        spec = importlib.util.find_spec(name)
        if spec is None or spec.origin is None:
            raise ValueError('Shared mosaic local dependency is not installed: '+name)
        path = Path(spec.origin).resolve()
        sources[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    sources.update(vendor_dependencies())
    return sources


def review_digest(config):
    fields = {k: config[k] for k in (
        'mosaic_request', 'source_bindings', 'mosaic_parents', 'mosaic_band_units',
        'shared_mosaic_policy', 'shared_solver_hints', 'shared_original_profiles',
        'shared_parent_quality', 'shared_dependencies', 'shared_measurement_policy')}
    if config.get('photometric_gmm_policy'):
        fields.update(photometric_gmm_policy=config['photometric_gmm_policy'],
                      photometric_gmm_settings=config['photometric_gmm_settings'])
    return hashlib.sha256(canonical(fields).encode()).hexdigest()


def prepare_shared_mosaic(request, project, *, processing_qualifications=None):
    from native_mosaic_jobs import bind_supplied_bundle_sources
    from catalog import image_header
    if (type(request) is not dict or set(request) != {'method', 'panel_job_ids', 'settings'}
            or request.get('method') != METHOD):
        raise ValueError('Choose two supplied LRGB bundles and the shared-panel method')
    ids = request['panel_job_ids']
    if (type(ids) is not list or len(ids) != 2 or len(set(map(str, ids))) != 2
            or any(type(i) is not str or not re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{6}', i) for i in ids)):
        raise ValueError('Select two different terminal supplied-master source bundles')
    params = normalize_settings(request['settings'])
    selected = bind_supplied_bundle_sources(ids, project)
    profiles = {k: _original_profile(row['path']) for k, row in selected['bindings'].items()}
    for panel in ('panel1', 'panel2'):
        if len({tuple(profiles[panel+'_'+b]['shape']) for b in BANDS}) != 1:
            raise ValueError('Original panel dimensions differ; sharing one pixel model is unsupported')
    hints = {p: _hints(image_header(selected['bindings'][p+'_L']['path']), params['solver_hint_overrides'][p]) for p in ('panel1', 'panel2')}
    parents = {}
    for ident in ids:
        path = Path(project)/'runs'/ident/'status.json'
        raw = path.read_bytes(); state = json.loads(raw)
        parents[ident] = dict(status_sha256=hashlib.sha256(raw).hexdigest(), status=state.get('status'),
            quality_warnings=deepcopy(state.get('quality_warnings', [])), geometry_qa=deepcopy(state.get('geometry_qa', [])),
            scope='Retained historical outcomes; original supplied masters are not replaced by parent downstream products')
    normalized = dict(method=METHOD, panel_job_ids=list(ids), settings=params)
    quals = list(dict.fromkeys(selected['qualifications']+(QUALIFICATIONS if processing_qualifications is None else processing_qualifications)+([
        'Explicit inspection purpose retains nonaccepted original/final stellar screens; it never waives source, finite, structural, domain or ownership failures and never publishes an accepted mosaic.'
    ] if params['purpose'] == 'inspection' else [])))
    config = dict(job_kind='mosaic', workflow='mosaic', mode='LRGB', name='Shared-panel astrometric LRGB mosaic',
        shared_mosaic_policy=POLICY, shared_mosaic_settings=params, mosaic_request=normalized,
        mosaic_parents=selected['parents'], source_bindings=selected['bindings'], channels=selected['channels'],
        mosaic_band_units=selected['units'], shared_solver_hints=hints, shared_original_profiles=profiles,
        shared_parent_quality=parents, shared_dependencies=_dependencies(), shared_measurement_policy=deepcopy(MEASUREMENT_POLICY),
        mosaic_projection_component=None, mosaic_alignment_spec=None, mosaic_inspection_projection=None,
        output_signal_linearity='linear', options={'memory_ratio': .5}, retry_policy='fresh_run',
        recipe_hash=hashlib.sha256(canonical(normalized).encode()).hexdigest(),
        scientific_qualifications=[dict(code='shared_mosaic_qualification', field='source', message=q) for q in quals],
        public_recipe=dict(workflow='linear', target=selected['parents'][0].get('target') or 'Mosaic',
            acquisition_mode='supplied_channels', composition={'mode':'LRGB'}, mosaic=normalized,
            output_intent=dict(signal_linearity='linear', separate_l_rgb=True, purpose=params['purpose'])))
    evidence = dict(records=selected['records'], source_identity=selected['bindings'], recipe_hash=config['recipe_hash'],
        shared_solver_hints=hints, shared_original_profiles=profiles, inherited_parent_quality=parents,
        steps=['Measure original same-panel corner registration before sharing models',
               'Fresh solve two L originals; share each model and project all eight originals',
               'Explicit optional one native L-derived translation shared by all P2 bands',
               'Retain all independent original, initial and final geometry screens',
               'Domain-trimmed native overlap normalization; exact own-crop RGB plus independent L',
               'No DBE, SPCC or permanent finishing in this job'])
    return config, evidence


def _seal(path, check):
    check(); path = Path(path).resolve(strict=True); a = path.stat()
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while True:
            check(); block = stream.read(8*1024**2)
            if not block: break
            digest.update(block)
    check(); b = path.stat()
    if (a.st_dev, a.st_ino, a.st_size, a.st_mtime_ns) != (b.st_dev, b.st_ino, b.st_size, b.st_mtime_ns):
        raise RuntimeError('Artifact changed during full hash')
    return dict(path=str(path), sha256=digest.hexdigest())


def _owned(path, folder):
    p = Path(path).resolve(strict=True)
    if not p.is_file() or not p.is_relative_to(Path(folder).resolve(strict=True)):
        raise RuntimeError('Native output escaped the owned stage')
    return p


def _write_proxy(job, array, path, box):
    import numpy as np
    from astropy.io import fits
    if array.ndim != 2 or array.dtype.kind != 'f' or array.dtype.itemsize != 4 or not np.isfinite(array).all():
        raise ValueError('QA proxy requires finite Float32 samples without normalization')
    data = np.asarray(array, dtype=np.float32)
    fits.PrimaryHDU(data, header=fits.Header({'ROWORDER':'TOP-DOWN', 'AF_LIN':True,
        'AF_ORGX':box[0], 'AF_ORGY':box[1]})).writeto(path, overwrite=False)
    with fits.open(path, memmap=True) as hdus:
        if not np.array_equal(np.asarray(hdus[0].data, dtype=np.float32).view(np.uint32), data.view(np.uint32)):
            raise RuntimeError('QA proxy serialization changed Float32 bits')
    return _seal(path, job.check_cancel)


def _corners(shape):
    h, w = shape
    edge = max(1, int(min(h, w)*MEASUREMENT_POLICY['original_edge_fraction']))
    side = min(1280, (min(h, w)-2*edge)//3)
    if side < 32: raise ValueError('Original panel is too small for the supported four-corner measurement')
    return {name:[x,y,side,side] for name,x,y in (
        ('left_top',edge,edge), ('right_top',w-edge-side,edge),
        ('left_bottom',edge,h-edge-side), ('right_bottom',w-edge-side,h-edge-side))}


def _original_qa(job, root):
    import numpy as np
    from provenance import atomic_json
    from registration_qa import verify_registration
    from resources import require_disk
    root.mkdir(exist_ok=False)
    planned = sum(4*box[2]*box[3] for profile in job.config['shared_original_profiles'].values() for box in _corners(profile['shape']).values())
    require_disk(planned+64*1024**2,path=root,reserve_bytes=6*1024**3)
    record = dict(policy='original-same-panel-four-corner-measurement-v1', sources={}, regions={}, qa={},
        scope='Actual original stored-pixel correspondence; sparse screens, not exact grid identity/calibration or a full-field certificate')
    for key in KEYS:
        job.check_cancel(); row = job.config['source_bindings'][key]
        profile = _original_profile(row['path'])
        if profile != job.config['shared_original_profiles'][key]:
            raise RuntimeError('Original primary profile changed after Review')
        panel = key.split('_')[0]; boxes = _corners(profile['shape'])
        record['regions'][panel] = boxes
        record['sources'][key] = dict(path=row['path'],sha256=row['expected_sha256'],profile=profile)
        array = np.memmap(row['path'], dtype='<f4', mode='r', offset=profile['offset'], shape=tuple(profile['shape']))
        try:
            for name, box in boxes.items():
                job.check_cancel(); x,y,w,h = box
                _write_proxy(job, array[y:y+h,x:x+w], root/(key+'_'+name+'.fit'), box)
        finally:
            del array
    for panel in ('panel1','panel2'):
        for name in record['regions'][panel]:
            for band in ('R','G','B'):
                job.check_cancel(); key = panel+'_'+name+'_'+band
                q = verify_registration(root/(panel+'_L_'+name+'.fit'),root/(panel+'_'+band+'_'+name+'.fit'), root/key,cancel_event=job.cancel_event)
                _check_qa(q); record['qa'][key] = q; job.geometry_qa.append(q)
                atomic_json(root/'progress.json',record)
    path = root/'receipt.json'; atomic_json(path,record,immutable=True)
    return dict(**record,receipt=str(path),receipt_sha256=_seal(path,job.check_cancel)['sha256'])


def _check_qa(q):
    if type(q) is not dict or type(q.get('acceptable')) is not bool or q.get('status') not in ('passed','qualified','failed'):
        raise RuntimeError('Registration screen did not return a typed result')


def _gate(checks, purpose, label, job):
    for key,q in checks.items():
        _check_qa(q)
        if not q['acceptable']:
            message = label+' '+key+': '+str(q.get('reason') or q['status'])+' (not accepted)'
            if message not in job.quality_warnings: job.quality_warnings.append(message)
    passed = all(q['acceptable'] for q in checks.values())
    if not passed and purpose == 'strict':
        raise RuntimeError(label+' has nonaccepted stellar screens; strict mosaic stopped with facts retained')
    return passed


def _native(job, folder, rendered, receipt):
    from pixinsight_adapter import PI
    from provenance import atomic_json
    folder.mkdir(exist_ok=False)
    for p,d in rendered['manifest']['vendor_sources'].items():
        if _seal(p,job.check_cancel)['sha256'] != d: raise RuntimeError('Installed native source changed')
    atomic_json(folder/'manifest.json',rendered['manifest'],immutable=True)
    start=folder/'start-console-log.js'; script=folder/'process.js'; end=folder/'end-console-log.js'
    start.write_text('console.beginLog('+json.dumps(str(folder/'full-console.log'))+');console.writeln("AstroFlow owned pre-parse console capture");')
    script.write_text(rendered['script'])
    end.write_text('console.writeln("AstroFlow ordered script execution finished");console.endLog();')
    job.command([PI,'--new','--automation-mode','--no-startup-scripts','--no-startup-check-updates',
        '--no-startup-gui-messages','--no-splash','--run='+str(start),'--run='+str(script),'--run='+str(end),'--force-exit'],
        folder,folder/'stdout.log',timeout=3600)
    if not Path(receipt).is_file():
        raise RuntimeError('Native script did not produce a receipt; inspect owned full-console.log')
    native = json.loads(Path(receipt).read_text())
    if native.get('ok') is not True or native.get('error'):
        raise RuntimeError('Native shared geometry failed: '+str(native.get('error')))
    return native



def _retain_catalogs(job, receipt, folder, report):
    """Bounded exclusive metadata retention, including a failed native receipt.

    Original SCI is never copied here. Paths are native-owned catalog responses
    from the pinned renderer, not customer inputs. First-error handling belongs
    to the caller's finally block; absence of a native receipt is not success.
    """
    from resources import require_disk
    receipt = Path(receipt)
    if not receipt.is_file():
        report['catalog_retention'] = dict(status='no_native_receipt', files=[])
        return
    if receipt.stat().st_size > 8*1024**2:
        raise RuntimeError('Native catalog receipt exceeds the bounded metadata profile')
    saved = json.loads(receipt.read_text())
    if type(saved) is not dict or type(saved.get('raw_catalog_paths', [])) is not list:
        raise ValueError('Native catalog path evidence is malformed')
    names = saved.get('raw_catalog_paths', [])
    if len(names) > 32:
        raise ValueError('Native catalog retention exceeds 32 responses; no silent truncation')
    state = dict(status='retaining', native_receipt=str(receipt),
        native_receipt_sha256=_seal(receipt,lambda:None)['sha256'],
        native_ok=saved.get('ok'), max_files=32, max_each_bytes=64*1024**2, files=[])
    report['catalog_retention'] = state
    original_paths = {Path(v['path']).resolve(strict=True) for v in job.config['source_bindings'].values()}
    paths = []
    for name in names:
        if type(name) is not str or not name or '\x00' in name or not Path(name).is_absolute():
            raise ValueError('Native catalog response path is invalid')
        path = Path(name).resolve(strict=True)
        if not path.is_file() or path in original_paths or path.stat().st_size > 64*1024**2:
            raise ValueError('Catalog response is not a bounded non-original metadata file')
        paths.append(path)
    if not paths:
        state['status'] = 'completed_no_responses'
        return
    folder = Path(folder); folder.mkdir(exist_ok=False)
    state['capacity'] = require_disk(sum(p.stat().st_size for p in paths)+1024**2,
        path=folder,reserve_bytes=6*1024**3)
    for i,path in enumerate(paths):
        # Preservation is bounded and deliberately completes even after cancel.
        before = _seal(path,lambda:None)
        dest = folder/('response_'+str(i)+'.tsv')
        entry = dict(source=before, planned_destination=str(dest))
        state['files'].append(entry)
        with path.open('rb') as source, dest.open('xb') as target:
            total = 0
            while True:
                block = source.read(1024**2)
                if not block: break
                total += len(block)
                if total > 64*1024**2:
                    raise RuntimeError('Native catalog grew beyond retention bound')
                target.write(block)
        copied = _seal(dest,lambda:None); after = _seal(path,lambda:None)
        entry.update(retained=copied,source_after=after)
        if before['sha256'] != copied['sha256'] or before['sha256'] != after['sha256']:
            raise RuntimeError('Native catalog response changed during retention')
    state['status'] = 'completed'


def _validate_projection(job, native, folder):
    import numpy as np
    from astropy.io import fits
    from native_mosaic_jobs import _native_grid
    from siril_compressed_overlap import _reader
    if native.get('executed_native_L_solves') != 2 or len(native.get('outputs',[])) != 8:
        raise RuntimeError('Native two-L/eight-original capture is incomplete')
    grid = _native_grid(native['geometry']); shape=grid['shape']; rows={}; counts={}
    for e in native['outputs']:
        k=e.get('key')
        if k not in KEYS or k in rows or e.get('ok') is not True:
            raise RuntimeError('Native output keys/acceptance are invalid')
        sci=_owned(e['science_path'],folder); mask=_owned(e['domain_path'],folder)
        if (e['science']['stats'] != e['science']['native_after_capture'] or
                e['domain']['native_source_stats'] != e['domain']['native_after_capture']):
            raise RuntimeError('Native capture changed source samples')
        sci_seal=_seal(sci,job.check_cancel); mask_seal=_seal(mask,job.check_cancel)
        inside=0
        with _reader(sci,'xisf',job) as (read,meta), fits.open(mask,memmap=True) as hd:
            if meta['shape'] != shape or hd[0].header['BITPIX'] != 8 or list(hd[0].shape) != shape:
                raise ValueError('SCI/domain shape/profile differs from common grid')
            for y in range(0,shape[0],128):
                job.check_cancel(); d=hd[0].section[y:y+128]; a=read(y,min(y+128,shape[0]),0,shape[1])
                if not np.isin(d,[0,255]).all() or not np.isfinite(a).all():
                    raise ValueError('Nonbinary domain or nonfinite native SCI')
                inside+=int(np.count_nonzero(d))
        expected=e['domain']['native_source_stats']['sample_count']-e['domain']['native_source_stats']['zero_count']
        if inside != expected or inside == 0: raise RuntimeError('Native domain count changed or is empty')
        rows[k]=dict(path=str(sci),sha256=sci_seal['sha256'],kind='xisf',mask_path=str(mask),mask_sha256=mask_seal['sha256'])
        counts[k]=dict(valid_count=inside,stored_true=255,full_values_verified=True)
    if len({r['path'] for r in rows.values()}) != 8 or len({r['mask_path'] for r in rows.values()}) != 8:
        raise RuntimeError('Native artifacts alias each other')
    _equal_masks(job,rows,shape)
    return rows,grid,counts


def _equal_masks(job, rows, shape):
    import numpy as np
    from astropy.io import fits
    for panel in ('panel1','panel2'):
        with ExitStack() as stack:
            hd=[stack.enter_context(fits.open(rows[panel+'_'+b]['mask_path'],memmap=True))[0] for b in BANDS]
            for y in range(0,shape[0],128):
                job.check_cancel(); blocks=[h.section[y:y+128] for h in hd]
                if any(list(h.shape)!=shape or h.header['BITPIX'] != 8 for h in hd) or not np.isin(blocks[0],[0,255]).all():
                    raise ValueError('Shared panel domains have an invalid representation')
                if any(not np.array_equal(blocks[0],b) for b in blocks[1:]):
                    raise RuntimeError('Shared panel band domains differ')


def _field(rect, panel):
    x,y,w,h=rect; side=min(1280,w//2,h//2)
    if side < 32: raise ValueError('Independent panel support has no useful broad stellar field')
    gap=min(256,max(0,(w-side)//8))
    return [x+gap if panel=='panel1' else x+w-gap-side,y+(h-side)//2,side,side]


def _geometry_qa(job, rows, shape, folder, reused_panel1=None):
    from mosaic_output import valid_rectangle
    from registration_qa import verify_registration
    from provenance import atomic_json
    from siril_compressed_overlap import _reader
    import numpy as np
    from resources import require_disk
    folder.mkdir(exist_ok=False)
    common=valid_rectangle([rows[p+'_L']['mask_path'] for p in ('panel1','panel2')],job.check_cancel,on_value=255)['array_rectangle']
    boxes={'overlap':common}
    for panel in ('panel1','panel2'):
        rect=valid_rectangle([rows[panel+'_L']['mask_path']],job.check_cancel,on_value=255)['array_rectangle']
        boxes[panel]=_field(rect,panel)
    source_seals={k:{f:row[f] for f in ('path','sha256','mask_path','mask_sha256')} for k,row in rows.items()}
    if reused_panel1:
        if (boxes['panel1'] != reused_panel1['boxes']['panel1'] or
                any(source_seals[k] != reused_panel1['source_seals'][k] for k in KEYS if k.startswith('panel1_'))):
            raise RuntimeError('Unchanged panel1 QA reuse binding does not match')
    planned=4*(8*common[2]*common[3]+4*sum(boxes[p][2]*boxes[p][3] for p in ('panel1','panel2') if not (p=='panel1' and reused_panel1)))
    require_disk(planned+64*1024**2,path=folder,reserve_bytes=6*1024**3)
    proxies={};qa={}
    for key,row in rows.items():
        panel=key.split('_')[0]; names=['overlap']+([] if panel=='panel1' and reused_panel1 else [panel])
        with _reader(row['path'],row['kind'],job) as (read,meta):
            if meta['shape'] != shape: raise ValueError('Geometry proxy source shape changed')
            for name in names:
                job.check_cancel(); box=boxes[name];x,y,w,h=box
                data=np.asarray(read(y,y+h,x,x+w),dtype=np.float32)
                dest=folder/(key+'_'+name+'.fit'); seal=_write_proxy(job,data,dest,box)
                proxies[key+'_'+name]=dict(**seal,box=box,source_path=row['path'],source_sha256=row['sha256'])
    for band in BANDS:
        q=verify_registration(proxies['panel1_'+band+'_overlap']['path'],proxies['panel2_'+band+'_overlap']['path'],folder/('qa_overlap_'+band),cancel_event=job.cancel_event)
        _check_qa(q);q['mosaic_overlap']=dict(band=band,phase=folder.name,method=METHOD)
        qa['overlap_'+band]=q;job.geometry_qa.append(q)
    for panel in ('panel1','panel2'):
        for band in ('R','G','B'):
            key=panel+'_'+band
            if panel=='panel1' and reused_panel1:
                q=deepcopy(reused_panel1['qa'][key]);qa[key]=q
            else:
                q=verify_registration(proxies[panel+'_L_'+panel]['path'],proxies[panel+'_'+band+'_'+panel]['path'],folder/('qa_'+key),cancel_event=job.cancel_event)
                _check_qa(q);qa[key]=q;job.geometry_qa.append(q)
    result=dict(boxes=boxes,proxies=proxies,qa=qa,source_seals=source_seals,
        reused_panel1_receipt=reused_panel1.get('receipt') if reused_panel1 else None,
        scope='Four same-filter overlap and six predeclared within-panel outer-field screens; not exhaustive full-field accuracy')
    path=folder/'receipt.json';atomic_json(path,result,immutable=True)
    return dict(**result,receipt=str(path),receipt_sha256=_seal(path,job.check_cancel)['sha256'])


def _crop_union(job, exported, rows, shape, folder):
    import numpy as np
    from astropy.io import fits
    from provenance import atomic_json
    x,y,w,h=exported['array_crop'];count=0
    with fits.open(rows['panel1_L']['mask_path'],memmap=True) as a, fits.open(rows['panel2_L']['mask_path'],memmap=True) as b:
        for yy in range(y,y+h,128):
            job.check_cancel();end=min(yy+128,y+h)
            v=(a[0].section[yy:end,x:x+w]==255)|(b[0].section[yy:end,x:x+w]==255)
            if v.shape != (end-yy,w) or not v.all(): raise RuntimeError('Export crop includes a pixel outside independent panel-domain union')
            count+=v.size
    proof=dict(array_crop=[x,y,w,h],canvas_shape=shape,verified_pixels=count,full_resolution_union_valid=True,
        domain_sha256={p:rows[p+'_L']['mask_sha256'] for p in ('panel1','panel2')},
        outputs={k:exported[k]['sha256'] for k in ('RGB','L')},scope='Projected/eroded integrated-source domain union, not a raw-exposure or kernel certificate')
    path=folder/'independent-crop-domain.json';atomic_json(path,proof,immutable=True)
    return dict(**proof,receipt=str(path),receipt_sha256=_seal(path,job.check_cancel)['sha256'])


def run_shared_mosaic(job):
    """Run only inside Job.run's heavy/admission/initial-audit lifecycle."""
    from provenance import atomic_json,utc_now
    from resources import require_disk,retained_native_admission,ResourceCancelled
    from engine import Cancelled
    from native_xisf import XISFCancelled
    from shared_panel_astrometry import render_shared_panel_astrometry
    from native_shift_fit import fit_native_shift
    from shared_shift_apply import apply_shared_shift
    from masked_siril_overlap import prepare_masked_overlap_pair
    from compressed_merge_export import export_compressed_merges
    if job.config.get('job_kind')!='mosaic' or job.config.get('shared_mosaic_policy')!=POLICY:
        raise ValueError('Typed shared-panel mosaic Job required')
    dependencies=_dependencies()
    photometric=bool(job.config.get('photometric_gmm_policy'))
    if photometric:
        from photometric_mosaic import extra_dependencies
        dependencies.update(extra_dependencies())
    if job.config['shared_dependencies']!=dependencies:
        raise ValueError('Reviewed shared-panel implementation changed; Review again')
    params=normalize_settings(job.config['shared_mosaic_settings']);root=job.dir/'shared_mosaic';root.mkdir(exist_ok=False)
    report=dict(policy=job.config.get('photometric_gmm_policy') or POLICY,started=utc_now(),status='running',request=deepcopy(job.config['mosaic_request']),
        parent_quality=deepcopy(job.config['shared_parent_quality']),accepted_mosaic=False,geometry_accepted=False,
        shared_solver_hints=deepcopy(job.config['shared_solver_hints']),qualifications=list(job.quality_warnings),
        stages={},absolute_background_removed=False,spcc_performed=False,permanent_stretch=False,luminance_fused=False)
    failure=None;candidates=[];sources_verified=False;after_attempted=False;rows={};accepted=False
    try:
        report['original_grid']=_original_qa(job,root/'original_grid')
        _gate(report['original_grid']['qa'],params['purpose'],'Original same-panel grid',job)
        raw_free=shutil.disk_usage(root).free-6*1024**3-512*1024**2-64*1024**2
        cap=min(250_000_000,raw_free//40)
        if cap<max(math.prod(p['shape']) for p in job.config['shared_original_profiles'].values()):
            raise RuntimeError('Insufficient worst-case projection space above the six-GiB reserve')
        report['stages']['projection_capacity']=require_disk(cap*40+512*1024**2,path=root,reserve_bytes=6*1024**3)
        report['projection_budget']=dict(max_output_pixels=cap,bytes_per_pixel=40,observation_headroom_bytes=64*1024**2,scope='Projection stage only; later retained stages require separate capacity and may fail without deleting prior outputs')
        stage=root/'projection';proof=report['original_grid'];items=[]
        for key in KEYS:
            row=job.config['source_bindings'][key];h,w=job.config['shared_original_profiles'][key]['shape']
            items.append(dict(key=key,path=row['path'],sha256=row['expected_sha256'],height=h,width=w))
        packet=dict(items=items,same_grid_evidence=dict(path=proof['receipt'],sha256=proof['receipt_sha256'],acknowledged=True),
            solver_hints={p:r['values'] for p,r in job.config['shared_solver_hints'].items()},output_dir=str(stage),
            receipt=str(stage/'native-receipt.json'),max_output_pixels=cap,qualifications=list(job.quality_warnings),purpose='quality_review')
        job.log('Fresh L solutions and one shared model per panel','Shared panel astrometry')
        rendered=render_shared_panel_astrometry(packet);atomic_json(root/'shared-packet.json',rendered['config'],immutable=True)
        native=_native(job,root/'native-call',rendered,stage/'native-receipt.json')
        rows,grid,mask_counts=_validate_projection(job,native,stage);shape=grid['shape']
        report.update(grid=grid,projection=dict(receipt=str(stage/'native-receipt.json'),receipt_sha256=_seal(stage/'native-receipt.json',job.check_cancel)['sha256'],outputs=deepcopy(rows),mask_checks=mask_counts))
        initial=_geometry_qa(job,rows,shape,root/'initial_geometry');report['initial_geometry']=initial
        _gate(initial['qa'],'inspection','Initial geometry before selected common-shift policy',job)
        # A selected correction is a predeclared processing step, not failure-triggered fallback.
        if params['common_shift']=='native_l_translation':
            require_disk(128*1024**2,path=root,reserve_bytes=6*1024**3)
            proxies=[initial['proxies'][p+'_L_overlap']['path'] for p in ('panel1','panel2')]
            fit=fit_native_shift(job,proxies,initial['boxes']['overlap'],root/'translation_fit');report['translation_fit']=fit
            require_disk(math.prod(shape)*4*14+512*1024**2,path=root,reserve_bytes=6*1024**3)
            application=apply_shared_shift(job,rows,fit['array_correction'],shape,root/'translation_apply')
            rows=application['outputs'];_equal_masks(job,rows,shape);report['translation_application']=application
            final=_geometry_qa(job,rows,shape,root/'final_geometry',reused_panel1=initial)
        else:
            final=initial
        report['final_geometry']=final;report['outputs_before_merge']=deepcopy(rows)
        geometry_ok=_gate(final['qa'],params['purpose'],'Final geometry',job)
        original_ok=all(q['acceptable'] for q in proof['qa'].values())
        # The reused export deliberately retains AFQUAL=NOT_ACCEPTED. Strict is a
        # required engineering-screen gate, not permission to rewrite that scope.
        accepted=False
        report.update(geometry_accepted=original_ok and geometry_ok,accepted_mosaic=False)
        if photometric:
            from photometric_mosaic import merge_and_export
            exported=merge_and_export(job,rows,shape,grid['sha256'],final,root,report)
        else:
            report['merges']={};raw=math.prod(shape)*4
            for band in BANDS:
                job.check_cancel();report['stages']['capacity_'+band]=require_disk(raw*3+128*1024**2,path=root,reserve_bytes=6*1024**3)
                pair=[{k:rows['panel'+str(p)+'_'+band][k] for k in ('path','sha256','kind','mask_path','mask_sha256')} for p in (1,2)]
                job.log('Native domain-bound overlap merge: '+band,'Overlap merge '+band)
                result=prepare_masked_overlap_pair(job,pair,root/(band+'_overlap'),feather=params['feather'])
                result['output_sha256']=_seal(result['output'],job.check_cancel)['sha256'];report['merges'][band]=result
                atomic_json(root/('merge-'+band+'.json'),result,immutable=True)
            bands={b:dict(path=r['output'],sha256=r['output_sha256'],mapping=r['mapping']) for b,r in report['merges'].items()}
            report['stages']['export_capacity']=require_disk(raw*4+256*1024**2,path=root,reserve_bytes=6*1024**3)
            exported=export_compressed_merges(job,bands,shape,root/'products',margin=16,minimum_retained_fraction=.5)
        report['export']=exported;report['independent_crop_domain']=_crop_union(job,exported,rows,shape,root)
        runtime_quals=list(dict.fromkeys(job.quality_warnings+exported['qualifications']))
        for warning in runtime_quals:
            if warning not in job.quality_warnings: job.quality_warnings.append(warning)
        for name,label in [('RGB','Linear RGB shared-panel mosaic'),('L','Separate linear luminance')]:
            row=exported[name];p=Path(row['path'])
            if _seal(p,job.check_cancel)['sha256']!=row['sha256']: raise RuntimeError('Export changed before private candidate preparation')
            product=job.add_product(p,label+' — qualified, not final acceptance',
                stage='shared_mosaic',publish=False,image_hdu=1,signal_linearity='linear')
            product.update(purpose='quality_review_copy' if params['purpose']=='inspection' else 'strict',
                accepted_mosaic=accepted,geometry_acceptance='accepted_engineering_screen' if report['geometry_accepted'] else 'not_accepted',
                geometry_scope='Sparse original/final registration screens, not all stars or physical calibration',
                celestial_wcs='not_serialized; authoritative common-grid geometry and integer crop retained in report',
                own_crop_receipt=exported['own_crop_receipt'],own_crop_receipt_sha256=exported['own_crop_receipt_sha256'],
                scientific_qualifications=deepcopy(job.config['scientific_qualifications'])+[
                    dict(code='shared_mosaic_runtime_qualification',field='quality',message=q) for q in runtime_quals])
            candidates.append(product)
        job.verify_sources(cancellable=False);sources_verified=True
        for row in rows.values():
            for path,digest in [(row['path'],row['sha256']),(row['mask_path'],row['mask_sha256'])]:
                if _seal(path,job.check_cancel)['sha256']!=digest: raise RuntimeError('Projected SCI/domain changed before publication')
        for product in candidates:
            if _seal(job.dir/product['relative'],job.check_cancel)['sha256']!=product['sha256']: raise RuntimeError('Output changed during private publication preparation')
            product['source_integrity']='all selected original source hashes unchanged'
        after_attempted=True
        retained_native_admission(root/'admission-after.json',project=job.dir.parent.parent)
        job.check_cancel();report['status']='publication_ready'
    except BaseException as exc:
        failure=exc;report.update(status='cancelled' if isinstance(exc, (Cancelled,ResourceCancelled,XISFCancelled)) else 'failed',error=str(exc),error_type=type(exc).__name__)
    finally:
        try:
            _retain_catalogs(job,root/'projection/native-receipt.json',root/'retained_catalogs',report)
        except BaseException as exc:
            report['catalog_retention_error']=str(exc)
            if failure is None:
                failure=exc;report.update(status='failed',error=str(exc),error_type=type(exc).__name__)
            else: failure.add_note('Native catalog retention also failed: '+str(exc))
        if not sources_verified:
            try: job.verify_sources(cancellable=False);report['sources_unchanged']=True
            except BaseException as exc:
                report['source_after_error']=str(exc)
                if failure is None: failure=exc;report.update(status='failed',error=str(exc),error_type=type(exc).__name__)
        else: report['sources_unchanged']=True
        if not after_attempted:
            after_attempted=True
            try: retained_native_admission(root/'admission-after.json',project=job.dir.parent.parent)
            except BaseException as exc:
                report['admission_after_error']=str(exc)
                if failure is None: failure=exc;report.update(status='failed',error=str(exc),error_type=type(exc).__name__)
        report.update(finished=utc_now(),qualifications=list(job.quality_warnings),geometry_qa=deepcopy(job.geometry_qa))
        if failure is not None and getattr(failure,'__notes__',None):report['error_notes']=list(failure.__notes__)
        try:
            path=root/'report.json';atomic_json(path,report,immutable=True)
            job.mosaic_report=dict(relative=str(path.relative_to(job.dir)),sha256=_seal(path,lambda:None)['sha256'])
        except BaseException as exc:
            if failure is None:failure=exc
            else:failure.add_note('Shared mosaic report retention failed: '+str(exc))
    if failure is not None: raise failure
    with job.state_lock:
        job.check_cancel();prior=list(job.products);job.products.extend(candidates)
        try:
            job.status='completed_with_warnings' if job.quality_warnings else 'completed'
            job.log('Linear RGB and independent L saved; inspect retained geometry and upstream qualifications','Shared mosaic completed')
        except BaseException:
            job.products[:]=prior
            raise
    return report
