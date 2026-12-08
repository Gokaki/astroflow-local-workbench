"""Map explicit v2 scientific intent to fresh, allowed native execution inputs.

No native program starts here. Filename-derived stages remain evidence rather
than silently acquiring confirmed linearity or calibration history.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from catalog import ARCHIVE,PROJECT,describe,bounded_header_identity
from schema import normalize_recipe,recipe_hash,issue,RecipeError,MODES


def _evidence_reason(provenance,field):
    if not isinstance(provenance,dict):return ''
    item=provenance.get(field,provenance.get('state_reason',''))
    # An explicitly erased explanation must not become an author/source label.
    if isinstance(item,dict):item=item.get('reason') if 'reason' in item else item.get('source')
    return str(item or '').strip()


def refreshed_source_records(records,bindings):
    """Current parsed discovery metadata, preserving requested alias identities.

    Evidence-backed missing-value declarations are execution assumptions, not
    newly measured header values. Restore those originals in the UI snapshot.
    """
    rows=[]
    for fid,binding in bindings.items():
        if binding.get('path') not in records:continue
        row=deepcopy(records[binding['path']]);canonical_id=row['id']
        row.update(row.pop('original_parsed_values',{}))
        row.pop('declared_metadata',None)
        row.update(id=fid,canonical_source_id=canonical_id)
        rows.append(row)
    return rows


def prepare_recipe(value,catalog,allowed_roots=None):
    """Normalize and resolve IDs; return plan-ready config and structured issues."""
    recipe=normalize_recipe(value)
    if recipe.get('processing_family')=='rendered_rgb':
        raise RecipeError([issue('rendered_family','processing_family','Use the distinct rendered HDR preflight; unknown rendered history is not a scientific finishing declaration.')])
    errors=[];warnings=[];records={};bindings={};header_identities={}
    roots=[Path(p).resolve() for p in (allowed_roots or [ARCHIVE,PROJECT])]
    by_id={r['id']:r for r in catalog.get('files',[])}
    from folder_inspector import _curated_records
    curated=_curated_records()
    from archive_sources import read_archive_ledger,bound_archive_source
    archive_ledger=read_archive_ledger(PROJECT)
    def resolve(frame_id,field):
        if frame_id not in by_id:
            errors.append(issue('missing_source',field,'Selected frame is no longer in the catalog: '+str(frame_id)));return None
        try:
            p=Path(by_id[frame_id]['path']).resolve(strict=True)
            if not any(p.is_relative_to(root) for root in roots):raise ValueError('Frame is outside imported folders')
            if not p.is_file():raise ValueError('Frame is not a readable file')
            path=str(p)
            if path not in records:
                before=bounded_header_identity(p)
                records[path]=describe(p)
                after=bounded_header_identity(p)
                if before!=after:raise ValueError('Source header changed while resolving scientific metadata')
                header_identities[path]=after
            if records[path].get('processing_family')=='rendered_rgb':
                raise ValueError('This canonical rendered RGB source retains unknown scientific history; use its distinct rendered workflow, not a scientific state override.')
            st=p.stat();bindings[frame_id]={'path':path,'bytes':st.st_size,'mtime_ns':st.st_mtime_ns,
                'header_identity':deepcopy(header_identities[path]),'verification':'metadata only; full SHA before native processing'}
            archived=bound_archive_source(PROJECT,p,header_identities[path],ledger=archive_ledger)
            if archived is not None:
                bindings[frame_id]['expected_sha256']=archived['sha256']
                bindings[frame_id]['archive_source']={key:deepcopy(archived[key]) for key in
                    ['operation_id','archive_path','archive_identity','member','member_id','sha256','header_sha256']}
                for warning in archived['qualifications']:
                    warnings.append(issue('derived_source_qualification',field,warning))
            return records[path]
        except Exception as exc:
            errors.append(issue('source_read',field,str(exc)));return None
    mode=recipe['composition']['mode'];pair=recipe['acquisition_mode']=='osc_dualband_pair'
    finishing=recipe['workflow']=='finishing'
    expected=['HO','SO'] if pair else (['image'] if finishing and mode!='LRGB' else (['L','RGB'] if finishing else MODES[mode]))
    got=[item.get('channel') for item in recipe['inputs']]
    if mode=='Mono' and not finishing and len(got)==1:expected=got
    if got!=expected:
        errors.append(issue('layout','inputs','Required input channels: '+', '.join(expected)))
    if recipe['registration']['reference'] not in expected:
        errors.append(issue('reference','registration.reference','Choose a reference from the actual input channel IDs: '+', '.join(expected)))
    if recipe['registration']['method']=='astrometric_sip':
        if finishing or pair or len(recipe['inputs'])<2 or any(i['declared_state']['channel_layout']!='mono' or i['declared_state']['processing_stage']!='integrated' for i in recipe['inputs']):
            errors.append(issue('sip_family','registration.method','Astrometric SIP currently supports two or more supplied integrated mono channel masters in linear preparation.'))
        if recipe['crop_policy'].get('target_roi'):
            errors.append(issue('sip_roi','crop_policy.target_roi','A protected ROI in the original distorted reference grid has no verified mapping to the SIP reference canvas. Clear it or use stellar registration.'))
    if recipe['acquisition_mode']=='osc_broadband' and mode!='OSC':
        errors.append(issue('layout','composition.mode','Broadband one-shot color uses an OSC color-master output.'))
    if recipe['workflow']=='linear' and recipe['output_intent'].get('signal_linearity')!='linear':
        errors.append(issue('state','output_intent.signal_linearity','Linear preparation preserves an un-stretched linear endpoint.'))
    excluded=recipe['selection_policy'].get('excluded',[])
    exclusions={}
    if not isinstance(excluded,list):errors.append(issue('type','selection_policy.excluded','Exclusions must be a list of frame_id / reason objects.'))
    else:
        for item in excluded:
            if not isinstance(item,dict) or not isinstance(item.get('frame_id'),str) or not item.get('reason'):
                errors.append(issue('reason','selection_policy.excluded','Every exclusion needs an exact frame_id and reason.'))
            else:exclusions[item['frame_id']]=item['reason']
    selected_ids={fid for item in recipe['inputs'] for fid in item['frame_ids']}
    if any(fid not in selected_ids for fid in exclusions):errors.append(issue('missing_source','selection_policy.excluded','Every excluded source must belong to the selected input set.'))
    if pair and mode not in {'SHO','HOO'}:
        errors.append(issue('layout','composition.mode','A dual-band pair produces SHO or HOO line mapping'))
    pair_contributions=[]
    if pair:
        comp=recipe['composition'];policy=comp['oxygen_policy'];contributions=deepcopy(comp.get('oxygen_contributions'))
        if not comp.get('oxygen_evidence'):
            errors.append(issue('required','composition.oxygen_evidence','Document comparable parent scales, prior color/background processing and correlated G/B contributions; these are not independent exposures.'))
        if policy=='equal':
            contributions=[{'parent':p,'plane':c,'weight':.25} for p in ['HO','SO'] for c in ['G','B']]
        if not isinstance(contributions,list) or not contributions or len(contributions)>4:
            errors.append(issue('required','composition.oxygen_contributions','Choose one to four explicit HO/SO G/B contributions.'))
        else:
            seen=set();weights=[]
            for contribution in contributions:
                if not isinstance(contribution,dict):errors.append(issue('type','composition.oxygen_contributions','Each contribution must name parent, plane and weight'));continue
                identity=(str(contribution.get('parent')),str(contribution.get('plane')))
                if identity[0] not in ['HO','SO'] or identity[1] not in ['G','B'] or identity in seen:
                    errors.append(issue('choice','composition.oxygen_contributions','Contributions must be unique HO/SO G/B planes.'))
                seen.add(identity)
                weight=contribution.get('weight')
                if isinstance(weight,bool) or not isinstance(weight,(int,float)) or not 0<=weight<=1:
                    errors.append(issue('range','composition.oxygen_contributions','Contribution weights must be finite fractions from 0 to 1.'))
                else:weights.append(weight)
            if policy=='inverse_variance':
                import numpy as np
                try:
                    covariance=np.asarray(comp.get('oxygen_covariance'),dtype=float);n=len(contributions)
                    if covariance.shape!=(n,n) or not np.isfinite(covariance).all() or not np.allclose(covariance,covariance.T) or np.linalg.eigvalsh(covariance).min()<=0:raise ValueError()
                    raw=np.linalg.solve(covariance,np.ones(n));weights=(raw/raw.sum()).tolist()
                    if any(w<0 or w>1 for w in weights):raise ValueError()
                    for item,weight in zip(contributions,weights):item['weight']=weight
                except (ValueError,TypeError,np.linalg.LinAlgError):errors.append(issue('covariance','composition.oxygen_covariance','Supply a positive-definite covariance matrix in contribution order whose optimal normalized weights are nonnegative; correlated duplicate planes cannot be treated as independent.'))
            if len(weights)==len(contributions) and abs(sum(weights)-1)>1e-8:errors.append(issue('weights','composition.oxygen_contributions','OIII contribution weights must sum to one.'))
        pair_contributions=deepcopy(contributions or [])
        warnings.append(issue('derived_mapping','composition','Extracted OSC line maps retain parent calibration/relative-scale uncertainty and correlated OIII. No independent-exposure or physical line-flux claim is made.'))
    calibrations={str(c.get('scope')):c for c in recipe['calibration'] if isinstance(c,dict)}
    if len(calibrations)!=len(recipe['calibration']):
        errors.append(issue('calibration_scope','calibration','Calibration scopes must be unique; repeated first/last scope interpretation is ambiguous.'))
    execution_channels=[];states={};overrides={}
    for index,item in enumerate(recipe['inputs']):
        channel=item.get('channel','?');field=f'inputs.{index}'
        state=item['declared_state'];stage=state['processing_stage'];states[channel]=deepcopy(state)
        provenance=item.get('provenance',{})
        inherited=provenance.get('upstream_qualifications',[])
        if not isinstance(inherited,list) or len(inherited)>100 or any(not isinstance(w,str) or len(w)>4000 for w in inherited):
            errors.append(issue('source_evidence',field+'.provenance.upstream_qualifications','Upstream limitations must be a bounded list of text records'))
        else:
            for warning in inherited:warnings.append(issue('derived_source_qualification',field,warning))
        ids=[fid for fid in item['frame_ids'] if fid not in exclusions]
        if len(ids)!=len(item['frame_ids']):warnings.append(issue('excluded',field+'.frame_ids',channel+': exclusions will omit '+str(len(item['frame_ids'])-len(ids))+' selected source(s), with the recorded reasons.'))
        if not ids:errors.append(issue('required',field+'.frame_ids',channel+': choose input frames'))
        if stage=='integrated' and len(ids)!=1:
            errors.append(issue('count',field+'.frame_ids',channel+': integrated input requires exactly one master'))
        if state['signal_linearity']=='unknown':
            errors.append(issue('state_unknown',field+'.declared_state.signal_linearity',channel+': declare linear or nonlinear input and its evidence'))
        elif not _evidence_reason(provenance,'signal_linearity'):
            errors.append(issue('state_evidence',field+'.provenance.signal_linearity',channel+': record the source of the declared linearity'))
        if not finishing and state['signal_linearity']=='nonlinear':
            errors.append(issue('requires_linear',field+'.declared_state.signal_linearity',channel+': linear preprocessing cannot use a stretched input; choose Finishing'))
        if stage!='raw' and not _evidence_reason(provenance,'processing_stage'):
            errors.append(issue('state_evidence',field+'.provenance.processing_stage',channel+': record why this input is already '+stage))
        selected=[]
        for fid in ids:
            row=resolve(fid,field+'.frame_ids')
            if row is None:continue
            if row.get('signal_linearity')=='nonlinear' and state['signal_linearity']!='nonlinear':
                errors.append(issue('known_source_state',field+'.declared_state.signal_linearity','Current primary header/history records nonlinear pixels; a linear declaration cannot override this source.'))
            if stage=='raw' and row.get('calibration_unit_status') in {'ambiguous','invalid','unknown'}:
                errors.append(issue('calibration_units',field+'.frame_ids',row.get('calibration_unit_evidence',{}).get('reason','Raw source calibration units are not defined.')))
            if provenance.get('quality_review') is not None:
                try:
                    from quality_jobs import quality_source_binding
                    bindings[fid].update(quality_source_binding(PROJECT/'runs',provenance['quality_review'],item['id'],fid,row))
                except (OSError,ValueError,KeyError,TypeError) as exc:
                    errors.append(issue('quality_source_binding',field+'.provenance.quality_review',str(exc)))
            try:
                from product_library import bound_product_source,parent_qualifications
                saved=bound_product_source(PROJECT/'runs',row['path'],provenance.get('saved_run_product'))
                if saved is not None:
                    proof,product,parent=saved
                    if state['signal_linearity']!=product['signal_linearity']:
                        raise ValueError('Saved product path, content identity or signal state differs from its published evidence')
                    bindings[fid]['expected_sha256']=product['sha256']
                    bindings[fid]['saved_run_product']=deepcopy(proof)
                    for warning in parent_qualifications(parent):warnings.append(issue('derived_source_qualification',field,warning))
                    if finishing and (product['stats']['minimum']<0 or product['stats']['maximum']>1):
                        permitted=(recipe.get('finishing_range_policy',{}).get('mode')=='reversible_power2'
                            and state['signal_linearity']=='linear' and product['stats']['minimum']>=0)
                        if not permitted:
                            errors.append(issue('native_range',field,'Native PixInsight finishing requires normalized [0,1] input. This saved scientific product contains unsupported values; choose an explicit reversible working copy for nonnegative linear inputs or retain the original values. No clipping or implicit rescaling is applied.'))

            except (OSError,ValueError,KeyError,TypeError) as exc:
                errors.append(issue('saved_product_binding',field+'.provenance.saved_run_product',str(exc)))
            # The caller may select a catalog symlink alias. resolve() has
            # already described the canonical file; its known limitations must
            # follow that identity while the binding retains the requested ID.
            canonical_id=row['id']
            if canonical_id in curated:
                try:
                    from folder_inspector import _inspect
                    observed=_inspect(row,curated)
                    if observed and observed['state']['signal_linearity']=='nonlinear' and state['signal_linearity']=='linear':
                        errors.append(issue('source_state_conflict',field+'.declared_state.signal_linearity','Current source evidence records nonlinear processing; an old linear declaration cannot override it.'))
                    if observed and observed['curated']:
                        evidence=curated[canonical_id]
                        bindings[fid]['historical_evidence_sha256']=hashlib.sha256(json.dumps(evidence,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
                        limits=list(evidence.get('limitations',[]))+list(evidence.get('unresolved',[]))+list(observed.get('warnings',[]))
                        for warning in dict.fromkeys(map(str,limits)):
                            warnings.append(issue('derived_source_qualification',field,warning))
                    else:
                        claims=[provenance.get(k,{}) for k in ['processing_stage','signal_linearity']]
                        automated=any(isinstance(c,dict) and str(c.get('source','')).startswith('curated') for c in claims)
                        message='Historical declarations do not match the current source identity. Replace stale automatic declarations with current source-state evidence.'
                        (errors if automated else warnings).append(issue('historical_evidence_stale',field,message))
                except (OSError,ValueError,KeyError,TypeError) as exc:
                    errors.append(issue('historical_source_read',field,'Current historical-source evidence could not be checked: '+str(exc)))
            if recipe['registration']['method']=='astrometric_sip':
                try:
                    from astrometric_registration import source_solve_hints
                    bindings[fid]['astrometric_source_hints']=source_solve_hints(row['path'])
                except (ImportError,OSError,ValueError,KeyError,TypeError) as exc:
                    errors.append(issue('sip_metadata',field+'.frame_ids','Current source cannot supply unambiguous SIP solve hints: '+str(exc)))
            planes=row.get('planes',1)
            layout=state['channel_layout']
            if layout=='unknown':errors.append(issue('layout_unknown',field+'.declared_state.channel_layout','Declare the actual pixel layout.'))
            required_layout='RGB' if pair or finishing and channel!='L' and mode!='Mono' or mode=='OSC' and stage!='raw' else 'CFA' if mode=='OSC' else 'mono'
            if layout!=required_layout:errors.append(issue('layout',field+'.declared_state.channel_layout',channel+': this route requires '+required_layout+' pixels.'))
            if layout=='RGB' and planes!=3:errors.append(issue('layout',field,channel+': declared RGB input is not three-plane color'))
            if layout in {'mono','CFA'} and planes!=1:errors.append(issue('layout',field,channel+': selected image is not a single plane'))
            if layout=='CFA' and not row.get('bayer'):errors.append(issue('cfa_unknown',field,channel+': CFA pattern and origin must be known'))
            if pair and layout!='RGB':errors.append(issue('layout',field,channel+': this pair route requires supplied RGB composites'))
            if pair and stage!='integrated':errors.append(issue('unsupported_family',field,channel+': raw dual-band pair extraction is not yet verified; use supplied integrated HO/SO RGB inputs'))
            selected.append(row['path'])
        c={'name':channel,'lights':selected,'input_stage':stage,'input_state':deepcopy(state),'state_provenance':deepcopy(provenance)}
        cal=calibrations.get(channel,calibrations.get(item.get('id'),{}))
        for role in ['bias','dark','flat','darkflat']:
            setting=cal.get(role,{})
            if not isinstance(setting,dict):
                errors.append(issue('type',f'calibration.{channel}.{role}',role+' must be a calibration object'));setting={}
            frame_ids=setting.get('frame_ids',[])
            if not isinstance(frame_ids,list):errors.append(issue('type',f'calibration.{channel}.{role}',role+' frame IDs must be a list'));frame_ids=[]
            paths=[]
            for fid in frame_ids:
                row=resolve(fid,f'calibration.{channel}.{role}')
                if row:
                    if row.get('signal_linearity')=='nonlinear':
                        errors.append(issue('calibration_state',f'calibration.{channel}.{role}','Current primary header/history records nonlinear processing; this source cannot be applied as linear '+role+': '+row['name']))
                    from calibration_edges import convention_conflict
                    conflict=convention_conflict(row,role,setting)
                    if conflict:errors.append(issue('known_calibration_convention',f'calibration.{channel}.{role}.convention',conflict))
                    if row.get('calibration_unit_status') in {'ambiguous','invalid','unknown'}:
                        errors.append(issue('calibration_units',f'calibration.{channel}.{role}',row.get('calibration_unit_evidence',{}).get('reason','Calibration source numerical domain is not defined.')))
                    observed=row.get('role');origin=row.get('metadata_evidence',{}).get('role',{}).get('origin')
                    accepted={role,'dark'} if role=='darkflat' else {role}
                    if origin=='header' and observed not in accepted:
                        errors.append(issue('calibration_role',f'calibration.{channel}.{role}','Header declares '+str(observed)+' rather than '+role+': '+row['name']))
                    paths.append(row['path'])
            c[role]={'kind':setting.get('kind','master'),'files':paths,'convention':setting.get('convention')}
            if paths and stage!='raw':errors.append(issue('double_calibration',f'calibration.{channel}.{role}',channel+': do not calibrate already calibrated/integrated inputs again'))
            if paths and role in {'dark','darkflat'} and setting.get('convention') not in {'raw_includes_bias','bias_subtracted'}:
                errors.append(issue('dark_convention',f'calibration.{channel}.{role}.convention','Declare whether the dark contains bias'))
            if paths and role=='flat' and setting.get('kind','master')=='master' and setting.get('convention')!='calibrated_normalized':
                errors.append(issue('flat_convention',f'calibration.{channel}.{role}.convention','Declare that the supplied flat master was calibrated and normalized'))
        c['dark_mode']='bias_subtracted' if c['dark']['convention']=='bias_subtracted' else 'contains_bias'
        c['darkflat_mode']='bias_subtracted' if c['darkflat']['convention']=='bias_subtracted' else 'contains_bias'
        if c['dark_mode']=='bias_subtracted' and c['dark']['files'] and not c['bias']['files']:
            errors.append(issue('bias_required',f'calibration.{channel}.bias','A bias-subtracted dark requires a compatible bias'))
        if c['darkflat_mode']=='bias_subtracted' and c['darkflat']['files'] and not c['bias']['files']:
            errors.append(issue('bias_required',f'calibration.{channel}.bias','A bias-subtracted dark-flat requires a compatible bias to calibrate the raw flats exactly once'))
        diagnostic_reason=cal.get('incomplete_calibration_reason','')
        if not isinstance(diagnostic_reason,str):
            errors.append(issue('type',f'calibration.{channel}.incomplete_calibration_reason','The incomplete-calibration reason must be text'))
            diagnostic_reason=''
        diagnostic_reason=diagnostic_reason.strip()
        if stage=='raw' and (not c['flat']['files'] or not(c['dark']['files'] or c['bias']['files'])):
            if not diagnostic_reason:
                errors.append(issue('calibration_missing',f'calibration.{channel}','Raw input requires a flat and dark/bias, or an explicit scoped incomplete-calibration diagnostic reason'))
        # Meeting the minimal executable combination does not establish complete
        # physical calibration. Preserve every explicit raw diagnostic limitation.
        if stage=='raw' and diagnostic_reason:
            warnings.append(issue('incomplete_calibration',f'calibration.{channel}',channel+': diagnostic calibration is incomplete: '+diagnostic_reason))
        if stage=='raw':
            for role,paths in [('science',selected)]+[(r,c[r]['files']) for r in ['bias','dark','flat','darkflat']]:
                unrecorded=[p for p in paths if records.get(p,{}).get('calibration_unit_status')=='native_encoding_assumption']
                if unrecorded:warnings.append(issue('calibration_unit_assumption',f'calibration.{channel}.{role}',channel+' '+role+': '+str(len(unrecorded))+' selected source(s) lack documentary numerical-scale evidence (missing/count BUNIT does not establish floating normalization). Native decoder input-domain convention is assumed; physical unit identity and scale are not certified. No implicit conversion is added. Exact sources remain in the execution manifest.'))
        # An override can explain an unknown field. It cannot change known
        # structural metadata. Keep originals separately for the later matcher.
        for override in cal.get('overrides',[]):
            if not isinstance(override,dict) or not override.get('reason') or not override.get('field') or not override.get('frame_id'):
                errors.append(issue('override_reason',f'calibration.{channel}.overrides','Each metadata override needs a frame, field and reason'));continue
            fid=override['frame_id'];row=resolve(fid,f'calibration.{channel}.overrides')
            if row:overrides.setdefault(row['path'],{})[override['field']]=deepcopy(override)
        execution_channels.append(c)
    # Apply declarations once across the complete resolved graph before binding
    # diagnostic decisions. Known observed values never become unknown/matching.
    for c in execution_channels:
        if finishing or pair:continue
        paths=c['lights']+[p for role in ['bias','dark','flat','darkflat'] for p in c[role]['files']]
        for path in dict.fromkeys(paths):
            row=records.get(path)
            if row is None:continue
            for key,ov in overrides.get(path,{}).items():
                declared=ov.get('declared_value')
                if declared is None:continue
                original=row.get(key)
                if original not in ('',None) and str(original).casefold()!=str(declared).casefold():
                    errors.append(issue('known_metadata_conflict','calibration.'+c['name']+'.overrides','Cannot replace known '+key+' for '+row['name']))
                elif original in ('',None):
                    row.setdefault('original_parsed_values',{})[key]=original
                    row[key]=declared
                    row.setdefault('declared_metadata',{})[key]=deepcopy(ov)
    # Full compatibility is checked before the legacy execution shim receives
    # its internal accepted-uncertainty flag. No public blanket bypass exists.
    from engine import metadata_match,diagnostic_temperature_reason
    calibration_report=None;accepted_fields=set()
    policy=recipe.get('calibration_policy',{})
    if policy.get('mode')=='diagnostic':
        from calibration_decisions import build_report,evaluate_acceptance,accepted_pair_fields,calibration_route
        calibration_report=build_report(execution_channels,records,bindings,route=calibration_route(recipe),matcher=metadata_match)
        decision=evaluate_acceptance(calibration_report,policy)
        errors.extend(decision['errors']);warnings.extend(decision['warnings'])
        if not decision['errors']:
            accepted_fields=accepted_pair_fields(calibration_report,decision['accepted_ids'])
    for index,c in enumerate(execution_channels):
        if finishing or pair:continue
        selected=[records[p] for p in c['lights'] if p in records]
        if not selected:continue
        light=selected[0];input_item=recipe['inputs'][index]
        assumptions=input_item.get('provenance',{}).get('metadata_assumptions',{})
        if not isinstance(assumptions,dict):assumptions={}
        def reason_for(row,key):
            key='filter' if key.startswith('filter ') else key
            ov=overrides.get(row['path'],{}).get(key,{})
            assumed=assumptions.get(key,{}) if row['path'] in c['lights'] else {}
            if isinstance(assumed,str):assumed={'reason':assumed}
            return str(ov.get('reason') or (assumed.get('reason') if isinstance(assumed,dict) else '') or '')
        def calibration_match(target,source,role):
            bad,unknown=metadata_match(target,source,role)
            return [m for m in bad if (c['name'],target['path'],source['path'],role,m.split(':',1)[0]) not in accepted_fields],unknown
        for other in selected[1:]:
            mismatch,missing=metadata_match(light,other,'dark')
            if diagnostic_temperature_reason(c):
                thermal=[m for m in mismatch if m.startswith('temperature:')]
                mismatch=[m for m in mismatch if not m.startswith('temperature:')]
                if thermal:warnings.append(issue('diagnostic_temperature',f'inputs.{index}',c['name']+': uncalibrated diagnostic retains measured temperature differences; no temperature-equivalent calibration is claimed.'))
            if light.get('filter') and other.get('filter') and light['filter']!=other['filter']:mismatch.append('mixed filters')
            if mismatch:errors.append(issue('mixed_acquisition',f'inputs.{index}','Split incompatible acquisitions: '+'; '.join(mismatch)))
            if c['input_stage']=='raw':
                for key in missing:
                    if not(reason_for(light,key) or reason_for(other,key)):
                        errors.append(issue('metadata_unknown',f'inputs.{index}.provenance.metadata_assumptions',c['name']+': explain unknown '+key+' for selected raw lights'))
        if c['input_stage']!='raw':continue
        for role in ['bias','dark','flat','darkflat']:
            rows=[records[p] for p in c[role]['files'] if p in records]
            target=light;check_role=role
            if role=='darkflat':
                flats=c['flat']['files']
                if not flats or c['flat']['kind']!='raw':
                    if rows:errors.append(issue('unused_darkflat','calibration.'+c['name']+'.darkflat','Dark-flat requires raw flats'))
                    continue
                target=records[flats[0]];check_role='dark'
            for row in rows:
                targets=[records[p] for p in c['flat']['files'] if p in records] if role=='darkflat' else selected
                mismatch=[];missing=[]
                for target in targets:
                    bad,unknown=calibration_match(target,row,check_role);mismatch.extend(bad);missing.extend(unknown)
                    # Reasons belong to this actual pair, not the last target
                    # encountered in an aggregated family comparison.
                    for key in unknown:
                        reason=reason_for(row,key) or reason_for(target,key)
                        if not reason:errors.append(issue('metadata_unknown','calibration.'+c['name']+'.'+role,c['name']+' '+role+': unknown '+key+' needs a scoped evidence/reason'))
                        else:warnings.append(issue('calibration_assumption','calibration.'+c['name']+'.'+role,key+': '+reason))
                mismatch=list(dict.fromkeys(mismatch));missing=list(dict.fromkeys(missing))
                if mismatch:errors.append(issue('calibration_mismatch','calibration.'+c['name']+'.'+role,'Incompatible '+role+': '+'; '.join(mismatch)))
            for row in rows[1:]:
                mismatch,missing=metadata_match(rows[0],row,'dark')
                if mismatch:errors.append(issue('mixed_calibration','calibration.'+c['name']+'.'+role,'Do not mix calibration acquisitions: '+'; '.join(mismatch)))
        if c['flat']['kind']=='raw' and c['flat']['files'] and not(c['bias']['files'] or c['darkflat']['files']):
            errors.append(issue('flat_calibration_required','calibration.'+c['name']+'.flat','Raw flats require compatible bias or dark-flat'))
        from calibration_edges import bias_correction_edges
        for target_role,target_path,bias_path in bias_correction_edges(c):
            if target_path not in records or bias_path not in records:continue
            target,bias=records[target_path],records[bias_path]
            mismatch,missing=calibration_match(target,bias,'bias')
            field='calibration.'+c['name']+'.bias'
            label='bias → raw '+target_role+' ('+bias['name']+' → '+target['name']+')'
            if mismatch:
                errors.append(issue('calibration_dependency_mismatch',field,'Incompatible calibration dependency '+label+': '+'; '.join(mismatch)))
                break  # Block on the first direct conflict; never dispatch it.
            blocked=False
            for key in missing:
                reason=reason_for(bias,key) or reason_for(target,key)
                if not reason:
                    errors.append(issue('metadata_unknown',field,label+': unknown '+key+' needs a scoped calibration-frame evidence/reason'))
                    blocked=True
                else:warnings.append(issue('calibration_assumption',field,label+' · '+key+': '+reason))
            if blocked:break
    group_contract=None
    if recipe['integration']['strategy']=='groups':
        from grouped_integration import resolve_group_contract
        original_records={}
        for item in recipe['inputs']:
            for fid in item['frame_ids']:
                binding=bindings.get(fid)
                if binding and binding['path'] in records:
                    row=deepcopy(records[binding['path']])
                    row.update(row.pop('original_parsed_values',{}))
                    original_records[fid]=row
        try:
            group_contract=resolve_group_contract(recipe,original_records)
            for warning in group_contract['qualifications']:
                warnings.append(issue('group_qualification','groups',warning))
            assumptions=recipe['inputs'][0].get('provenance',{}).get('metadata_assumptions',{})
            if not isinstance(assumptions,dict):assumptions={}
            for fid,fields in group_contract.get('metadata_unknowns',{}).items():
                for key in fields:
                    key='filter' if key.startswith('filter ') else key
                    evidence=assumptions.get(key)
                    reason=evidence if isinstance(evidence,str) else evidence.get('reason','') if isinstance(evidence,dict) else ''
                    if not isinstance(reason,str) or not reason.strip():
                        errors.append(issue('metadata_unknown','inputs.0.provenance.metadata_assumptions.'+key,'Grouped source '+fid+': explain unknown '+key+'; equality is not proved.'))
        except RecipeError as exc:errors.extend(exc.errors)
    sp=recipe['spcc'];coord=sp.get('coordinates') or {};nb=sp.get('narrowband') or {};responses=sp.get('responses') or {}
    if sp['enabled']:
        if sp['response_basis']=='unrecorded' or not sp['response_evidence'].strip():
            errors.append(issue('response_evidence','spcc.response_evidence','Record the basis and source of the complete sensor/filter response, or explicitly choose an assumed diagnostic model.'))
        if len(sp['response_evidence'])>3000:
            errors.append(issue('response_evidence','spcc.response_evidence','Response evidence must be no longer than 3000 characters.'))
        if sp['response_basis']=='assumed':
            warnings.append(issue('response_assumption','spcc.response_basis','SPCC uses an assumed sensor/filter response model; actual acquisition responses are not fully established. This is a model diagnostic, not validated physical color. Evidence: '+sp['response_evidence']))
        if pair:errors.append(issue('effective_response_unverified','spcc.enabled','Direct SPCC on extracted OSC-pair SHO/HOO requires verified effective channel responses. Original OSC R/G/B curves do not match the remapped red/red/combined-G-B signals. Preserve the strict line-map baseline; do not substitute an incorrect response.'))
        if finishing:errors.append(issue('requires_linear','spcc.enabled','Run SPCC on a separate linear color baseline before finishing'))
        for key in ['ra_deg','dec_deg','focal_mm','pixel_um']:
            if coord.get(key) is None:errors.append(issue('required','spcc.coordinates.'+key,'SPCC requires '+key.replace('_',' ')))
        if not sp.get('sensor'):errors.append(issue('required','spcc.sensor','Choose the actual sensor response'))
        if mode in {'HOO','SHO'}:
            for channel in (['h','o','s'] if mode=='SHO' else ['h','o']):
                if nb.get(channel+'_bandwidth_nm') is None:errors.append(issue('required','spcc.narrowband.'+channel+'_bandwidth_nm','Enter the actual '+channel.upper()+' bandpass width'))
            if not nb.get('assumption'):errors.append(issue('response_evidence','spcc.narrowband.assumption','Record filter evidence and the ideal rectangular bandpass approximation'))
        if mode=='HOO' and recipe['composition'].get('hoo_green_ha',0):errors.append(issue('response_mismatch','composition.hoo_green_ha','Pure H/O/O is required for matching narrowband SPCC'))
        if recipe['composition'].get('matrix') is not None:errors.append(issue('response_mismatch','composition.matrix','Custom channel mixing changes effective responses; keep the SPCC baseline on its literal channel mapping.'))
    if recipe['composition'].get('matrix') is not None and mode in {'Mono','OSC'}:
        errors.append(issue('layout','composition.matrix','Custom matrices currently require supplied mono science channels.'))
    opts={
        'reference':recipe['registration']['reference'],'transform':recipe['registration']['transform'],
        'local_registration_sequence':recipe['registration'].get('local_registration_sequence',''),
        'registration_method':recipe['registration']['method'],'sip_order':recipe['registration']['sip_order'],
        'solve_timeout_seconds':recipe['registration']['solve_timeout_seconds'],
        'interpolation':recipe['registration']['interpolation'],'star_sigma':recipe['registration']['star_sigma'],
        **{k:recipe['integration'][k] for k in ['normalization','rejection','sigma_low','sigma_high','weight','keep_percent']},
        'memory_ratio':recipe['resources']['siril_memory_ratio'],'threads':recipe['resources']['threads'],
        'crop_margin':recipe['crop_policy']['margin_px'],'minimum_retained_fraction':recipe['crop_policy']['minimum_retained_fraction'],
        'target_roi':recipe['crop_policy'].get('target_roi'),'spcc':sp['enabled'],'sensor':sp.get('sensor') or '',
        'white_reference':sp['white_reference'],'ra':str(coord['ra_deg']) if coord.get('ra_deg') is not None else '',
        'dec':str(coord['dec_deg']) if coord.get('dec_deg') is not None else '',
        'focal':coord.get('focal_mm'),'pixel_size':coord.get('pixel_um'),
        'h_bw':nb.get('h_bandwidth_nm'),'o_bw':nb.get('o_bandwidth_nm'),'s_bw':nb.get('s_bandwidth_nm'),
        'h_wl':nb.get('h_wavelength_nm',656.28),'o_wl':nb.get('o_wavelength_nm',500.7),'s_wl':nb.get('s_wavelength_nm',672.4),
        'hoo_green_ha':recipe['composition'].get('hoo_green_ha',0),
        'dark_mode':'contains_bias','allow_uncalibrated':True,'accept_unknown_metadata':True,
        **{k:responses.get(k) or '' for k in ['red_filter','green_filter','blue_filter','osc_filter','osc_lpf']},
        'spcc_timeout':sp['timeout_seconds'],'catalog_policy':sp['catalog_policy'],
        'response_basis':sp['response_basis'],'response_evidence':sp['response_evidence'],
        'limit_magnitude':sp.get('limit_magnitude'),
    }
    passes=recipe['background_passes'];first=passes[0] if passes else {}
    opts.update(background=bool(passes),background_engine=first.get('backend','none'),
                background_smoothing=first.get('smoothing',.9),graxpert_model=first.get('model','1.0.1'),
                background_degree=first.get('degree',1),background_samples=first.get('samples',20),background_tolerance=first.get('tolerance',1))
    if recipe.get('finishing_range_policy',{}).get('mode')=='reversible_power2':
        warnings.append(issue('finishing_range_qualification','finishing_range_policy','Explicit reversible power-of-two working copies precede native finishing where required. RGB uses a common scale; independent L has its own scale. Original scientific baselines remain unchanged. Full inverse float32 bit identity is required. Fresh AutoSTF is not scale-invariant; this changes its mechanical rendition and does not calibrate physical units or colors.'))
    warnings=list({json.dumps(w,sort_keys=True):w for w in warnings}.values())
    config={'name':recipe['name'],'mode':mode,'input_stage':execution_channels[0]['input_stage'] if execution_channels else 'integrated',
            'channels':execution_channels,'options':opts,'public_recipe':recipe,'background_passes':deepcopy(passes),
            'pair_inputs':pair,'pair_contributions':pair_contributions,'workflow':recipe['workflow'],'metadata_overrides':overrides,
            'registration_backend':recipe['registration']['backend'],'integration':deepcopy(recipe['integration']),
            'finishing':deepcopy(recipe['finishing']),'finishing_range_policy':deepcopy(recipe.get('finishing_range_policy',{'mode':'strict','version':'f32-v1'})),'source_bindings':bindings,'group_contract':deepcopy(group_contract),
            'scientific_qualifications':deepcopy([w for w in warnings if w.get('code') in {'incomplete_calibration','calibration_assumption','calibration_unit_assumption','diagnostic_temperature','derived_source_qualification','response_assumption','group_qualification','approximate_calibration','finishing_range_qualification'}])}
    if calibration_report is not None:
        config['calibration_decisions']=deepcopy(calibration_report)
    return {'recipe':recipe,'recipe_hash':recipe_hash(recipe),'execution':config,
            'errors':errors,'warnings':warnings,'records':records,'source_identity':bindings,'states':states,
            **({'calibration_review':calibration_report} if calibration_report is not None else {})}
