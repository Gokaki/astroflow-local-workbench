"""Content-bound recovery of complete, published common-grid checkpoints.

Reused images are previous scientific results, not a claim that the current
native runtime executed them again. Failed/unpublished native scratch is never
accepted as a checkpoint. All originals are rehashed by the new Job first.
"""
from pathlib import Path
import json, shutil
from provenance import sha256_file, atomic_json
from astropy.io import fits

def _json(path):return json.loads(Path(path).read_text())

def parent_run(runs, ident):
    if not isinstance(ident,str) or not ident or '/' in ident or '\\' in ident:
        raise ValueError('Choose a saved failed, cancelled or interrupted run')
    root=Path(runs).resolve();parent=(root/ident).resolve()
    if parent.parent!=root or not parent.is_dir():raise ValueError('Unknown recovery run')
    return parent

def restore_integrated_channels(job):
    """Reuse only published integrations; remeasure their registered support next.

    The old native integration is not rerun. Registered scratch is used only as
    fresh conservative coverage evidence, never as an accepted science master.
    """
    ident=job.config.get('resume_from')
    if not ident or job.config.get('pair_inputs') or job.config.get('group_contract'):return {}
    parent=parent_run(job.dir.parent,ident)
    prior=_json(parent/'execution.json');state=_json(parent/'status.json')
    if prior.get('recipe_hash')!=job.config.get('recipe_hash'):
        raise ValueError('Recovery requires the exact saved recipe')
    if state.get('status') not in {'failed','cancelled','interrupted'}:
        raise ValueError('Only a terminal unsuccessful run can be recovered')
    if not all((parent/p).is_file() for p in ['source-content-before.json','source-content-after.json']):return {}
    identity=lambda rows:{r['path']:r['sha256'] for r in rows}
    before=_json(parent/'source-content-before.json');after=_json(parent/'source-content-after.json')
    if identity(before)!=identity(_json(job.dir/'source-content-before.json')):
        raise ValueError('Recovery source content changed')
    if identity(after)!=identity(before) or not all(r.get('unchanged') for r in after):
        raise ValueError('Parent run has no complete original-preservation verification')
    out={};reused=[];job.integration_registered_inputs={}
    for channel in job.config['channels']:
        name=channel['name'];relative='channels/'+name+'_integrated.fit'
        if len(channel.get('lights',[]))<2 or channel.get('input_stage',job.config.get('input_stage'))=='integrated':continue
        product=next((p for p in state.get('products',[]) if p.get('relative')==relative and 'integration' in p.get('stages',[])),None)
        if not product:continue
        source=(parent/relative).resolve()
        if not source.is_relative_to(parent) or not source.is_file() or sha256_file(source)!=product.get('sha256'):
            raise ValueError('Saved integration checkpoint changed: '+name)
        header=fits.getheader(source)
        if header.get('BITPIX')!=-32:raise ValueError('Saved integration is not float32')
        candidates=list((parent/(name+'_lights')/'inputs'/'seq').glob('r_*lights_*.fit'))
        # Exactly one registered sequence and every selected source are required.
        prefix='r_pp_lights_' if any(p.name.startswith('r_pp_lights_') for p in candidates) else 'r_lights_'
        registered=sorted(p for p in candidates if p.name.startswith(prefix))
        expected=[prefix+f'{i:05d}.fit' for i in range(1,len(channel['lights'])+1)]
        if [p.name for p in registered]!=expected:continue
        destination=job.dir/relative;destination.parent.mkdir(parents=True,exist_ok=True)
        with source.open('rb') as src,destination.open('xb') as dst:shutil.copyfileobj(src,dst,1024*1024)
        if sha256_file(destination)!=product['sha256']:raise ValueError('Recovery copy failed its content check')
        job.add_product(destination,name+' recovered completed integration; coverage review follows',stage='integration',display_transform=product.get('display_transform'))
        out[name]=destination;job.integration_registered_inputs[name]=registered
        reused.append({'channel':name,'parent_path':str(source),'sha256':product['sha256'],
                       'registered_support_policy':'Freshly hash and measure every retained registered frame before downstream processing',
                       'native_execution':'previous run; not rerun'})
    if reused:
        job.quality_warnings.extend(x for x in state.get('quality_warnings',[]) if x not in job.quality_warnings)
        job.recovery={'parent_id':ident,'checkpoint':'completed_channel_integration','reused':reused}
        atomic_json(job.dir/'recovery-integration.json',job.recovery,immutable=True)
        job.log('Recovered completed channel integrations; all registered support will be freshly verified','Recovered integration')
    return out

