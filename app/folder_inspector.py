"""Read-only folder understanding and explicit continuation proposals.

This is discovery, not a scientific acceptance receipt. Only the primary image's
bounded header is inspected; pixel data, archive extraction and native processing
are deliberately outside this module. A proposal still goes through normal v2
review, fresh preflight, full source hashes and native output validation.
"""
from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path, PurePosixPath
import hashlib
import json
import math
import os
import re
import selectors
import struct
import subprocess
import time
import uuid
import xml.etree.ElementTree as ET

from catalog import PROJECT, describe
from schema import MODES, default_recipe, normalize_recipe


MAX_HEADER = 16 * 1024 * 1024
MAX_ARCHIVES = 32
MAX_ARCHIVE_ENTRIES = 10000
MAX_ARCHIVE_OUTPUT = 1024 * 1024
_CAL_ROLES = {'bias', 'dark', 'flat', 'darkflat'}
_NONLINEAR = {'HistogramTransformation', 'GeneralizedHyperbolicStretch',
              'MaskedStretch', 'ArcsinhStretch', 'AutoHistogram', 'CurvesTransformation'}
_STEP_PROCESSES = {
    'calibration': {'ImageCalibration', 'calibrate', 'calibrate_single'},
    'registration': {'StarAlignment', 'register', 'seqapplyreg'},
    'integration': {'ImageIntegration', 'DrizzleIntegration', 'stack', 'stackall'},
    'mosaic': {'PhotometricMosaic', 'GradientMergeMosaic'},
    'crop': {'Crop', 'DynamicCrop'},
    'background_extraction': {'DynamicBackgroundExtraction', 'AutomaticBackgroundExtractor', 'GradientCorrection', 'GraXpert', 'subsky'},
    'spcc': {'SpectrophotometricColorCalibration', 'SPCC', 'spcc'},
}
_KNOWN_PROCESSES = set().union(*_STEP_PROCESSES.values(), _NONLINEAR,
    {'WeightedBatchPreprocessing', 'PixelMath', 'Crop', 'DynamicCrop', 'ScreenTransferFunction'})


def _key(value):
    return re.sub(r'[^A-Z0-9]', '', str(value or '').upper())


def _target(value):
    text = str(value or 'Unidentified').strip()
    match = re.fullmatch(r'(NGC|IC|M)\s*(\d+)', text, re.I)
    return match[1].upper() + ' ' + match[2] if match else text


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False).encode()).hexdigest()[:20]


def _tag(node):
    return node.tag.split('}')[-1]


