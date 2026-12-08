"""Typed representation-only views of canonically prepared scientific primaries.

No source-state inference, scientific processing, server imports or new decoder.
Full payload hashes are execution work; preparation reads bounded metadata only.
"""
from copy import deepcopy
from pathlib import Path
import json
import hashlib
import math
import re
import stat

from catalog import describe, image_header, bounded_header_identity
from archive_sources import bound_archive_source
from provenance import atomic_json, sha256_file
from resources import require_disk

SOURCE_INSPECTION_READY = True
_KIND = 'source_inspection'
_OPERATION = 'representation_only'
_ROLES = ('bias', 'dark', 'flat', 'darkflat')
_STATE = {'linear', 'nonlinear', 'unknown'}
_WARNING = ('This is a representation-only view of a supplied primary image. '
            'No calibration, registration, integration, crop, background extraction, '
            'SPCC or permanent stretch was performed; scientific quality is not certified.')


def _stamp(path):
    s = path.stat()
    if not stat.S_ISREG(s.st_mode):
        raise ValueError('Prepared image must resolve to a regular file')
    return {'device': s.st_dev, 'inode': s.st_ino, 'bytes': s.st_size,
            'mtime_ns': s.st_mtime_ns, 'ctime_ns': s.st_ctime_ns}


def _safe_json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':'), allow_nan=False)


def _primary(header, path, record):
    width, height, planes = header.get('NAXIS1'), header.get('NAXIS2'), header.get('NAXIS3', 1)
    if not all(type(v) is int and v > 0 for v in (width, height, planes)) or planes not in (1, 3):
        raise ValueError('Source inspection requires a positive mono or three-plane RGB primary')
    if path.suffix.lower() != '.xisf' and header.get('NAXIS') not in (2, 3):
        raise ValueError('Source inspection supports two-dimensional mono/RGB FITS primaries only')
    if header.get('BAYERPAT') not in (None, '') or record.get('bayer') not in (None, ''):
        raise ValueError('CFA primary images have no verified representation-only inspection route')
    kind = ' '.join(str(v or '') for v in
                    (header.get('_AF_PRIMARY_IMAGE'), header.get('_AF_IMAGE_TYPE'),
                     header.get('IMAGETYP'), header.get('FRAME')))
    if re.search(r'rejection|crop.?mask|weight.?map|background.?model|noise.?map|\bmask\b', kind, re.I):
        raise ValueError('The selected primary is an auxiliary mask/map, not a scientific source image')
    if path.suffix.lower() == '.xisf':
        sample = header.get('_AF_SAMPLE_FORMAT')
        if sample != 'Float32':
            raise ValueError('The first XISF source-inspection route supports Float32 only; preservation of this encoding has not been verified')
        unit = record.get('calibration_unit_evidence', {})
        if unit.get('status') not in {'native_encoding_assumption', 'documented_native_domain'}:
            raise ValueError('Unsupported native XISF source encoding/units: ' + str(unit.get('reason', 'No verified unit evidence')))
        bitpix = -32
    else:
        bitpix = header.get('BITPIX')
        if type(bitpix) is not int or bitpix not in (8, 16, 32, 64, -32, -64):
            raise ValueError('Unsupported FITS primary BITPIX for an exact-byte view copy')
        for key in ('BSCALE', 'BZERO'):
            value = header.get(key, 1 if key == 'BSCALE' else 0)
            if type(value) is bool:
                raise ValueError('FITS scaling declarations must be finite numbers')
            try:
                if not math.isfinite(float(value)):raise ValueError()
            except (TypeError, ValueError, OverflowError):
                raise ValueError('FITS scaling declarations must be finite numbers')
        if header.get('BUNIT') is not None and not isinstance(header['BUNIT'], str):
            raise ValueError('BUNIT must be a textual declaration')
        sample = {-32: 'Float32', -64: 'Float64'}.get(bitpix, 'FITS BITPIX ' + str(bitpix))
    return {'width': width, 'height': height, 'planes': planes,
            'sample_format': sample, 'bitpix': bitpix, 'color_space': 'RGB' if planes == 3 else 'Gray',
            'image_id': header.get('_AF_PRIMARY_IMAGE', ''),
            'image_type': header.get('_AF_IMAGE_TYPE', header.get('IMAGETYP', ''))}


