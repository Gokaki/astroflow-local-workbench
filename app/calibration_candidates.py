"""Cached discovery and original-base calibration selection proposals.

Discovery never touches source files. A selected proposal regenerates fresh
whole-plan facts through the existing review boundary; neither operation runs.
"""
from copy import deepcopy
import hashlib
import json

from schema import normalize_recipe,recipe_hash,RecipeError
from calibration_decisions import FIELDS,evaluate_acceptance

CALIBRATION_CANDIDATES_READY=True  # Reviewed core/HTTP; enabled for actual HTML validation, not final acceptance.
ROLES={'bias','dark','flat','darkflat'}
MAX_MEMBERS=1000


def _hash(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def _scope(recipe,scope,role):
    if type(scope) is not str or scope not in {i['channel'] for i in recipe['inputs']}:
        raise ValueError('Choose an actual science channel for calibration comparison.')
    if role not in ROLES:raise ValueError('Choose bias, dark, flat or darkflat.')


def _strict_keys(value,keys,label):
    if not isinstance(value,dict) or set(value)-set(keys):
        raise ValueError(label+' has unsupported fields or is not an object.')


def discover_candidates(request,catalog):
    """List complete navigation families from cached rows, never fresh sources."""
    _strict_keys(request,{'recipe','scope','role','kind','query','cursor','limit'},'Candidate request')
    recipe=normalize_recipe(request.get('recipe',{}));scope=request.get('scope');role=request.get('role')
    _scope(recipe,scope,role)
    kind=request.get('kind');query=request.get('query','');limit=request.get('limit',24)
    if kind not in {None,'raw','master'}:raise ValueError('Choose raw or master candidates.')
    if type(query) is not str or len(query)>500:raise ValueError('Candidate search must be short text.')
    if type(limit) is not int or not 1<=limit<=24:raise ValueError('Choose a candidate page size from1 to24.')
    rows=catalog.get('files',[])
    revision=_hash(rows)
    cursor=request.get('cursor');offset=0
    query_key=_hash([scope,role,kind,query,limit])
    if cursor is not None:
        if type(cursor) is not str:raise ValueError('Invalid candidate cursor.')
        parts=cursor.split(':')
        if len(parts)!=3 or parts[:2]!=[revision,query_key] or not parts[2].isdecimal():
            raise ValueError('Candidate catalog/search changed. Refresh the candidate list; selection was not applied.')
        offset=int(parts[2])
    observed_roles={role,'dark'} if role=='darkflat' else {role}
    bypath={}
    for row in rows:
        if row.get('role') not in observed_roles:continue
        if row.get('metadata_evidence',{}).get('role',{}).get('origin')!='header':continue
        path=row.get('path');fid=row.get('id')
        if type(path) is not str or type(fid) is not str:continue
        bypath.setdefault(path,[]).append(row)
    groups={}
    for path,aliases in sorted(bypath.items()):
        aliases=sorted(aliases,key=lambda r:r['id']);row=aliases[0]
        hint='master' if row.get('stage') in {'integrated','master'} or 'master' in str(row.get('name','')).casefold() else 'raw'
        if kind is not None and hint!=kind:continue
        # Directory is a cached lexical grouping, never filesystem resolution.
        folder=row.get('folder') or path.rsplit('/',1)[0]
        key={'folder':folder,'kind':hint,'role':row.get('role'),
             'facts':{f:row.get(f) for f in sorted(FIELDS)},
             'evidence':{f:row.get('metadata_evidence',{}).get(f) for f in sorted(FIELDS)},
             'state':row.get('signal_linearity'),'units':row.get('calibration_unit_evidence'),
             'convention':row.get('calibration_convention')}
        if hint=='master':key['master_path']=path
        group=groups.setdefault(_hash(key),{'key':key,'rows':[],'aliases':[]})
        group['rows'].append(row);group['aliases'].extend({'id':r['id'],'path':path} for r in aliases[1:])
    candidates=[]
    for ident,group in groups.items():
        members=sorted(group['rows'],key=lambda r:(r['path'],r['id']))
        row=members[0];key=group['key'];ids=[r['id'] for r in members]
        if query.casefold() not in (' '.join(str(r.get(k,'')) for r in members for k in ['path','name','camera','filter'])).casefold():continue
        convention=row.get('calibration_convention')
        summary={k:deepcopy(row.get(k)) for k in ['camera','bin_x','bin_y','width','height','filter','gain','offset','read_mode','temperature','exposure','signal_linearity']}
        summary['folder']=key['folder'];summary['name']=row.get('name') if key['kind']=='master' else str(key['folder']).rsplit('/',1)[-1]
        oversized=len(ids)>MAX_MEMBERS
        candidates.append({'id':ident,'membership_hash':_hash(ids),'frame_ids':ids if not oversized else [],
            'count':len(ids),'kind':key['kind'],'convention':convention,
            'convention_evidence':'cached_primary_header' if convention else 'unknown',
            'observed_roles':sorted({r['role'] for r in members}),'summary':summary,
            'catalog_category':'not_inspected','selectable':not oversized,
            'reasons':['Cached imported metadata only. Inspect the complete selected plan before deciding.'],
            'unknowns':[f for f in sorted(FIELDS) if row.get(f) in (None,'')],
            'selection_warnings':(['This family exceeds the1000-member calibration-role limit. Choose an explicit subset through Choose files; this list is not a truncated selectable family.'] if oversized else [])+
                ['Raw/master is a catalog hint; known preparation must be checked. Equal missing values do not prove physical homogeneity.'],
            'aliases':group['aliases']})
    candidates.sort(key=lambda c:(str(c['summary'].get('name','')).casefold(),str(c['summary']['folder']),c['id']))
    if offset>len(candidates):raise ValueError('Candidate cursor exceeds the current list.')
    next_offset=offset+limit
    return {'submitted_recipe_hash':recipe_hash(recipe),'submitted_revision':recipe['revision'],'normalized_recipe':recipe,
        'catalog_revision':revision,'scope':scope,'role':role,'evidence_level':'catalog_only',
        'candidates':candidates[offset:next_offset],'total_candidates':len(candidates),
        'next_cursor':f'{revision}:{query_key}:{next_offset}' if next_offset<len(candidates) else None,
        'warnings':['Only imported rows with the observed role are listed. Unknown roles remain available through Choose files. No disk search or scientific inspection was performed.']}


def selection_recipe(recipe,selection,catalog):
    """Reconstruct just one role replacement; no metadata or numeric changes."""
    _strict_keys(selection,{'scope','role','kind','convention','frame_ids'},'Selection')
    original=normalize_recipe(recipe);scope=selection.get('scope');role=selection.get('role')
    _scope(original,scope,role)
    kind=selection.get('kind');convention=selection.get('convention');ids=selection.get('frame_ids')
    if kind not in {'raw','master'}:raise ValueError('Choose raw frames or a supplied master.')
    if type(ids) is not list or len(ids)>MAX_MEMBERS or any(type(i) is not str for i in ids) or len(set(ids))!=len(ids):
        raise ValueError('Select up to1000 unique complete calibration member IDs.')
    known={r.get('id') for r in catalog.get('files',[])}
    if not set(ids)<=known:raise ValueError('A selected source is no longer in the imported catalog; no replacement was applied.')
    if kind=='master' and len(ids)>1:raise ValueError('Choose one supplied master; multiple masters are not averaged automatically.')
    valid={None} if role=='bias' else {'raw_includes_bias','bias_subtracted'} if role in {'dark','darkflat'} else {'raw_needs_correction' if kind=='raw' else 'calibrated_normalized'}
    if not ids:valid=valid|{None}  # Omission selects no input/equation to declare.
    if convention not in valid:raise ValueError('Choose the explicit preparation convention for this role/kind.')
    prospective=deepcopy(original);prospective.pop('calibration_policy',None)
    cal=next((c for c in prospective['calibration'] if c['scope']==scope),None)
    if cal is None:cal={'scope':scope,'overrides':[]};prospective['calibration'].append(cal)
    cal[role]={'kind':kind,'convention':convention,'frame_ids':deepcopy(ids)}
    return normalize_recipe(prospective)


def propose_candidate(request,catalog,allowed_roots):
    from calibration_review import review_calibration
    from planner import _intent_diff
    _strict_keys(request,{'recipe','selection','report_hash','policy_mode','accepted_difference_ids'},'Candidate proposal')
    original=normalize_recipe(request.get('recipe',{}))
    prospective=selection_recipe(original,request.get('selection'),catalog)
    review=review_calibration(prospective,catalog,allowed_roots)
    if request.get('report_hash')!=review['report']['report_hash']:
        raise ValueError('Selected calibration facts changed. Inspect this selection again; nothing was applied.')
    mode=request.get('policy_mode');accepted=request.get('accepted_difference_ids')
    if mode not in {'strict','diagnostic'}:raise ValueError('Choose an explicit strict or diagnostic selection proposal.')
    if type(accepted) is not list:raise ValueError('Provide the exact selected difference IDs, or an empty strict list.')
    decision={'warnings':[]}
    if mode=='strict':
        if accepted:raise ValueError('Strict selection cannot contain mismatch permissions.')
    else:
        prospective['calibration_policy']={'mode':'diagnostic','version':'mono-v1','accepted_difference_ids':deepcopy(accepted)}
        prospective=normalize_recipe(prospective)
        decision=evaluate_acceptance(review['report'],prospective['calibration_policy'])
        if decision['errors']:raise RecipeError(decision['errors'])
    # A strict proposal can select files despite prerequisites, but may never
    # quietly retain missing/unreadable sources as an actionable choice.
    selected=set(request['selection']['frame_ids'])
    refreshed={r.get('id') for r in review['refreshed_records']}
    if not selected<=refreshed:raise ValueError('A selected source could not be inspected; selection was not applied.')
    prospective['revision']=original['revision']+1;prospective=normalize_recipe(prospective)
    # Canonical current conditions use the actual proposed policy, rather than
    # inspection's deliberately unapproved diagnostic policy.
    from domain import prepare_recipe
    checked=prepare_recipe(prospective,catalog,allowed_roots)
    for fid,binding in review['report'].get('source_bindings',{}).items():
        if checked['source_identity'].get(fid)!=binding:
            raise ValueError('Source evidence changed while preparing the selection. Inspect again; nothing was applied.')
    if mode=='diagnostic' and checked['calibration_review']['report_hash']!=review['report']['report_hash']:
        raise ValueError('Calibration report changed while preparing the selection. Inspect again.')
    conditions=deepcopy(checked['errors'])
    return {'submitted_recipe_hash':recipe_hash(original),'submitted_revision':original['revision'],
        'proposal_hash':recipe_hash(prospective),'proposal':prospective,'diff':_intent_diff(original,prospective),
        'decisions':['Replace only the selected calibration role. Other roles, parameters and source metadata are preserved.',
                     'Strict removes old diagnostic permissions; diagnostic grants only the complete freshly reviewed set.',
                     'Apply is reversible. Validate again before processing; this proposal does not start a job.'],
        'warnings':[w['message'] for w in decision['warnings']],
        'excluded':deepcopy(prospective['selection_policy']['excluded']),
        'refreshed_records':review['refreshed_records'],'calibration_report':review['report'],
        'current_validation_conditions':conditions,
        'selection_status':'selection_only_blocked' if conditions else 'review_required'}