def _header_history(path, size, mtime_ns):
    """Read the bounded current primary header, never a stat-keyed memo.

    A metadata editor can preserve size and modification time while changing
    LINEAR or processing history. Those discovery hints cannot validate a
    cached scientific state. Keep the three-argument API for callers; compute
    header identity from fresh bytes in the curated ledger's existing domain.
    No science pixels or whole-file digest are read here.
    """
    result = {'header_sha256': None, 'processes': [], 'signatures': {},
              'history_sha256': None, 'history_chars': 0, 'image_index': 0,
              'image_count': 1, 'primary_image': '', 'image_type': '',
              'history_excerpt': '', 'warnings': [], 'explicit_linearity': None,
              'calibration_convention': None, 'acquisition_header': {}}
    result['calibration_convention_values']=[]
    result['calibration_convention_conflict']=False
    with Path(path).open('rb') as stream:
        prefix = stream.read(16)
        stream.seek(0)
        if prefix.startswith(b'XISF0100'):
            length = struct.unpack('<I', prefix[8:12])[0]
            if length > MAX_HEADER:
                raise ValueError('XISF XML header exceeds the read-only inspection limit')
            stream.seek(16)
            raw = stream.read(length)
            if len(raw) != length:
                raise ValueError('Truncated XISF XML header')
            root = ET.fromstring(raw)
            images = [node for node in root if _tag(node) == 'Image']
            if not images:
                raise ValueError('XISF contains no primary image')
            image = images[0]
            result.update(header_sha256=hashlib.sha256(raw).hexdigest(),
                          image_count=len(images), primary_image=image.attrib.get('id', ''),
                          image_type=image.attrib.get('imageType', ''))
            props = {node.attrib.get('id'): node for node in image if _tag(node) == 'Property'}
            history_node = props.get('PixInsight:ProcessingHistory')
            history = ''
            if history_node is not None:
                location = history_node.attrib.get('location', '')
                if not location and not history_node.attrib.get('compression'):
                    history = history_node.text or ''
                else:
                    result['warnings'].append('Primary processing history uses an unsupported external/compressed property; its state remains unverified.')
            classes = re.findall(r'<instance\s+[^>]*class=[\"\']([^\"\']+)', history)
            signatures = {key: node.text or '' for key, node in props.items()
                          if str(key).startswith('PCL:Signature:')}
            result['signatures'] = signatures
            # A secondary crop mask or rejection map must never supply history.
            classes += [m[1] for value in signatures.values()
                        for m in [re.search(r'(?:^|,)process=([^,]+)', value)] if m]
            result['processes'] = sorted(set(classes))
            # XISF's primary FITSKeyword declarations carry the same explicit
            # state as FITS. Secondary images/rejection maps never supply it.
            state_values=[node.attrib.get('value','').strip().strip("'").strip()
                          for node in image if _tag(node)=='FITSKeyword'
                          and node.attrib.get('name') in {'LINEAR','AF_LIN'}]
            states=[str(value).casefold() for value in state_values]
            if any(value in {'f','false','nonlinear'} for value in states):
                result['explicit_linearity']='nonlinear'
            elif any(value in {'t','true','linear'} for value in states):
                result['explicit_linearity']='linear'
            conventions=[node.attrib.get('value','').strip().strip("'").strip()
                         for node in image if _tag(node)=='FITSKeyword'
                         and node.attrib.get('name') in {'DARKMODE','CALCONV'}]
            if conventions:
                result['calibration_convention_values']=conventions
                known=set(conventions)&{'raw_includes_bias','bias_subtracted','calibrated_normalized','raw_needs_correction'}
                result['calibration_convention_conflict']=len(known)>1
                if len(known)==1:result['calibration_convention']=next(iter(known))
        elif Path(path).suffix.lower() in {'.fit', '.fits', '.fts'}:
            cards = []
            for _ in range(MAX_HEADER // 80):
                card = stream.read(80)
                if len(card) != 80:
                    raise ValueError('Truncated FITS primary header')
                cards.append(card.decode('ascii', errors='replace'))
                if card[:8].strip() == b'END':
                    break
            else:
                raise ValueError('FITS primary header exceeds inspection limit')
            result['header_sha256'] = hashlib.sha256(''.join(cards).encode()).hexdigest()
            history = '\n'.join(card[8:].rstrip() for card in cards if card[:8].strip() == 'HISTORY')
            # HISTORY is documentary evidence, never an instruction or an
            # authenticated success receipt. Retain all repeated cards in order.
            result['processes'] = sorted(p for p in _KNOWN_PROCESSES
                if re.search(r'(?<![A-Za-z0-9_])' + re.escape(p) + r'(?![A-Za-z0-9_])', history)
                and not re.search(re.escape(p) + r'.{0,32}(?:failed|failure|error)', history, re.I))
            from astropy.io import fits
            header = fits.Header.fromstring(''.join(cards), sep='')
            result['acquisition_header'] = {key: header.get(key) for key in
                ['BITPIX', 'BZERO', 'BSCALE', 'NAXIS', 'SWCREATE', 'IMAGETYP',
                 'INSTRUME', 'EXPTIME', 'GAIN', 'OFFSET', 'READOUTM', 'DATE-OBS',
                 'XBINNING', 'YBINNING']}
            result['image_type'] = str(header.get('IMAGETYP', header.get('FRAME', '')))
            values=[header.get('LINEAR'),header.get('AF_LIN')]
            if any(value is False or isinstance(value,str) and value.strip().casefold() in {'f','false','nonlinear'} for value in values):
                result['explicit_linearity'] = 'nonlinear'
            elif any(value is True or isinstance(value,str) and value.strip().casefold() in {'t','true','linear'} for value in values):
                result['explicit_linearity'] = 'linear'
            conventions=[header.get(key) for key in ['DARKMODE','CALCONV'] if header.get(key) is not None]
            result['calibration_convention_values']=conventions
            known=set(conventions)&{'raw_includes_bias','bias_subtracted','calibrated_normalized','raw_needs_correction'}
            result['calibration_convention_conflict']=len(known)>1
            if len(known)==1:result['calibration_convention']=next(iter(known))
        else:
            history = ''
            result['warnings'].append('This camera-raw format has no supported processing-history reader.')
    result['history_sha256'] = hashlib.sha256(history.encode()).hexdigest()
    result['history_chars'] = len(history)
    # Display bounded evidence, not thousands of paths/parameters per frame.
    lines = [line.strip() for line in history.splitlines()
             if any(p in line for p in _KNOWN_PROCESSES)]
    result['history_excerpt'] = '\n'.join(lines)[:1600]
    return result


def _curated_records():
    try:
        data = json.loads((PROJECT / 'docs/historical-frame-evidence.json').read_text())
        return data.get('records', {})
    except (OSError, ValueError):
        return {}


def _inspect(row, curated, archive_ledger=None):
    path = Path(row['path'])
    st = path.stat()
    fresh = describe(path)
    if row.get('id') != fresh['id']:
        raise ValueError('Catalog identity does not match the current file path')
    observed = deepcopy(_header_history(str(path), st.st_size, st.st_mtime_ns))
    after = path.stat()
    if (after.st_size, after.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
        raise ValueError('Source changed during header inspection; refresh the catalog and try again')
    image_type = observed['image_type'].lower()
    processes = set(observed['processes'])
    from archive_sources import bound_archive_source
    archived = bound_archive_source(PROJECT, path, {'sha256': observed['header_sha256']}, ledger=archive_ledger)
    if archived is not None:
        processes.update(archived['summary'].get('recorded_processes', []))
    if re.search(r'rejection|crop.?mask|weight.?map', image_type + ' ' + observed['primary_image'], re.I):
        return None
    layout = 'RGB' if fresh.get('planes') == 3 else 'CFA' if fresh.get('bayer') else 'mono' if fresh.get('planes') == 1 else 'unknown'
    stage = ('integrated' if processes & _STEP_PROCESSES['integration'] or 'masterlight' in image_type.replace(' ', '')
             else 'calibrated' if processes & _STEP_PROCESSES['calibration']
             else fresh.get('stage', 'unknown'))
    if stage == 'master':
        stage = 'unknown'
    linearity = 'nonlinear' if processes & _NONLINEAR else observed['explicit_linearity'] or 'unknown'
    acquisition = observed['acquisition_header']
    # Positive acquisition-writer/type/encoding/metadata evidence, not an empty
    # HISTORY alone. This is a scoped documentary declaration, not authentication
    # or proof that the physical detector response is linear at saturation.
    nina_raw = (stage == 'raw' and fresh.get('role') == 'light'
        and re.match(r'^N\.I\.N\.A\.\s+\d', str(acquisition.get('SWCREATE') or '')) is not None
        and str(acquisition.get('IMAGETYP') or '').strip().upper() in {'LIGHT', 'LIGHT FRAME'}
        and acquisition.get('BITPIX') == 16 and acquisition.get('BZERO') == 32768
        and acquisition.get('BSCALE') in {None, 1, 1.0} and acquisition.get('NAXIS') == 2
        and all(acquisition.get(k) not in (None, '') for k in
                ['INSTRUME', 'EXPTIME', 'GAIN', 'OFFSET', 'READOUTM', 'DATE-OBS', 'XBINNING', 'YBINNING'])
        and isinstance(acquisition.get('EXPTIME'), (float, int)) and acquisition['EXPTIME'] > 0
        and observed['history_chars'] == 0 and not observed['signatures']
        and observed['explicit_linearity'] != 'nonlinear')
    if nina_raw and linearity == 'unknown':
        linearity = 'linear'
    evidence = {'kind': 'current_primary_header', 'frame_id': fresh['id'], 'path': str(path),
                'header_sha256': observed['header_sha256'], 'bytes': st.st_size,
                'mtime_ns': st.st_mtime_ns, 'image_index': 0,
                'primary_image': observed['primary_image'], 'image_count': observed['image_count'],
                'processes': observed['processes'], 'history_sha256': observed['history_sha256'],
                'history_chars': observed['history_chars'], 'history_excerpt': observed['history_excerpt'],
                'reason': 'Current primary-image header and history; no pixel-domain or full-content acceptance asserted.'}
    if nina_raw:
        evidence['acquisition_header'] = acquisition
        evidence['acquisition_linearity_basis'] = 'NINA unsigned16 LIGHT acquisition writer with recorded sensor/readout/exposure/date and no downstream history'
    provenance = {
        'processing_stage': {'source': 'current_primary_header' if processes or image_type else 'discovery_hint',
            'reason': 'Current primary history/type records ' + stage + '.' if processes or image_type else 'Name/catalog discovery hint only; processing stage needs review.',
            'evidence_refs': [evidence]},
        'signal_linearity': {'source': 'current_primary_header', 'reason':
            'An applied nonlinear process is recorded.' if linearity == 'nonlinear' else
            'Explicit LINEAR header declaration; documentary rather than authenticated pixel provenance.' if linearity == 'linear' else
            'No sufficient current source-specific evidence of signal linearity; absence of a stretch entry is not proof.',
            'evidence_refs': [evidence]},
        'channel_layout': {'source': 'primary_image_geometry', 'reason': 'Current primary planes/CFA metadata identify ' + layout + ' pixels.'},
    }
    warnings = list(observed['warnings'])
    if archived is not None:
        provenance['upstream_qualifications'] = list(archived['qualifications'])
        provenance['archive_source'] = {key: deepcopy(archived[key]) for key in
            ['operation_id', 'member_id', 'member', 'archive_path', 'sha256', 'header_sha256']}
        evidence['archive_source'] = deepcopy(provenance['archive_source'])
        warnings.extend(archived['qualifications'])
    if nina_raw:
        provenance['signal_linearity'] = {
            'source': 'documented_nina_raw_acquisition', 'status': 'documentary_declaration',
            'reason': 'NINA unsigned16 LIGHT acquisition header records sensor, readout, exposure and date; official save/display contracts support an unstretched raw declaration.',
            'evidence_refs': [evidence],
            'source_refs': ['https://nighttime-imaging.eu/docs/master/site/tabs/options/imaging/',
                            'https://nighttime-imaging.eu/docs/master/site/advanced/file_formats/fits/'],
            'limits': ['Header metadata is not authenticated complete processing provenance.',
                       'This does not prove detector linearity, absence of saturation, or adequate calibration.']}
    h = curated.get(fresh['id'])
    valid_curated = False
    if h:
        identity = h.get('source_identity', {})
        valid_curated = (h.get('path') == str(path) and identity.get('bytes') == st.st_size
            and identity.get('mtime_ns') == st.st_mtime_ns
            and identity.get('header_sha256') == observed['header_sha256'])
        if valid_curated:
            state = {'processing_stage': stage, 'signal_linearity': linearity, 'channel_layout': layout}
            for key, declaration in h.get('effective_declarations', {}).items():
                if key in state and isinstance(declaration, dict):
                    state[key] = declaration.get('value', state[key])
                    provenance[key] = deepcopy(declaration)
            stage, linearity, layout = (state[k] for k in ['processing_stage', 'signal_linearity', 'channel_layout'])
            # Current explicit nonlinear history always wins over an old linear declaration.
            if processes & _NONLINEAR or observed['explicit_linearity'] == 'nonlinear':
                linearity = 'nonlinear'
                provenance['signal_linearity'] = {'source': 'current_primary_history',
                    'reason': 'Current source records nonlinear processing; cannot continue linear preparation.'}
        else:
            warnings.append('Curated historical declaration no longer matches current path/stat/header identity; not applied.')
    steps = {}
    for step, names in _STEP_PROCESSES.items():
        hits = sorted(processes & names)
        if hits:
            steps[step] = {'id': step, 'label': step.replace('_', ' ').title(),
                'status': 'history_recorded', 'reason': 'Primary history records ' + ', '.join(hits) + '; prior quality is not newly verified.'}
    if stage == 'integrated' and 'integration' not in steps:
        steps['integration'] = {'id': 'integration', 'label': 'Integration',
            'status': 'documentary_declaration' if valid_curated or 'masterlight' in image_type.replace(' ', '') else 'discovery_hint',
            'reason': 'Use the supplied integrated master as a continuation; do not stack it as a new exposure.'}
    if valid_curated:
        for name, prior in h.get('prior_processing', {}).items():
            key = 'background_extraction' if name == 'dbe' else name
            if prior.get('status') in {'historical_documented', 'historical_preprocessed_not_revalidated'}:
                steps.setdefault(key, {'id': key, 'label': key.replace('_', ' ').title(),
                                      'status': prior['status'], 'reason': prior.get('reason', '')})
    if 'WeightedBatchPreprocessing' in processes:
        steps.setdefault('calibration', {'id': 'calibration', 'label': 'Prior preprocessing',
            'status': 'historical_preprocessed_not_revalidated',
            'reason': 'WBPP preprocessing signature exists; exact applied calibration and physical adequacy are not newly proved.'})
    return {'record': fresh, 'state': {'processing_stage': stage, 'signal_linearity': linearity,
            'channel_layout': layout}, 'provenance': provenance, 'evidence': evidence,
            'steps': steps, 'warnings': warnings, 'curated': valid_curated,
            'calibration_convention': observed['calibration_convention'],
            'nina_raw_acquisition': nina_raw}


def _family_folder(row):
    folder = Path(row['folder'])
    if row.get('stage') == 'raw' and row.get('role') == 'light':
        # Acquisition programs often create target/filter/bin/gain subfolders.
        # Their exact target ancestor reunites compatible filters; instrument,
        # bin, ROI, readout and exposure still partition the physical cohort.
        wanted = _key(row.get('object'))
        if wanted and wanted not in {'UNIDENTIFIED', 'CALIBRATION'}:
            ancestor = next((p for p in [folder, *folder.parents] if _key(p.name) == wanted), None)
            if ancestor is not None:
                return str(ancestor)
    # Group adjacent per-filter folders without merging unrelated processing versions.
    while re.fullmatch(r'(?:raw|lights?|calibrated|registered|integrated|masters?|masterlight|filter[-_ ]*[LRGBHOS]|[LRGBHOS]|Ha|OIII|SII)', folder.name, re.I):
        folder = folder.parent
    return str(folder)


def _documented_sibling_family(item):
    """Bridge only punctuation variants of one documented integrated family.

    This is not a target/shape join. Both actual family directories must be
    immediate siblings with identical alphanumeric names; primary acquisition
    optics, dimensions, header center and source-specific linear/integrated
    evidence are required. Header centers are rounded only to 1e-6 degree to
    tolerate serialization precision (not registration or pointing tolerance).
    """
    row, state = item['record'], item['state']
    if state != {'processing_stage': 'integrated', 'signal_linearity': 'linear', 'channel_layout': 'mono'}:
        return None
    integration = item.get('steps', {}).get('integration', {})
    source_backed = item.get('curated') or integration.get('status') == 'history_recorded'
    if not source_backed:
        return None
    required = ['camera','bin_x','bin_y','telescope','focal','pixel_size','width','height','ra','dec']
    if any(row.get(k) in (None, '') for k in required):
        return None
    numbers = {}
    try:
        for key in ['bin_x','bin_y','focal','pixel_size','width','height','ra','dec']:
            value = float(row[key])
            if not math.isfinite(value):return None
            numbers[key] = value
    except (TypeError,ValueError):
        return None
    if not(0 <= numbers['ra'] < 360 and -90 <= numbers['dec'] <= 90):return None
    if any(numbers[k] <= 0 for k in ['bin_x','bin_y','focal','pixel_size','width','height']):return None
    # Effective integrated state, never a stale scanner raw label, determines
    # which per-filter directory is stripped before sibling comparison.
    actual = Path(_family_folder({**row, 'stage': 'integrated'}))
    canonical = _key(actual.name)
    if not canonical or len(canonical) < 5:return None
    signature = {**{k:_key(row[k]) for k in ['camera','telescope']},
                 **numbers, 'ra':round(numbers['ra'],6),'dec':round(numbers['dec'],6)}
    evidence = {'source': 'documented_integrated_sibling_family',
        'family_parent': str(actual.parent), 'actual_family_folder': str(actual),
        'punctuation_normalized_name': canonical, 'matched_metadata': signature,
        'reason': 'Documented linear integrated channels have matching detector/bin/optics/geometry/header center and punctuation-only sibling family names; native alignment and source SHA are still required.',
        'center_precision_degrees': .000001}
    return ('documented-sibling',str(actual.parent),canonical,
            json.dumps(signature,sort_keys=True,separators=(',',':'))),evidence


def _cohort(item):
    row, state = item['record'], item['state']
    fields = ['camera', 'bin_x', 'bin_y', 'gain', 'offset', 'read_mode', 'telescope']
    if state['processing_stage'] in {'raw', 'calibrated', 'unknown'}:
        fields += ['width', 'height', 'roi_x', 'roi_y', 'bayer', 'cfa_x', 'cfa_y', 'exposure']
    family = item.get('_documented_sibling_key', _family_folder(row))
    values = []
    for key in fields:
        value = row.get(key)
        if '_documented_sibling_key' in item and key in {'bin_x','bin_y','gain','offset'} and value is not None:
            try:value = format(float(value), '.15g')
            except (TypeError,ValueError):pass
        values.append((key,str(value)))
    return (_key(row.get('object')), family,
            tuple(values), tuple(state.items()),
            'background_extraction' in item['steps'], 'spcc' in item['steps'])


def _temperature_cohorts(items):
    """Use the executor's documented 2 C tolerance without transitive drift.

    Each known-temperature cohort has max-min <= 2 C, not merely neighbouring
    pairs within tolerance. Unknown temperatures never merge with known values.
    This is an engineering compatibility policy, not proof of dark adequacy.
    """
    if items[0]['state']['processing_stage'] == 'integrated':
        return [items]
    known, unknown = [], []
    for item in items:
        value = item['record'].get('temperature')
        if isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value):
            known.append(item)
        else:
            unknown.append(item)
    groups = []
    for item in sorted(known, key=lambda x: x['record']['temperature']):
        if not groups or item['record']['temperature'] - groups[-1][0]['record']['temperature'] > 2:
            groups.append([item])
        else:
            groups[-1].append(item)
    if unknown:
        groups.append(unknown)
    return groups


def _mode(channels, layout):
    if layout in {'RGB', 'CFA'}:
        return 'OSC', ['RGB']
    available = set(channels)
    for mode in ['SHO', 'HOO', 'LRGB', 'RGB']:
        if set(MODES[mode]) <= available:
            return mode, MODES[mode]
    # A single line is still a useful monochrome continuation, not fake color.
    chosen = next((c for c in ['L', 'H', 'O', 'S', 'R', 'G', 'B'] if c in available), sorted(available)[0])
    return 'Mono', [chosen]


def _match(light, cal, role):
    from engine import metadata_match
    errors, unknowns = metadata_match(light, cal, role)
    return errors, sorted(set(unknowns))


def _calibration(science, calibrations, channel):
    """Only fully recorded compatible families can populate a proposed recipe."""
    selections = {'scope': channel, 'overrides': []}
    report, blockers = {}, []
    unique_science = {json.dumps({k: x['record'].get(k) for k in
        ['width', 'height', 'planes', 'camera', 'bin_x', 'bin_y', 'gain', 'offset',
         'read_mode', 'roi_x', 'roi_y', 'bayer', 'cfa_x', 'cfa_y', 'temperature',
         'exposure', 'filter', 'filter_source', 'telescope', 'focal', 'pixel_size', 'rotation']}, sort_keys=True): x['record'] for x in science}
    science_records = list(unique_science.values())
    for role in ['bias', 'dark', 'flat', 'darkflat']:
        matches, near = [], []
        for item in calibrations:
            row = item['record']
            if row['role'] != role:
                continue
            errors, unknowns = [], []
            for source in science_records:
                mismatch, missing = _match(source, row, role)
                errors.extend(mismatch)
                unknowns.extend(missing)
            errors = list(dict.fromkeys(errors))
            unknowns = list(dict.fromkeys(unknowns))
            if item['state']['signal_linearity'] == 'nonlinear':
                errors.append('Calibration source records nonlinear processing')
            if item['state']['processing_stage'] == 'calibrated' and not item['calibration_convention']:
                unknowns.append('processed calibration source has unknown bias/flat convention')
            # Header identities, not filenames, must support detector/role claims.
            origin = row.get('metadata_evidence', {}).get('role', {}).get('origin')
            if origin != 'header':
                unknowns.append('calibration role is inferred rather than header-confirmed')
            candidate = {'frame_id': row['id'], 'status': 'incompatible' if errors else 'metadata_unknown' if unknowns else 'compatible_metadata',
                         'errors': errors, 'unknowns': sorted(set(unknowns))}
            if not errors and not unknowns:
                matches.append(item)
            near.append(candidate)
        near.sort(key=lambda c: (bool(c['errors']), len(c['errors']), len(c['unknowns']), c['frame_id']))
        report[role] = {'compatible_count': len(matches), 'selected_frame_ids': [],
                        'near_matches': near[:8], 'candidate_count': len(near)}
        selections[role] = {'kind': 'master', 'frame_ids': [], 'convention': None}
        if role == 'darkflat':
            # The dark-flat must match the selected RAW FLAT, never science exposure.
            continue
        masters = [x for x in matches if x['record']['stage'] == 'master'
                   or x['state']['processing_stage'] != 'raw']
        if len(masters) == 1:
            selected = masters
            kind = 'master'
        elif masters:
            blockers.append(channel + ': multiple compatible ' + role + ' masters require a source-specific choice.')
            continue
        else:
            families = defaultdict(list)
            for item in matches:
                if item['state']['processing_stage'] != 'raw':
                    continue
                row = item['record']
                families[(row['folder'], row.get('exposure'))].append(item)
            if len(families) != 1:
                if not matches and role in {'dark', 'flat'}:
                    blockers.append(channel + ': no fully documented compatible ' + role + ' family; unknown metadata is not a match.')
                elif matches:
                    blockers.append(channel + ': multiple compatible raw ' + role + ' families require a source-specific choice.')
                continue
            selected = next(iter(families.values()))
            kind = 'raw'
        convention = None
        if role == 'flat':
            convention = 'raw_needs_correction' if kind == 'raw' else selected[0]['calibration_convention']
            if kind == 'master' and convention != 'calibrated_normalized':
                blockers.append(channel + ': candidate flat master has no documented calibrated/normalized convention; left unselected.')
                continue
        if role == 'dark':
            convention = 'raw_includes_bias' if kind == 'raw' else selected[0]['calibration_convention']
            if convention not in {'raw_includes_bias', 'bias_subtracted'}:
                blockers.append(channel + ': candidate dark master has unknown bias convention; left unselected.')
                continue
        frame_ids = [x['record']['id'] for x in sorted(selected, key=lambda x: x['record']['path'])]
        if len(frame_ids) > 1000:
            blockers.append(channel + ': calibration family exceeds the recipe limit; split it explicitly.')
            continue
        selections[role] = {'kind': kind, 'frame_ids': frame_ids, 'convention': convention}
        report[role]['selected_frame_ids'] = frame_ids
    flat = selections['flat']
    if flat['kind'] == 'raw' and flat['frame_ids']:
        by_id = {x['record']['id']: x for x in calibrations}
        flat_targets = [by_id[fid]['record'] for fid in flat['frame_ids']]
        matched = []
        near = []
        for item in calibrations:
            row = item['record']
            if row['role'] not in {'dark', 'darkflat'}:
                continue
            errors, unknowns = [], []
            for target in flat_targets:
                mismatch, missing = _match(target, row, 'dark')
                errors.extend(mismatch)
                unknowns.extend(missing)
            errors = list(dict.fromkeys(errors))
            unknowns = list(dict.fromkeys(unknowns))
            if item['state']['signal_linearity'] == 'nonlinear':
                errors.append('Dark-flat source records nonlinear processing')
            if item['state']['processing_stage'] == 'calibrated' and not item['calibration_convention']:
                unknowns.append('processed dark-flat has unknown bias convention')
            origin = row.get('metadata_evidence', {}).get('role', {}).get('origin')
            if origin != 'header':
                unknowns.append('dark-flat role is not header-confirmed')
            near.append({'frame_id': row['id'], 'status': 'incompatible' if errors else 'metadata_unknown' if unknowns else 'compatible_metadata',
                         'errors': errors, 'unknowns': unknowns})
            if not errors and not unknowns:
                matched.append(item)
        families = defaultdict(list)
        for item in matched:
            row = item['record']
            families[(row['folder'], row['stage'], item['calibration_convention'])].append(item)
        report['darkflat'] = {'candidate_count': len(near), 'compatible_count': len(matched),
                             'near_matches': sorted(near, key=lambda x: (bool(x['errors']), len(x['errors']), len(x['unknowns'])))[:8],
                             'selected_frame_ids': []}
        if len(families) == 1:
            family = next(iter(families.values()))
            kind = 'master' if family[0]['record']['stage'] == 'master' or family[0]['state']['processing_stage'] != 'raw' else 'raw'
            convention = family[0]['calibration_convention'] if kind == 'master' else 'raw_includes_bias'
            if convention in {'raw_includes_bias', 'bias_subtracted'} and (kind != 'master' or len(family) == 1) and len(family) <= 1000:
                ids = [x['record']['id'] for x in family]
                selections['darkflat'] = {'kind': kind, 'frame_ids': ids, 'convention': convention}
                report['darkflat']['selected_frame_ids'] = ids
        if not selections['darkflat']['frame_ids'] and not selections['bias']['frame_ids']:
            blockers.append(channel + ': raw flats need compatible bias or exposure-matched dark-flat correction.')
    if not selections['flat']['frame_ids'] or not (selections['dark']['frame_ids'] or selections['bias']['frame_ids']):
        blockers.append(channel + ': raw calibration is incomplete; no silent uncalibrated diagnostic was enabled.')
    if selections['dark'].get('convention') == 'bias_subtracted' and not selections['bias']['frame_ids']:
        blockers.append(channel + ': bias-subtracted dark requires a compatible bias.')
    if selections['darkflat'].get('convention') == 'bias_subtracted' and not selections['bias']['frame_ids']:
        blockers.append(channel + ': bias-subtracted dark-flat requires a compatible bias for exactly-once flat correction.')
    return selections, report, list(dict.fromkeys(blockers))


def _group(items, calibrations):
    first = items[0]
    row, state = first['record'], first['state']
    channels = defaultdict(list)
    for item in items:
        r = item['record']
        channel = 'RGB' if state['channel_layout'] in {'RGB', 'CFA'} else r.get('filter') or 'Unknown'
        channels[channel].append(item)
    mode, actual_channels = _mode(channels, state['channel_layout'])
    gid = 'folder-' + _digest(sorted(x['record']['id'] for x in items))
    target = _target(row.get('object'))
    recipe = default_recipe()
    recipe.update(recipe_id=str(uuid.uuid5(uuid.NAMESPACE_URL, 'astroflow:' + gid)),
                  name=target + ' ' + mode + ' continuation', target=target,
                  acquisition_mode='osc_broadband' if mode == 'OSC' else 'supplied_channels')
    recipe['composition']['mode'] = mode
    recipe['inputs'] = []
    recipe['calibration'] = []
    unknowns, blockers, reports = [], [], {}
    if state['processing_stage'] not in {'raw', 'calibrated', 'integrated'}:
        blockers.append('The actual processing stage is unknown; the draft integrated state is provisional and must be corrected before execution.')
    if state['signal_linearity'] == 'unknown':
        blockers.append('Confirm signal linearity from source-specific processing provenance before execution.')
    if state['channel_layout'] == 'unknown':
        blockers.append('Primary pixel layout is unknown.')
    if 'Unknown' in actual_channels:
        blockers.append('The single-channel identity is unknown; identify its actual filter before applying this draft.')
    nonlinear = state['signal_linearity'] == 'nonlinear'
    if nonlinear:
        recipe['workflow'] = 'finishing'
        recipe['output_intent']['signal_linearity'] = 'nonlinear'
        recipe['background_passes'] = []
        if state['channel_layout'] != 'RGB':
            blockers.append('This nonlinear mono continuation is not supported by the current public Finishing input contract.')
        # Finishing operates on one supplied image, not a new narrowband palette.
        actual_channels = [next(iter(channels))]
        recipe['composition']['mode'] = 'OSC' if state['channel_layout'] == 'RGB' else 'Mono'
    selected_by_channel = {}
    for actual in actual_channels:
        options = sorted(channels[actual], key=lambda x: (not x['curated'],
            'masterlight' not in x['record']['name'].lower(), x['record'].get('generated', False), x['record']['path']))
        selected = options[:1] if state['processing_stage'] == 'integrated' or nonlinear else options
        if len(options) > 1 and (state['processing_stage'] == 'integrated' or nonlinear):
            blockers.append(actual + ': several integrated variants exist; review the selected documented base and alternatives before running.')
        if len(selected) > 2000:
            blockers.append(actual + ': science family exceeds the recipe input limit; explicit partitioning is required.')
            selected = []
        channel = 'image' if nonlinear else actual
        selected_by_channel[channel] = selected
        declared = deepcopy(state)
        if declared['processing_stage'] not in {'raw', 'calibrated', 'integrated'}:
            declared['processing_stage'] = 'integrated'
        provenance = deepcopy(selected[0]['provenance'] if selected else first['provenance'])
        provenance['folder_analysis'] = {'group_id': gid, 'source_channel': actual,
            'reason': 'Read-only documentary recommendation; native preflight and full source-content audit remain mandatory.'}
        recipe['inputs'].append({'id': 'science-' + channel, 'role': 'science', 'channel': channel,
                                 'frame_ids': [x['record']['id'] for x in selected],
                                 'declared_state': declared, 'provenance': provenance})
        if state['processing_stage'] == 'raw' and selected:
            calibration, report, issues = _calibration(selected, calibrations, channel)
            recipe['calibration'].append(calibration)
            reports[channel] = report
            blockers.extend(issues)
            # Missing science acquisition facts must not be waived by a recommendation.
            _, missing = _match(selected[0]['record'], selected[0]['record'], 'dark')
            if missing:
                unknowns.append(actual + ': raw acquisition metadata unknown: ' + ', '.join(missing))
                blockers.append(actual + ': raw acquisition metadata needs source-specific evidence: ' + ', '.join(missing))
    selected_items = [x for values in selected_by_channel.values() for x in values]
    source_channels = list(selected_by_channel)
    recipe['registration']['reference'] = 'G' if 'G' in source_channels else 'H' if 'H' in source_channels else source_channels[0]
    if not nonlinear:
        recipe['background_passes'][0]['selector'] = {'channels': source_channels}
        if all('background_extraction' in x['steps'] for x in selected_items) and selected_items:
            recipe['background_passes'] = []
    coordinates = {}
    for field, source, low, high in [('ra_deg', 'ra', 0, 360), ('dec_deg', 'dec', -90, 90),
                                      ('focal_mm', 'focal', 1, 30000), ('pixel_um', 'pixel_size', .1, 100)]:
        value = row.get(source)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and low <= value <= high:
            coordinates[field] = value
    recipe['spcc']['coordinates'] = coordinates or None
    # Never invent optical response names or 6 nm widths from an old preset.
    recipe['spcc']['enabled'] = False
    if mode in {'HOO', 'SHO'}:
        unknowns.append('Actual narrowband filter widths/effective responses are not supplied; SPCC stays disabled until documented. HOO/SHO is a false-color line mapping.')
    elif mode != 'Mono':
        unknowns.append('Actual sensor/filter responses and prior color-scale provenance require verification before enabling SPCC.')
    if state['processing_stage'] in {'integrated', 'calibrated'}:
        unknowns.append('Prior calibration quality is not newly revalidated; existing processed inputs remain valid continuation points without repeated calibration.')
    if len({(x['record'].get('width'), x['record'].get('height')) for x in selected_items}) > 1:
        unknowns.append('Selected channel masters have different cropped dimensions; alignment and a verified common crop are required before DBE.')
    used_ids = {x['record']['id'] for x in selected_items}
    unused = [x['record']['id'] for x in items if x['record']['id'] not in used_ids]
    if unused:
        unknowns.append(str(len(unused)) + ' other source(s) remain listed as alternatives, not combined as independent integrated exposures.')
    completed = []
    for step in ['calibration', 'registration', 'integration', 'mosaic', 'crop', 'background_extraction', 'spcc']:
        present = [x['steps'][step] for x in items if step in x['steps']]
        if present:
            item = deepcopy(present[0])
            item['frame_ids'] = [x['record']['id'] for x in items if step in x['steps']]
            item['coverage'] = 'all' if len(present) == len(items) else 'partial'
            completed.append(item)
    next_steps = []
    def step(ident, label, reason, status='proposed'):
        next_steps.append({'id': ident, 'label': label, 'status': status, 'reason': reason})
    if blockers:
        step('review', 'Review source-specific unknowns', 'Resolve the listed execution blockers in the normal recipe editor/preflight.', 'required')
    if nonlinear:
        step('finishing', 'Choose optional PixInsight finishing', 'Preserve this supplied nonlinear source; final curves and aesthetic color grading stay under user control.')
    else:
        if state['processing_stage'] == 'raw':
            step('calibration', 'Calibrate compatible raw frames', 'Use only individually documented calibration families and exactly-once bias/dark conventions.')
        if state['processing_stage'] in {'raw', 'calibrated'}:
            step('integration', 'Register and integrate exposures', 'Retain usable exposures; do not treat duplicate file copies as new exposure time.')
        step('alignment', 'Verify one common sky grid', 'Supplied masters can have different crop origins; independently verify registration.')
        step('crop', 'Remove invalid registration borders', 'A fresh valid-coverage crop receipt is mandatory before every DBE.')
        if recipe['background_passes']:
            step('background_extraction', 'Run actual GraXpert DBE', 'Operate on the border-free aligned science channels; preserve before/background/after products.')
        step('composition', mode + ' linear endpoint', 'Preserve un-stretched scientific pixels and a separate display-only preview.')
        if mode != 'Mono':
            step('spcc', 'SPCC after response verification', 'Optional stage remains disabled until real responses, astrometry/catalog and quality conditions are met.', 'requires_response_evidence')
    recipe = normalize_recipe(recipe)
    blockers = list(dict.fromkeys(blockers))
    reason = ('Continue from existing ' + state['processing_stage'] + ' products; no upstream calibration/stacking is repeated.'
              if state['processing_stage'] in {'integrated', 'calibrated'} else
              'Keep this acquisition family separate; prepare only physically compatible recorded calibration and integration.')
    group = {'id': gid, 'target': target, 'folder': _family_folder(row),
            'stage': state['processing_stage'], 'signal_linearity': state['signal_linearity'],
            'channel_layout': state['channel_layout'], 'frame_ids': [x['record']['id'] for x in items],
            'channels': {c: {'frame_ids': [x['record']['id'] for x in values], 'count': len(values),
                            'state': deepcopy(state), 'filter_sources': sorted(set(x['record'].get('filter_source', 'unknown') for x in values))}
                         for c, values in sorted(channels.items())},
            'completed_steps': completed, 'next_steps': next_steps,
            'evidence': [x['evidence'] for x in items], 'unknowns': list(dict.fromkeys(unknowns)),
            'calibration_candidates': reports,
            'acquisition_summary': {key: sorted({str(x['record'].get(key)) for x in items})
                for key in ['camera', 'bin_x', 'bin_y', 'gain', 'offset', 'read_mode', 'temperature', 'exposure', 'width', 'height']},
            'recommendation': {'recipe_proposal': recipe, 'reason': reason, 'blockers': blockers,
                'status': 'blocked' if state['processing_stage'] == 'unknown' or state['channel_layout'] == 'unknown' else
                          'review_required' if blockers else 'ready_for_preflight'}}
    _add_diagnostic(group, selected_by_channel)
    return group


def _add_diagnostic(group, selected_by_channel):
    """Offer a separate, explicit no-calibration route; never weaken fullcal."""
    selected = [x for values in selected_by_channel.values() for x in values]
    if (not selected or group['stage'] != 'raw' or group['signal_linearity'] != 'linear'
            or not all(x.get('nina_raw_acquisition') for x in selected)):
        return
    proposal = deepcopy(group['recommendation']['recipe_proposal'])
    if not any('incomplete' in b or 'compatible' in b or 'unknown' in b
               for b in group['recommendation']['blockers']):
        return
    proposal['recipe_id'] = str(uuid.uuid5(uuid.NAMESPACE_URL, 'astroflow:diagnostic:' + group['id']))
    proposal['name'] = group['target'] + ' available-data diagnostic — uncalibrated'
    reason = ('Explicit available-data diagnostic: no calibration frames are applied because fully documented '
              'compatible calibration has not been established. Bias/dark signal, hot pixels, dust/vignetting '
              'and differing thermal noise may remain; DBE does not replace detector calibration. '
              'This is not a fully calibrated scientific acceptance case.')
    proposal['calibration'] = []
    warnings = [reason]
    from engine import metadata_match
    for source in proposal['inputs']:
        channel = source['channel']
        values = selected_by_channel[channel]
        # No unknown value is invented and no known structural mismatch waived.
        missing = set()
        for item in values:
            _, unknown = metadata_match(item['record'], item['record'], 'dark')
            missing.update(unknown)
        assumptions = {}
        for key in sorted(missing):
            text = (key + ' is not recorded in these acquisition headers; it remains unknown. '
                    'This explicitly uncalibrated diagnostic applies no calibration/flat match, does not '
                    'assume a zero ROI origin or sensor equivalence, and still requires registration/crop/output QA.')
            assumptions[key] = {'reason': text}
            warnings.append(channel + ': ' + text)
        source['provenance']['metadata_assumptions'] = assumptions
        source['provenance']['available_data_diagnostic'] = {
            'reason': reason, 'scientific_acceptance': False,
            'actual_temperatures_c': sorted({x['record'].get('temperature') for x in values
                                          if isinstance(x['record'].get('temperature'), (float, int))}),
            'temperature_policy': 'Retain structurally identical uncalibrated exposures across recorded temperatures; no dark matching is asserted.'}
        proposal['calibration'].append({'scope': channel, 'overrides': [],
            'incomplete_calibration_reason': reason,
            **{role: {'kind': 'master', 'frame_ids': [], 'convention': None}
               for role in ['bias', 'dark', 'flat', 'darkflat']}})
    temps = sorted({x['record'].get('temperature') for x in selected
                    if isinstance(x['record'].get('temperature'), (float, int))})
    if len(temps) > 1:
        warnings.append('All selected acquisition temperatures are retained: ' + ', '.join(map(str, temps))
            + ' C. Thermal noise may differ; no temperature-equivalent dark calibration is claimed.')
    proposal['spcc']['enabled'] = False
    proposal['finishing'] = []
    group['recommendation'].update(diagnostic_recipe_proposal=normalize_recipe(proposal),
        diagnostic_reason=reason, diagnostic_warnings=list(dict.fromkeys(warnings)),
        diagnostic_status='review_required', diagnostic_scientific_acceptance=False)


def _list_archive(path, timeout_seconds=10):
    """libarchive via literal argv; bounded stdout/time, listing only, no extraction."""
    st = path.stat()
    result = {'path': str(path), 'bytes': st.st_size, 'mtime_ns': st.st_mtime_ns,
              'format': path.suffix.lower().lstrip('.'), 'extracted': False,
              'members': [], 'master_members': [], 'warnings': []}
    if not Path('/usr/bin/tar').exists():
        result['status'] = 'listing_unavailable'
        result['warnings'].append('No supported read-only archive lister is available.')
        return result
    process = subprocess.Popen(['/usr/bin/tar', '-tf', str(path)], stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    output = bytearray()
    started = time.monotonic()
    selector = selectors.DefaultSelector()
    try:
        selector.register(process.stdout, selectors.EVENT_READ)
        limited = False
        while selector.get_map():
            if time.monotonic() - started > timeout_seconds:
                limited = True
                break
            for key, _ in selector.select(.1):
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                output.extend(chunk)
                if len(output) > MAX_ARCHIVE_OUTPUT:
                    limited = True
                    break
            if limited:
                break
        if limited:
            process.kill()  # Only this owned, read-only archive listing child.
        code = process.wait(timeout=2)
        text = bytes(output[:MAX_ARCHIVE_OUTPUT]).decode('utf-8', errors='replace')
        if limited or code:
            result['status'] = 'listing_limited' if limited else 'listing_failed'
            result['warnings'].append('Archive listing exceeded limits or was unsupported; no extraction was attempted.')
            result['diagnostic'] = text[:1000]
            return result
        members = text.splitlines()
        result['status'] = 'listed' if len(members) <= MAX_ARCHIVE_ENTRIES else 'listing_limited'
        result['members'] = members[:MAX_ARCHIVE_ENTRIES]
        result['member_count'] = len(members)
        result['master_members'] = [name for name in result['members']
            if re.search(r'master|integrat|stack', PurePosixPath(name).name, re.I)
            and Path(name).suffix.lower() in {'.xisf', '.fit', '.fits', '.fts'}]
        unsafe = [name for name in result['members']
                  if PurePosixPath(name).is_absolute() or '..' in PurePosixPath(name).parts
                  or any(ord(c) < 32 for c in name)]
        if unsafe:
            result['warnings'].append('Archive contains unsafe-looking paths; listing is data only and never authorizes extraction.')
        result['listing_sha256'] = hashlib.sha256(bytes(output)).hexdigest()
        after = path.stat()
        if (after.st_size, after.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
            result['status'] = 'source_changed'
            result['warnings'].append('Archive changed during listing; member discovery is stale and cannot be applied.')
        return result
    finally:
        selector.close()
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdout.close()


def _archives(catalog, target, warnings):
    paths = set()
    for record in catalog.get('archives', []):
        if isinstance(record, dict) and record.get('path'):
            paths.add(Path(record['path']))
    # A bounded directory walk also discovers archives which contain no extracted
    # image and therefore have no catalog frame. Never follow directory symlinks.
    roots = [Path(p) for p in catalog.get('roots', [])]
    if not roots:
        roots = sorted({Path(r['folder']) for r in catalog.get('files', []) if r.get('folder')})
    visited = 0
    for root in roots:
        if root.is_file():
            if root.suffix.lower() in {'.7z', '.zip', '.tar', '.gz'}:
                paths.add(root)
            continue
        for folder, dirs, names in os.walk(root, followlinks=False):
            dirs[:] = [d for d in dirs if d not in {'.venv', '.git', 'node_modules', 'site-packages'}]
            visited += len(names) + len(dirs)
            for name in names:
                path = Path(folder) / name
                if path.suffix.lower() in {'.7z', '.zip', '.tar', '.gz'}:
                    paths.add(path)
            if visited > 50000:
                warnings.append('Archive discovery reached its 50,000-entry budget; import a smaller folder to inspect remaining archives.')
                dirs[:] = []
                break
        if visited > 50000:
            break
    if target:
        match = re.fullmatch(r'(NGC|IC|M)\s*(\d+)', _target(target), re.I)
        if match:
            pattern = r'(?<![A-Za-z0-9])' + match[1] + r'[\s_-]*' + match[2] + r'(?!\d)'
            paths = {p for p in paths if re.search(pattern, str(p), re.I)}
        else:
            paths = {p for p in paths if _key(target) in _key(str(p))}
    ordered = sorted(paths)
    if len(ordered) > MAX_ARCHIVES:
        warnings.append('Archive listing is limited to the first 32 paths; narrower imported roots can expose the remainder.')
    result = []
    deadline = time.monotonic() + 20
    for path in ordered[:MAX_ARCHIVES]:
        if time.monotonic() > deadline:
            warnings.append('Archive listing time budget reached; remaining archives were preserved without extraction.')
            break
        try:
            result.append(_list_archive(path.absolute(), timeout_seconds=min(10, max(.1, deadline - time.monotonic()))))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            result.append({'path': str(path), 'status': 'listing_failed', 'extracted': False,
                           'members': [], 'master_members': [], 'warnings': [str(exc)]})
    return result


def analyze_folder(catalog, target=None):
    """Explain catalog contents and propose complete v2 continuations, without mutation.

    ``catalog`` is the normal read-only scanner output (files/errors/roots), with
    an optional archives list. ``target`` narrows science groups but retains all
    available calibration candidates. No original bytes or recipe are changed.
    """
    if not isinstance(catalog, dict) or not isinstance(catalog.get('files', []), list):
        raise ValueError('Folder analysis requires a catalog object with a files list')
    warnings = ['Folder analysis is documentary discovery, not native scientific acceptance. Full source-content audit and fresh preflight remain required.']
    curated = _curated_records()
    from archive_sources import read_archive_ledger
    archive_ledger = read_archive_ledger(PROJECT)
    science, calibrations, ignored = [], [], []
    seen = set()
    for row in catalog.get('files', []):
        if not isinstance(row, dict) or not row.get('path') or not row.get('id'):
            warnings.append('A malformed catalog row was excluded; no path/identity was guessed.')
            continue
        if row['id'] in seen:
            warnings.append('Duplicate catalog ID excluded: ' + row['id'])
            continue
        seen.add(row['id'])
        if row.get('processing_family')=='rendered_rgb' or Path(row['path']).suffix.lower() in {'.tif','.tiff'}:
            ignored.append(row['id'])
            continue
        try:
            item = _inspect(row, curated, archive_ledger=archive_ledger)
            if item is None:
                ignored.append(row['id'])
                continue
            warnings.extend(item['record']['name'] + ': ' + w for w in item['warnings'])
            if item['record']['role'] in _CAL_ROLES:
                calibrations.append(item)
            elif not target or _key(item['record'].get('object')) == _key(target):
                science.append(item)
        except (OSError, ValueError, ET.ParseError, struct.error) as exc:
            warnings.append(str(row.get('name', row['id'])) + ': header inspection failed: ' + str(exc))
    sibling_candidates = defaultdict(list)
    for item in science:
        sibling = _documented_sibling_family(item)
        if sibling:
            sibling_candidates[sibling[0]].append((item,sibling[1]))
    for key, members in sibling_candidates.items():
        # Do not split an existing same-folder HOO/SHO family just because one
        # channel has more header evidence than another. Activate the bridge
        # only when at least two different punctuation sibling folders agree.
        if len({e['actual_family_folder'] for _,e in members}) < 2:continue
        for item,evidence in members:
            item['_documented_sibling_key'] = key
            item['evidence']['continuation_family'] = evidence
    cohorts = defaultdict(list)
    for item in science:
        cohorts[_cohort(item)].append(item)
    groups = []
    for items in cohorts.values():
        temperature_groups = _temperature_cohorts(items)
        normal = [_group(sorted(group, key=lambda x: x['record']['path']), calibrations)
                  for group in temperature_groups]
        groups.extend(normal)
        if (len(temperature_groups) > 1 and all(x.get('nina_raw_acquisition') for x in items)
                and items[0]['state']['processing_stage'] == 'raw'):
            # Additional explicitly diagnostic view; full-calibration cohorts
            # remain separate. _cohort already binds family/instrument/bin/gain/
            # readout/geometry/exposure/state; only temperatures are reunited.
            union = _group(sorted(items, key=lambda x: x['record']['path']), calibrations)
            if 'diagnostic_recipe_proposal' in union['recommendation']:
                union['group_kind'] = 'diagnostic_temperature_union'
                union['diagnostic_cohort'] = True
                union['cohort_members'] = [g['id'] for g in normal]
                union['unknowns'].append('Additional uncalibrated diagnostic view spanning the listed temperature cohorts; ordinary full-calibration cohorts remain separate.')
                groups.append(union)
    from material_priority import prioritize_groups
    groups=prioritize_groups(groups)
    archives = _archives(catalog, target, warnings)
    if catalog.get('errors'):
        warnings.append(str(len(catalog['errors'])) + ' scanner read error(s) remain; unreadable files were not treated as usable frames.')
    for archive in archives:
        warnings.extend(Path(archive['path']).name + ': ' + message for message in archive.get('warnings', []))
    summary = {'target_filter': _target(target) if target else None,
        'targets': sorted({g['target'] for g in groups}, key=_key), 'group_count': len(groups),
        'science_frame_count': len(science), 'calibration_frame_count': len(calibrations),
        'archive_count': len(archives), 'archive_master_member_count': sum(len(a.get('master_members', [])) for a in archives),
        'stage_counts': dict(Counter(x['state']['processing_stage'] for x in science)),
        'ready_for_preflight_count': sum(g['recommendation']['status'] == 'ready_for_preflight' for g in groups),
        'recommended_group_id': groups[0]['id'] if groups else None,
        'ignored_ancillary_frame_ids': ignored, 'read_only': True,
        'pixel_data_read': False, 'archives_extracted': False,
        'scientific_acceptance': False}
    return {'summary': summary, 'groups': groups, 'archives': archives,
            'warnings': list(dict.fromkeys(warnings))}
