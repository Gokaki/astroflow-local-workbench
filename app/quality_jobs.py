"""Explicit asynchronous pre-stack measurements; never a stacking success."""
from copy import deepcopy
from decimal import Decimal,InvalidOperation
import json,math,re
from pathlib import Path
import uuid

from catalog import PROJECT,describe,bounded_header_identity,image_header
from schema import normalize_recipe,recipe_hash,RecipeError,issue
from provenance import atomic_json,sha256_file,utc_now

POLICY='frame-quality-review-v1'
FRAME_QUALITY_READY=True  # Reviewed native/parser/control/UI; real-material verification follows.


def prepare_quality_recipe(value,catalog,allowed_roots):
    recipe=normalize_recipe(value);rows={r['id']:r for r in catalog.get('files',[])}
    roots=[Path(p).resolve() for p in allowed_roots];records={};bindings={};quality_records={};channels=[]
    if recipe['workflow']!='linear':raise ValueError('Measure raw or calibrated exposures before registration and stacking; integrated finishing images have no individual exposure quality.')
    from folder_inspector import _curated_records,_inspect
    curated=_curated_records();seen=set()
    for index,item in enumerate(recipe['inputs']):
        state=item['declared_state'];field='inputs.'+str(index)
        if state['processing_stage'] not in {'raw','calibrated'} or state['channel_layout']!='mono':
            raise RecipeError([issue('quality_family',field,'First quality analysis measures monochrome raw or calibrated individual FITS exposures, not integrated masters or CFA/RGB.')])
        if not item['frame_ids']:raise RecipeError([issue('required',field,'Select exposures to measure.')])
        paths=[]
        for fid in item['frame_ids']:
            if fid not in rows:raise ValueError('Selected source is not in the current library: '+fid)
            path=Path(rows[fid]['path']).resolve(strict=True)
            if not any(path.is_relative_to(root) for root in roots):raise ValueError('Source is outside imported folders')
            if not path.is_file():raise ValueError('Quality source is not a readable regular file')
            if path.suffix.lower() not in {'.fit','.fits','.fts'}:raise ValueError('First quality analysis requires individual mono FITS exposures')
            stat=path.stat();inode=(stat.st_dev,stat.st_ino)
            if inode in seen:raise ValueError('Quality inputs must not count the same exposure twice')
            seen.add(inode)
            before=bounded_header_identity(path);row=describe(path);after=bounded_header_identity(path)
            if before!=after:raise ValueError('Source header changed during quality preparation')
            header=image_header(path)
            from product_library import bound_product_source
            if bound_product_source(PROJECT/'runs',path) is not None:
                raise ValueError('Choose original individual exposures, rather than a published processing product, for this quality-analysis family')
            if row.get('planes')!=1 or row.get('bayer') or row.get('role')!='light':raise ValueError('Quality input must be a genuine monochrome science light: '+path.name)
            kind=str(header.get('IMAGETYP',header.get('FRAME',''))).casefold()
            if float(row.get('stack_count') or 1)>1 or 'master' in kind:raise ValueError('An integrated master cannot supply per-exposure quality: '+path.name)
            observed=_inspect(row,curated)
            if observed is None:raise ValueError('A known auxiliary mask, weight or rejection map is not an individual science exposure')
            if observed and observed.get('steps',{}).get('integration',{}).get('status') in {'history_recorded','documentary_declaration','historical_documented'}:
                raise ValueError('Current source-specific evidence records prior integration; an integrated master cannot supply individual-exposure quality')
            if state['signal_linearity']=='nonlinear' or observed and observed['state']['signal_linearity']=='nonlinear':
                raise ValueError('This source declares nonlinear processing; do not measure it as a raw/calibrated single.')
            key=str(path);records[key]=row;quality_records[fid]=row;paths.append(key)
            bindings[fid]={'path':key,'bytes':stat.st_size,'mtime_ns':stat.st_mtime_ns,'header_identity':after,
                'verification':'Fresh metadata; full source SHA before any native quality measurement'}
        channels.append({'name':item['channel'],'lights':paths,'input_stage':state['processing_stage'],
            'input_state':deepcopy(state),'state_provenance':deepcopy(item.get('provenance',{})),
            **{role:{'files':[]} for role in ['bias','dark','flat','darkflat']}})
    digest=recipe_hash(recipe)
    config={'name':(recipe.get('target') or recipe.get('name') or 'Selected exposures')+' · Frame quality review',
        'job_kind':'frame_quality','workflow':'quality_analysis','mode':recipe['composition']['mode'],
        'input_stage':channels[0]['input_stage'],'channels':channels,'source_bindings':bindings,
        'quality_records':quality_records,'public_recipe':recipe,'recipe_hash':digest,
        'options':{'memory_ratio':recipe['resources']['siril_memory_ratio'],'threads':recipe['resources']['threads']},
        'scientific_qualifications':[issue('quality_diagnostic','inputs','This task measures current individual exposures before registration; it performs no new calibration, integration, background extraction or color calibration. Existing selection exclusions are included for reconsideration.')]}
    return config,{'records':records,'source_identity':bindings,'recipe_hash':digest}


