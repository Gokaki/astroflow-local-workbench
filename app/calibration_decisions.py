"""Pure, exact-pair diagnostic calibration decisions; no files/native imports.

This module describes permissions, never executes or transforms calibration.
Caller still owns fresh-header/full-content auditing, source role/state/unit
validation, scoped unknown reasons and permanent publication qualifications.
"""
from copy import deepcopy
import hashlib
from itertools import combinations
import json
import math
import re

from calibration_edges import bias_correction_edges,convention_conflict

POLICY_VERSION = 'mono-v1'
MATCHER_POLICY = 'metadata21-CALOPT1-CALDEP1-v1'
FIELDS = frozenset(('width','height','camera','bin_x','bin_y','gain','offset',
    'read_mode','roi_x','roi_y','planes','bayer','cfa_x','cfa_y','temperature',
    'exposure','filter','telescope','focal','pixel_size','rotation'))
STRUCTURAL = frozenset(('width','height','planes','bayer','cfa_x','cfa_y'))
NUMERIC = FIELDS - {'camera','read_mode','bayer','filter','telescope'}
ROLES = ('bias','dark','flat','darkflat')
# Explicit representation bounds, not scientific thresholds. Never sample or
# silently omit later members when either bound is exceeded.
MAX_PAIRS = 100_000
MAX_FACTS = 250_000
MAX_DIFFERENCES = 10_000  # Same bound as public accepted_difference_ids.
INFERRED_FILTER = 'filter is inferred rather than header-confirmed'

CONSEQUENCES = {
    'camera':'Different detector/electronics may add unrelated pattern; equal dimensions do not prove corresponding photosites.',
    'bin_x':'Different horizontal binning changes photosite footprints; no resampling is requested.',
    'bin_y':'Different vertical binning changes photosite footprints; no resampling is requested.',
    'gain':'Different gain settings may change electronic level/response and flat zero correction; no gain-ratio scaling is requested.',
    'offset':'Different pedestal settings may leave additive residuals and spatial flat errors; no setting-to-ADU conversion is requested.',
    'read_mode':'Different read modes may change conversion, read noise and patterns; no mode conversion is requested.',
    'roi_x':'Different horizontal detector origins may refer to different photosites; no shift is requested.',
    'roi_y':'Different vertical detector origins may refer to different photosites; no shift is requested.',
    'temperature':'Thermal signal/pattern may under- or over-subtract; no temperature scaling is requested.',
    'exposure':'Dark signal may correspond to a different integration time; subtraction remains unscaled.',
    'filter':'Spectral illumination/dust/vignetting response may differ; no filter-response equivalence is established.',
    'telescope':'Different optical trains may have different illumination and dust patterns; no optical remapping is requested.',
    'focal':'Different focal configurations may have different illumination; no geometric or exposure correction is requested.',
    'pixel_size':'Different sampling metadata may indicate a different detector/bin convention; no sampling conversion is requested.',
    'rotation':'Different physical optical orientations may change dust/vignetting; no rotation is requested.',
}


def _issue(code, message, field='calibration_policy'):
    return {'code':code,'field':field,'message':message}


def _typed(value, depth=0):
    """Finite, explicitly typed JSON identity; true cannot equal numeric one."""
    if depth > 32:raise ValueError('Calibration decision JSON nesting exceeds32 levels')
    if value is None:return ['null']
    if type(value) is bool:return ['boolean',value]
    if type(value) is int:return ['integer',str(value)]
    if type(value) is float:
        if not math.isfinite(value):raise ValueError('Calibration decision facts must be finite')
        return ['number',value.hex()]
    if type(value) is str:return ['string',value]
    if type(value) is list:return ['array',[_typed(v,depth+1) for v in value]]
    if type(value) is dict:
        if any(type(k) is not str for k in value):raise ValueError('Calibration decision object keys must be strings')
        return ['object',[[k,_typed(value[k],depth+1)] for k in sorted(value)]]
    raise ValueError('Calibration decision facts must use JSON scalar/list/object types')


def _hash(value):
    return hashlib.sha256(json.dumps(_typed(value),ensure_ascii=False,
        separators=(',',':'),allow_nan=False).encode()).hexdigest()


