"""Pure-data post-stack quality contracts. No filesystem, native or agent calls.

Adapters authenticate membership, acquisition identity and measurements. This
module validates their typed evidence, not its truth. Equal hashes never create
acquisition identity. Durations/counts use exact decimal strings on the wire.
"""
import copy
import math
import re
import json
from fractions import Fraction
from decimal import Decimal

SCHEMA_VERSION=1
MAX_MEMBERS=100000
MAX_SAFE_INTEGER=2**53-1
STATUSES={'measured','qualified','unavailable','failed'}
TIME_BASES={'member_header','historical_receipt','header_declared','unknown'}
MEMBER_STATES={'used','requested','rejected','excluded','failed'}
DOMAINS={'full_image','roi','accepted_background_centers','stellar_sample','cfa_subgrid','unknown'}
SHA=re.compile(r'[0-9a-f]{64}')
DECIMAL=re.compile(r'(?:0|[1-9][0-9]*)(?:\.[0-9]+)?')

class QualityContractError(ValueError):
    pass

def _text(value,name,limit=4096):
    if not isinstance(value,str) or not value.strip() or len(value)>limit:
        raise QualityContractError(name+' must be a nonempty bounded string')
    return value

def _strings(value,name,required=False):
    if not isinstance(value,list) or len(value)>1000:raise QualityContractError(name+' must be a bounded string list')
    result=[_text(x,name) for x in value]
    if required and not result:raise QualityContractError(name+' requires evidence')
    return result

def _finite(value,name):
    if type(value) not in (int,float) or (type(value) is int and abs(value)>MAX_SAFE_INTEGER) or not math.isfinite(value):
        raise QualityContractError(name+' must be a finite JSON-safe number (not Boolean)')
    return value

def _integer(value,name,minimum=0):
    if type(value) is not int or value<minimum or value>MAX_SAFE_INTEGER:raise QualityContractError(name+' must be a safe integer')
    return value

def _count(value,name):
    if type(value) is int and value>=0:value=str(value)
    if not isinstance(value,str) or not re.fullmatch(r'0|[1-9][0-9]{0,127}',value):raise QualityContractError(name+' must be a nonnegative integer or exact decimal integer string')
    return value

def _time(value,name):
    if value is None:return None
    if type(value) in (int,float):
        if type(value) is float and not math.isfinite(value):raise QualityContractError(name+' must be finite')
        value=format(Decimal(str(value)),'f')
    if not isinstance(value,str) or len(value)>128 or not DECIMAL.fullmatch(value):raise QualityContractError(name+' must be a plain positive decimal seconds value')
    v=Fraction(value)
    if v<=0:raise QualityContractError(name+' must be positive; unknown is null, not zero')
    return v

def _decimal(value):
    # Denominators originate only from decimal strings, hence divide 10**k.
    n,d=value.numerator,value.denominator;twos=fives=0
    while d%2==0:d//=2;twos+=1
    while d%5==0:d//=5;fives+=1
    if d!=1:raise QualityContractError('Non-decimal duration')
    k=max(twos,fives);n*=2**(k-twos)*5**(k-fives)
    if not k:return str(n)
    s=str(n).rjust(k+1,'0');return (s[:-k]+'.'+s[-k:]).rstrip('0').rstrip('.')

