"""Explicit canonical L/RGB continuation proposals; no science processing.

Current publications and complete source content bind both selected inputs.
The server owns the latest-catalog lock and one atomic two-row registration.
"""
from copy import deepcopy
from pathlib import Path
import math,re,uuid
from catalog import describe,image_header,processing_state_evidence
from product_library import product_source,parent_qualifications
from schema import default_recipe,normalize_recipe,recipe_hash


def _reference(value):
    if (not isinstance(value,dict) or set(value)!={'id','relative','sha256'}
            or not all(isinstance(value[k],str) and value[k] for k in value)
            or not re.fullmatch('[0-9a-f]{64}',value['sha256'])):
        raise ValueError('Choose an exact published run/product/SHA reference')
    return deepcopy(value)


def _identity(path):
    s=Path(path).stat()
    return dict(device=s.st_dev,inode=s.st_ino,bytes=s.st_size,mtime_ns=s.st_mtime_ns,ctime_ns=s.st_ctime_ns)


def _checked(runs,reference,channel):
    ref=_reference(reference)
    # The canonical publication and complete current bytes both need to match
    # the selected reference. Never silently substitute a newer product.
    path,product,parent=product_source(runs,ref['id'],ref['relative'])
    if product['sha256']!=ref['sha256']:raise ValueError(channel+': selected publication identity changed')
    before=_identity(path)
    path,product,parent=product_source(runs,ref['id'],ref['relative'],verify_bytes=True)
    if product['sha256']!=ref['sha256']:raise ValueError(channel+': selected publication changed during verification')
    if product.get('operation_class')=='representation_only':raise ValueError('A representation-only view has no verified scientific processing state')
    stats=product.get('stats',{});shape=stats.get('shape')
    if (not isinstance(shape,list) or len(shape) not in (2,3)
            or any(type(n) is not int or n<=0 for n in shape)
            or stats.get('bitpix')!=-32 or type(stats.get('nonfinite_count')) is not int or stats.get('nonfinite_count')!=0
            or type(stats.get('finite_count')) is not int or stats['finite_count']!=math.prod(shape)):
        raise ValueError(channel+': complete finite F32 publication statistics are required')
    if (channel=='L' and len(shape)!=2) or (channel=='RGB' and not(len(shape)==3 and shape[0]==3)):
        raise ValueError(channel+': choose mono2D luminance or three-plane RGB respectively')
    if any(type(stats.get(k)) not in (int,float) or not math.isfinite(stats[k]) for k in ('minimum','maximum')):
        raise ValueError(channel+': a complete finite published sample range is required')
    if stats['minimum']>stats['maximum']:raise ValueError(channel+': published minimum exceeds maximum; no reliable native range decision is available')
    expected_layout='mono' if channel=='L' else 'RGB'
    if product.get('channel_layout') not in (None,'unknown',expected_layout):raise ValueError(channel+': canonical pixel layout conflicts with this mono/RGB role')
    header=image_header(path)
    if channel=='L' and any(str(header.get(k,'')).strip() for k in ('BAYERPAT','BAYPAT','CFA')):
        raise ValueError('L: a single plane with a current CFA/Bayer declaration is not verified mono luminance. Choose a documented resolved mono product; no implicit demosaicing is applied.')
    if str(header.get('AF_FAM','')).strip().lower()=='rendered_rgb':raise ValueError('Rendered-code products cannot enter scientific pair preparation')
    if header.get('SIMPLE') is not True or header.get('BITPIX')!=-32:raise ValueError('Choose an ordinary primary F32 FITS product')
    for key,default in [('BSCALE',1),('BZERO',0)]:
        v=header.get(key,default)
        if type(v) not in (int,float) or not math.isfinite(v) or v!=default:raise ValueError('Pair preparation requires unscaled F32; no implicit conversion')
    ndim=header.get('NAXIS')
    actual=[header.get('NAXIS'+str(i)) for i in range(ndim,0,-1)] if type(ndim) is int and ndim in (2,3) else None
    if actual is None or any(type(n) is not int or n<=0 for n in actual) or actual!=shape:raise ValueError(channel+': current header geometry differs from the published statistics')
    observed=processing_state_evidence(path,header)
    if observed.get('signal_linearity') in ('linear','nonlinear') and observed['signal_linearity']!=product['signal_linearity']:
        raise ValueError(channel+': current primary history contradicts the published scientific state')
    explicit=[]
    for key in ('LINEAR','AF_LIN'):
        value=header.get(key)
        if type(value) is bool:explicit.append('linear' if value else 'nonlinear')
        elif isinstance(value,str) and value.strip().lower() in ('linear','nonlinear'):explicit.append(value.strip().lower())
    if any(s!=product['signal_linearity'] for s in explicit):raise ValueError(channel+': current primary state contradicts publication')
    row=describe(path);row['stage']='integrated';row['saved_run_product']=deepcopy(ref)
    if _identity(path)!=before:raise ValueError(channel+': source changed during pair preparation')
    reason='Completed published '+channel+' source '+ref['id']+'/'+ref['relative']+'; SHA '+ref['sha256']+'. State is canonical workflow evidence, not inferred from appearance.'
    provenance={'saved_run_product':deepcopy(ref),'processing_stage':reason,'signal_linearity':reason,
                'upstream_qualifications':list(dict.fromkeys(parent_qualifications(parent)))}
    evidence={'saved_run_product':deepcopy(ref),'state':product['signal_linearity'],'stats':deepcopy(stats),
              'provenance':deepcopy(provenance),'current_source_identity':before}
    return path,row,product,parent,provenance,evidence