def mixing_basis_identity(recipe):
    """Only output name/recipe bookkeeping and linear palette may change."""
    from schema import normalize_recipe
    value=normalize_recipe(recipe)
    for key in ['recipe_id','revision','name']:value.pop(key,None)
    value['composition'].pop('matrix',None)
    value['composition'].pop('hoo_green_ha',None)
    return value

def check_remix_basis(parent,recipe):
    prior=_json(Path(parent)/'execution.json');state=_json(Path(parent)/'status.json')
    if state.get('status') not in {'completed','completed_with_warnings'}:
        raise ValueError('Choose a completed source basis for a new mix')
    if prior.get('mode') not in {'HOO','SHO'} or prior.get('workflow')!='linear':
        raise ValueError('Saved mixing requires a linear HOO or SHO workflow')
    if mixing_basis_identity(prior['public_recipe'])!=mixing_basis_identity(recipe):
        raise ValueError('Sources or processing settings differ from the saved basis; run the full edited workflow')
    return prior,state

def restore_mixing_sources(job):
    """Freshly bind saved pre-composition planes, preserving upstream provenance."""
    parent=parent_run(job.dir.parent,job.config['recompose_from'])
    prior,state=check_remix_basis(parent,job.config['public_recipe'])
    before=_json(parent/'source-content-before.json');after=_json(parent/'source-content-after.json')
    identity=lambda rows:{r['path']:r['sha256'] for r in rows}
    if identity(before)!=identity(_json(job.dir/'source-content-before.json')):
        raise ValueError('Saved mix original-source content changed')
    if identity(after)!=identity(before) or not all(r.get('unchanged') for r in after):
        raise ValueError('Saved mix basis has no complete original-preservation verification')
    from mixing_preview import build_mixing_preview
    basis=build_mixing_preview(parent,state,max_side=32)
    out={};copied=[]
    for name in basis['channels']:
        binding=basis['planes'][name];source=parent/binding['relative']
        job.check_cancel()
        destination=job.dir/'channels'/(name+'_remix_basis.fit')
        destination.parent.mkdir(parents=True,exist_ok=True)
        with source.open('rb') as src,destination.open('xb') as dst:
            while block:=src.read(1024*1024):
                job.check_cancel();dst.write(block)
        if sha256_file(destination)!=binding['sha256'] or sha256_file(source)!=binding['sha256']:
            raise ValueError('Saved mixing plane changed during copy')
        job.add_product(destination,name+' saved linear mixing basis; upstream processing reused',stage='reused_precomposition')
        out[name]=destination;copied.append({'channel':name,'parent_path':str(source),'sha256':binding['sha256']})
    crop=_json(parent/'common-crop.json') if (parent/'common-crop.json').is_file() else None
    lineage=state.get('recovery') or {}
    job.geometry_offset=list(crop['array_offset']) if crop else list(lineage.get('geometry_offset',[0,0]))
    job.geometry_qa=[]
    for original in state.get('geometry_qa',[]):
        qa=json.loads(json.dumps(original));qa['reused_from']=parent.name
        qa['measurement_context']='Saved parent geometry before composition; paths and pixel identities describe that original measurement, not a new star fit on the remixed image.'
        job.geometry_qa.append(qa)
    job.integration_coverage=state.get('integration_coverage',{})
    job.quality_warnings.extend(w for w in state.get('quality_warnings',[]) if w not in job.quality_warnings)
    job.recovery={'parent_id':parent.name,'checkpoint':'verified_precomposition_channels','reused':copied,
        'geometry_offset':job.geometry_offset,'parent_crop_receipt':str(parent/'common-crop.json') if crop else lineage.get('parent_crop_receipt'),
        'policy':'New original-source audit and content-verified copies. Upstream calibration/integration/alignment/background are previous results, not rerun. Composition and requested downstream operations execute freshly.'}
    atomic_json(job.dir/'recovery-mixing.json',job.recovery,immutable=True)
    job.log('Saved linear channels verified; creating the requested new full-resolution mix','Reusing mixing basis')
    return out

