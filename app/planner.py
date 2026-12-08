"""Conservative, explainable automatic decisions from observed acquisition metadata."""
from workbench_config import configured_path
from collections import defaultdict
from pathlib import Path
import re

from engine import MODES, metadata_match
from catalog import describe


def _intent_diff(before,after,path=''):
    """Complete proposal changes; derived metadata must be reviewable too."""
    if before==after:return []
    if isinstance(before,dict) and isinstance(after,dict):
        return [d for key in sorted(set(before)|set(after)) if key!='revision'
                for d in _intent_diff(before.get(key),after.get(key),path+'.'+key if path else key)]
    if isinstance(before,list) and isinstance(after,list) and len(before)==len(after) and all(isinstance(x,dict) for x in before+after):
        return [d for i,(a,b) in enumerate(zip(before,after)) for d in _intent_diff(a,b,path+'.'+str(i))]
    from copy import deepcopy
    return [{'field':path,'before':deepcopy(before),'after':deepcopy(after)}]


def target_key(value):
    return re.sub(r'[^A-Z0-9]','',str(value).upper())


def sensor_response(camera,osc):
    camera=str(camera or '').upper()
    if not osc and any(s in camera for s in ['QHY600','IMX455','IMX571','ASI2600MM','ASI6200MM','ASI533MM']):
        return 'Sony IMX411/455/461/533/571'
    if osc and any(s in camera for s in ['ATR2600','IMX571','ASI2600MC']):return 'Sony IMX571'
    if osc and any(s in camera for s in ['ASI533MC','IMX533']):return 'Sony IMX533'
    return ''