def build_pair_workflow(runs,request):
    """Prepare both rows in memory; caller commits neither until this succeeds."""
    if (not isinstance(request,dict) or set(request)-{'recipe','rgb','luminance','sequence','finishing_range_policy'}
            or not {'recipe','rgb','luminance','sequence'}<=set(request)):
        raise ValueError('Use the exact paired-product proposal interface')
    original=normalize_recipe(request['recipe']);sequence=request['sequence']
    if sequence not in ('none','auto_stf_lrgb'):raise ValueError('Choose sources only or the explicit both-linear automatic STF/LRGB preset')
    policy=request.get('finishing_range_policy')
    if 'finishing_range_policy' in request and (not isinstance(policy,dict) or set(policy)!={'mode','version'}
            or policy.get('mode') not in ('strict','reversible_power2') or policy.get('version')!='f32-v1'):
        raise ValueError('Choose strict or reversible_power2 using the exact f32-v1 range policy')
    rgb=_checked(runs,request['rgb'],'RGB');lum=_checked(runs,request['luminance'],'L')
    if rgb[0]==lum[0] or (rgb[5]['current_source_identity']['device'],rgb[5]['current_source_identity']['inode'])==(lum[5]['current_source_identity']['device'],lum[5]['current_source_identity']['inode']):
        raise ValueError('Choose two distinct published sources for L and RGB')
    if rgb[2]['stats']['shape'][-2:]!=lum[2]['stats']['shape'][-2:]:raise ValueError('L and RGB dimensions differ; prepare and verify a common grid before fusion')
    if sequence=='auto_stf_lrgb' and any(s[2]['signal_linearity']!='linear' for s in (rgb,lum)):
        raise ValueError('The automatic preparation preset requires both sources linear. Sources-only preserves a nonlinear pair for manual choices.')
    lref=lum[1]['saved_run_product'];prior=lum[3].get('public_recipe') or {}
    recorded=(prior.get('workflow')=='linear' and prior.get('composition',{}).get('mode')=='LRGB'
        and any(i.get('channel')=='L' for i in prior.get('inputs',[]))
        and lum[3].get('mixing_sources',{}).get('L')=={'relative':lref['relative'],'sha256':lref['sha256']})
    role_basis='recorded_separate_luminance_channel' if recorded else 'selected_mono_for_perceptual_luminance'
    role_limits=(['Recorded separate-L lineage is documentary; it does not certify original independent exposure count, detector calibration or physical luminance response.'] if recorded else
                 ['Selected mono source is assigned as perceptual luminance; independent luminance acquisition is not established by this choice.'])
    lum[4]['upstream_qualifications']+=role_limits;lum[5]['provenance']=deepcopy(lum[4])
    proposal=default_recipe();target=(rgb[3].get('public_recipe') or {}).get('target','')
    proposal.update(recipe_id=original['recipe_id'],revision=original['revision']+1,workflow='finishing',
                    target=target,name=(target or rgb[3].get('name') or 'Saved pair')+' · LRGB finishing')
    proposal['composition']['mode']='LRGB';proposal['registration']['reference']='RGB';proposal['background_passes']=[]
    proposal['inputs']=[{'id':'science-'+ch,'role':'science','channel':ch,'frame_ids':[source[1]['id']],
        'declared_state':{'processing_stage':'integrated','signal_linearity':source[2]['signal_linearity'],'channel_layout':'mono' if ch=='L' else 'RGB'},
        'provenance':deepcopy(source[4])} for ch,source in [('L',lum),('RGB',rgb)]]
    proposal['output_intent']={'signal_linearity':rgb[2]['signal_linearity'],'separate_l_rgb':False}
    if policy and policy['mode']=='reversible_power2':proposal['finishing_range_policy']=deepcopy(policy)
    if sequence=='auto_stf_lrgb':
        from pixinsight_adapter import normalize_parameters
        proposal['finishing']=[{'id':'finish-'+uuid.uuid4().hex,'process':process,'enabled':True,'parameters':normalize_parameters(process),**({'target':'L'} if target=='L' else {})}
            for process,target in [('AutoSTFHistogramTransformation','L'),('AutoSTFHistogramTransformation','main'),('LRGBCombination','main')]]
        proposal['output_intent']['signal_linearity']='nonlinear'
    proposal=normalize_recipe(proposal)
    warnings=list(dict.fromkeys(lum[4]['upstream_qualifications']+rgb[4]['upstream_qualifications']))
    for ch,source in [('L',lum),('RGB',rgb)]:
        stats=source[2]['stats']
        if stats['minimum']<0:warnings.append(ch+': negative samples remain unsupported by current normalized native finishing; reversible positive scaling cannot remove negative values.')
        elif stats['maximum']>1:warnings.append(ch+': saved values exceed 1; strict native preflight blocks. A nonnegative linear working copy requires a separate explicit range choice and complete inverse-bit proof; nonlinear samples cannot be rescaled.')
    warnings.append('Pair proposal does not establish common sky geometry. Distributed-star QA must pass at execution; no resampling or processing occurs here.')
    if sequence=='auto_stf_lrgb':warnings.append('Explicit optional permanent STF stretches use fresh statistics on separate copies. Linear baselines remain; final curves and aesthetic color grading are user choices. LRGB uses an assumed target-only sRGB-D50 working space, not verified photometric color.')
    for source in (lum,rgb):
        if _identity(source[0])!=source[5]['current_source_identity']:raise ValueError('A selected source changed while the other source was verified; review the pair again')
    from planner import _intent_diff
    return {'submitted_recipe_hash':recipe_hash(original),'submitted_revision':original['revision'],
        'proposal_hash':recipe_hash(proposal),'proposal':proposal,'diff':_intent_diff(original,proposal),
        'decisions':['Use exactly the two selected published products; keep every original and both canonical parent limitations.',
                     'No operations selected.' if sequence=='none' else 'Explicit preset: automatic STF on independent L, automatic linked STF on RGB, then native perceptual LRGB with full source L contribution.',
                     'Range policy remains strict.' if not policy or policy['mode']=='strict' else 'Explicit reversible power-of-two working copies; native execution must verify every inverse sample bit.'],
        'warnings':warnings,'excluded':[],'catalog_rows':[lum[1],rgb[1]],
        'source_evidence':{'L':lum[5],'RGB':rgb[5],'luminance_role_basis':role_basis,'role_limitations':role_limits,
            'geometry':{'status':'runtime_verification_required','documentary_evidence':['Same completed parent run.'] if lref['id']==rgb[1]['saved_run_product']['id'] else []}}}


def merge_pair_rows(catalog,rows):
    """Pure merge of latest snapshot; update in place, append new L/RGB rows."""
    if not isinstance(rows,list) or len(rows)!=2 or len({r['id'] for r in rows})!=2:raise ValueError('Expected two distinct prepared catalog rows')
    result=deepcopy(catalog);by_id={r['id']:r for r in rows};seen=set()
    for index,row in enumerate(result['files']):
        if row['id'] in by_id:result['files'][index]=deepcopy(by_id[row['id']]);seen.add(row['id'])
    result['files'] += [deepcopy(r) for r in rows if r['id'] not in seen]
    return result