def prepare_source_inspection(frame_id, catalog, allowed_roots, project):
    """Resolve one catalog ID against current primary facts and canonical lineage.

    Reads only bounded primary metadata/stat and the existing bounded archive
    ledger. Does not compute any science/content digest or mutate the catalog.
    """
    if not isinstance(frame_id, str) or not re.fullmatch('[0-9a-f]{20}', frame_id):
        raise ValueError('Choose one exact prepared frame ID')
    matches = [r for r in catalog.get('files', []) if isinstance(r, dict) and r.get('id') == frame_id]
    if len(matches) != 1:
        raise ValueError('Prepared frame is missing or has an ambiguous catalog identity')
    row = matches[0]
    if not isinstance(row.get('path'), str) or not Path(row['path']).is_absolute():
        raise ValueError('Prepared source catalog path must be absolute')
    requested = Path(row['path'])
    path = requested.resolve(strict=True)
    roots = [Path(p).resolve(strict=True) for p in allowed_roots]
    if not roots or not any(path.is_relative_to(root) for root in roots):
        raise ValueError('Prepared source is outside the imported roots')
    if path.suffix.lower() not in {'.fit', '.fits', '.fts', '.xisf'}:
        raise ValueError('Source inspection supports prepared FITS/XISF primaries only')
    before = _stamp(path)
    header_before = bounded_header_identity(path)
    header = image_header(path)
    current = describe(path, primary_header=header)
    header_after = bounded_header_identity(path)
    archived = bound_archive_source(project, path, header_after)
    if archived is None:
        raise ValueError('Source inspection requires canonical completed archive preparation lineage')
    if (before != _stamp(path) or requested.resolve(strict=True) != path
            or header_before != header_after):
        raise ValueError('Prepared primary changed while resolving source inspection')
    if current.get('processing_family') == 'rendered_rgb':
        raise ValueError('Rendered RGB belongs to its separate encoding workflow')
    integrity = (archived.get('archive_format') == '7z'
                 and archived.get('stream_integrity_verified') is True
                 and archived.get('integrity_method') == 'libarchive-7z-stream') or archived.get('crc32_verified') is True
    if (not integrity
            or not re.fullmatch('[0-9a-f]{32}', str(archived.get('operation_id', '')))
            or not re.fullmatch('[0-9a-f]{64}', str(archived.get('member_id', '')))):
        raise ValueError('Canonical source has no complete verified archive preparation identity')
    primary = _primary(header, path, current)
    summary = archived.get('summary')
    if not isinstance(summary, dict) or summary.get('header_sha256') != header_after['sha256']:
        raise ValueError('Canonical primary summary is missing or contradicts the current header seal')
    declared = summary.get('primary', {})
    if any(declared.get(key) != primary[key] for key in ('width', 'height', 'planes', 'color_space')) or (path.suffix.lower() == '.xisf' and declared.get('sample_format') != primary['sample_format']):
        raise ValueError('Canonical primary layout/encoding contradicts the current source')
    labels = ' '.join(str(declared.get(k) or '') for k in ('image_id', 'image_type'))
    if re.search(r'rejection|crop.?mask|weight.?map|background.?model|noise.?map|\bmask\b', labels, re.I):
        raise ValueError('Canonical selected primary is an auxiliary mask/map')
    old_state, fresh_state = summary.get('signal_linearity'), current.get('signal_linearity')
    if old_state not in _STATE or fresh_state not in _STATE:
        raise ValueError('Prepared source signal-state evidence is malformed')
    if old_state != 'unknown' and fresh_state != 'unknown' and old_state != fresh_state:
        raise ValueError('Current primary signal state contradicts its canonical archive summary')
    signal = fresh_state if fresh_state != 'unknown' else old_state
    stage = summary.get('processing_stage', 'unknown')
    if stage not in {'raw', 'calibrated', 'integrated', 'composed', 'unknown'}:
        raise ValueError('Canonical source processing stage is malformed')
    state = {'processing_stage': stage, 'signal_linearity': signal,
             'channel_layout': 'RGB' if primary['planes'] == 3 else 'mono'}
    warnings = list(archived['qualifications']) + [_WARNING]
    if signal == 'unknown':
        warnings.append('Scientific signal linearity remains unknown; viewing does not authorize linear preprocessing or nonlinear finishing.')
    unit = deepcopy(current['calibration_unit_evidence'])
    if path.suffix.lower() != '.xisf':
        unit = {'status': 'exact_fits_storage_copy', 'bunit': header.get('BUNIT'),
                'bscale': header.get('BSCALE', 1), 'bzero': header.get('BZERO', 0),
                'reason': 'FITS storage, scaling and declared units are preserved byte for byte; physical calibration and normalization are not certified.'}
        warnings.append(unit['reason'])
    if unit['status'] == 'native_encoding_assumption':
        warnings.append('Source numerical-domain qualification: ' + unit['reason'])
    warnings = list(dict.fromkeys(warnings))
    binding = {'path': str(path), **before, 'header_identity': deepcopy(header_after),
               'expected_sha256': archived['sha256'],
               'archive_source': {k: deepcopy(archived[k]) for k in
                                  ('operation_id', 'archive_path', 'archive_identity', 'member',
                                   'member_id', 'sha256', 'header_sha256')},
               'verification': 'Fresh bounded primary metadata; complete expected archive-member SHA checked at execution'}
    metadata = {'frame_id': frame_id, 'canonical_source_id': current['id'],
                'primary': primary, 'input_state': state,
                'primary_state_evidence': deepcopy(current.get('processing_state_evidence', {})),
                'canonical_summary': deepcopy(summary),
                'unit_evidence': deepcopy(unit)}
    channel = {'name': 'image', 'lights': [str(path)], 'input_state': deepcopy(state),
               **{role: {'kind': 'master', 'files': []} for role in _ROLES}}
    config = {'job_kind': _KIND, 'workflow': _KIND, 'operation_class': _OPERATION,
              'name': 'Inspect prepared image · ' + path.name,
              'mode': 'OSC' if primary['planes'] == 3 else 'Mono',
              'output_signal_linearity': signal, 'source_inspection_request': {'frame_id': frame_id},
              'source_inspection': metadata, 'channels': [channel],
              'source_bindings': {frame_id: binding}, 'options': {'memory_ratio': .5},
              'scientific_qualifications': [{'code': 'source_inspection_qualification',
                  'field': 'source', 'message': w} for w in warnings]}
    evidence = {'ok': True, 'errors': [], 'warnings': warnings, 'records': {str(path): current},
                'steps': ['Audit the complete prepared source', 'Convert only the primary image',
                          'Measure full numeric validity and range', 'Publish display-only preview and five tiles',
                          'Verify source content unchanged'], 'source_inspection': deepcopy(metadata)}
    _safe_json(config); _safe_json(evidence)
    return config, evidence