def recommend(request,catalog):
    target,mode,stage=request.get('target',''),request.get('mode','HOO'),request.get('input_stage','integrated')
    if mode not in MODES or stage not in {'raw','calibrated','integrated'}:raise ValueError('Choose an output mode and input stage')
    decisions,warnings=[],[]
    rows=[r for r in catalog['files'] if r['role']=='light' and target_key(r['object'])==target_key(target)]
    if not rows:raise ValueError('No local images found for this target')
    candidates={}
    for name in MODES[mode]:
        choices=[r for r in rows if (r['filter']==name if name!='RGB' else r.get('planes')==3 or bool(r.get('bayer')))]
        if stage=='integrated':
            choices=[r for r in choices if r['stage']=='integrated' and (r.get('planes')==3 if mode=='OSC' else r.get('planes')==1) and any(s in r['name'].lower() for s in ['linear','masterlight','stack'])]
            # Prefer original supplied masterLight over repeated processing derivatives.
            choices.sort(key=lambda r:(0 if 'masterlight' in r['name'].lower() else 1,0 if 'aligned_channels' in r['path'] else 1,r['generated'],len(r['path'])))
            candidates[name]=choices[:1]
        else:
            choices=[r for r in choices if r['stage']=='raw' and not r.get('generated')]
            if stage=='calibrated':
                choices=[r for r in choices if re.search(r'(?:^|[_-])(cal|calibrated|pp)(?:[_-])',r['name'].lower())]
            groups=defaultdict(list)
            for r in choices:
                group=tuple(str(r.get(k)) for k in ['folder','width','height','camera','bin_x','bin_y','gain','offset','read_mode','exposure','bayer'])
                groups[group].append(r)
            candidates[name]=sorted(max(groups.values(),key=len),key=lambda r:(r.get('date') or '',r['name'])) if groups else []
            if len(groups)>1:decisions.append(f'{name}: chose one consistent acquisition group; {len(groups)-1} other group(s) remain available for separate jobs')
    if any(not v for v in candidates.values()):
        missing=', '.join(k for k,v in candidates.items() if not v)
        warnings.append('No trustworthy '+stage+' selection for '+missing+'. Choose those inputs manually.')
    for name,selected in candidates.items():
        if selected:decisions.append(f'{name}: selected {len(selected)} '+('linear master' if stage=='integrated' else 'frame(s)')+' from '+selected[0]['folder'])
    ref=next((v[0] for v in candidates.values() if v),rows[0])
    options={'reference':'G' if 'G' in candidates else ('H' if 'H' in candidates else next(iter(candidates))),
             'background':True,'background_engine':'graxpert','background_smoothing':.9,'graxpert_model':'1.0.1',
             'crop_margin':4,'star_sigma':.8,'memory_ratio':.5,'transform':'homography','interpolation':'lanczos4',
             'normalization':'addscale','weight':'wfwhm','keep_percent':100,'rejection':'w','sigma_low':3,'sigma_high':3,
             'dark_mode':'contains_bias','accept_unknown_metadata':False,'allow_uncalibrated':False,
             'spcc':mode!='Mono','sensor':sensor_response(ref.get('camera'),mode=='OSC'),
             'red_filter':'','green_filter':'','blue_filter':'','osc_filter':'No filter','osc_lpf':'No filter',
             'white_reference':'Average Spiral Galaxy','h_bw':6,'o_bw':6,'s_bw':6,'hoo_green_ha':0,
             'focal':ref.get('focal') or 1920,'pixel_size':ref.get('pixel_size') or 3.76,
             'ra':str(ref.get('ra') or ''),'dec':str(ref.get('dec') if ref.get('dec') is not None else ''),
             'bxt_correct':False,'bxt':False,'nxt':False,'sxt':False}
    if not ref.get('focal') or not ref.get('pixel_size'):warnings.append('Focal length / pixel size missing: displayed defaults require review')
    if mode in {'RGB','LRGB'}:warnings.append('Select your actual R/G/B response curves before SPCC; no approximate filter brand was inferred')
    if mode in {'HOO','SHO'}:warnings.append('Narrowband FWHM defaults to the historical 6 nm assumption; verify your actual filter widths')
    channels=[]
    calibration=[r for r in catalog['files'] if r['role']!='light']
    for name,selected in candidates.items():
        c={'name':name,'lights':[r['path'] for r in selected]}
        for role in ['bias','dark','flat','darkflat']:
            c[role]={'kind':'master','files':[]}
            if stage!='raw' or not selected or role=='darkflat':continue
            matches=[]
            for r in calibration:
                if r['role']!=role:continue
                errors,missing=metadata_match(selected[0],r,role)
                if not errors and not missing:matches.append(r)
            masters=[r for r in matches if r['stage']=='master']
            if masters:
                # Candidate is still reviewable; exact metadata cannot prove optical dust/rotation validity.
                masters.sort(key=lambda r:(r['date'] or '',r['path']),reverse=True)
                c[role]={'kind':'master','files':[masters[0]['path']]}
                decisions.append(f'{name}: matched {role} by complete recorded acquisition metadata')
            else:
                groups=defaultdict(list)
                for r in matches:groups[(r['folder'],r.get('exposure'))].append(r)
                if groups:
                    group=max(groups.values(),key=len)
                    c[role]={'kind':'raw','files':[r['path'] for r in group]}
                    decisions.append(f'{name}: build {role} from {len(group)} exact-metadata frames')
                else:warnings.append(f'{name}: no fully verified {role} match; inspect available candidates manually')
        channels.append(c)
    decisions += ['All channel masters share '+options['reference']+' geometry before one common border crop',
                  'Actual GraXpert subtraction precedes composition and plate-solving / SPCC',
                  'All original files and intermediate products are preserved; no scientific stretch is applied']
    return {'recipe':{'name':str(target)+' '+mode,'mode':mode,'input_stage':stage,'channels':channels,'options':options},
            'decisions':decisions,'warnings':warnings}


