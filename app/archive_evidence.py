"""Pure documentary summaries of bounded archive primary-header observations.

No filesystem access, image decoding or state promotion from packaging names.
The full raw observation remains the audit; these summaries are UI projections.
"""
import hashlib
import io
import json
import re
import xml.etree.ElementTree as ET


NONLINEAR = {'HistogramTransformation', 'GeneralizedHyperbolicStretch',
             'MaskedStretch', 'ArcsinhStretch', 'AutoHistogram', 'CurvesTransformation'}
STEPS = [
    ('calibration', 'Calibration', {'ImageCalibration'}),
    ('registration', 'Registration', {'StarAlignment'}),
    ('integration', 'Integration', {'ImageIntegration', 'DrizzleIntegration'}),
    ('mosaic', 'Mosaic joining', {'PhotometricMosaic', 'GradientMergeMosaic'}),
    ('crop', 'Historical crop', {'Crop', 'DynamicCrop'}),
    ('background_extraction', 'Recorded background correction',
     {'GradientCorrection', 'DynamicBackgroundExtraction', 'AutomaticBackgroundExtractor', 'GraXpert'}),
    ('spcc', 'Spectrophotometric color calibration', {'SpectrophotometricColorCalibration'}),
]


def _tag(node):
    return node.tag.rsplit('}', 1)[-1]


def _value(value):
    return str(value or '').strip().strip("'").strip()


def _history_xml(text):
    if len(text) > 16*1024*1024:
        raise ValueError('Inline processing history exceeds the interpretation budget')
    count = depth = 0
    parser = ET.iterparse(io.StringIO(text), events=('start', 'end'))
    for event, _ in parser:
        if event == 'start':
            count += 1
            depth += 1
            if count > 200000 or depth > 64:
                raise ValueError('Inline processing history exceeds the node/depth budget')
        else:
            depth -= 1
    if _tag(parser.root) != 'ProcessingHistory':
        raise ValueError('Unsupported processing-history root')
    return parser.root


def _history(facts):
    processes = []
    unknowns = []
    for entry in facts.get('processing_histories', []):
        attrs = entry.get('attributes', {})
        if attrs.get('location') or attrs.get('compression'):
            unknowns.append('Processing history is external or compressed; it was not decoded.')
            continue
        text = entry.get('text', '')
        if not text:
            continue
        try:
            # The enclosing reader has already bounded the complete XML. This
            # inner documentary string is never executed or used to open paths.
            if re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b', text, re.I):
                raise ValueError('Unsupported declaration inside processing history')
            root = _history_xml(text)
            for node in root.iter():
                if _tag(node) != 'instance' or node.get('enabled', 'true').lower() == 'false':
                    continue
                name = node.get('class', '')
                if name:
                    processes.append(name)
                if name == 'Script':
                    for parameter in node:
                        if (_tag(parameter) == 'parameter' and parameter.get('id') == 'filePath'
                                and (parameter.text or '').replace('\\', '/').endswith('/PhotometricMosaic.js')):
                            processes.append('PhotometricMosaic')
        except (ET.ParseError, ValueError):
            unknowns.append('An inline processing-history document could not be interpreted; retain the raw audit.')
    for entry in facts.get('signatures', []):
        match = re.search(r'(?:^|,)process=([^,]+)', entry.get('text', ''))
        if match:
            processes.append(match[1])
    # Some writers put repeated FITS HISTORY text in the comment attribute.
    # Retain it as documentary support, never as a command or scientific proof.
    for entry in facts.get('fits_keywords', []):
        attrs = entry.get('attributes', {})
        if attrs.get('name') == 'HISTORY':
            text = ' '.join((attrs.get('value', ''), attrs.get('comment', ''), entry.get('text', '')))
            if re.search(r'(?<![A-Za-z0-9_])PhotometricMosaic\s+\d', text):
                processes.append('PhotometricMosaic')
    return list(dict.fromkeys(processes)), unknowns