def restore_registration(job):
    ident=job.config.get('resume_from')
    if not ident:return None
    parent=parent_run(job.dir.parent,ident)
    prior=_json(parent/'execution.json');state=_json(parent/'status.json')
    if prior.get('recipe_hash')!=job.config.get('recipe_hash'):
        raise ValueError('Recovery requires the exact saved recipe')
    if state['status'] not in {'failed','cancelled','interrupted'}:
        raise ValueError('Only a terminal unsuccessful run can be recovered')
    # Raw integrations need freshly measured support across every registered
    # exposure. Recover their published integrations below, then recrop/re-align.
    # Older common-grid receipts measured only the integrated image's padding.
    if any(c.get('input_stage',job.config.get('input_stage'))!='integrated' and len(c.get('lights',[]))>1 for c in job.config['channels']):return None
    if not all((parent/name).is_file() for name in ['source-content-before.json','source-content-after.json','common-crop.json']):return None
    before=_json(parent/'source-content-before.json')
    current=_json(job.dir/'source-content-before.json')
    identity=lambda rows:{r['path']:r['sha256'] for r in rows}
    if identity(before)!=identity(current):raise ValueError('Recovery source content changed')
    after=_json(parent/'source-content-after.json')
    if identity(after)!=identity(before) or not all(r.get('unchanged') for r in after):
        raise ValueError('Parent run has no complete original-preservation verification')
    # Pair extraction and finishing need distinct recovery contracts.
    if job.config.get('pair_inputs') or job.config.get('workflow')=='finishing':return None
    selected={}
    for channel in job.config['channels']:
        name=channel['name'];relative='channels/'+name+'_aligned.fit'
        product=next((p for p in state.get('products',[]) if p.get('relative')==relative and 'registration_crop' in p.get('stages',[])),None)
        if not product:return None
        path=(parent/relative).resolve()
        if not path.is_relative_to(parent) or not path.is_file() or sha256_file(path)!=product.get('sha256'):
            raise ValueError('Saved registration checkpoint changed: '+name)
        selected[name]=(path,product)
    crop=_json(parent/'common-crop.json')
    qas=state.get('geometry_qa',[])
    reference=job.options.get('reference') if hasattr(job,'options') else job.config.get('options',{}).get('reference')
    if reference not in selected:reference='G' if 'G' in selected else 'H' if 'H' in selected else next(iter(selected))
    if crop.get('reference')!=reference or crop.get('protected_target_roi')!=job.config.get('options',{}).get('target_roi'):
        raise ValueError('Saved crop reference or protected ROI differs from the recovery recipe')
    if not isinstance(crop.get('array_offset'),list) or len(crop['array_offset'])!=2 or any(type(v)is not int or v<0 for v in crop['array_offset']):
        raise ValueError('Saved crop has no valid common-grid offset')
    for name,(path,product) in selected.items():
        if name==reference:continue
        refpath,refproduct=selected[reference]
        expected={str(refpath):refproduct['sha256'],str(path):product['sha256']}
        qa=next((q for q in qas if q.get('reference')==str(refpath) and q.get('target')==str(path)),None)
        if not qa or qa.get('status') not in {'passed','qualified'} or qa.get('source_sha256_before')!=expected or qa.get('source_sha256_after')!=expected:
            raise ValueError('Registration checkpoint lacks content-bound independent geometry evidence for '+name)
    shapes=set()
    for path,product in selected.values():
        header=fits.getheader(path)
        spatial=(int(header.get('NAXIS2',0)),int(header.get('NAXIS1',0)))
        shape=((int(header['NAXIS3']),)+spatial) if header.get('NAXIS')==3 else spatial
        if header.get('BITPIX')!=-32 or header.get('NAXIS') not in {2,3} or tuple(product['stats']['shape'])!=shape or list(spatial)!=list(reversed(crop['crop'][2:])):
            raise ValueError('Saved registration checkpoint is not the recorded float32 common-grid geometry')
        shapes.add(shape)
    if len(shapes)!=1:raise ValueError('Saved checkpoint channels do not share a grid')
    out={};reused=[]
    for name,(source,product) in selected.items():
        destination=job.dir/'channels'/(name+'_aligned.fit')
        destination.parent.mkdir(parents=True,exist_ok=True)
        with source.open('rb') as src,destination.open('xb') as dst:shutil.copyfileobj(src,dst,1024*1024)
        if sha256_file(destination)!=product['sha256']:raise ValueError('Recovery copy failed its content check')
        job.add_product(destination,name+' recovered registered common-field crop',stage='registration_crop',display_transform=product.get('display_transform'))
        out[name]=destination;reused.append({'channel':name,'parent_path':str(source),'sha256':product['sha256']})
    job.geometry_offset=list(crop['array_offset'])
    job.geometry_qa=[]
    for qa in qas:
        measured=json.loads(json.dumps(qa))
        old_paths={str(path):str(out[name]) for name,(path,_) in selected.items()}
        if measured.get('reference') not in old_paths or measured.get('target') not in old_paths:continue
        measured['measurement_origin']=qa.get('measurement_origin',{'parent_id':ident,'reference':qa['reference'],'target':qa['target']})
        measured['reused_from']=ident
        measured['reference']=old_paths[qa['reference']];measured['target']=old_paths[qa['target']]
        for key in ['source_sha256_before','source_sha256_after']:
            measured[key]={old_paths[k]:v for k,v in qa[key].items()}
        job.geometry_qa.append(measured)
    job.quality_warnings.extend(state.get('quality_warnings',[]))
    if any(q.get('status')=='qualified' for q in qas) and not job.quality_warnings:
        job.quality_warnings.append('Recovered registration carries qualified geometry evidence; inspect the parent QA.')
    atomic_json(job.dir/'common-crop.json',{**crop,'reused_from':str(parent/'common-crop.json')},immutable=True)
    job.recovery={'parent_id':ident,'checkpoint':'registered_common_field','reused':reused,
                  'policy':'Copy and freshly validate completed published artifacts; preserve prior geometry qualifications; rerun downstream unless separately content-verified.'}
    atomic_json(job.dir/'recovery-registration.json',job.recovery,immutable=True)
    job.log('Recovered complete verified common-grid checkpoint; imports, integration and alignment were not rerun','Recovered registration')
    return out