def run_source_inspection(job):
    """Run only after root Job.run ownership/heavy/all-registry/source audit.

    No independent native runner or terminal exception handling: existing Job.run
    owns cancellation/failure persistence. Numerical conversion equivalence is a
    separate generated/actual QA gate, not inferred from native exit status.
    """
    config = job.config
    if (config.get('job_kind') != _KIND or config.get('workflow') != _KIND
            or config.get('operation_class') != _OPERATION or config.get('public_recipe') is not None):
        raise ValueError('A typed representation-only source-inspection configuration is required')
    meta = config['source_inspection']; state = meta['input_state']; fid = meta['frame_id']
    if not isinstance(config.get('source_inspection_request'), dict) or config['source_inspection_request'].get('frame_id') != fid:
        raise ValueError('Source inspection request differs from its canonical frame binding')
    if state.get('signal_linearity') not in _STATE or config.get('output_signal_linearity') != state['signal_linearity']:
        raise ValueError('Source inspection must preserve its explicit signal state')
    channels = config.get('channels', [])
    if (len(channels) != 1 or len(channels[0].get('lights', [])) != 1
            or any(channels[0].get(role, {}).get('files') for role in _ROLES)
            or any(config.get(k) for k in ('finishing', 'background_passes', 'pair_inputs', 'recompose_from', 'restart_from'))):
        raise ValueError('Source inspection permits exactly one prepared primary and no processing stages')
    bindings = config.get('source_bindings', {})
    if set(bindings) != {fid}:
        raise ValueError('Source inspection must have one exact canonical binding')
    binding = bindings[fid]; source = channels[0]['lights'][0]
    if source != binding['path'] or channels[0].get('input_state') != state:
        raise ValueError('Source inspection input/state differs from its canonical binding')
    audited = json.loads((job.dir/'source-content-before.json').read_bytes())
    if (not isinstance(audited, list) or len(audited) != 1
            or audited[0].get('path') != source or audited[0].get('sha256') != binding['expected_sha256']
            or audited[0].get('header_identity') != binding['header_identity']):
        raise ValueError('The prepared source complete content/header audit is missing or changed')
    primary = meta['primary']; shape = [primary['height'], primary['width']]
    if primary['planes'] == 3:shape = [3, *shape]
    if (not all(type(primary.get(k)) is int and primary[k] > 0 for k in ('width', 'height', 'planes'))
            or state.get('channel_layout') != ('RGB' if primary['planes'] == 3 else 'mono')
            or config.get('mode') != ('OSC' if primary['planes'] == 3 else 'Mono')
            or primary['planes'] not in (1, 3)
            or (Path(source).suffix.lower() == '.xisf' and primary['sample_format'] != 'Float32')):
        raise ValueError('Source inspection has an unsupported primary encoding')
    before = _stamp(Path(source))
    if any(before[k] != binding[k] for k in ('device', 'inode', 'bytes', 'mtime_ns')):
        raise ValueError('Prepared source identity changed before conversion')
    job.check_cancel()
    budget = max(binding['bytes'], 2*primary['width']*primary['height']*primary['planes']*4) + 128*1024**2
    atomic_json(job.dir/'source-inspection-disk-budget.json', require_disk(budget, path=job.dir), immutable=True)
    target = job.dir/'products/supplied_source.fit'
    if target.exists():raise FileExistsError('A source-view artifact already exists; outputs are not overwritten')
    job.log('Opening only the prepared primary; no scientific processing will be applied', 'Inspecting supplied image')
    if Path(source).suffix.lower() == '.xisf':
        job.convert_one(source, target, 'source_inspection_import', allow_constant=True)
        method = 'Siril primary-only format conversion'
        equivalence = {'status': 'not_verified_by_runtime_conversion',
            'reason': 'Format conversion/finite statistics do not prove full sample identity; independent native QA is separate.'}
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        with Path(source).open('rb') as inp, target.open('xb') as out:
            while True:
                job.check_cancel()
                block = inp.read(4*1024*1024)
                if not block:break
                out.write(block);digest.update(block)
            out.flush()
            import os
            os.fsync(out.fileno())
        if digest.hexdigest() != binding['expected_sha256']:
            raise ValueError('FITS source content changed during the exact-byte copy')
        method = 'Exact FITS byte copy; no native processing'
        equivalence = {'status': 'expected_source_byte_digest_verified',
            'sha256': digest.hexdigest(),
            'reason': 'Copied bytes match the complete expected source SHA; storage/scaling/precision are unchanged.'}
    job.check_cancel()
    copied_header = image_header(target)
    actual_shape = [copied_header['NAXIS2'], copied_header['NAXIS1']]
    if copied_header.get('NAXIS') == 3:actual_shape = [copied_header.get('NAXIS3'), *actual_shape]
    allowed_shapes = [shape] + ([[1, *shape]] if len(shape) == 2 else [])
    if actual_shape not in allowed_shapes or copied_header.get('BITPIX') != primary['bitpix']:
        raise ValueError('View primary dimensions/channels/encoding differ from the source')
    # Existing product writer repeats streamed integrity checking and records
    # display sampling separately; explicit state prevents its LINEAR default.
    job.config['output_signal_linearity'] = state['signal_linearity']
    product = job.add_product(target, 'Supplied primary · representation-only view',
                              stage='source_inspection', allow_constant=True, publish=False)
    if product['stats']['shape'] not in allowed_shapes:
        raise ValueError('Converted primary dimensions/channels differ from the source')
    if product['stats']['bitpix'] != primary['bitpix']:
        raise ValueError('The view encoding differs from its prepared source')
    if Path(source).suffix.lower() != '.xisf' and product['sha256'] != binding['expected_sha256']:
        raise ValueError('FITS view publication differs from the source exact-byte seal')
    if product.get('signal_linearity') != state['signal_linearity']:
        raise ValueError('Publication changed the source scientific state')
    product.update(operation_class=_OPERATION, processing_stage=state['processing_stage'],
                   channel_layout=state['channel_layout'],
                   source_identity=deepcopy(binding), state_provenance=deepcopy(meta))
    receipt = {'schema_version': 1, 'job_kind': _KIND, 'operation_class': _OPERATION,
               'source_binding': deepcopy(binding), 'input_state': deepcopy(state),
               'output_state': deepcopy(state), 'output_relative': target.relative_to(job.dir).as_posix(),
               'output_sha256': product['sha256'], 'statistics': deepcopy(product['stats']),
               'conversion_method': method, 'numeric_equivalence': equivalence,
               'scientific_qualifications': deepcopy(config['scientific_qualifications']),
               'native_receipts': deepcopy(job.native_receipts),
               'display_only': True, 'pixel_operations': []}
    job.verify_sources()
    if sha256_file(target) != product['sha256']:
        raise ValueError('Source view changed during publication')
    product['source_integrity'] = 'all selected original source hashes unchanged'
    receipt['source_integrity'] = product['source_integrity']
    with job.state_lock:
        job.check_cancel()
        atomic_json(job.dir/'source-inspection-receipt.json', receipt, immutable=True)
        job.products.append(product)
        job.status = 'completed_with_warnings'
        job.log('Prepared primary view saved; source state and inherited qualifications preserved',
                'Completed with qualifications')
    return receipt