def calibration_route(recipe):
    """One route builder for public v2 and legacy adapters; excludes approval.

    Root may provide the equivalent explicit dict to build_report. All supplied
    route keys are bound; recipe identity/revision is deliberately not included.
    """
    return {
        'workflow':recipe.get('workflow'),
        'acquisition_mode':recipe.get('acquisition_mode'),
        'composition_mode':recipe.get('composition',{}).get('mode'),
        'calibration_backend':'siril',
        'registration_backend':recipe.get('registration',{}).get('backend'),
        'integration_backend':recipe.get('integration',{}).get('backend'),
        'calibration_options':{
            'calibration':deepcopy(recipe.get('calibration',[])),
            'integration':deepcopy(recipe.get('integration',{})),
            'groups':deepcopy(recipe.get('groups',[])),
            'selection_policy':deepcopy(recipe.get('selection_policy',{})),
            'dark_optimization':False,'implicit_exposure_scaling':False,
        },
    }


def _fact(row, field):
    return {
        'original_value':deepcopy(row.get('original_parsed_values',{}).get(field,row.get(field))),
        'effective_value':deepcopy(row.get(field)),
        'metadata':deepcopy(row.get('metadata_evidence',{}).get(field,{})),
        'declaration':deepcopy(row.get('declared_metadata',{}).get(field)),
    }


def _mode(channel, role):
    convention=channel.get(role,{}).get('convention')
    expected={'raw_includes_bias':'contains_bias','bias_subtracted':'bias_subtracted'}.get(convention)
    actual=channel.get(role+'_mode',expected)
    return actual,expected


def _field(text, missing=False):
    if missing and text==INFERRED_FILTER:return 'filter'
    field=text if missing else text.split(':',1)[0]
    if field not in FIELDS:raise ValueError('Unexpected metadata_match field: '+str(text))
    return field


def _seal(report):
    report['report_hash']=_hash({k:v for k,v in report.items() if k!='report_hash'})
    return report