def reuse_background(job,path,destination,background,index,name):
    if not getattr(job,'recovery',None) or not job.config.get('resume_from') or background['backend']!='graxpert':return False
    parent=parent_run(job.dir.parent,job.config['resume_from'])
    label=f'background_{index+1:02d}'
    diagnostic=parent/(label+'_'+name+'_graxpert')/'diagnostics.json'
    guard_file=parent/(label+'_'+name+'_crop_guard.json')
    if not guard_file.is_file():return False
    previous_recovery=parent/(label+'_'+name+'_recovery.json')
    if diagnostic.is_file():diag=_json(diagnostic)
    elif previous_recovery.is_file():
        record=_json(previous_recovery)
        diag=record.get('previous_diagnostics',{})
        if record.get('output_sha256')!=diag.get('output_sha256') or record.get('pass')!=background:return False
        diagnostic=previous_recovery
    else:return False
    guard=_json(guard_file)
    if not diag.get('ok'):return False
    from graxpert_adapter import _model_path
    source_digest=sha256_file(path)
    if not (diag.get('model')==background.get('model','1.0.1') and diag.get('smoothing')==background['smoothing']
            and diag.get('correction')=='Subtraction' and diag.get('gpu') is False
            and diag.get('model_sha256')==sha256_file(_model_path(diag['model']))
            and diag.get('source_sha256_before')==source_digest==diag.get('source_sha256_after')
            and guard.get('output_sha256')==source_digest and guard.get('before_every_dbe')):return False
    source=(parent/'channels'/(label+'_'+name+'_corrected.fit')).resolve()
    state=_json(parent/'status.json')
    product=next((p for p in state.get('products',[]) if p.get('relative')==str(source.relative_to(parent)) and 'background' in p.get('stages',[])),None) if source.is_relative_to(parent) else None
    if not product or not source.is_file() or not diag.get('output_sha256')==product.get('sha256')==sha256_file(source):return False
    with source.open('rb') as src,Path(destination).open('xb') as dst:shutil.copyfileobj(src,dst,1024*1024)
    if sha256_file(destination)!=diag['output_sha256']:raise ValueError('Recovered DBE copy failed its content check')
    receipt={'reused_from':str(diagnostic),'parent_guard':str(guard_file),'input_sha256':source_digest,
             'output_sha256':diag['output_sha256'],'pass':background,'current_model_sha256':diag['model_sha256'],
             'native_execution':'previous run; not rerun','previous_diagnostics':diag}
    atomic_json(job.dir/(label+'_'+name+'_recovery.json'),receipt,immutable=True)
    job.recovery.setdefault('reused_background',[]).append({'channel':name,'pass_id':background['id'],'parent_path':str(source),'sha256':diag['output_sha256']})
    job.log(name+' reused validated GraXpert result; failed and later stages continue','Recovered background')
    return receipt
