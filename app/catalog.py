"""Read-only astronomy file discovery. Metadata is evidence, never instructions."""
from workbench_config import configured_path
from pathlib import Path
from copy import deepcopy
import collections
import hashlib
import json
import os
import re
import struct
import xml.etree.ElementTree as ET

from astropy.io import fits

ARCHIVE = configured_path('ARCHIVE', 'inputs')
PROJECT = configured_path('WORKSPACE', '.local')
DISCOVERY_ROOT = configured_path('DISCOVERY_ROOT', ARCHIVE / 'astrophotography')
EXTENSIONS = {'.fit', '.fits', '.fts', '.xisf', '.cr2', '.dng', '.nef', '.arw', '.tif', '.tiff'}
MAX_PRIMARY_HEADER=16*1024*1024


def image_header(path):
    path = Path(path)
    if path.suffix.lower() == '.xisf':
        with path.open('rb') as f:
            prefix=f.read(16)
            if len(prefix)!=16 or prefix[:8] != b'XISF0100':
                raise ValueError('Unsupported XISF signature')
            length,reserved=struct.unpack('<II',prefix[8:])
            if reserved or length<1:
                raise ValueError('Invalid XISF primary header')
            if length > MAX_PRIMARY_HEADER:
                raise ValueError('XISF XML header exceeds 16 MiB')
            payload=f.read(length)
            if len(payload)!=length:raise ValueError('Truncated XISF XML header')
            xml = ET.fromstring(payload)
        images=[node for node in xml if node.tag.split('}')[-1]=='Image']
        if not images:raise ValueError('XISF has no primary image')
        # Both Siril load and our PI adapter open the first image. Many WBPP
        # files also contain low/high rejection maps; never merge their headers.
        h = {'_AF_IMAGE_COUNT':len(images),'_AF_PRIMARY_IMAGE':images[0].attrib.get('id',''),
             '_AF_IMAGE_TYPE':images[0].attrib.get('imageType',''),
             '_AF_SAMPLE_FORMAT':images[0].attrib.get('sampleFormat'),'_AF_FITS_COMMENTS':{}}
        for node in images[0].iter():
            tag = node.tag.split('}')[-1]
            if tag == 'Image':
                geometry = node.attrib.get('geometry', '').split(':')
                if len(geometry) >= 2:
                    h['NAXIS1'], h['NAXIS2'] = map(int, geometry[:2])
                    h['NAXIS3'] = int(geometry[2]) if len(geometry) > 2 else 1
            if tag == 'FITSKeyword':
                value = node.attrib.get('value', '').strip().strip("'").strip()
                try:
                    value = float(value) if '.' in value else int(value)
                except (ValueError, TypeError):
                    pass
                h[node.attrib.get('name', '')] = value
                h['_AF_FITS_COMMENTS'][node.attrib.get('name','')]=node.attrib.get('comment','')
        return h
    if path.suffix.lower() in {'.fit', '.fits', '.fts'}:
        # Bound the FIRST read, not only the later history/digest inspection.
        # Header.fromstring preserves repeated HISTORY and long-string cards.
        cards=[]
        with path.open('rb') as stream:
            for _ in range(MAX_PRIMARY_HEADER//80):
                card=stream.read(80)
                if len(card)!=80:raise ValueError('Truncated FITS primary header')
                cards.append(card.decode('ascii',errors='replace'))
                if card[:8].strip()==b'END':break
            else:raise ValueError('FITS primary header exceeds 16 MiB')
        original=fits.Header.fromstring(''.join(cards),sep='');h={'_AF_FITS_COMMENTS':{}};problems=[]
        if original.get('SIMPLE') is not True or not cards[0].startswith('SIMPLE  ='):
            raise ValueError('FITS primary header requires SIMPLE = T')
        essential={'NAXIS','NAXIS1','NAXIS2','NAXIS3','BITPIX','INSTRUME','FILTER','EXPTIME','XBINNING','YBINNING','GAIN','OFFSET','BAYERPAT','RA','DEC','XPIXSZ','FOCALLEN'}
        for card in original.cards:
            try:
                h[card.keyword]=card.value
                h['_AF_FITS_COMMENTS'][card.keyword]=card.comment
            except Exception as e:
                if card.keyword in essential:raise ValueError('Unparsable acquisition/geometry card '+card.keyword) from e
                problems.append(card.keyword+': '+str(e))
        if problems:h['_AF_HEADER_WARNINGS']=problems
        return h
    return {}


def safe_value(value):
    return value if isinstance(value, (str, int, float, bool)) else str(value)


def bounded_header_identity(path):
    """Fresh processing/acquisition header identity, never a stat-keyed cache.

    FITS primary cards through END and the complete bounded XISF XML are the
    existing inspector's exact digest domains. Unsupported camera-raw metadata
    remains explicitly unavailable; this does not authenticate science pixels.
    """
    path=Path(path)
    if path.suffix.lower() in {'.tif','.tiff'}:
        from rendered_inputs import inspect_rendered_tiff
        identity=inspect_rendered_tiff(path).get('header_identity')
        if not identity:raise ValueError('Current bounded TIFF structure identity could not be established')
        return identity
    if path.suffix.lower() not in {'.fit','.fits','.fts','.xisf'}:return None
    from folder_inspector import _header_history
    stat=path.stat();observed=_header_history(str(path),stat.st_size,stat.st_mtime_ns)
    digest=observed.get('header_sha256')
    if not isinstance(digest,str) or len(digest)!=64:raise ValueError('Current primary header identity could not be established')
    return {'sha256':digest,'scope':'bounded XISF XML' if path.suffix.lower()=='.xisf' else 'primary FITS cards through END',
        'verification':'fresh bounded header only; full science SHA at execution'}


def processing_state_evidence(path,header=None):
    """Known primary-header/history state, never inferred from a dark preview.

    Unknown stays unknown. This is a bounded documentary contradiction guard,
    not authentication of complete history or a scientific pixel/unit audit.
    """
    path=Path(path)
    if path.suffix.lower() not in {'.fit','.fits','.fts','.xisf'}:
        return {'signal_linearity':'unknown','source':'unsupported processing-history reader',
                'calibration_unit_evidence':{'status':'not_inspected','reason':'No primary FITS/XISF unit evidence is available for this format.'},
                'scope':'Processing history and numerical units were not inspected for this format.'}
    from folder_inspector import _header_history,_NONLINEAR
    from calibration_units import native_unit_evidence
    st=path.stat();observed=_header_history(str(path),st.st_size,st.st_mtime_ns)
    nonlinear=sorted(set(observed['processes'])&_NONLINEAR)
    signal='nonlinear' if nonlinear else observed['explicit_linearity'] or 'unknown'
    return {'signal_linearity':signal,'source':'current bounded primary header/history',
            'header_sha256':observed['header_sha256'],'explicit_linearity':observed['explicit_linearity'],
            'calibration_convention':observed['calibration_convention'],
            'calibration_convention_values':observed['calibration_convention_values'],
            'calibration_convention_conflict':observed['calibration_convention_conflict'],
            'nonlinear_processes':nonlinear,'history_sha256':observed['history_sha256'],
            'warnings':observed['warnings'],
            'calibration_unit_evidence':native_unit_evidence(header if header is not None else image_header(path),path.suffix.lower()),
            'scope':'Documentary known-state guard; absence is not proof of linearity; no pixels read'}


def first(h, *names):
    return next((safe_value(h[n]) for n in names if n in h and h[n] not in ('', None)), None)


def channel_name(value):
    s = str(value or '').strip().upper().replace('[', '').replace(']', '').replace(' ', '')
    return {'HA': 'H', 'H-ALPHA': 'H', 'HALPHA': 'H', 'OIII': 'O', 'O3': 'O',
            'SII': 'S', 'S2': 'S', 'RED': 'R', 'GREEN': 'G', 'BLUE': 'B',
            'LUMINANCE': 'L', 'LUM': 'L'}.get(s, s)


def observed_frame_role(value):
    """Recognize acquisition-type labels without authenticating substrings."""
    if not isinstance(value,str):
        return None
    label=re.sub(r'[\s_-]+','',value).casefold()
    match=re.fullmatch(r'(?:master)?(darkflat|flatdark|light|object|science|bias|offset|dark|flatfield|flat)(?:frame|image)?',label)
    if not match:
        return None
    return {'flatdark':'darkflat','flatfield':'flat','offset':'bias',
            'object':'light','science':'light'}.get(match[1],match[1])


def discovery_role(path):
    """Infer a discovery hint from English names or externally supplied aliases."""
    raw = os.environ.get('ASTROFLOW_DISCOVERY_ALIASES', '{}')
    def distinct_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate discovery configuration key: ' + key)
            result[key] = value
        return result
    options = json.loads(raw, object_pairs_hook=distinct_keys)
    if not isinstance(options, dict) or set(options) - {'ignored_parent_names', 'roles'}:
        raise ValueError('Discovery aliases require ignored_parent_names and roles only')
    ignored = options.get('ignored_parent_names', [])
    aliases = options.get('roles', {})
    if not isinstance(ignored, list) or any(not isinstance(x, str) or not x.strip() for x in ignored):
        raise ValueError('Ignored parent names must be nonempty strings')
    order = ('darkflat', 'bias', 'dark', 'flat', 'light')
    if not isinstance(aliases, dict) or set(aliases) - set(order):
        raise ValueError('Discovery role aliases use darkflat, bias, dark, flat or light')
    seen = {}
    for role, names in aliases.items():
        if not isinstance(names, list) or any(not isinstance(x, str) or not x.strip() for x in names):
            raise ValueError('Discovery role aliases must be lists of nonempty strings')
        for name in names:
            key = name.casefold()
            if key in seen and seen[key] != role:
                raise ValueError('A discovery alias cannot name multiple roles')
            seen[key] = role
    path = Path(path)
    ignored = {x.casefold() for x in ignored}
    parents = [part.casefold() for part in path.parts[-4:-1] if part.casefold() not in ignored]
    for evidence, tokens in [(path.name.casefold(), [path.name.casefold()]), ('/'.join(parents), parents)]:
        if re.search(r'dark.?flat|flat.?dark', evidence):
            return 'darkflat'
        for role in order[1:]:
            if role in evidence:
                return role
        matched = {seen[token] for token in tokens if token in seen}
        if len(matched) > 1:
            raise ValueError('Conflicting discovery aliases in nearby parent names')
        if matched:
            return matched.pop()
    return None


def describe(path,*,primary_header=None,state_evidence=None,source_stat=None):
    path = Path(path).absolute()
    if path.suffix.lower() in {'.tif','.tiff'}:
        return describe_rendered(path)
    h = image_header(path) if primary_header is None else primary_header
    name = path.name
    text = str(path).lower()
    kind_value=first(h,'IMAGETYP','FRAME','FRAME-TYP','_AF_IMAGE_TYPE')
    kind_keyword=next((k for k in ('IMAGETYP','FRAME','FRAME-TYP','_AF_IMAGE_TYPE') if h.get(k) not in ('',None)),None)
    kind = str(kind_value or '').lower()
    # Header wins. A broad calibration archive category must never
    # make every flat and dark inside it a bias frame.
    role=observed_frame_role(kind_value)
    role_origin='header' if role else 'unknown'
    if role is None:
        role = discovery_role(path)
        if role:
            role_origin = 'discovery_inference'
    role=role or 'light'
    generated = any(s in text for s in ['/process/', '/work/', '/siril_work', '/logs/', '/.venv/', '/tests/data/'])
    master = 'master' in kind or any(s in name.lower() for s in ['master', 'stack', 'linear', 'spcc', 'dbe', 'aligned']) or '/04_final_linear/' in text or float(h.get('STACKCNT',h.get('NCOMBINE',1)) or 1)>1
    filt = channel_name(first(h, 'FILTER', 'INSFLNAM'))
    if not filt:
        m = re.search(r'(?:FILTER[-_ ]|[_ -])([LRGBHOS])(?:[_ .-]|$)', name, re.I)
        filt = m.group(1).upper() if m else ('RGB' if h.get('NAXIS3') == 3 else '')
    obj = str(first(h, 'OBJECT', 'OBJNAME') or '').strip()
    if not obj and role == 'light':
        m = re.search(r'(NGC\s*\d+|IC\s*\d+|SH2[- ]*\d+|M\s*\d+)', str(path), re.I)
        obj = re.sub(r'\s+', ' ', m.group(1).upper()) if m else 'Unidentified'
    s = path.stat() if source_stat is None else source_stat
    record={'id': hashlib.sha256(str(path).encode()).hexdigest()[:20], 'path': str(path),
            'name': name, 'folder': str(path.parent), 'bytes': s.st_size,
            'object': obj or 'Calibration', 'filter': filt, 'role': role,
            'stage': 'integrated' if master and role == 'light' else ('master' if master else 'raw'),
            'generated': generated, 'width': first(h, 'NAXIS1'), 'height': first(h, 'NAXIS2'),
            'planes': h.get('NAXIS3', 1), 'exposure': first(h, 'EXPTIME', 'EXPOSURE'),
            'camera': first(h, 'INSTRUME', 'CAMERA', 'DETECTOR'),
            'bin_x': first(h, 'XBINNING', 'BINNING'), 'bin_y': first(h, 'YBINNING', 'BINNING'),
            'gain': first(h, 'GAIN', 'ISOSPEED', 'ISO'), 'egain': first(h, 'EGAIN'), 'offset': first(h, 'OFFSET', 'BLKLEVEL'),
            'read_mode': first(h, 'READOUTM', 'READMODE', 'READOUT', 'CAMMODE'),
            'temperature': first(h, 'CCD-TEMP', 'SET-TEMP'), 'date': first(h, 'DATE-OBS'),
            'roi_x': first(h, 'XORGSUBF', 'XORIGIN', 'ROI_X'), 'roi_y': first(h, 'YORGSUBF', 'YORIGIN', 'ROI_Y'),
            'cfa_x': first(h, 'XBAYROFF', 'BAYOFFX'), 'cfa_y': first(h, 'YBAYROFF', 'BAYOFFY'),
            'telescope': first(h, 'TELESCOP'), 'rotation': first(h, 'ROTANGLE', 'ROTATANG'),
            'planned_rotation':first(h,'OBJCTROT'),
            'focal': first(h, 'FOCALLEN'), 'pixel_size': first(h, 'XPIXSZ', 'PIXSIZE1'),
            'ra': first(h, 'RA', 'OBJCTRA', 'CRVAL1'), 'dec': first(h, 'DEC', 'OBJCTDEC', 'CRVAL2'),
            'bayer': first(h, 'BAYERPAT'), 'has_wcs': all(k in h for k in ('CTYPE1', 'CTYPE2', 'CRVAL1', 'CRVAL2')),
            'stack_count': first(h, 'STACKCNT', 'NCOMBINE'), 'live_time': first(h, 'LIVETIME'),
            'filter_source': 'header' if first(h,'FILTER','INSFLNAM') else ('filename' if filt else 'unknown'),
            'image_count':h.get('_AF_IMAGE_COUNT',1),'primary_image':h.get('_AF_PRIMARY_IMAGE',''),
            'header_warnings':h.get('_AF_HEADER_WARNINGS',[]),
            'metadata_source': 'Per-field origins below; discovery stage is not verified processing history',
            'metadata_schema_version':1}
    if h.get('AF_FAM')=='rendered_rgb':
        role='rendered'
        record.update(processing_family='rendered_rgb',role='rendered',stage='rendered',filter='RGB',
                      signal_linearity='unknown')
    keys={
        'width':['NAXIS1'],'height':['NAXIS2'],'planes':['NAXIS3'],'exposure':['EXPTIME','EXPOSURE'],
        'camera':['INSTRUME','CAMERA','DETECTOR'],'bin_x':['XBINNING','BINNING'],'bin_y':['YBINNING','BINNING'],
        'gain':['GAIN','ISOSPEED','ISO'],'egain':['EGAIN'],'offset':['OFFSET','BLKLEVEL'],
        'read_mode':['READOUTM','READMODE','READOUT','CAMMODE'],'temperature':['CCD-TEMP','SET-TEMP'],
        'date':['DATE-OBS'],'roi_x':['XORGSUBF','XORIGIN','ROI_X'],'roi_y':['YORGSUBF','YORIGIN','ROI_Y'],
        'cfa_x':['XBAYROFF','BAYOFFX'],'cfa_y':['YBAYROFF','BAYOFFY'],'bayer':['BAYERPAT'],
        'focal':['FOCALLEN'],'pixel_size':['XPIXSZ','PIXSIZE1'],'ra':['RA','OBJCTRA','CRVAL1'],
        'dec':['DEC','OBJCTDEC','CRVAL2'],'filter':['FILTER','INSFLNAM'],'object':['OBJECT','OBJNAME'],
        'telescope':['TELESCOP'],'rotation':['ROTANGLE','ROTATANG'],'planned_rotation':['OBJCTROT'],'stack_count':['STACKCNT','NCOMBINE'],'live_time':['LIVETIME']}
    actual_rotation_key=next((k for k in keys['rotation'] if first(h,k) is not None),None)
    ignored_rotation=None
    if actual_rotation_key and re.search(r'planned|target|desired|requested|\bsky\b|position\s+angle|astrometr|\bwcs\b',h.get('_AF_FITS_COMMENTS',{}).get(actual_rotation_key,''),re.I):
        ignored_rotation={'keyword':actual_rotation_key,'reported_value':h[actual_rotation_key],
                          'reason':'Planned or sky-relative orientation does not establish camera rotation relative to the optical train for flat matching.'}
        record['rotation']=None
        keys['rotation']=[]
    origins={}
    for field,aliases in keys.items():
        keyword=next((k for k in aliases if k in h and h[k] not in ('',None)),None)
        origin='header' if keyword else 'filename' if field=='filter' and filt else 'path' if field=='object' and obj else 'format_default' if field=='planes' and h else 'unknown'
        origins[field]={'value':record.get(field),'origin':origin,'keyword':keyword}
        if field in ['focal','pixel_size'] and isinstance(record.get(field),(int,float)) and record[field]<=0:
            origins[field].update(valid=False,reason='Nonpositive acquisition measurement; do not use as an optical parameter')
    origins['stage']={'value':record['stage'],'origin':'discovery_inference','reason':'Name, image-type and integration-count hints; must be declared from actual processing history'}
    if ignored_rotation:origins['rotation'].update(ignored_rotation)
    if record['planned_rotation'] is not None:
        origins['planned_rotation']['reason']='OBJCTROT is the planned object framing angle; it does not establish actual camera/rotator orientation for flat matching.'
    origins['role']={'value':role,'origin':role_origin,'keyword':kind_keyword,
                     'reported_value':kind_value,'reason':'Recognized header role wins; filename/nearby folder is discovery inference only'}
    if record.get('processing_family')=='rendered_rgb':
        origins['processing_family']={'value':'rendered_rgb','origin':'header','keyword':'AF_FAM','reason':'Canonical encoded-family marker; scientific history remains unknown.'}
        origins['role']={'value':'rendered','origin':'header','keyword':'AF_FAM','reason':'A rendered working copy cannot become a scientific exposure by editing declarations.'}
    record['metadata_evidence']=origins
    if record.get('processing_family')!='rendered_rgb':
        evidence=processing_state_evidence(path,h) if state_evidence is None else deepcopy(state_evidence)
        record['signal_linearity']=evidence['signal_linearity']
        record['processing_state_evidence']=evidence
        record['calibration_convention']=evidence.get('calibration_convention')
        record['calibration_convention_conflict']=evidence.get('calibration_convention_conflict',False)
        record['calibration_unit_evidence']=evidence['calibration_unit_evidence']
        record['calibration_unit_status']=evidence['calibration_unit_evidence']['status']
        record['metadata_evidence']['signal_linearity']={'value':evidence['signal_linearity'],
            'origin':'current_primary_header','reason':evidence['scope']}
    return record


def describe_rendered(path):
    """A TIFF is a rendered candidate, never guessed raw light/exposure/target."""
    from rendered_inputs import inspect_rendered_tiff
    path=Path(path).absolute();metadata=inspect_rendered_tiff(path);s=path.stat()
    shape=metadata.get('shape') or [None,None,None]
    return {'id':hashlib.sha256(str(path).encode()).hexdigest()[:20], 'path':str(path),
        'name':path.name,'folder':str(path.parent),'bytes':s.st_size,'object':'Unidentified',
        'filter':'RGB','role':'rendered','stage':'rendered','processing_family':'rendered_rgb',
        'signal_linearity':'unknown','planes':shape[2],'width':shape[1],'height':shape[0],
        'exposure':None,'camera':None,'generated':False,'image_count':metadata.get('main_image_count'),
        'rendered_metadata':metadata,'metadata_evidence':{
            'role':{'origin':'format_candidate','value':'rendered','reason':'TIFF candidate classification; no capture or tone-history certification.'},
            'object':{'origin':'unknown','value':'Unidentified'},'exposure':{'origin':'unknown','value':None}},
        'metadata_source':'Fresh bounded TIFF structure/profile; no pixels, exposure or scientific linearity inferred.'}


def scan(roots=None):
    roots = roots or [DISCOVERY_ROOT]
    records, errors = [], []
    for root in roots:
        root = Path(root)
        paths = [root] if root.is_file() else root.rglob('*')
        for path in paths:
            if path.suffix.lower() not in EXTENSIONS or not path.is_file():
                continue
            if any(p in {'.venv', 'node_modules', '.git', 'site-packages'} for p in path.parts):
                continue
            try:
                records.append(describe(path))
            except Exception as e:
                errors.append({'path': str(path), 'error': str(e)})
    return {'files': records, 'errors': errors, 'roots': [str(p) for p in roots]}


if __name__ == '__main__':
    result = scan()
    (PROJECT / 'docs/catalog.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps({'files': len(result['files']), 'errors': len(result['errors']),
                      'roles': dict(collections.Counter(r['role'] for r in result['files']))}))