def member_summary(member, operation_id):
    """Project one exact member; caller keeps canonical observations privately."""
    if not isinstance(operation_id, str) or not re.fullmatch('[0-9a-f]{32}', operation_id):
        raise ValueError('A canonical archive operation identity is required')
    name = member['member']
    binding = {'operation_id': operation_id, 'name': name,
               'zip_member': member.get('zip_member'), 'xml_sha256': member.get('xml_sha256')}
    if 'archive_member' in member:
        binding['archive_member'] = member['archive_member']
    ident = hashlib.sha256(json.dumps(binding, sort_keys=True, ensure_ascii=False,
                                      allow_nan=False, separators=(',', ':')).encode()).hexdigest()
    result = {'member_id': ident, 'name': name,
              'bytes': member.get('archive_member', member.get('zip_member', {})).get('bytes'),
              'status': member.get('status', 'failed')}
    if result['status'] != 'inspected':
        result['error'] = member.get('error', 'No successful primary-header observation is available.')
        return result
    facts = member['facts']
    attrs = facts.get('primary_attributes', {})
    geometry = facts.get('geometry')
    valid_geometry = (isinstance(geometry, list) and len(geometry) == 3
                      and all(type(n) is int and n > 0 for n in geometry))
    processes, unknowns = _history(facts)
    selected = set(processes)
    states = [_value(entry.get('attributes', {}).get('value')).casefold()
              for entry in facts.get('fits_keywords', [])
              if entry.get('attributes', {}).get('name') in {'LINEAR', 'AF_LIN'}]
    explicit_linear = any(value in {'t', 'true', 'linear'} for value in states)
    explicit_nonlinear = any(value in {'f', 'false', 'nonlinear'} for value in states)
    nonlinear = explicit_nonlinear or bool(selected & NONLINEAR)
    linearity = 'nonlinear' if nonlinear else 'linear' if explicit_linear else 'unknown'
    if explicit_linear and nonlinear:
        unknowns.append('A linear declaration conflicts with explicit nonlinear evidence; nonlinear evidence takes precedence.')
    if linearity == 'unknown':
        unknowns.append('Signal linearity is not established; absence of a recorded stretch does not prove linear pixels.')
    stage = ('composed' if selected & {'PhotometricMosaic', 'GradientMergeMosaic'}
             else 'integrated' if selected & {'ImageIntegration', 'DrizzleIntegration'}
             or _value(attrs.get('imageType')).replace(' ', '').casefold() == 'masterlight'
             else 'unknown')
    unknowns += ['Header/history observations are documentary; full payload and scientific quality are not yet verified.',
                 'Complete upstream calibration identities, response curves and physical adequacy are not established by this inspection.']
    if facts.get('duplicate_keyword_names') or facts.get('duplicate_property_ids'):
        unknowns.append('Repeated keyword/property declarations exist; consult the complete audit rather than assuming one value.')
    if not valid_geometry:
        unknowns.append('A supported primary W×H×channels geometry was not established.')
    primary = {'width': geometry[0] if valid_geometry else None,
               'height': geometry[1] if valid_geometry else None,
               'planes': geometry[2] if valid_geometry else None,
               'sample_format': facts.get('sample_format'), 'color_space': facts.get('color_space'),
               'image_type': attrs.get('imageType'), 'image_id': facts.get('primary_id'),
               'image_count': facts.get('top_level_image_count')}
    completed = [{'id': key, 'label': label, 'status': 'history_recorded',
                  'reason': 'Primary history records ' + ', '.join(name for name in processes if name in names)
                            + '; its quality is not newly verified.'}
                 for key, label, names in STEPS if selected & names]
    if stage == 'integrated' and not any(step['id'] == 'integration' for step in completed):
        completed.append({'id': 'integration', 'label': 'Integration', 'status': 'documentary_declaration',
                          'reason': 'The primary image type declares MasterLight; do not count it as one raw exposure.'})
    return {**result, 'primary': primary, 'header_sha256': member['xml_sha256'],
            'processing_stage': stage, 'signal_linearity': linearity,
            'recorded_processes': processes, 'completed_steps': completed,
            'unknowns': list(dict.fromkeys(unknowns)),
            'candidate_kind': 'existing_rgb_mosaic' if stage == 'composed' and valid_geometry
                              and geometry[2] == 3 and facts.get('color_space') == 'RGB' else None}


def summarize_observation(observation, operation_id):
    members = [member_summary(member, operation_id) for member in observation.get('members', [])]
    candidates = [m for m in members if m.get('candidate_kind') == 'existing_rgb_mosaic']
    recommended = [candidates[0]['member_id']] if len(candidates) == 1 else []
    return {'members': members, 'recommended_member_ids': recommended,
            'recommendation_reason': ('Assess the supplied RGB mosaic first. Preparation copies the selected file; '
                                      'scientific state review and fresh preflight still precede processing.'
                                      if recommended else 'Choose exact primary images; versions and masters are not independent raw exposures.'),
            'warnings': ['Preparation has not yet read or verified whole member payloads.',
                         'Screen display mappings and ICC profiles do not prove a permanent pixel stretch.'],
            'payload_integrity_verified': False}
