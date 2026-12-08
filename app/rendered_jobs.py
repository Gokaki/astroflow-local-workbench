"""Distinct encoded RGB HDR workflow; unknown science is never nonlinear proof."""
from copy import deepcopy
from pathlib import Path
import hashlib,json
from schema import normalize_recipe,recipe_hash,issue,rendered_recipe
from catalog import describe,bounded_header_identity,PROJECT
from rendered_inputs import inspect_rendered_tiff,QUALIFICATIONS,STATE,CODE_SCALE
from provenance import atomic_json,image_statistics,sha256_file

RENDERED_HDR_READY=True  # Typed/native-generated/import/publication/recovery/UI gates reviewed; real-photo quality remains qualified.
RENDERED_FEATURE='rendered_rgb_hdr_v1'


def _resolve_source(fid,catalog,allowed_roots):
    row=next((r for r in catalog.get('files',[]) if r.get('id')==fid),None)
    if row is None:raise ValueError('The selected rendered source is no longer in the imported library')
    path=Path(row['path']).resolve(strict=True)
    if not any(path.is_relative_to(Path(root).resolve()) for root in allowed_roots):
        raise ValueError('Rendered source is outside imported folders')
    if not path.is_file() or path.suffix.lower() not in {'.tif','.tiff'}:
        raise ValueError('This branch requires one supported original RGB16 TIFF, not a scientific master or derived alias')
    # Known scientific declarations may not be downgraded by editing intent.
    from folder_inspector import _curated_records
    for curated in _curated_records().values():
        if isinstance(curated,dict) and curated.get('path') and Path(curated['path']).resolve()==path:
            declarations=curated.get('effective_declarations',{})
            declared=declarations.get('signal_linearity',{})
            if isinstance(declared,dict) and declared.get('value') in {'linear','nonlinear'}:
                raise ValueError('This source has a known scientific signal declaration; use its scientific workflow rather than downgrading it')
    before=inspect_rendered_tiff(path);fresh=describe(path);after=inspect_rendered_tiff(path)
    if (before.get('header_identity')!=after.get('header_identity')
            or any(before['file_identity'][k]!=after['file_identity'][k] for k in ('device','inode','bytes','mtime_ns'))):
        raise ValueError('Source structure changed during rendered inspection')
    if not after['supported']:raise ValueError('; '.join(after['reasons']))
    identity=after['file_identity']
    binding={'path':str(path),'bytes':identity['bytes'],'mtime_ns':identity['mtime_ns'],
        'device':identity['device'],'inode':identity['inode'],'header_identity':after['header_identity'],
        'processing_family':'rendered_rgb','profile_sha256':after['profile']['sha256'],
        'verification':'Fresh bounded structure/profile; full source SHA before import and after processing'}
    fresh.update(id=fid,canonical_source_id=hashlib.sha256(str(path).encode()).hexdigest()[:20])
    return path,fresh,after,binding


def rendered_candidates(catalog,allowed_roots):
    candidates=[]
    for row in catalog.get('files',[]):
        if Path(row.get('path','')).suffix.lower() not in {'.tif','.tiff'}:continue
        try:
            path=Path(row['path']).resolve(strict=True)
            if not any(path.is_relative_to(Path(root).resolve()) for root in allowed_roots):raise ValueError('Source outside imported folders')
            metadata=inspect_rendered_tiff(path)
            reasons=list(metadata['reasons'])
            current=row
            if metadata['supported']:
                try:_,current,metadata,_=_resolve_source(row['id'],catalog,allowed_roots)
                except (OSError,ValueError) as exc:reasons.append(str(exc))
            if not RENDERED_HDR_READY:reasons.append('Rendered HDR integration is not enabled yet')
            candidates.append({'frame_id':row['id'],'record':{**current,'processing_family':'rendered_rgb'},
                'metadata':metadata,'ready_for_review':bool(metadata['supported'] and RENDERED_HDR_READY and not reasons),
                'blocking_reasons':reasons})
        except (OSError,ValueError) as exc:
            candidates.append({'frame_id':row['id'],'record':row,'metadata':{'supported':False,'reasons':[str(exc)]},
                'ready_for_review':False,'blocking_reasons':[str(exc)]})
    return candidates


