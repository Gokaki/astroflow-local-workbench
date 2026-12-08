"""Deterministic, addressed view of the executable stage ordering.

This describes current executor semantics. Background nodes always depend on
an immediate crop-guard node for their exact selected upstream artifact.
"""
from copy import deepcopy
import hashlib
from schema import canonical


def build_plan(recipe):
    nodes=[];artifacts={};last=None
    def node(ident,kind,label,inputs=(),parameters=None,output=None):
        nonlocal last
        entry={'id':ident,'type':kind,'label':label,'state':'planned',
               'dependencies':list(dict.fromkeys([x for x in inputs if x])),
               'parameters':deepcopy(parameters or {})}
        if output:entry['output_artifact_id']=output
        nodes.append(entry);last=ident
        return ident
    audit=node('audit','audit','Read-only source audit and full content identities')
    if recipe['workflow']=='finishing':
        for item in recipe['inputs']:
            ch=item['channel'];artifacts[ch]=node('import-'+ch,'import','Import declared '+ch+' without recalibration',[audit],item['declared_state'],ch)
        current=artifacts.get('image',artifacts.get('RGB'))
        if 'L' in artifacts:
            current=node('verify-L-RGB','registration_qa','Independently verify registered luminance and RGB',[current,artifacts['L']])
            artifacts['L']=current  # Both pointwise branches wait for the same actual geometry gate.
        if recipe.get('finishing_range_policy',{}).get('mode')=='reversible_power2':
            geometry=current
            for ch in list(artifacts):
                if next(item for item in recipe['inputs'] if item['channel']==ch)['declared_state']['signal_linearity']!='linear':continue
                artifacts[ch]=node('range-copy-'+ch,'range_preparation','Verify reversible power-of-two working copy · '+ch,[artifacts[ch],geometry],recipe['finishing_range_policy'],ch)
            current=artifacts.get('image',artifacts.get('RGB'))

    else:
        for item in recipe['inputs']:
            ch=item['channel'];stage=item['declared_state']['processing_stage']
            current=node('prepare-'+ch,'prepare','Prepare '+ch+' '+stage+' sources',[audit],{'state':item['declared_state'],'source_frame_ids':item['frame_ids']},ch)
            if stage=='raw':
                settings=[c for c in recipe['calibration'] if c['scope'] in {ch,item.get('id')}]
                has_calibration=any(c.get(role,{}).get('frame_ids') for c in settings for role in ['bias','dark','flat','darkflat'])
                current=node('calibrate-'+ch,'calibration' if has_calibration else 'diagnostic_omission',
                    ('Build/match masters and calibrate ' if has_calibration else 'Uncalibrated diagnostic: omit detector calibration for ')+ch,[current],{'scope':ch,'settings':settings})
            if stage!='integrated':
                if recipe['integration']['strategy']=='groups':
                    current=node('register-all-'+ch,'registration','Register every active '+ch+' exposure once to one source reference',[current],recipe['registration'])
                    support=node('coverage-all-'+ch,'common_crop','Prove all-N observed support and one common crop before any group mean',[current],recipe['crop_policy'])
                    ends=[]
                    for gi,group in enumerate(recipe['groups']):
                        group_current=node('group-'+str(gi+1)+'-mean','integration','Native mean · '+group['id']+' · '+str(len(group['frame_ids']))+' frames',[support],{**group,'normalization':'none','rejection':'none','weight':'none'})
                        group_current=node('group-'+str(gi+1)+'-crop','common_crop','Apply and verify the same all-N rectangle · '+group['id'],[group_current],recipe['crop_policy'])
                        for bi,bg in enumerate(recipe['background_passes']):
                            if bg['scope']=='group' and group['id'] in bg['selector'].get('groups',[]):
                                prefix='group-'+str(gi+1)+'-background-'+str(bi+1)
                                guard=node(prefix+'-guard','crop_guard','Verify exact group input; reject divergent extra crop',[group_current],recipe['crop_policy'])
                                group_current=node(prefix,'background',bg['backend']+' · '+group['id']+' · '+bg['id'],[guard],bg)
                        ends.append(group_current)
                    current=node('integrate-'+ch,'group_merge','Combine group means by actual frame count; F64 sum then F32',[*ends],{'policy':'group-count-mean-v1','groups':recipe['groups']},ch)
                else:
                    single=len(item['frame_ids'])==1
                    current=node('integrate-'+ch,'preparation' if single else 'integration',('Prepare single '+ch+' exposure; no multi-frame integration' if single else 'Register and integrate '+ch),[current],{**recipe['integration'],'registration':recipe['registration']},ch)
            artifacts[ch]=current
        if recipe['acquisition_mode']=='osc_dualband_pair':
            current=node('align-parents','registration','Align HO and SO parents, crop common field and independently check stars',artifacts.values(),recipe['registration'])
            current=node('extract-lines','extraction','Extract approximate H / S / correlated O line maps',[current],recipe['composition'])
            artifacts={ch:current for ch in (['S','H','O'] if recipe['composition']['mode']=='SHO' else ['H','O'])}
    def backgrounds(scope,placement,artifact_map):
        for i,bg in enumerate(recipe['background_passes']):
            if bg['scope']!=scope or bg['placement']!=placement:continue
            names=bg['selector'].get('channels',[bg['selector'].get('artifact_id')])
            shared=None
            if scope in ['aligned_channels','composed','finishing']:
                shared=node('background-shared-'+str(i+1),'common_crop','Preserve shared companion grid before '+bg['id'],artifact_map.values(),recipe['crop_policy'])
                artifact_map={key:shared for key in artifact_map}
            for name in names:
                prefix='background-'+str(i+1)+'-'+name
                guard=node(prefix+'-guard','crop_guard','Verify exact '+name+' input and crop invalid borders',[artifact_map[name]],recipe['crop_policy'])
                artifact_map[name]=node(prefix,'background',bg['backend']+' '+name+' · '+bg['id'],[guard],bg,name)
        return artifact_map
    if recipe['workflow']!='finishing':
        artifacts=backgrounds('channel','after_integration',artifacts)
        if recipe['acquisition_mode']!='osc_dualband_pair':
            multiple=len(artifacts)>1
            method='Use supplied local SIP WCS/registration records and resample once to ' if recipe['registration'].get('method')=='astrometric_sip' else 'Register all channel masters to '
            current=node('align-common','registration' if multiple else 'geometry',method+recipe['registration']['reference'] if multiple else 'Preserve the single-channel reference grid',artifacts.values(),recipe['registration'])
            current=node('common-crop','common_crop','Crop verified common field and protect target ROI',[current],recipe['crop_policy'])
            current=node('independent-star-qa','registration_qa' if multiple else 'geometry','Independent distributed native-pixel stellar geometry check' if multiple else 'Single channel: inter-channel star comparison is not applicable',[current])
            artifacts={ch:current for ch in artifacts}
        artifacts=backgrounds('aligned_channels','after_alignment',artifacts)
        mode=recipe['composition']['mode']
        current=node('compose','composition',('Compose RGB; retain separate linear L' if mode=='LRGB' else 'Compose '+mode)+(' with explicit linear mixing coefficients' if recipe['composition'].get('matrix') is not None else ' with recorded palette mapping'),artifacts.values(),recipe['composition'],'composition')
        companions={'composition':current}
        if recipe['composition']['mode']=='LRGB':companions['L']=artifacts['L']
        companions=backgrounds('composed','after_composition',companions);current=companions['composition']
        if recipe['spcc']['enabled']:
            current=node('local-wcs','geometry','Validate supplied local celestial WCS',[current],recipe['spcc']['coordinates'])
            current=node('spectral-catalog','catalog','Verify already-local Gaia XP coverage; missing chunks stop preparation',[current],{'policy':recipe['spcc']['catalog_policy']})
            current=node('spcc','spcc','Execute and validate actual spectrophotometric stellar fit',[current],recipe['spcc'],'spcc')
            companions={'spcc':current,**({'L':companions['L']} if 'L' in companions else {})}
            companions=backgrounds('composed','after_spcc',companions);current=companions['spcc']
    luminance=artifacts.get('L') if recipe['workflow']=='finishing' else None
    for i,op in enumerate(recipe['finishing']):
        if not op.get('enabled',True):continue
        target=op.get('target','main')
        if target=='L':
            luminance=node('finishing-'+str(i+1),'pixinsight',op['process']+' · L · preserve prior baseline',[luminance],op)
        else:
            current=node('finishing-'+str(i+1),'pixinsight',op['process']+' · preserve prior baseline',[current]+([luminance] if op['process']=='LRGBCombination' else []),op)

    artifacts=backgrounds('finishing','after_finishing',{'finishing':current});current=artifacts['finishing']
    node('publish','publication','Validate and publish requested scientific products; preserve separate L when selected',[current]+([luminance] if luminance else []),recipe['output_intent'])
    for entry in nodes:
        if entry['type']=='background':
            assert len(entry['dependencies'])==1
            guard=next(n for n in nodes if n['id']==entry['dependencies'][0])
            assert guard['type']=='crop_guard'
    digest=hashlib.sha256(canonical(nodes).encode()).hexdigest()
    return nodes,digest