def propose_grouping(request,catalog,allowed_roots):
    """A reversible proposal; no membership or estimator is silently applied."""
    from copy import deepcopy
    from schema import normalize_recipe,recipe_hash,RecipeError
    from grouped_integration import propose_groups,resolve_group_contract
    original=normalize_recipe(request.get('recipe',request));proposal=deepcopy(original)
    if len(proposal['inputs'])!=1:raise ValueError('First grouped integration supports one monochrome raw or calibrated science sequence. Choose Mono with one input first.')
    item=proposal['inputs'][0];by_id={r['id']:r for r in catalog.get('files',[])};records={}
    roots=[Path(p).resolve() for p in allowed_roots]
    excluded={x.get('frame_id') for x in proposal['selection_policy'].get('excluded',[]) if isinstance(x,dict)}
    active=deepcopy(item);active['frame_ids']=[fid for fid in item['frame_ids'] if fid not in excluded]
    for fid in active['frame_ids']:
        if fid not in by_id:raise ValueError('A selected source is no longer in the imported library: '+fid)
        path=Path(by_id[fid]['path']).resolve(strict=True)
        if not any(path.is_relative_to(root) for root in roots):raise ValueError('Selected source lies outside imported folders')
        records[fid]=describe(path)
    proposal['integration'].update(strategy='groups',normalization='none',rejection='none',weight='none',keep_percent=100)
    proposal['groups']=propose_groups(active,records,proposal['integration']['group_size'])
    contract=resolve_group_contract(proposal,records)
    proposal['revision']=original['revision']+1;proposal=normalize_recipe(proposal)
    return {'submitted_recipe_hash':recipe_hash(original),'submitted_revision':original['revision'],
        'proposal_hash':recipe_hash(proposal),'proposal':proposal,'diff':_intent_diff(original,proposal),
        'decisions':['Keep the selected active exposures and calibration unchanged.',
            'Review explicit memberships: '+', '.join(str(g['count'])+' frames in '+g['id'] for g in contract['groups']),
            'The first supported estimator requires no rejection, no normalization, equal per-frame weights and all frames retained; these proposed changes require Apply.',
            'Register all exposures once on one reference grid, prove all-N common coverage, then combine native group means using their actual frame counts.'],
        'warnings':contract['qualifications']+['This proposal does not validate missing metadata or calibration evidence. Validate the exact applied recipe before processing.'],
        'refreshed_records':[{**deepcopy(row),'id':fid,'canonical_source_id':row['id']} for fid,row in records.items()],
        'excluded':deepcopy(proposal['selection_policy'].get('excluded',[]))}