def propose_rendered_workflow(body,catalog,allowed_roots):
    original=normalize_recipe(body.get('recipe',{}))
    fid=body.get('frame_id')
    if not isinstance(fid,str) or not fid:raise ValueError('Choose one inspected rendered source')
    path,row,metadata,binding=_resolve_source(fid,catalog,allowed_roots)
    proposal=rendered_recipe(fid,name=path.name+' · HDR experiment',parameters=(original['finishing'][0]['parameters']
        if original.get('processing_family')=='rendered_rgb' else None))
    proposal.update(recipe_id=original['recipe_id'],revision=original['revision']+1)
    proposal['inputs'][0]['provenance']={'rendered_source':{'path':str(path),
        'header_identity':metadata['header_identity'],'profile_sha256':metadata['profile']['sha256']}}
    proposal=normalize_recipe(proposal)
    diff=[{'field':key,'before':original.get(key),'after':proposal.get(key)} for key in sorted(set(original)|set(proposal))
        if original.get(key)!=proposal.get(key)]
    return {'proposal':proposal,'proposal_hash':recipe_hash(proposal),'submitted_revision':original['revision'],
        'submitted_recipe_hash':recipe_hash(original),'diff':diff,'refreshed_records':[row],
        'rendered_source_evidence':{'metadata':metadata,'source_identity':binding},
        'decisions':['Use this exact inspected RGB16 source in a distinct rendered HDR experiment; preserve its unknown scientific signal history.',
            'Keep a code-preserving baseline and run only the selected HDR operation; no recalibration, integration, DBE, SPCC, curves or color grading.'],
        'warnings':list(QUALIFICATIONS)}


def check_rendered_recipe(value,catalog,allowed_roots):
    recipe=normalize_recipe(value)
    if recipe.get('processing_family')!='rendered_rgb':raise ValueError('Use scientific preflight for a scientific recipe')
    errors=[];records={};bindings={};refreshed=[];metadata=None
    if not RENDERED_HDR_READY:
        errors.append(issue('rendered_backend_pending','processing_family','Rendered RGB HDR integration is being verified; no processing started.'))
    ids=recipe['inputs'][0]['frame_ids']
    if len(ids)!=1:errors.append(issue('missing_source','inputs.0.frame_ids','Choose exactly one positively inspected rendered RGB source.'))
    else:
        try:
            path,row,metadata,binding=_resolve_source(ids[0],catalog,allowed_roots)
            proposed=recipe['inputs'][0].get('provenance',{}).get('rendered_source')
            current={'path':str(path),'header_identity':metadata['header_identity'],'profile_sha256':metadata['profile']['sha256']}
            if proposed is not None and proposed!=current:
                raise ValueError('Rendered source structure/profile changed since the proposal; inspect and review the current source again')
            records[str(path)]=row;bindings[ids[0]]=binding;refreshed=[row]
        except (ValueError,OSError) as exc:errors.append(issue('rendered_source','inputs.0.frame_ids',str(exc)))
    from pixinsight_adapter import runtime_readiness
    readiness=runtime_readiness('HDRMultiscaleTransform',recipe['finishing'][0]['parameters'])
    if not readiness['ready']:errors.append(issue('native_runtime_unavailable','finishing',readiness['reason']))
    labels=['Audit original source content and current encoding identity','Import every RGB16 code into a separate F32 baseline',
        'Run native HDR on an owned view with an explicit local RGB working space','Compare endpoints and preserve source/baseline/processed encoding evidence']
    plan=[{'id':ident,'type':ident,'label':label,'dependencies':[] if index==0 else [str(index-1)],
        'parameters':{},'state':'planned'} for index,(ident,label) in enumerate(zip(['audit','rendered_import','rendered_hdr','rendered_publish'],labels))]
    for i,node in enumerate(plan):node['dependencies']=[] if i==0 else [plan[i-1]['id']]
    plan[1]['parameters']={'code_scale':deepcopy(CODE_SCALE),'scientific_signal_linearity':'unknown',
        'profile_sha256':None if metadata is None else metadata['profile']['sha256']}
    plan[2]['parameters']=deepcopy(recipe['finishing'][0]['parameters'])
    plan[3]['parameters']={'display_policy':'encoded_rgb_direct','preserve_baseline':True,
        'full_endpoint_comparison':True,'applied_operation_class':'nonlinear_tone_mapping'}
    digest=recipe_hash(recipe);plan_hash=hashlib.sha256(json.dumps(plan,sort_keys=True).encode()).hexdigest()
    public={'ok':not errors,'normalized_recipe':recipe,'revision':recipe['revision'],'recipe_hash':digest,
        'errors':errors,'warnings':[issue('rendered_qualification','processing_family',s) for s in QUALIFICATIONS],
        'steps':labels if not errors else [],'plan':plan if not errors else [],'plan_hash':plan_hash,
        'source_identity':bindings,'refreshed_records':refreshed,'runtime_readiness_checks':[readiness],
        'required_features':[RENDERED_FEATURE],'processing_family':'rendered_rgb',
        'estimated_resources':{'policy':'One shared heavy stage; streamed code and endpoint checks',
            'single_f32_bytes':None if metadata is None else 4*metadata['shape'][0]*metadata['shape'][1]*3,
            'native_peak':'Stage dependent; actual full-frame RSS not yet measured'}}
    if not errors:
        source=str(path)
        config={'name':recipe['name'],'job_kind':'rendered_hdr','workflow':'rendered_hdr','processing_family':'rendered_rgb',
            'mode':'RGB','input_stage':'rendered','output_signal_linearity':'unknown','public_recipe':recipe,'recipe_hash':digest,
            'channels':[{'name':'image','lights':[source],'input_stage':'rendered','input_state':dict(STATE),
                **{r:{'files':[]} for r in ('bias','dark','flat','darkflat')}}],
            'source_bindings':bindings,'rendered_metadata':metadata,'finishing':deepcopy(recipe['finishing']),
            'options':{},'scientific_qualifications':public['warnings'],'retry_policy':'fresh_run'}
        public['_execution']=config;public['_evidence']={'records':records,'source_identity':bindings,'recipe_hash':digest}
    return public


