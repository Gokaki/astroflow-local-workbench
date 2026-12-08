"""paired-color published-source/integer-frame binder candidate.

No science decoding here: the existing LP preflight resolves scientific metadata.
Only bounded canonical producer JSON is inspected for the supported frame edges.
Caller owns Job full before/after audits, explicit-HDU patch reads and publication.
"""
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import re
import stat

POLICY = 'paired-color-published-integer-frame-v1'
VERSION = 'paired-color-v1'
RELATION = 'same_pixel_integer_offsets_no_resampling'
COORDINATES = 'zero-based ancestor array x right/y down; half-open rectangle bounds'
MAX_NODES = 12
MAX_JSON = 8 * 1024**2
MAX_METADATA = 64
GX_POLICY = 'gx302-compact-primary-input-q0-finals-direct-fits-hwc-ram-mean-v2'
QUALIFICATIONS = [
    'Paired positions follow bound published producer/integer-crop records, not equal shapes, WCS similarity or an independent astrometric acceptance.',
    'Source and producer JSON hashes are current Review snapshots; no unrecorded historical parent digest is invented.',
    'Comparison support is the common available published array, not raw-exposure or exact native interpolation-kernel coverage.',
    'Channel gauge, upstream calibration/geometry/response and diffuse-emission limitations remain; no physical color improvement or true-sky claim is established.',
]


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def _sha(value):
    return type(value) is str and re.fullmatch('[0-9a-f]{64}', value) is not None