def run_quality(job):
    """Called only inside Job.run's owned heavy permit and source audit."""
    from frame_quality import analyze_channel
    from resources import require_disk
    # Native FITS import normally links, but allow for its documented copy
    # fallback plus retained fit lists/statistics; never delete to make room.
    source_bytes=sum(Path(p).stat().st_size for c in job.config['channels'] for p in c['lights'])
    count=sum(len(c['lights']) for c in job.config['channels'])
    atomic_json(job.dir/'quality-disk-estimate.json',{**require_disk(source_bytes+count*2*1024**2,path=job.dir),
        'scope':'Conservative native-copy fallback plus retained PSF/statistics estimate, not measured peak memory'},immutable=True)
    channels=[]
    for item,channel in zip(job.config['public_recipe']['inputs'],job.config['channels']):
        job.check_cancel();channels.append(analyze_channel(job,channel,item,job.config['quality_records']))
    job.verify_sources()
    report={'policy':POLICY,'job_id':job.id,'created_at':utc_now(),'submitted_recipe_hash':job.config['recipe_hash'],
        'measurement_stage':'Current selected raw/calibrated exposures before registration; no new calibration',
        'channels':channels,'warnings':['Quality metrics describe different tradeoffs; no universal optimal stack count or calibrated quality probability is claimed.'],
        'original_integrity':'All selected original SHA identities unchanged after measurement'}
    if any(c.get('coverage',{}).get('unassessed_count',0) or c.get('coverage',{}).get('failed_count',0) for c in channels):
        job.quality_warnings.append('Some exposures have unavailable quality measurements. Review them explicitly; they were not automatically excluded.')
    with job.state_lock:
        job.check_cancel()
        path=job.dir/'quality-report.json';atomic_json(path,report,immutable=True)
        job.frame_quality_report={'relative':'quality-report.json','sha256':sha256_file(path),**report}
        job.status='completed_with_warnings' if job.quality_warnings else 'completed'
        job.log('Frame quality measurements saved for review. No exposure selection or stacking was performed.','Quality review ready')


def load_quality_report(runs,ident,expected_sha=None):
    from recovery import parent_run
    run=parent_run(runs,ident);state=json.loads((run/'status.json').read_text())
    if state.get('job_kind')!='frame_quality' or state.get('status') not in {'completed','completed_with_warnings'}:
        raise ValueError('Choose a completed frame-quality analysis')
    published=state.get('frame_quality_report',{});path=run/'quality-report.json'
    digest=sha256_file(path)
    if published.get('relative')!='quality-report.json' or digest!=published.get('sha256') or expected_sha is not None and digest!=expected_sha:
        raise ValueError('The saved frame-quality report changed')
    after=json.loads((run/'source-content-after.json').read_text())
    if not after or not all(x.get('unchanged') for x in after):raise ValueError('Quality analysis lacks a complete original-source preservation check')
    report=json.loads(path.read_text())
    if report.get('job_id')!=ident:raise ValueError('Quality report belongs to another task')
    audited={x['path']:x['sha256'] for x in after}
    for channel in report.get('channels',[]):
        for frame in channel.get('frames',[]):
            if audited.get(frame['source_path'])!=frame['source_sha256']:
                raise ValueError('Quality frame does not match its original-source audit')
    return report,digest


def quality_source_binding(runs,proof,input_id,fid,row):
    """Bind a selected measurement to its canonical published report."""
    if not isinstance(proof,dict):raise ValueError('Quality review needs its saved report identity')
    report,digest=load_quality_report(runs,proof.get('job_id'),proof.get('report_sha256'))
    channel=next((c for c in report['channels'] if c['input_id']==input_id),None)
    frame=next((f for f in (channel or {}).get('frames',[]) if f['frame_id']==fid),None)
    if not frame or Path(frame['source_path']).resolve()!=Path(row['path']).resolve():raise ValueError('Quality report does not measure this selected source')
    if frame.get('evidence',{}).get('header_identity')!=bounded_header_identity(row['path']):raise ValueError('Source metadata changed since quality analysis; analyze again')
    return {'expected_sha256':frame['source_sha256'],'quality_report':{'job_id':report['job_id'],'sha256':digest,'input_id':input_id}}