def _hms(value):
    hours=int(value//3600);rest=value-hours*3600;minutes=int(rest//60);seconds=_decimal(rest-minutes*60)
    parts=seconds.split('.');seconds=parts[0].zfill(2)+('.'+parts[1] if len(parts)>1 else '')
    return str(hours)+':'+str(minutes).zfill(2)+':'+seconds

def _choice(value,options,name):
    if not isinstance(value,str) or value not in options:raise QualityContractError(name+' has an unsupported typed value')
    return value

def _json(value,name='payload',depth=0):
    if depth>32:raise QualityContractError(name+' nesting is too deep')
    if value is None or type(value) in (str,bool):return
    if type(value) in (int,float):_finite(value,name);return
    if isinstance(value,list):
        if len(value)>MAX_MEMBERS:raise QualityContractError(name+' list exceeds capacity')
        for v in value:_json(v,name,depth+1)
        return
    if isinstance(value,dict):
        for k,v in value.items():_text(k,name+' key',256);_json(v,name,depth+1)
        return
    raise QualityContractError(name+' is not typed finite JSON')

def build_exposure_ledger(members,*,acquisition_mode,header_declarations=None,historical_claims=None):
    """Validate an adapter's acquisition graph and calculate exact unique time.

    Leaf: {id,status,evidence,seconds,time_basis,acquisition:{id,basis,evidence},
    sha256?}. Confirmed acquisition needs basis='confirmed' and evidence. Unknown
    uses id=None,basis='unknown'. Container adds members and must omit seconds
    and acquisition. All descendants inherit unused ancestor status. Historical
    aggregates remain claims, never silently become independently verified time.
    acquisition_mode={kind:mono|osc|unknown,evidence:[...]}; osc proof required.
    """
    if not isinstance(members,list):raise QualityContractError('members must be a list')
    if not isinstance(acquisition_mode,dict):raise QualityContractError('Declare mono/osc/unknown acquisition mode')
    _choice(acquisition_mode.get('kind'),('mono','osc','unknown'),'acquisition mode')
    mode=copy.deepcopy(acquisition_mode);mode['evidence']=_strings(mode.get('evidence',[]),'acquisition_mode.evidence',mode['kind']=='osc')
    _json(mode)
    leaves=[];containers=[];seen_top=set();visited=0
    def walk(node,ancestors,active,depth):
        nonlocal visited
        visited+=1
        if visited>MAX_MEMBERS or depth>16:raise QualityContractError('Exposure graph exceeds bounded capacity/depth; no rows truncated')
        if not isinstance(node,dict):raise QualityContractError('Every member must be an object')
        ident=_text(node.get('id'),'member.id',256);state=node.get('status')
        _choice(state,MEMBER_STATES,'member status')
        evidence=_strings(node.get('evidence',[]),'member.evidence',state=='used')
        effective=state if active else 'ancestor_not_used'
        chain=ancestors+[ident]
        if ident in ancestors:raise QualityContractError('Cyclic member identity chain')
        if 'members' in node:
            if 'seconds' in node or 'acquisition' in node:raise QualityContractError('Nested container cannot also declare an aggregate acquisition/time')
            children=node['members']
            if not isinstance(children,list) or not children:raise QualityContractError('Nested members must be a nonempty list')
            containers.append({'id':ident,'status':state,'effective_status':effective,'evidence':evidence,'chain':chain})
            return {'id':ident,'status':state,'evidence':evidence,'members':[walk(child,chain,active and state=='used',depth+1) for child in children]}
        basis=node.get('time_basis')
        _choice(basis,TIME_BASES,'exposure time basis')
        seconds=_time(node.get('seconds'),'member.seconds')
        if (seconds is None)!=(basis=='unknown'):raise QualityContractError('Unknown time requires null seconds and unknown basis together')
        acq=node.get('acquisition')
        if not isinstance(acq,dict):raise QualityContractError('Acquisition identity requires explicit confirmed/unknown basis')
        _choice(acq.get('basis'),('confirmed','unknown'),'acquisition basis')
        ae=_strings(acq.get('evidence',[]),'acquisition.evidence',acq['basis']=='confirmed')
        aid=acq.get('id')
        if acq['basis']=='confirmed':aid=_text(aid,'acquisition.id',256)
        elif aid is not None:raise QualityContractError('Unknown acquisition identity must be null, not an unverified ID')
        digest=node.get('sha256')
        if digest is not None and (not isinstance(digest,str) or not SHA.fullmatch(digest)):raise QualityContractError('Member SHA must be lowercase64hex or null')
        row={'id':ident,'status':state,'effective_status':effective,'chain':chain,'evidence':evidence,
            'seconds':_decimal(seconds) if seconds is not None else None,'time_basis':basis,
            'acquisition':{'id':aid,'basis':acq['basis'],'evidence':ae},'sha256':digest}
        leaves.append(row)
        return {k:copy.deepcopy(v) for k,v in row.items() if k not in ('chain','effective_status')}
    normalized=[]
    for node in members:
        if not isinstance(node,dict):raise QualityContractError('Every member must be an object')
        ident=_text(node.get('id'),'member.id',256)
        if ident in seen_top:raise QualityContractError('Duplicate top-level source IDs')
        seen_top.add(ident);normalized.append(walk(node,[],True,0))
    used=[x for x in leaves if x['effective_status']=='used'];groups={};unresolved=[];warnings=[];claims=[]
    source_ids={}
    for row in used:
        old=source_ids.get(row['id']);aid=row['acquisition']['id']
        if row['id'] in source_ids and old!=aid:raise QualityContractError('Conflicting acquisition identities for the same source ID')
        source_ids[row['id']]=aid
        aid=row['acquisition']['id']
        if aid is None:unresolved.append({'id':row['id'],'chain':row['chain'],'reason':'Acquisition identity unconfirmed; no unique-time contribution inferred'})
        else:groups.setdefault(aid,[]).append(row)
    total=Fraction(0);resolved_count=0;group_rows=[];aliases=[]
    for aid,rows in groups.items():
        vals={r['seconds'] for r in rows if r['seconds'] is not None};qualified=any(r['time_basis']=='header_declared' for r in rows)
        missing=any(r['seconds'] is None for r in rows)
        conflict=len(vals)>1
        if conflict or not vals or missing or qualified:
            reason='Conflicting duration declarations' if conflict else 'Missing alias duration' if missing or not vals else 'Aggregate header declaration is not verified acquisition duration'
            unresolved.append({'acquisition_id':aid,'ids':[r['id'] for r in rows],'reason':reason})
            seconds=None;status='conflict' if conflict else 'unresolved'
        else:
            seconds=next(iter(vals));total+=Fraction(seconds);resolved_count+=1;status='resolved'
        group_rows.append({'acquisition_id':aid,'source_ids':[r['id'] for r in rows],'chains':[r['chain'] for r in rows],
            'status':status,'seconds':seconds,'duration_declarations':sorted(vals),'time_bases':sorted(set(r['time_basis'] for r in rows))})
        if len(rows)>1:aliases.append({'acquisition_id':aid,'source_ids':[r['id'] for r in rows],'counted_once':status=='resolved'})
    by_sha={}
    for r in used:
        if r['sha256']:by_sha.setdefault(r['sha256'],[]).append(r)
    for digest,rows in by_sha.items():
        if len(rows)>1:
            ids={r['acquisition']['id'] for r in rows}
            warnings.append({'code':'equal_content_acquisition_distinct' if None not in ids and len(ids)>1 else 'equal_content_not_acquisition_proof',
                'sha256':digest,'ids':[r['id'] for r in rows],'message':'Equal content is a clue only; no hash-based acquisition merge was performed.'})
    for name,values,allowed in [('header_declarations',[] if header_declarations is None else header_declarations,{'header_declared'}),('historical_claims',[] if historical_claims is None else historical_claims,{'historical_receipt_verified'})]:
        if not isinstance(values,list) or len(values)>10000:raise QualityContractError(name+' must be a bounded list')
        for claim in values:
            if not isinstance(claim,dict):raise QualityContractError('Incorrect declaration evidence basis')
            _choice(claim.get('basis'),allowed,'claim basis')
            c=copy.deepcopy(claim);_text(c.get('id'),'claim.id',256);c['evidence']=_strings(c.get('evidence',[]),'claim.evidence',True)
            t=_time(c.get('seconds'),'claim.seconds')
            if t is None:raise QualityContractError('Declaration seconds must be known; omit absent declaration')
            c['seconds']=_decimal(t)
            if 'frame_count' in c:c['frame_count']=_count(c['frame_count'],'claim.frame_count')
            _json(c);claims.append(c)
    if claims:warnings.append({'code':'aggregate_claim_not_merged','message':'Historical/header aggregates are retained separately; overlap with leaf acquisitions is not inferred.'})
    historical=any(r['time_basis']=='historical_receipt' for r in used)
    complete=bool(used) and not unresolved
    result={'schema_version':SCHEMA_VERSION,'kind':'exposure_ledger','acquisition_mode':mode,'membership_evidence':'adapter_asserted_not_authenticated_by_pure_helper',
        'status':('historical_receipt_verified' if historical else 'actual_members_verified') if complete else 'partial' if resolved_count else 'unknown',
        'known_unique_seconds':_decimal(total),'total_seconds':_decimal(total) if complete else None,'known_unique_hms':_hms(total),
        'unique_acquisitions_resolved':resolved_count,'used_leaf_occurrences':len(used),'unused_leaf_occurrences':len(leaves)-len(used),
        'leaves':leaves,'containers':containers,'acquisitions':group_rows,'confirmed_aliases':aliases,'unresolved':unresolved,
        'aggregate_claims':claims,'warnings':warnings,'time_guarantee':'Declared retained acquisition time; not per-pixel effective depth, elapsed span or physical shutter calibration'}
    levels={'member_header':'actual_members_verified','historical_receipt':'historical_receipt_verified',
        'header_declared':'header_declared','unknown':'unknown'}
    result['evidence_levels_present']=sorted({levels[r['time_basis']] for r in used}|{c['basis'] for c in claims})
    result['adapter_input']={'members':normalized,'acquisition_mode':mode,
        'header_declarations':[copy.deepcopy(c) for c in claims if c['basis']=='header_declared'],
        'historical_claims':[copy.deepcopy(c) for c in claims if c['basis']=='historical_receipt_verified']}
    _json(result)
    return result

def _scope(value,name):
    if not isinstance(value,dict):raise QualityContractError(name+' requires a named domain')
    _choice(value.get('domain'),DOMAINS,name+' domain')
    v=copy.deepcopy(value);_text(v.get('channel'),name+'.channel',64)
    v['evidence']=_strings(v.get('evidence',[]),name+'.evidence')
    if v['domain']=='roi':
        roi=v.get('roi')
        if not isinstance(roi,list) or len(roi)!=4:raise QualityContractError('ROI is [x,y,width,height]')
        for i,n in enumerate(roi):_integer(n,'ROI',0 if i<2 else 1)
    if 'mask_id' in v and v['mask_id'] is not None:_text(v['mask_id'],name+'.mask_id',256)
    _json(v);return v

def validate_metric(metric):
    if not isinstance(metric,dict):raise QualityContractError('Metric must be an object')
    m=copy.deepcopy(metric)
    for key in ('metric_id','estimator_id','unit'):_text(m.get(key),key,256)
    _choice(m.get('kind'),('noise','snr','contrast','gradient','psf','descriptive'),'metric kind')
    status=m.get('status')
    _choice(status,STATUSES,'metric status')
    available=status in ('measured','qualified')
    if available:_finite(m.get('value'),'metric.value')
    elif m.get('value') is not None:raise QualityContractError('Unavailable/failed values must be null, not zero')
    _text(m.get('reason'),'metric.reason')
    m['scope']=_scope(m.get('scope'),'scope')
    if available and m['scope']['domain']=='unknown':raise QualityContractError('Measured metric needs a known scope')
    m['sample_count']=_count(m.get('sample_count'),'sample_count')
    if available and m['sample_count']=='0':raise QualityContractError('Measured metric needs samples')
    m['assumptions']=_strings(m.get('assumptions',[]),'assumptions',status=='qualified')
    m['source_evidence']=_strings(m.get('source_evidence',[]),'source_evidence',available)
    if available and m['kind']=='noise' and m['value']<=0:raise QualityContractError('Nonpositive noise requires a degenerate/unavailable result, not perfect quality')
    known={'siril.fnnoise1.1.4.4':('noise','native_intensity'),'pi.mrs.raw_sigma':('noise','native_intensity'),
        'pi.noiseevaluation.scaled_noise':('noise','dimensionless_scaled_by_Sn'),
        'pi.psf_snr_estimator':('snr','native_psf_snr_estimator'),'siril.aperture_snr':('snr','dB_10log10_ratio')}
    if m['estimator_id'] in known and (m['kind'],m['unit'])!=known[m['estimator_id']]:raise QualityContractError('Known native estimator kind/unit cannot be relabeled')
    if available and m['estimator_id']=='pi.noiseevaluation.scaled_noise':
        n=m.get('noise_details')
        if not isinstance(n,dict) or n.get('scale_estimator')!='Sn':raise QualityContractError('Scaled PI noise needs its explicit Sn normalization')
        for k in ('raw_sigma','scale_value'):
            if _finite(n.get(k),k)<=0:raise QualityContractError('Scaled noise needs positive raw sigma and scale')
        if m['value']!=n['raw_sigma']/n['scale_value']:raise QualityContractError('Scaled noise must equal raw_sigma/Sn')
        _text(n.get('wrapper_version'),'noise wrapper version');_count(n.get('noise_pixel_count'),'noise_pixel_count')
        if type(n.get('fallback')) is not bool:raise QualityContractError('Noise fallback must be Boolean')
        _integer(n.get('layers'),'noise layers',1)
    if m['kind']=='snr':
        definition=m.get('snr_definition')
        units={'native_psf_estimator':'native_psf_snr_estimator','native_aperture_db':'dB_10log10_ratio','aperture_total_flux':'dimensionless','region_total_flux':'dimensionless'}
        if not isinstance(definition,str) or definition not in units or m['unit']!=units[definition]:raise QualityContractError('SNR definition/unit mismatch; CNR and weights are separate metrics')
        m['signal_scope']=_scope(m.get('signal_scope'),'signal_scope');m['noise_scope']=_scope(m.get('noise_scope'),'noise_scope')
        if available and any(m[k]['domain']=='unknown' for k in ('signal_scope','noise_scope')):raise QualityContractError('Available SNR needs both signal and noise measurement domains')
        model=m.get('error_model')
        if not isinstance(model,dict):raise QualityContractError('SNR covariance components must be explicit')
        _choice(model.get('covariance_components'),('background_only','total','unknown'),'covariance components')
        if type(model.get('physical_claim')) is not bool or type(model.get('validated')) is not bool:raise QualityContractError('SNR error model requires typed claim/validation flags')
        source=model.get('source_poisson')
        _choice(source,('included_in_covariance','added_separately','not_modelled','not_applicable'),'source Poisson')
        if model['covariance_components']=='total' and source=='added_separately':raise QualityContractError('Source Poisson would be counted twice')
        if model['covariance_components']=='background_only' and source=='included_in_covariance':raise QualityContractError('Background-only covariance cannot already include source Poisson')
        if model['physical_claim'] and (not model['validated'] or model['covariance_components']=='unknown' or source=='not_modelled'):raise QualityContractError('Missing error model cannot claim physical SNR')
        if definition=='native_psf_estimator' and model['physical_claim']:raise QualityContractError('PI PSF estimator is not physical target SNR')
        components=model.get('components',[])
        if not isinstance(components,list) or len(components)>32 or (available and not components):raise QualityContractError('SNR needs bounded component-source evidence; unavailable may omit components or use an empty list')
        parts={}
        for c in components:
            if not isinstance(c,dict):raise QualityContractError('SNR component must be an object')
            cid=_choice(c.get('component'),('background_covariance','source_poisson','background_estimate_error','cross_covariance','native_estimator'),'error component')
            if cid in parts:raise QualityContractError('Duplicate error component')
            _choice(c.get('included_in'),('covariance','separate_term','native_formula','not_modelled'),'component treatment')
            c['scope']=_scope(c.get('scope'),'component scope');c['evidence']=_strings(c.get('evidence',[]),'component evidence',True);parts[cid]=c
        model['components']=components
        if available:
            if model['physical_claim']:
                background=parts.get('background_covariance')
                if background is None or background['included_in']!='covariance' or background['scope']['domain']=='unknown':raise QualityContractError('Physical SNR requires background covariance included in covariance with a known domain')
                if source in ('included_in_covariance','added_separately'):
                    expected='covariance' if source=='included_in_covariance' else 'separate_term'
                    if 'source_poisson' not in parts or parts['source_poisson']['included_in']!=expected or parts['source_poisson']['scope']['domain']=='unknown':raise QualityContractError('Physical source Poisson component lacks its declared treatment or known domain')
                else:raise QualityContractError('Physical SNR cannot omit the source uncertainty model')
            if definition=='native_aperture_db' and model.get('native_photometry_valid') is not True:raise QualityContractError('Native aperture SNR requires valid photometry, not findstar placeholders')
            if definition!='native_aperture_db' and m['value']<=0:raise QualityContractError('Nonpositive signal/noise ratio is unavailable')
            if definition=='native_aperture_db':
                try:ratio=10.0**(m['value']/10.0)
                except OverflowError:raise QualityContractError('Native dB cannot be represented as a finite ratio') from None
                if not math.isfinite(ratio) or ratio==0:raise QualityContractError('Native dB ratio overflows/underflows')
                if 'linear_ratio' in m and (type(m['linear_ratio']) not in (int,float) or m['linear_ratio']!=ratio):raise QualityContractError('Native dB/linear ratio disagree')
                if m.get('ratio_convention','10log10(Q)')!='10log10(Q)':raise QualityContractError('Native aperture convention is 10log10(Q)')
                m.update(linear_ratio=ratio,ratio_convention='10log10(Q)')
        if m['signal_scope']!=m['noise_scope']:_text(model.get('cross_scope_handling'),'error_model.cross_scope_handling')
        if available and (not model['validated'] or model['covariance_components']=='unknown') and status!='qualified':raise QualityContractError('Unvalidated native diagnostic must remain qualified')
    if m['kind']=='contrast' and m.get('snr_definition') not in (None,'cnr'):raise QualityContractError('Contrast metric cannot claim total-flux SNR')
    if m['kind']=='gradient':
        g=m.get('gradient')
        if not isinstance(g,dict):raise QualityContractError('Gradient requires its three-state decision')
        _choice(g.get('decision'),('potential_variation','no_significant_trend_under_test','inconclusive'),'gradient decision')
        if available:
            if m['scope']['domain']!='accepted_background_centers':raise QualityContractError('Gradient amplitude domain must be accepted supported centers')
            centers=g.get('accepted_centers');weights=g.get('weights')
            if not isinstance(centers,list) or not 3<=len(centers)<=10000 or not isinstance(weights,list) or len(weights)!=len(centers):raise QualityContractError('Gradient needs bounded center/weight support')
            for point in centers:
                if not isinstance(point,list) or len(point)!=2:raise QualityContractError('Each center is [x,y]')
                for x in point:_finite(x,'center coordinate')
            if any(_finite(w,'center weight')<=0 for w in weights):raise QualityContractError('Accepted center weights must be positive')
            if int(m['sample_count'])!=len(centers):raise QualityContractError('Gradient sample count must match accepted centers')
            if g.get('amplitude_definition')!='model_p95_minus_p5_at_accepted_centers':raise QualityContractError('Gradient amplitude definition must be explicit')
            _text(g.get('quantile_method'),'gradient.quantile_method');_text(g.get('model_id'),'gradient.model_id')
            if m['value']<0:raise QualityContractError('Gradient amplitude cannot be negative')
        if g.get('direction_degrees') is not None:
            angle=_finite(g['direction_degrees'],'gradient direction')
            if not -180<=angle<=180 or g.get('coordinate_system')!='image_x_right_y_down':raise QualityContractError('Gradient direction requires image coordinate convention')
        if g['decision']=='inconclusive' and available:raise QualityContractError('Inconclusive gradient must have null amplitude')
        if g['decision']!='potential_variation' and g.get('direction_degrees') is not None:raise QualityContractError('Inconclusive/weak trend direction must be null')
    _json(m);return m

def build_metric(**fields):return validate_metric(fields)

def build_report(*,report_id,measurement_revision,artifact,metrics,exposure,tool_versions,qualifications=None):
    """Create a validated detached JSON report; caller seals/persists atomically."""
    return validate_report({'schema_version':SCHEMA_VERSION,'report_id':report_id,'measurement_revision':measurement_revision,
        'artifact':artifact,'metrics':metrics,'exposure':exposure,'tool_versions':tool_versions,'qualifications':[] if qualifications is None else qualifications,
        'report_guarantee':'Adapter-supplied evidence validated structurally, not authenticated by this pure module'})

def validate_report(report):
    if not isinstance(report,dict) or type(report.get('schema_version')) is not int or report['schema_version']!=SCHEMA_VERSION:raise QualityContractError('Unknown report schema')
    r=copy.deepcopy(report);_text(r.get('report_id'),'report_id',256);_integer(r.get('measurement_revision'),'measurement_revision',1)
    a=r.get('artifact')
    if not isinstance(a,dict):raise QualityContractError('Artifact proof is required')
    for key in ('id','path','target','filter','stage'):_text(a.get(key),'artifact.'+key)
    if not isinstance(a.get('sha256'),str) or not SHA.fullmatch(a['sha256']):raise QualityContractError('Canonical artifact content seal required')
    _choice(a.get('signal_linearity'),('linear','nonlinear','unknown'),'signal linearity');_choice(a.get('layout'),('mono','RGB','CFA'),'layout')
    shape=a.get('spatial_shape')
    if not isinstance(shape,list) or len(shape)!=2:raise QualityContractError('Spatial shape is [height,width]')
    for n in shape:_integer(n,'shape',1)
    mode=a.get('acquisition_mode')
    _choice(mode,('mono','osc','unknown'),'artifact acquisition mode')
    if mode=='osc' and (a['layout']!='RGB' or not _strings(a.get('acquisition_evidence',[]),'artifact acquisition evidence',True)):raise QualityContractError('OSC RGB needs actual acquisition/debayer provenance')
    ms=r.get('metrics')
    if not isinstance(ms,list) or len(ms)>1000:raise QualityContractError('Metrics must be a bounded list')
    r['metrics']=[validate_metric(x) for x in ms];ids=[x['metric_id'] for x in r['metrics']]
    if len(ids)!=len(set(ids)):raise QualityContractError('Duplicate metric IDs')
    for m in r['metrics']:
        if a['signal_linearity']!='linear' and m['kind']=='snr' and m['error_model']['physical_claim']:raise QualityContractError('Unknown/nonlinear state cannot claim physical SNR')
        scopes=[m['scope']]+([m['signal_scope'],m['noise_scope']]+[c['scope'] for c in m['error_model'].get('components',[])] if m['kind']=='snr' else [])
        for scope in scopes:
            if scope['domain']=='roi':
                x,y,w,h=scope['roi']
                if x+w>shape[1] or y+h>shape[0]:raise QualityContractError('Metric ROI exceeds artifact canvas')
        if m['kind']=='gradient' and m['status'] in ('measured','qualified'):
            if any(x<0 or x>=shape[1] or y<0 or y>=shape[0] for x,y in m['gradient']['accepted_centers']):raise QualityContractError('Gradient support center exceeds artifact canvas')
    exp=r.get('exposure')
    if not isinstance(exp,dict) or exp.get('kind')!='exposure_ledger' or exp.get('schema_version')!=SCHEMA_VERSION:raise QualityContractError('Validated exposure ledger required')
    # Rebuild from canonical leaf/container tree supplied in sealed adapter input.
    if 'adapter_input' not in exp:raise QualityContractError('Exposure ledger must retain adapter input for exact recomputation')
    adapter=exp['adapter_input']
    if not isinstance(adapter,dict) or set(adapter)!={'members','acquisition_mode','header_declarations','historical_claims'}:raise QualityContractError('Exposure adapter input has malformed/missing/unexpected fields')
    rebuilt=build_exposure_ledger(**exp['adapter_input'])
    _json(exp)
    if json.dumps(exp,sort_keys=True,separators=(',',':'),allow_nan=False)!=json.dumps(rebuilt,sort_keys=True,separators=(',',':'),allow_nan=False):raise QualityContractError('Exposure summary differs from retained adapter input')
    if exp['acquisition_mode']['kind']!=mode:raise QualityContractError('Artifact/ledger acquisition modes disagree')
    if not isinstance(r.get('tool_versions'),dict) or not r['tool_versions']:raise QualityContractError('Tool/algorithm version map required')
    for k,v in r['tool_versions'].items():_text(k,'tool',256);_text(v,'version',256)
    r['qualifications']=_strings(r.get('qualifications',[]),'qualifications')
    if a['signal_linearity']!='linear' and not any('linearity' in x.lower() or 'nonlinear' in x.lower() for x in r['qualifications']):raise QualityContractError('Unknown/nonlinear measurement state needs a persistent explicit qualification')
    _json(r);return r