def _publish(job,path,label,encoding,stage,*,expected_sha256):
    from display_preview import build_display_preview,render_encoded_tiles
    job.check_cancel();path=Path(path);stats=image_statistics(path);digest=sha256_file(path)
    if not isinstance(expected_sha256,str) or len(expected_sha256)!=64 or digest!=expected_sha256:
        raise ValueError('Rendered output changed after its validated import/native receipt; no new artifact was published')
    if stats['bitpix']!=-32 or len(stats['shape'])!=3 or stats['shape'][0]!=3 or stats['minimum']<0 or stats['maximum']>1:
        raise ValueError('Rendered publication requires finite normalized RGB F32; no clipping or rescaling is applied')
    product={'name':path.name,'label':label,'relative':path.relative_to(job.dir).as_posix(),
        'stats':stats,'sha256':digest,'validation_status':'technical_valid',
        'source_integrity':'pending final source comparison','signal_linearity':'unknown',
        'processing_family':'rendered_rgb','rendered_encoding':deepcopy(encoding),'stages':[stage],
        'processing_stage':'rendered','channel_layout':'RGB',
        'applied_operation_class':'nonlinear_tone_mapping' if stage=='rendered_hdr' else 'representation_only',
        'scientific_qualifications':list(QUALIFICATIONS)}
    # Preview the sealed candidate privately. Only a fully finished publication
    # is added to the live job; failed display work remains in its run as evidence.
    preview_state=job.state();preview_state['products']=[*preview_state['products'],product]
    preview=build_display_preview(job.dir,preview_state,product['relative'],linking='encoded')
    product.update(preview=preview['preview'],display_transform=preview['display_transform'],
        qa_tiles=render_encoded_tiles(path,job.dir/'qa'/path.stem,encoding,run_root=job.dir,source_sha256=digest))
    if sha256_file(path)!=digest:raise ValueError('Rendered artifact changed during display publication; the candidate was not published')
    job.check_cancel();job.products.append(product)
    job.write_state();return product