def propose_quality_selection(request,catalog,runs):
    from planner import _intent_diff
    from grouped_integration import propose_groups
    original=normalize_recipe(request['recipe']);proposal=deepcopy(original)
    report,digest=load_quality_report(runs,request.get('quality_job_id'))
    item=next((i for i in proposal['inputs'] if i['id']==request.get('input_id')),None)
    channel=next((c for c in report['channels'] if c['input_id']==request.get('input_id')),None)
    if item is None or channel is None:raise ValueError('Choose an input measured by this report')
    if item['channel']!=channel.get('channel') or item['declared_state']!=channel.get('declared_state'):
        raise ValueError('The input channel or declared measurement state changed; analyze the current exposures again')
    frames={f['frame_id']:f for f in channel['frames']};selected=item['frame_ids']
    if set(frames)!=set(selected):raise ValueError('Selected source IDs changed since this analysis; analyze the current selection')
    rules=[key for key in ['keep_count','keep_fraction','manual_ids'] if key in request]
    if len(rules)!=1:raise ValueError('Choose exactly one frame count, fraction or manual selection')
    metric={'fwhm':'fwhm_major_px','eccentricity':'eccentricity','stars':'stars_usable','background_noise':'background_noise'}.get(request.get('criterion','fwhm'))
    rule=rules[0]
    if rule=='manual_ids':
        retained=request[rule]
        if not isinstance(retained,list) or not retained or any(not isinstance(f,str) or f not in selected for f in retained) or len(set(retained))!=len(retained):raise ValueError('Manual selection needs nonempty unique measured source IDs')
        criterion='Explicit manual review'
    else:
        if metric is None:raise ValueError('Choose a supported quality metric')
        if len({frames[f]['cohort_id'] for f in selected})!=1:raise ValueError('Rank within one compatible acquisition cohort; use manual review for mixed families')
        unavailable=[f for f in selected if frames[f].get('status')=='failed' or
            metric!='background_noise' and frames[f].get('status')=='unassessed' or
            not isinstance(frames[f]['metrics'].get(metric),(int,float)) or isinstance(frames[f]['metrics'].get(metric),bool) or not math.isfinite(frames[f]['metrics'][metric])]
        if unavailable:raise ValueError(str(len(unavailable))+' exposures have no reliable value for this metric. Review them manually rather than automatically ranking them as bad.')
        value=request[rule]
        if rule=='keep_count':
            if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):raise ValueError('Choose a finite retained count')
            if int(value)!=value or not 1<=value<=len(selected):raise ValueError('Retained count must be an integer from one to the measured count')
            count=int(value)
        else:
            # The browser can send the exact decimal fraction as text, without
            # losing a user-entered percentage to binary division by 100.
            if isinstance(value,bool) or not isinstance(value,(int,float,str)) or len(str(value))>128:
                raise ValueError('Choose a finite retained fraction')
            if isinstance(value,str) and re.fullmatch(r'\d+(?:\.\d*)?',value) is None:
                raise ValueError('Use a plain decimal retained fraction')
            try:fraction=Decimal(str(value))
            except InvalidOperation:raise ValueError('Choose a finite retained fraction') from None
            if not fraction.is_finite() or not 0<fraction<=1:raise ValueError('Retained fraction must be greater than zero and at most one')
            numerator,denominator=fraction.as_integer_ratio()
            count=max(1,numerator*len(selected)//denominator)
        retained=sorted(selected,key=lambda f:((-1 if metric=='stars_usable' else 1)*frames[f]['metrics'][metric],f))[:count]
        criterion=metric+' '+('descending' if metric=='stars_usable' else 'ascending')
    keep=set(retained);omitted=[f for f in selected if f not in keep]
    before=proposal['selection_policy'].get('excluded',[])
    proposal['selection_policy']['excluded']=[x for x in before if x.get('frame_id') not in selected]+[
        {'frame_id':f,'reason':'Quality review '+report['job_id']+' · '+criterion+' · explicitly proposed omission'} for f in omitted]
    item.setdefault('provenance',{})['quality_review']={'job_id':report['job_id'],'report_sha256':digest}
    decisions=['Review retains '+str(len(keep))+'/'+str(len(selected))+' selected exposures using '+criterion+'. No source file is deleted or moved.']
    warnings=list(report.get('warnings',[]))+list(channel.get('warnings',[]))
    if proposal['integration']['strategy']=='groups':
        if len(keep)<4:raise ValueError('Grouped integration requires at least four retained exposures. Choose Single integration before proposing this smaller selection.')
        records={r['id']:r for r in catalog.get('files',[])}
        active={**item,'frame_ids':[f for f in selected if f in keep]}
        proposal['groups']=propose_groups(active,records,proposal['integration']['group_size'])
        decisions.append('Group memberships were explicitly regenerated in this proposal to match the retained source IDs; inspect the changed groups and any old background selectors.')
    known=[frames[f].get('exposure_seconds') for f in selected if f in keep]
    valid=[x for x in known if isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x) and x>0]
    exposure={'retained_frames':len(keep),'measured_frames':len(selected),'known_exposure_seconds':sum(valid),'unknown_exposure_frames':len(known)-len(valid)}
    decisions.append('Retained known exposure: '+str(exposure['known_exposure_seconds'])+' seconds; unknown exposure frames: '+str(exposure['unknown_exposure_frames'])+'.')
    proposal['revision']=original['revision']+1;proposal=normalize_recipe(proposal)
    return {'submitted_recipe_hash':recipe_hash(original),'submitted_revision':original['revision'],
        'proposal_hash':recipe_hash(proposal),'proposal':proposal,'diff':_intent_diff(original,proposal),
        'decisions':decisions,'warnings':warnings,'excluded':deepcopy(proposal['selection_policy']['excluded']),
        'quality_selection':exposure}