def build_report(channels, records, source_bindings, *, route, matcher):
    """Return a deterministic exact-membership report from fresh in-memory data.

    records is keyed by canonical resolved path. source_bindings is keyed by
    requested frame ID, with each binding containing that same path. No path
    resolution/file reads are performed here. Unrepresented data fails closed.
    """
    report={'policy_version':POLICY_VERSION,'route':deepcopy(route),'context_hash':None,
        'pairs':[],'differences':[],'unknowns':[],'blockers':[],
        'coverage':{'complete':False,'pair_count':0,'maximum_pairs':MAX_PAIRS,
                    'maximum_facts':MAX_FACTS,'maximum_accepted_differences':MAX_DIFFERENCES}}
    try:
        if not isinstance(channels,list) or not isinstance(records,dict) or not isinstance(source_bindings,dict) or not isinstance(route,dict):
            raise ValueError('Channels/records/source_bindings/route have invalid shapes')
        _typed([channels,records,source_bindings,route])
        required={'workflow','acquisition_mode','composition_mode','calibration_backend',
                  'registration_backend','integration_backend','calibration_options'}
        if not required.issubset(route):raise ValueError('Calibration route is missing explicit backend/options fields')
        if (route['workflow']!='linear' or route['acquisition_mode'] not in {'mono_filters','supplied_channels'}
                or any(route[k]!='siril' for k in ['calibration_backend','registration_backend','integration_backend'])):
            report['blockers'].append(_issue('approximate_calibration_route',
                'Diagnostic mono-v1 requires raw linear mono science with Siril preprocessing/registration/integration; mono_filters and supplied_channels retain their declared meanings.'))
        if not isinstance(route['calibration_options'],dict):raise ValueError('Calibration numerical options must be an object')
        if any(route['calibration_options'].get(k) not in (None,False) for k in ['dark_optimization','implicit_exposure_scaling']):
            report['blockers'].append(_issue('approximate_calibration_transform','mono-v1 permissions do not request dark optimization or implicit exposure scaling.'))
        aliases={}
        for fid,binding in source_bindings.items():
            if not isinstance(binding,dict) or type(binding.get('path')) is not str:raise ValueError('Every source binding needs a canonical path')
            if not binding['path'].startswith('/') or not fid:raise ValueError('Every source binding needs an absolute canonical path and nonempty requested ID')
            for key in ['bytes','mtime_ns']:
                if key in binding and (type(binding[key]) is not int or binding[key]<0):raise ValueError('Source binding '+key+' must be a nonnegative integer, never boolean or float')
            if binding.get('expected_sha256') is not None and (type(binding['expected_sha256']) is not str or re.fullmatch('[0-9a-f]{64}',binding['expected_sha256']) is None):raise ValueError('Expected scientific source SHA256 must be64 lowercase hex characters')
            aliases.setdefault(binding['path'],[]).append(fid)
        used=set();specs=[];builds=[];families=[];names=set()
        def add(channel,target_role,cal_role,target,cal,match_role,operation,actual,kind='dependency'):
            if len(specs)>=MAX_PAIRS:raise OverflowError('Exact calibration pair report exceeds '+str(MAX_PAIRS)+' pairs; split the selected acquisition families; no later pairs were waived.')
            specs.append({'channel':channel,'target_role':target_role,'calibration_role':cal_role,
                'target_path':target,'calibration_path':cal,'match_role':match_role,
                'operation':operation,'actual_operation':actual,'pair_kind':kind})
        for c in channels:
            name=c.get('name');lights=c.get('lights')
            if type(name) is not str or name in names or not isinstance(lights,list) or not lights:raise ValueError('Each channel needs a unique name and active lights')
            names.add(name)
            if c.get('input_stage')!='raw' or c.get('input_state',{}).get('processing_stage')!='raw' or c.get('input_state',{}).get('signal_linearity')!='linear' or c.get('input_state',{}).get('channel_layout')!='mono':
                report['blockers'].append(_issue('approximate_calibration_state',name+': mono-v1 calibrates only declared raw linear single-plane science.'))
            selections={r:c.get(r,{}) for r in ROLES}
            for r,s in selections.items():
                if not isinstance(s,dict) or not isinstance(s.get('files',[]),list):raise ValueError('Invalid '+r+' selection')
                paths=s.get('files',[])
                for path in paths:
                    if path in records:
                        conflict=convention_conflict(records[path],r,s)
                        if conflict:report['blockers'].append(_issue('known_calibration_convention',conflict))
                if s.get('kind','master') not in {'master','raw'}:raise ValueError('Unknown '+r+' build kind')
                if paths and s.get('kind','master')=='master' and len(paths)!=1:raise ValueError('Select exactly one supplied '+r+' master')
                if r in {'dark','darkflat'} and paths:
                    actual,expected=_mode(c,r)
                    if expected is None or actual!=expected:report['blockers'].append(_issue('calibration_convention',name+': '+r+' needs one consistent explicit contains-bias/bias-subtracted convention.'))
                    if actual=='bias_subtracted' and not selections['bias'].get('files'):report['blockers'].append(_issue('calibration_convention',name+': bias-subtracted '+r+' requires a separate bias.'))
                if r=='flat' and paths and s.get('kind','master')=='master' and s.get('convention')!='calibrated_normalized':report['blockers'].append(_issue('calibration_convention',name+': supplied master-flat convention must be calibrated_normalized.'))
                builds.append({'channel':name,'role':r,**deepcopy(s)})
                families.append((name,r,paths,s.get('kind','master')))
                used.update(paths)
            used.update(lights);families.append((name,'light',lights,'raw'))
            B=selections['bias'].get('files',[]);D=selections['dark'].get('files',[])
            F=selections['flat'].get('files',[]);DF=selections['darkflat'].get('files',[])
            rawflat=selections['flat'].get('kind','master')=='raw'
            if DF and (not F or not rawflat):report['blockers'].append(_issue('unused_darkflat',name+': dark-flat requires selected raw flats.'))
            if F and rawflat and not(B or DF):report['blockers'].append(_issue('flat_calibration_required',name+': raw flats require bias or dark-flat.'))
            for light in lights:
                for role,paths in [('bias',B),('dark',D),('flat',F)]:
                    actual=not(role=='bias' and D and _mode(c,'dark')[0]=='contains_bias')
                    op={'bias':'bias_subtract','dark':'unscaled_dark_subtract','flat':'flat_divide'}[role] if actual else 'compatibility_screen'
                    for cal in paths:add(name,'light',role,light,cal,role,op,actual)
            if rawflat:
                for flat in F:
                    for df in DF:add(name,'flat','darkflat',flat,df,'dark','unscaled_dark_subtract',True)
            for target_role,target,bias in bias_correction_edges(c):
                add(name,target_role,'bias',target,bias,'bias','bias_subtract',True)
        # Exact every-pair family checks (no first-member/transitivity assumption).
        for name,role,paths,kind in families:
            if len(paths)!=len(set(paths)):report['blockers'].append(_issue('duplicate_calibration_source',name+': duplicate canonical path in '+role+' family.'))
            for a,b in combinations(paths,2):
                add(name,role,role,a,b,'dark','compatibility_screen',False,'family')
                if role in {'flat','light'}:
                    add(name,role,role,a,b,'flat','compatibility_screen',False,'family')
        if any(type(p) is not str for p in used):raise ValueError('Every active source path must be a string')
        for path in sorted(used):
            if path not in records or not aliases.get(path):raise ValueError('Missing fresh record/source binding for '+path)
            row=records[path]
            if row.get('path')!=path or type(row.get('id')) is not str:raise ValueError('Record must retain its canonical path and ID')
            if row.get('planes')!=1 or type(row.get('planes')) is bool or row.get('bayer'):
                report['blockers'].append(_issue('approximate_calibration_layout',path+': mono-v1 requires known single-plane non-CFA pixels.'))
            for key in ['width','height']:
                if type(row.get(key)) not in {int,float} or row[key]<=0 or int(row[key])!=row[key]:report['blockers'].append(_issue('calibration_geometry',path+': actual '+key+' must be a known positive integer.'))
            if row.get('processing_family')=='rendered_rgb' or row.get('signal_linearity')=='nonlinear':report['blockers'].append(_issue('calibration_state',path+': rendered/nonlinear input is outside linear calibration.'))
            uses=[role for _,role,paths,_ in families if path in paths]
            origin=row.get('metadata_evidence',{}).get('role',{}).get('origin')
            if origin=='header':
                for role in uses:
                    allowed={'dark','darkflat'} if role=='darkflat' else {role}
                    if row.get('role') not in allowed:report['blockers'].append(_issue('calibration_role',path+': header-confirmed '+str(row.get('role'))+' cannot be used as '+role+'.'))
            if 'light' in uses and row.get('stack_count') not in (None,'',0,1):report['blockers'].append(_issue('calibration_state',path+': a recorded integrated science master cannot be calibrated as a raw exposure.'))
            if row.get('calibration_unit_status') in {'unknown','invalid','ambiguous'}:
                evidence=deepcopy(row.get('calibration_unit_evidence',{}))
                reason=evidence.get('reason') if isinstance(evidence,dict) else None
                blocker=_issue('calibration_units',path+': '+(reason if isinstance(reason,str) and reason.strip() else 'Calibration numerical domain has not been defined.'))
                blocker.update(source_path=path,evidence=evidence)
                report['blockers'].append(blocker)
            for field in FIELDS:
                v=row.get(field)
                if v is None or v=='':continue
                if type(v) is bool or type(v) not in {str,int,float}:raise ValueError('Malformed '+field+' metadata in '+path)
                if field in NUMERIC:
                    try:valid=math.isfinite(float(v))
                    except (ValueError,OverflowError):valid=False
                    if not valid:raise ValueError('Non-numeric/nonfinite '+field+' metadata in '+path)
                old=row.get('original_parsed_values',{}).get(field)
                if old is not None and old!='' and _typed(old)!=_typed(v):report['blockers'].append(_issue('known_metadata_conflict',path+': a declaration cannot replace known '+field+'.'))
        sources={p:{'record':deepcopy(records[p]),'requested_ids':sorted(aliases[p]),
                    'bindings':{fid:deepcopy(source_bindings[fid]) for fid in sorted(aliases[p])}} for p in sorted(used)}
        # Ordered build/selection lists bind actual normalisation/member order.
        context={'policy_version':POLICY_VERSION,'matcher_policy':MATCHER_POLICY,
            'route':deepcopy(route),'channels':deepcopy(channels),'sources':sources,
            'builds':builds,'pair_graph':sorted(specs,key=_hash)}
        report['context_hash']=_hash(context)
        report['channel_states']=[{k:deepcopy(c[k]) for k in ['name','lights','input_stage','input_state','state_provenance','dark_mode','darkflat_mode'] if k in c} for c in channels]
        report['source_bindings']={fid:deepcopy(source_bindings[fid]) for p in sorted(used) for fid in sorted(aliases[p])}
        report['sources']=sources;report['builds']=builds
        grouped={};unknowns={};facts=0
        for spec in sorted(specs,key=_hash):
            pair=deepcopy(spec);a,b=records[pair['target_path']],records[pair['calibration_path']]
            pair.update(target_ids=sorted(aliases[pair['target_path']]),calibration_ids=sorted(aliases[pair['calibration_path']]),
                target_canonical_id=a['id'],calibration_canonical_id=b['id'])
            pair['id']=_hash({'context_hash':report['context_hash'],'pair':pair})
            report['pairs'].append(pair)
            bad,missing=matcher(a,b,pair['match_role'])
            if not isinstance(bad,list) or not isinstance(missing,list) or any(type(x) is not str for x in bad+missing):raise ValueError('metadata_match must return two lists of field descriptions')
            # A declaration can supply a comparison value under existing core
            # rules, but cannot turn an unobserved original into measured fact.
            fields=FIELDS-{'temperature','exposure','filter','telescope','focal','pixel_size','rotation','bayer','cfa_x','cfa_y'}
            if pair['match_role'] in {'dark','darkflat'}:fields=fields|{'temperature','exposure'}
            if pair['match_role']=='flat':fields=fields|{'filter','telescope','focal','pixel_size','rotation'}
            if a.get('bayer') or b.get('bayer'):fields=fields|{'bayer','cfa_x','cfa_y'}
            declared_unknown={field for field in fields if any(field in row.get('declared_metadata',{})
                and row.get('original_parsed_values',{}).get(field) in (None,'') for row in (a,b))}
            missing=list(dict.fromkeys(missing+sorted(declared_unknown)))
            for text in bad+missing:
                facts+=1
                if facts>MAX_FACTS:raise OverflowError('Exact calibration facts exceed '+str(MAX_FACTS)+'; split selected acquisition families; no later difference was waived.')
            for text in bad:
                field=_field(text);family=pair['pair_kind']=='family'
                permitted=field not in STRUCTURAL and not family
                consequence=CONSEQUENCES.get(field,'Current mono layout/shape does not support this elementwise calibration pair.')
                if not pair['actual_operation'] and not family:consequence='This selected bias is not subtracted from LIGHT in the contains-bias-dark branch; this is only the existing compatibility screen. '+consequence
                payload={'channel':pair['channel'],'field':field,'target_value':a.get(field),'calibration_value':b.get(field),
                    'target_evidence':_fact(a,field),'calibration_evidence':_fact(b,field),
                    'operation':pair['operation'],'actual_operation':pair['actual_operation'],
                    'target_role':pair['target_role'],'calibration_role':pair['calibration_role'],
                    'match_role':pair['match_role'],'pair_kind':pair['pair_kind'],'permitted':permitted,
                    'recommendation':'Select a homogeneous acquisition family; this difference cannot be waived.' if family else
                        'Select matching geometry/layout; no implicit conversion is available.' if field in STRUCTURAL else
                        'Prefer a documented matching calibration or omit this correction; explicitly accept only for a qualified diagnostic.',
                    'consequence':consequence,'transformation':'none'}
                key=_hash(payload);grouped.setdefault(key,{**payload,'pairs':[]})['pairs'].append(pair['id'])
            for text in missing:
                field=_field(text,True)
                condition=text+' (original unknown; effective value is a declaration)' if field in declared_unknown else text
                payload={'channel':pair['channel'],'field':field,'condition':condition,
                    'target_value':a.get(field),'calibration_value':b.get(field),
                    'target_evidence':_fact(a,field),'calibration_evidence':_fact(b,field),
                    'operation':pair['operation'],'actual_operation':pair['actual_operation'],
                    'target_role':pair['target_role'],'calibration_role':pair['calibration_role'],
                    'match_role':pair['match_role'],'pair_kind':pair['pair_kind'],
                    'reason':'Unknown/inferred metadata remains subject to the exact scoped evidence/reason checks; it is not a known-difference permission.'}
                key=_hash(payload);unknowns.setdefault(key,{**payload,'pairs':[]})['pairs'].append(pair['id'])
        for groups,destination in [(grouped,'differences'),(unknowns,'unknowns')]:
            for item in groups.values():
                item['pairs']=sorted(item['pairs']);item['id']=_hash({'context_hash':report['context_hash'],'fact':item})
                report[destination].append(item)
            report[destination].sort(key=lambda x:x['id'])
        for d in report['differences']:
            if not d['permitted']:report['blockers'].append(_issue('calibration_family' if d['pair_kind']=='family' else 'calibration_structure',
                d['channel']+': '+d['field']+' differs in an unwaivable '+d['pair_kind']+' comparison.'))
        required=sum(d['permitted'] for d in report['differences'])
        report['coverage']['required_difference_count']=required
        if required>MAX_DIFFERENCES:
            raise OverflowError('The exact report requires '+str(required)+' distinct approvals, but the public policy supports at most '+str(MAX_DIFFERENCES)+'. Split the selected homogeneous families; no differences or pairs were silently truncated.')
        report['coverage'].update(complete=True,pair_count=len(specs),fact_count=facts)
    except (ValueError,TypeError,KeyError,OverflowError) as exc:
        # An incomplete graph produces no usable permissions. Retained explicit
        # bound/error distinguishes unsupported capacity from successful review.
        report['pairs']=[];report['differences']=[];report['unknowns']=[]
        report['coverage']['complete']=False
        report['blockers'].append(_issue('calibration_report_capacity' if isinstance(exc,OverflowError) else 'calibration_report_invalid',str(exc)))
        # Invalid input may contain NaN; do not echo unsafe payload as JSON.
        try:_typed(report)
        except ValueError:report['route']={};report['source_bindings']={};report['sources']={};report['builds']=[]
    report['blockers']=list({(x['code'],x['field'],x['message']):x for x in report['blockers']}.values())
    return _seal(report)