def _ref(value):
    _require(isinstance(value, dict) and set(value) == {'kind', 'job_id', 'relative'} and value['kind'] == 'product',
             'Use one canonical published product reference')
    ident, relative = value['job_id'], value['relative']
    _require(type(ident) is str and re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{6}', ident) is not None, 'Saved run identity required')
    _require(type(relative) is str and 0 < len(relative) <= 4096 and '\x00' not in relative and '\\' not in relative and
             bool(Path(relative).parts) and not Path(relative).is_absolute() and '..' not in Path(relative).parts and '.' not in Path(relative).parts and
             Path(relative).as_posix() == relative, 'Canonical relative product path required')
    return dict(kind='product', job_id=ident, relative=relative)


def _key(ref):
    return ref['job_id'], ref['relative']


def normalize_comparison(value):
    if value is None:
        return None
    _require(isinstance(value, dict) and set(value) == {'version', 'sources', 'baseline_index'} and value['version'] == VERSION,
             'Exact supported paired-color comparison required')
    sources = value['sources']
    _require(isinstance(sources, list) and 2 <= len(sources) <= 4, 'Select two to four processing stages')
    sources = [_ref(ref) for ref in sources]
    _require(len({_key(ref) for ref in sources}) == len(sources), 'Select distinct published products')
    index = value['baseline_index']
    _require(type(index) is int and 0 <= index < len(sources), 'Choose one selected mask-reference stage')
    return dict(version=VERSION, sources=sources, baseline_index=index)


def _stamp(path):
    s = path.stat()
    _require(stat.S_ISREG(s.st_mode), 'A canonical regular source file is required')
    return dict(device=s.st_dev, inode=s.st_ino, bytes=s.st_size, mtime_ns=s.st_mtime_ns, ctime_ns=s.st_ctime_ns)


def _same_image(a, b):
    return isinstance(a, dict) and isinstance(b, dict) and all(a.get(k) == b.get(k) for k in ('path', 'sha256', 'image_hdu_index'))


class _Context:
    def __init__(self, project):
        self.project = Path(project).resolve(strict=True)
        self.runs = (self.project/'runs').resolve(strict=True)
        self.cache = {}; self.chains = {}; self.active = set()
        self.metadata = {}; self.bindings = {}; self.records = {}; self.edges = []

    def run(self, ref):
        from recovery import parent_run
        return parent_run(self.runs, ref['job_id'])

    def add_binding(self, binding):
        path = Path(binding['path'])
        _require(path.is_absolute() and not path.is_symlink() and path.resolve(strict=True) == path and
                 path.is_relative_to(self.project), 'Bound source escapes the canonical project')
        expected = binding.get('expected_sha256')
        _require(_sha(expected), 'Expected complete source/metadata SHA required')
        existing = self.bindings.get(str(path))
        _require(existing is None or existing['expected_sha256'] == expected, 'Conflicting content claims for one path')
        self.bindings[str(path)] = deepcopy(binding)
        self.records[str(path)] = {}

    def read(self, path, *, expected=None, list_ok=False):
        path = Path(path)
        _require(path.is_absolute() and path.is_relative_to(self.runs) and not path.is_symlink() and
                 path.resolve(strict=True) == path, 'Producer metadata must stay inside canonical runs')
        key = str(path)
        if key not in self.metadata:
            _require(len(self.metadata) < MAX_METADATA, 'Paired producer metadata exceeds the supported bound')
            before = _stamp(path)
            _require(before['bytes'] <= MAX_JSON, 'Producer metadata exceeds the bounded record size')
            with path.open('rb') as stream:
                raw = stream.read(MAX_JSON+1)
            _require(len(raw) <= MAX_JSON and _stamp(path) == before, 'Producer metadata changed during Review')
            value = json.loads(raw)
            _require(isinstance(value, (dict, list)) if list_ok else isinstance(value, dict), 'Malformed producer metadata')
            digest = hashlib.sha256(raw).hexdigest()
            self.metadata[key] = dict(value=value, sha256=digest)
            self.add_binding(dict(path=key, expected_sha256=digest, **before))
        item = self.metadata[key]
        _require(expected is None or expected == item['sha256'], 'Producer receipt no longer matches its recorded digest')
        return deepcopy(item['value'])

    def resolve(self, value):
        ref = _ref(value); key = _key(ref)
        if key in self.cache:
            return self.cache[key]
        _require(len(self.cache) < MAX_NODES, 'Paired product chain exceeds the supported node count')
        # This is the existing scientific metadata boundary, not a new finishing
        # resolver. It checks q0/primary, failed-LP partial publication, exact AF_LIN
        # and known false-color ancestry. It never runs a science process here.
        from linear_postprocess_jobs import prepare_linear_postprocess
        config, evidence = prepare_linear_postprocess(dict(version='linear-rgb-v1', source=ref,
            background=dict(enabled=False), spcc=dict(enabled=False), finishing=[]), self.project)
        artifact = deepcopy(config['linear_postprocess_artifact'])
        for binding in config['source_bindings'].values():
            self.add_binding(binding)
        run = self.run(ref); state = self.read(run/'status.json')
        _require(state.get('id') == ref['job_id'], 'Producer state identity differs')
        matches = [p for p in state.get('products', []) if isinstance(p, dict) and p.get('relative') == ref['relative']]
        _require(len(matches) == 1 and matches[0].get('sha256') == artifact['sha256'], 'Published source changed during Review')
        shape = artifact['stats']['shape']
        _require(len(shape) == 3 and shape[0] == 3 and artifact['signal_linearity'] == 'linear', 'First paired family requires linear three-plane RGB')
        index = artifact['image_hdu_index']
        _require(type(index) is int and index in (0, 1), 'Explicit supported image HDU required')
        unit = artifact.get('bunit')
        if not isinstance(unit, str) or not unit.strip(): unit = 'native_intensity'
        quals = [q['message'] for q in config['scientific_qualifications']]
        item = dict(ref=ref, path=artifact['path'], sha256=artifact['sha256'], image_hdu_index=index,
            spatial_shape=list(shape[-2:]), signal_linearity='linear', unit=unit,
            label=str(matches[0].get('label') or Path(ref['relative']).name)+' · '+ref['job_id'], qualifications=quals,
            state=state, run=run, product=matches[0])
        self.cache[key] = item
        return item

    def source_after(self, item, parent):
        rows = self.read(item['run']/'source-content-after.json', list_ok=True)
        _require(isinstance(rows, list), 'Final source audit must be a list')
        matches = [r for r in rows if isinstance(r, dict) and r.get('path') == parent['path']]
        _require(len(matches) == 1 and matches[0].get('unchanged') is True and matches[0].get('sha256') == parent['sha256'],
                 'Producer has no final preserved audit of its declared image source')

    def lp_edge(self, item):
        run = item['run']; report = self.read(run/'linear_postprocess/report.json')
        execution = self.read(run/'execution.json')
        req = report.get('request')
        _require(isinstance(req, dict) and req.get('version') == 'linear-rgb-v1' and
                 execution.get('job_kind') == 'linear_postprocess' and
                 req == execution.get('linear_postprocess_request') and report.get('policy') == 'saved-linear-rgb-postprocess-v1',
                 'Unsupported or inconsistent saved linear producer contract')
        parent = self.resolve(req.get('source'))
        _require(_same_image(report.get('source'), parent), 'Saved producer source differs from its canonical publication')
        self.source_after(item, parent)
        crop = report.get('crop')
        _require(isinstance(crop, dict) and crop.get('crop_receipt') == str(run/'linear_postprocess/crop/own-crop-receipt.json') and
                 _sha(crop.get('crop_receipt_sha256')), 'Bound own-crop receipt required')
        receipt = self.read(run/'linear_postprocess/crop/own-crop-receipt.json', expected=crop['crop_receipt_sha256'])
        rect = receipt.get('array_crop'); ph, pw = parent['spatial_shape']
        _require(isinstance(rect, list) and len(rect) == 4 and all(type(v) is int for v in rect) and
                 0 <= rect[0] and 0 <= rect[1] and rect[2] > 0 and rect[3] > 0 and rect[0]+rect[2] <= pw and rect[1]+rect[3] <= ph,
                 'Producer crop is not a confined integer array rectangle')
        cropped = (receipt.get('outputs') or {}).get('RGB')
        _require(receipt.get('ok') is True and receipt.get('source_unchanged') is True and
                 receipt.get('policy') == 'linear-rgb-available-array-crop-v1' and
                 receipt.get('source') == parent['path'] and receipt.get('source_sha256') == parent['sha256'] and
                 receipt.get('source_image_hdu') == parent['image_hdu_index'] and receipt.get('source_shape') == [3, ph, pw] and
                 crop.get('crop') == rect and _same_image(crop, cropped), 'Producer integer-crop evidence differs')
        _require(isinstance(cropped, dict) and _sha(cropped.get('sha256')) and
                 Path(cropped['path']).parent == run/'linear_postprocess/crop', 'Invalid owned crop endpoint')
        if rect == [0, 0, pw, ph]:
            _require(cropped.get('identity_file_copy') is True and cropped['sha256'] == parent['sha256'] and
                     cropped['image_hdu_index'] == parent['image_hdu_index'], 'Identity crop must retain exact bytes/profile')
        else:
            _require(cropped.get('bit_mismatches') == 0 and cropped.get('sample_count') == 3*rect[2]*rect[3] and
                     cropped.get('image_hdu_index') == 0, 'Nonidentity crop needs complete serialized bit identity')
        shape = [rect[3], rect[2]]
        _require(item['spatial_shape'] == shape, 'Selected output canvas differs from the verified crop')
        current = cropped; kind = 'integer_crop'; raw_preserved = True
        if _same_image(item, cropped):
            pass
        else:
            if req.get('background', {}).get('enabled'):
                bg = report.get('background')
                _require(isinstance(bg, dict) and bg.get('diagnostics_path') == str(run/'linear_postprocess/background/diagnostics.json'),
                         'Canonical background diagnostic required')
                diagnostic = self.read(run/'linear_postprocess/background/diagnostics.json')
                _require(bg.get('diagnostics') == diagnostic and diagnostic.get('ok') is True and
                         diagnostic.get('policy') == GX_POLICY and diagnostic.get('source') == cropped['path'] and
                         diagnostic.get('source_sha256') == cropped['sha256'] and diagnostic.get('source_image_hdu') == cropped['image_hdu_index'] and
                         diagnostic.get('own_crop_sha256') == crop['crop_receipt_sha256'] and
                         diagnostic.get('shape') == [3, *shape] and diagnostic.get('source_and_native_artifacts_unchanged') is True,
                         'Unsupported or unbound same-array background edge')
                current = diagnostic.get('output')
                _require(isinstance(current, dict) and current.get('path') == bg.get('output') and current.get('image_hdu_index') == bg.get('image_hdu_index') and
                         _sha(current.get('sha256')) and current.get('serialized_bit_mismatches') == 0,
                         'Background output does not match its serialized endpoint')
                kind = 'same_grid_gx_original_units'
                raw_preserved = diagnostic.get('correction') == 'Subtraction' and diagnostic.get('subtraction_contract_max_abs_residual') == 0 and diagnostic.get('native_clipped_pixels') == 0
            if _same_image(item, current):
                pass
            else:
                endpoint = report.get('linear_endpoint')
                _require(_same_image(item, endpoint), 'Selected LP product is not a supported crop/background/linear endpoint')
                _require(not any(op.get('enabled') for op in req.get('finishing', [])) and report.get('ok') is True,
                         'First paired endpoint family excludes finishing/failed incomplete endpoints')
                if req.get('spcc', {}).get('enabled'):
                    primary = report.get('primary')
                    bridge_path = run/'linear_postprocess/RGB_primary_linear.bridge.json'
                    _require(isinstance(primary, dict) and primary.get('receipt') == str(bridge_path), 'Canonical primary bridge receipt required')
                    bridge = self.read(bridge_path)
                    _require(bridge.get('ok') is True and bridge.get('sources_unchanged') is True and
                             bridge.get('source') == current['path'] and bridge.get('source_sha256') == current['sha256'] and
                             bridge.get('source_image_hdu') == current['image_hdu_index'] and _same_image(bridge.get('result'), primary) and
                             bridge.get('lineage', {}).get(crop['crop_receipt']) == crop['crop_receipt_sha256'],
                             'Primary representation edge is not source/crop bound')
                    copied = bridge['result']
                    exact_copy = copied.get('bit_mismatches') == 0 and copied.get('sample_count') == 3*rect[2]*rect[3]
                    exact_reuse = copied.get('representation_reused') is True and _same_image(copied, current) and current['image_hdu_index'] == 0
                    _require(exact_copy or exact_reuse, 'Primary bridge lacks complete bit identity')
                    solved = report.get('solve_pixel_identity', {})
                    _require(solved.get('changed_samples') == 0 and solved.get('sample_count') == 3*rect[2]*rect[3] and
                             solved.get('coverage') == 'full image, row streamed' and endpoint.get('image_hdu_index') == 0,
                             'Fresh solve lacks complete pixel-grid identity')
                    kind = 'same_grid_spcc_after_exact_primary_and_solve'; raw_preserved = False
                else:
                    _require(_same_image(item, current), 'Unknown endpoint transformation cannot establish an array frame')
        edge = dict(child=deepcopy(item['ref']), parent=deepcopy(parent['ref']), kind=kind, array_crop=rect,
                    raw_units_preserved=raw_preserved and item['unit'] == parent['unit'])
        self.edges.append(edge)
        return parent, edge

    def chain(self, ref):
        item = self.resolve(ref); key = _key(item['ref'])
        if key in self.chains: return self.chains[key]
        _require(key not in self.active and len(self.active) < 8, 'Paired lineage contains a cycle or excessive depth')
        self.active.add(key)
        try:
            if item['state'].get('job_kind') == 'linear_postprocess':
                parent, edge = self.lp_edge(item)
                old = self.chain(parent['ref']); offset = [old['offset'][0]+edge['array_crop'][0], old['offset'][1]+edge['array_crop'][1]]
                group = old['raw_group'] if edge['raw_units_preserved'] else None
                result = dict(root=old['root'], offset=offset, raw_group=group)
            else:
                identity = hashlib.sha256(_json(dict(ref=item['ref'],sha256=item['sha256'])).encode()).hexdigest()
                result = dict(root=item['ref'], offset=[0,0], raw_group='stored-computational-'+identity)
            self.chains[key] = result
            return result
        finally:
            self.active.remove(key)

    def public_bindings(self):
        return {'paired_'+str(i): deepcopy(binding) for i, binding in enumerate(self.bindings.values())}


def prepare_paired_color_sources(project, current_ref, comparison):
    request = normalize_comparison(comparison); current = _ref(current_ref)
    _require(request is not None and sum(ref == current for ref in request['sources']) == 1,
             'Include the current image exactly once in the comparison')
    ctx = _Context(project); resolved = [ctx.resolve(ref) for ref in request['sources']]
    relations = [ctx.chain(ref) for ref in request['sources']]
    roots = {_key(r['root']) for r in relations}
    _require(len(roots) == 1, 'Selected stages lack one supported common published array ancestor')
    anchor = ctx.resolve(relations[0]['root']); fh, fw = anchor['spatial_shape']
    stages = []
    for item, relation in zip(resolved, relations):
        ox, oy = relation['offset']; h, w = item['spatial_shape']
        _require(0 <= ox and 0 <= oy and ox+w <= fw and oy+h <= fh, 'Derived stage rectangle leaves the ancestor canvas')
        stable = hashlib.sha256(_json(item['ref']).encode()).hexdigest()[:20]
        stages.append(dict(stage_id='stage-'+stable, artifact_id=stable, ref=item['ref'], path=item['path'],
            sha256=item['sha256'], image_hdu=item['image_hdu_index'], spatial_shape=item['spatial_shape'],
            signal_linearity=item['signal_linearity'], unit=item['unit'], array_offset_xy=[ox,oy],
            raw_comparison_group=relation['raw_group'], label=item['label'], qualifications=item['qualifications']))
    left = max(s['array_offset_xy'][0] for s in stages); top = max(s['array_offset_xy'][1] for s in stages)
    right = min(s['array_offset_xy'][0]+s['spatial_shape'][1] for s in stages)
    bottom = min(s['array_offset_xy'][1]+s['spatial_shape'][0] for s in stages)
    _require(right > left and bottom > top, 'Selected stages have no common integer array rectangle')
    snapshots = [dict(path=path,sha256=item['sha256'],scope='current_review_metadata_snapshot_not_historical_attestation')
                 for path,item in sorted(ctx.metadata.items())]
    frame_evidence = dict(policy=POLICY, anchor=dict(ref=anchor['ref'],sha256=anchor['sha256'],spatial_shape=anchor['spatial_shape']),
        edges=ctx.edges, metadata=snapshots, stages=[{k:s[k] for k in ('stage_id','ref','sha256','image_hdu','array_offset_xy')} for s in stages])
    frame_sha = hashlib.sha256(_json(frame_evidence).encode()).hexdigest()
    descriptor = dict(frame_id='published-array-'+hashlib.sha256(_json(anchor['ref']).encode()).hexdigest()[:20],
        frame_shape=anchor['spatial_shape'], coordinate_system=COORDINATES, frame_relation=RELATION,
        frame_binding_sha256=frame_sha, comparison_rect=dict(x=left,y=top,width=right-left,height=bottom-top),
        baseline_stage=stages[request['baseline_index']]['stage_id'], stages=[{k:s[k] for k in (
            'stage_id','artifact_id','sha256','image_hdu','spatial_shape','array_offset_xy','unit','signal_linearity','raw_comparison_group')} for s in stages])
    quals = list(dict.fromkeys(QUALIFICATIONS+[q for stage in stages for q in stage['qualifications']]))
    result = dict(policy=POLICY, comparison=request, stages=stages, descriptor_base=descriptor,
        source_bindings=ctx.public_bindings(), records=deepcopy(ctx.records), frame_evidence=frame_evidence,
        current_stage_id=next(s['stage_id'] for s in stages if s['ref'] == current), qualifications=quals)
    _json(result)
    return result


def paired_color_candidates(project, current_ref):
    """Only current supported LP ancestry and its published sibling stages; no scan."""
    current = _ref(current_ref); ctx = _Context(project)
    ctx.chain(current)
    refs = [deepcopy(current)]
    seen = {_key(current)}
    for item in list(ctx.cache.values()):
        for product in item['state'].get('products', [])[:32]:
            ref = dict(kind='product',job_id=item['ref']['job_id'],relative=product.get('relative'))
            try: ref = _ref(ref)
            except ValueError: continue
            if _key(ref) not in seen:
                seen.add(_key(ref)); refs.append(ref)
    choices = []; root = ctx.chain(current)['root']
    for ref in refs[:16]:
        try:
            item = ctx.resolve(ref); relation = ctx.chain(ref)
            _require(relation['root'] == root, 'No supported common array ancestor')
            choices.append(dict(ref=ref,label=item['label'],reason=None,current=ref == current,eligible=True))
        except ValueError as exc:
            choices.append(dict(ref=ref,label=ref['job_id']+' / '+Path(ref['relative']).name,
                reason=str(exc),current=ref == current,eligible=False))
    return dict(current_ref=current,choices=choices,policy=POLICY)