def recommend_v2(request,catalog):
    """Propose explicit intent; never commit it or certify inferred metadata."""
    from copy import deepcopy
    from schema import normalize_recipe,recipe_hash
    import json
    original=normalize_recipe(request.get('recipe',request))
    if original.get('processing_family')=='rendered_rgb':
        raise ValueError('Rendered RGB requires its source-specific HDR proposal; scientific target recommendations cannot change this family.')
    proposal=deepcopy(original);decisions=[];warnings=[];excluded=[];diff=[]
    original_sources=[(i['channel'],tuple(i['frame_ids'])) for i in original['inputs']]
    evidence_path=configured_path('WORKSPACE', '.local')/'docs/historical-frame-evidence.json'
    historical={}
    if evidence_path.exists():
        source=json.loads(evidence_path.read_text())
        historical=source.get('records',source.get('frames',source))
        if isinstance(historical,list):historical={x['id']:x for x in historical}
    trusted_history=set();selected_records={}
    rows=[r for r in catalog.get('files',[]) if r['role']=='light' and target_key(r.get('object'))==target_key(original['target'])]
    if not rows:raise ValueError('No readable catalog frames match this target. Choose sources in the library.')
    for inp in proposal['inputs']:
        channel=inp['channel'];stage=inp['declared_state']['processing_stage']
        def eligible(row):
            if channel in {'RGB','image'}:return row.get('planes')==3 or bool(row.get('bayer'))
            if channel in {'HO','SO'}:return row.get('planes')==3 and ('HOO' if channel=='HO' else 'SOO') in row['name'].upper()
            return row.get('planes',1)==1 and row.get('filter')==channel
        choices=[r for r in rows if eligible(r)]
        if stage=='integrated':
            choices=[r for r in choices if r['stage']=='integrated' or '/03_INTEGRATED/' in r['path'] or r['id'] in historical]
            choices.sort(key=lambda r:(0 if r['id'] in historical else 1,0 if 'masterlight' in r['name'].lower() else 1,r.get('generated',False),len(r['path'])))
            selected=choices[:1]
        else:
            groups=defaultdict(list)
            for r in choices:
                if r.get('generated') or r['stage']!=stage:continue
                signature=tuple(str(r.get(k)) for k in ['folder','camera','width','height','bin_x','bin_y','gain','offset','read_mode','exposure','bayer'])
                groups[signature].append(r)
            selected=sorted(max(groups.values(),key=len),key=lambda r:(r.get('date') or '',r['name'])) if groups else []
            excluded.extend({'channel':channel,'reason':'Other acquisition group; available for a separate explicit group/job','frame_ids':[r['id'] for r in group]} for group in groups.values() if {r['id'] for r in group}!={r['id'] for r in selected})
        fresh_selected=[]
        for candidate in selected:
            try:
                fresh=describe(Path(candidate['path']))
                if fresh['id']!=candidate['id'] or fresh['role']!='light' or target_key(fresh.get('object'))!=target_key(original['target']) or not eligible(fresh):
                    raise ValueError('Current source target, channel or identity no longer matches this selection')
                fresh_selected.append(fresh);selected_records[fresh['id']]=fresh
            except (OSError,ValueError,KeyError) as exc:
                warnings.append(channel+': current source could not be selected: '+str(exc))
        selected=fresh_selected
        old=list(inp['frame_ids']);inp['frame_ids']=[r['id'] for r in selected]
        if old!=inp['frame_ids']:diff.append({'field':'inputs.'+channel+'.frame_ids','before':old,'after':inp['frame_ids']})
        if old!=inp['frame_ids']:
            inp['provenance']={}
            inp['declared_state']['signal_linearity']='unknown'
        if not selected:
            warnings.append(channel+': no compatible '+stage+' candidate found; choose inputs manually.');continue
        decisions.append(channel+': selected '+str(len(selected))+' current readable source(s) from '+selected[0]['folder'])
        # Curated declarations carry exact historical evidence and limitations.
        # The old parsed catalog is retained; no source headers are rewritten.
        if len(selected)==1 and selected[0]['id'] in historical:
            h=historical[selected[0]['id']]
            try:
                from folder_inspector import _inspect
                inspected=_inspect(selected[0],historical)
                if inspected:selected_records[selected[0]['id']]=inspected['record']
                if not inspected or not inspected['curated']:
                    warnings.append(channel+': historical declarations no longer match the current source identity; not applied.')
                else:
                    trusted_history.add(selected[0]['id'])
                    if old!=inp['frame_ids']:
                        inp['declared_state'].update(deepcopy(inspected['state']))
                        inp['provenance']=deepcopy(inspected['provenance'])
                    warnings.extend(channel+': '+str(w) for w in inspected['warnings'])
                    for limit in h.get('limitations',h.get('unresolved',[])):warnings.append(channel+': '+str(limit))
            except (OSError,ValueError,KeyError) as exc:
                warnings.append(channel+': historical source identity could not be validated; no automatic declarations applied: '+str(exc))
        elif not inp.get('provenance',{}).get('signal_linearity'):
            inp['declared_state']['signal_linearity']='unknown'
            warnings.append(channel+': processing stage is a discovery hint; declare linearity from actual history before execution.')
        if stage!='raw':
            proposal['calibration']=[c for c in proposal['calibration'] if c.get('scope') not in {channel,inp['id']}]
    sources_changed=original_sources!=[(i['channel'],tuple(i['frame_ids'])) for i in proposal['inputs']]
    reference_input=next((i for i in proposal['inputs'] if i['channel']==proposal['registration']['reference']),None)
    reference=next((selected_records[fid] for fid in (reference_input or {}).get('frame_ids',[]) if fid in selected_records),None)
    if reference is None:
        warnings.append('The selected reference channel has no current source. No other channel was substituted for astrometry hints; choose a valid reference and sources.')
    if reference:
        import math
        previous=deepcopy(proposal['spcc'].get('coordinates'))
        coord={} if sources_changed else deepcopy(previous or {})
        for field,key,low,high in [('focal_mm','focal',1,30000),('pixel_um','pixel_size',.1,100)]:
            if coord.get(field) is None and isinstance(reference.get(key),(int,float)) and not isinstance(reference[key],bool) and math.isfinite(reference[key]) and low<=reference[key]<=high:
                coord[field]=reference[key];decisions.append(field+' read from selected source header; verify known historical conflicts.')
            elif coord.get(field) is None and reference.get(key) is not None:
                warnings.append(field+': header value is not a valid positive measurement; left unknown for review.')
        # Only unambiguous numeric degree fields are proposed. Sexagesimal and
        # contradictory WCS/property values require a proper origin-aware read.
        for field,key in [('ra_deg','ra'),('dec_deg','dec')]:
            bounds=(0,360) if field=='ra_deg' else (-90,90)
            if coord.get(field) is None and isinstance(reference.get(key),(int,float)) and not isinstance(reference[key],bool) and math.isfinite(reference[key]) and bounds[0]<=reference[key]<=bounds[1]:
                coord[field]=reference[key]
        proposal['spcc']['coordinates']=coord or None
        if previous!=proposal['spcc']['coordinates']:
            diff.append({'field':'spcc.coordinates','before':previous,'after':deepcopy(proposal['spcc']['coordinates'])})
        if sources_changed:
            decisions.append('Source selection changed. Astrometry hints now come from the selected reference header; unavailable values were cleared instead of inherited from another target. This is a proposal, not a successful plate solve.')
    if sources_changed:
        if not reference:
            proposal['spcc']['coordinates']=None
            diff.append({'field':'spcc.coordinates','before':original['spcc'].get('coordinates'),'after':None})
        for key,empty in [('response_basis','unrecorded'),('response_evidence','')]:
            if proposal['spcc'][key]!=empty:
                diff.append({'field':'spcc.'+key,'before':proposal['spcc'][key],'after':empty})
                proposal['spcc'][key]=empty
        warnings.append('Sources changed: review the complete response model evidence for these exposures before enabling SPCC. Old source declarations were not transferred.')
    prior_dbe={fid for fid in trusted_history if historical[fid].get('prior_background') or historical[fid].get('prior_processing',{}).get('dbe',{}).get('status')=='historical_documented'}
    processed_channels={i['channel'] for i in proposal['inputs'] if i['frame_ids'] and all(fid in prior_dbe for fid in i['frame_ids'])}
    if processed_channels:
        passes=[]
        for bg in proposal['background_passes']:
            if bg.get('scope') in {'channel','aligned_channels'}:
                bg['selector']['channels']=[c for c in bg['selector'].get('channels',[]) if c not in processed_channels]
                if not bg['selector']['channels']:continue
            passes.append(bg)
        proposal['background_passes']=passes
        decisions.append('Current identity-bound historical evidence records prior DBE for '+', '.join(sorted(processed_channels))+'. Repeated channel DBE was removed for those sources only; explicit composed-image passes remain reviewable and need their own fresh crop guard.')
    warnings.append('No filter brand, bandpass width, missing calibration or unknown linearity was silently invented.')
    proposal['revision']=original['revision']+1
    proposal=normalize_recipe(proposal)
    diff=_intent_diff(original,proposal)
    return {'submitted_recipe_hash':recipe_hash(original),'submitted_revision':original['revision'],
            'proposal_hash':recipe_hash(proposal),'proposal':proposal,'diff':diff,'decisions':decisions,'warnings':warnings,'excluded':excluded,
            'refreshed_records':[{**deepcopy(row),'id':fid,'canonical_source_id':row['id']} for fid,row in selected_records.items()]}