def evaluate_acceptance(report, policy):
    """Validate exact current known-difference consent; return structured issues."""
    result={'errors':[],'warnings':[],'accepted_ids':[]}
    try:
        if not isinstance(report,dict) or report.get('policy_version')!=POLICY_VERSION or report.get('report_hash')!=_hash({k:v for k,v in report.items() if k!='report_hash'}):raise ValueError('Calibration report seal/version is invalid')
        if not report.get('coverage',{}).get('complete'):raise ValueError('Calibration report has incomplete pair coverage')
        if policy is None:policy={'mode':'strict','version':POLICY_VERSION,'accepted_difference_ids':[]}
        if not isinstance(policy,dict) or set(policy)!={'mode','version','accepted_difference_ids'}:raise ValueError('Calibration policy requires exactly mode/version/accepted_difference_ids')
        if policy['mode'] not in {'strict','diagnostic'} or policy['version']!=POLICY_VERSION:raise ValueError('Unsupported calibration policy mode/version')
        accepted=policy['accepted_difference_ids']
        if not isinstance(accepted,list) or any(type(x) is not str or re.fullmatch('[0-9a-f]{64}',x) is None for x in accepted) or len(set(accepted))!=len(accepted):raise ValueError('Difference IDs must be unique lowercase SHA256 strings')
        if policy['mode']=='strict' and accepted:raise ValueError('Strict calibration grants no mismatch permissions')
        by_id={x['id']:x for x in report['differences']}
        if any(x not in by_id or by_id[x]['permitted'] is not True for x in accepted):raise ValueError('Accepted difference is stale, absent or not permitted')
        result['errors'].extend(deepcopy(report['blockers']))
        required={x['id'] for x in report['differences'] if x['permitted']}
        if policy['mode']=='strict':
            if required:result['errors'].append(_issue('calibration_mismatch','Strict calibration does not permit the reported known differences.'))
        elif set(accepted)!=required:
            result['errors'].append(_issue('calibration_acceptance_missing','Review and accept every currently permitted known difference; selecting diagnostic mode alone grants no permission.'))
        if not result['errors']:
            result['accepted_ids']=sorted(accepted)
            for did in result['accepted_ids']:
                d=by_id[did];result['warnings'].append(_issue('approximate_calibration',
                    d['channel']+' · Approximate calibration diagnostic: '+d['field']+' '+json.dumps(d['target_value'],ensure_ascii=False)+' vs '+json.dumps(d['calibration_value'],ensure_ascii=False)+'; '+d['operation']+'; '+str(len(d['pairs']))+' exact pairs; '+d['consequence']+' Transformation: none. Difference '+did))
    except (ValueError,TypeError,KeyError) as exc:result['errors'].append(_issue('calibration_acceptance_invalid',str(exc)))
    return result


def accepted_pair_fields(report, accepted_ids):
    """Return set[(channel,target_path,cal_path,match_role,field)] only if valid.

    Never return partial waivers when another accepted/required item is invalid.
    Caller may suppress only matching mismatch entries, never unknown/family
    checks or downstream scientific qualifications.
    """
    verdict=evaluate_acceptance(report,{'mode':'diagnostic','version':POLICY_VERSION,
        'accepted_difference_ids':accepted_ids})
    if verdict['errors']:raise ValueError('; '.join(x['message'] for x in verdict['errors']))
    pairs={x['id']:x for x in report['pairs']};out=set()
    for d in report['differences']:
        if d['id'] not in verdict['accepted_ids']:continue
        for pid in d['pairs']:
            p=pairs[pid]
            if p['pair_kind']!='dependency':raise ValueError('Family checks can never be waived')
            out.add((p['channel'],p['target_path'],p['calibration_path'],p['match_role'],d['field']))
    return out