def run_rendered(job):
    """Only after Job.run ownership/heavy permit/full original audit."""
    from rendered_inputs import import_rendered_tiff,compare_rendered_endpoints
    from pixinsight_adapter import run_rendered_hdr
    from resources import require_disk
    source=job.config['channels'][0]['lights'][0]
    audited=json.loads((job.dir/'source-content-before.json').read_text())
    source_sha=next(s['sha256'] for s in audited if s['path']==source)
    h,w,_=job.config['rendered_metadata']['shape']
    atomic_json(job.dir/'rendered-disk-budget.json',require_disk(4*3*h*w*4+1024**3,path=job.dir),immutable=True)
    job.log('Preserving every original RGB16 code in a separate F32 working baseline','Importing rendered RGB16')
    imported=import_rendered_tiff(job,source,job.dir/'rendered_import',expected_metadata=job.config['rendered_metadata'],expected_source_sha256=source_sha)
    encoding={'declared_encoding':'sRGB','icc_sha256':imported['profile']['sha256'],
        'icc_relative':Path(imported['profile']['path']).relative_to(job.dir).as_posix(),
        'xmp_sha256':None if imported['xmp'] is None else imported['xmp']['sha256'],
        'xmp_relative':None if imported['xmp'] is None else Path(imported['xmp']['path']).relative_to(job.dir).as_posix(),
        'code_scale':deepcopy(CODE_SCALE),'scientific_signal_linearity':'unknown'}
    atomic_json(job.dir/'rendered-encoding.json',encoding,immutable=True)
    _publish(job,imported['baseline_path'],'Preserved rendered RGB16 codes · no extra stretch',encoding,'rendered_import',expected_sha256=imported['baseline_sha256'])
    job.check_cancel();job.log('Native HDR experiment; original calibration/tone history remains unknown','HDRMultiscaleTransform')
    output=job.dir/'products/rendered_HDR.fit'
    result=run_rendered_hdr(imported['baseline_path'],output,job.dir/'PI_rendered_HDR',input_state={**STATE,'processing_family':'rendered_rgb'},
        import_receipt_path=imported['receipt_path'],import_receipt_sha256=imported['receipt_sha256'],
        parameters=job.config['finishing'][0]['parameters'],run_command=job.command,cancel_event=job.cancel_event,on_wait=job.waiting_resources)
    endpoints=compare_rendered_endpoints(imported['baseline_path'],output,cancel_event=job.cancel_event)
    atomic_json(job.dir/'rendered-endpoint-comparison.json',endpoints,immutable=True)
    for warning in endpoints['warnings']:
        if warning not in job.quality_warnings:job.quality_warnings.append(warning)
    _publish(job,output,'Rendered HDR experiment · unknown scientific history',encoding,'rendered_hdr',expected_sha256=result['receipt']['output_sha256'])
    job.verify_sources()
    with job.state_lock:
        job.check_cancel();job.status='completed_with_warnings'
        job.log('Rendered HDR copy and unchanged baseline saved. Review direct-encoding before/after views and endpoint changes.','Completed with qualifications')


def bind_rendered_retry(parent,config):
    """Retry original sealed family/metadata/pixels, never an implicit new source."""
    parent=Path(parent)
    old=json.loads((parent/'execution.json').read_text())
    if old.get('processing_family')!='rendered_rgb' or old.get('job_kind')!='rendered_hdr':
        raise ValueError('Rendered retry has no canonical rendered parent execution')
    old_bindings=old.get('source_bindings',{});new_bindings=config.get('source_bindings',{})
    def structural(bindings):
        return {fid:{k:v for k,v in item.items() if k!='expected_sha256'} for fid,item in bindings.items()}
    if structural(old_bindings)!=structural(new_bindings):
        raise ValueError('Rendered source/header/profile identity changed since the original run; review a new explicit branch')
    audit=parent/'source-content-before.json'
    hashes={r['path']:r['sha256'] for r in json.loads(audit.read_text())} if audit.is_file() else {}
    for fid,binding in new_bindings.items():
        inherited=old_bindings[fid].get('expected_sha256');observed=hashes.get(binding['path'])
        if audit.is_file() and observed is None:raise ValueError('Rendered parent source-content identity is missing')
        if inherited and observed and inherited!=observed:raise ValueError('Rendered parent source identities disagree')
        if inherited or observed:binding['expected_sha256']=inherited or observed
    config['restart_from']=parent.name
