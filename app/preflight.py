"""Immutable v2 preflights: scientific blockers are persistent structured data."""
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import time
import uuid
from schema import issue,RecipeError,normalize_recipe,needs_lrgb2
from domain import prepare_recipe,refreshed_source_records
from provenance import atomic_json
from catalog import PROJECT

PREFLIGHTS={}
LRGB2_READY=True  # Enable only after independent range/target/native integration review.
APPROXIMATE_CALIBRATION_READY=True  # Reviewed controls/native proof; actual HTML/product acceptance remains open.


def finishing_state_errors(recipe,states,caps):
    """Track the main and independent L branches separately; predictions are not pixel proof."""
    errors=[]
    current=(states.get('image') or states.get('RGB') or {}).get('signal_linearity') if recipe['workflow']=='finishing' else 'linear'
    luminance=states.get('L',{}).get('signal_linearity')
    for index,op in enumerate(recipe['finishing']):
        if not isinstance(op,dict) or not op.get('enabled',True):continue
        process=op.get('process');cap=caps.get(process)
        if not cap:continue
        field=f'finishing.{index}';target=op.get('target','main')
        signal=luminance if target=='L' else current
        if target=='L' and (process!='AutoSTFHistogramTransformation' or recipe['workflow']!='finishing'
                or recipe['composition']['mode']!='LRGB' or states.get('L',{}).get('channel_layout')!='mono'):
            errors.append(issue('finishing_target',field+'.target','An L-targeted automatic stretch requires the separate declared mono L in LRGB finishing.'))
        if signal not in cap['input_states']:
            errors.append(issue('input_state',field,process+' requires '+ '/'.join(cap['input_states'])+' input at this step; current '+target+' state is '+str(signal)))
        if process=='LRGBCombination' and luminance!='nonlinear':
            errors.append(issue('input_state',field,'LRGBCombination requires a separately nonlinear luminance; stretching RGB does not stretch L.'))
        if process=='AutoSTFHistogramTransformation' and recipe['workflow']!='finishing':
            errors.append(issue('stretch_branch',field,'Create an explicit finishing branch from the preserved linear product for automatic STF stretch.'))
        if target=='L':luminance=cap.get('output_signal_linearity',luminance)
        else:current=cap.get('output_signal_linearity',current)
    if recipe['workflow']=='finishing' and recipe['output_intent'].get('signal_linearity')!=current:
        errors.append(issue('output_state','output_intent.signal_linearity','The requested output state must match the selected native main sequence: '+str(current)))
    return errors


def check_recipe(value,catalog,allowed_roots):
    from engine import validate
    from pixinsight_adapter import capability_list,normalize_parameters,runtime_readiness
    try:
        normalized=normalize_recipe(value)
        if normalized.get('processing_family')=='rendered_rgb':
            from rendered_jobs import check_rendered_recipe
            public=check_rendered_recipe(normalized,catalog,allowed_roots)
            execution=public.pop('_execution',None);evidence=public.pop('_evidence',None)
            if public['ok']:
                ident=uuid.uuid4().hex
                entry={'id':ident,'created':time.time(),'recipe':deepcopy(normalized),'recipe_hash':public['recipe_hash'],
                    'execution':deepcopy(execution),'evidence':deepcopy(evidence),'public':deepcopy(public)}
                PREFLIGHTS[ident]=entry
                atomic_json(PROJECT/'diagnostics/preflights'/(ident+'.json'),entry,immutable=True)
                public['preflight_id']=ident
            return public
        result=prepare_recipe(normalized,catalog,allowed_roots)
    except RecipeError as exc:return {'ok':False,'errors':exc.errors,'warnings':[],'steps':[]}
    recipe=result['recipe'];config=result['execution'];errors=result['errors'];warnings=result['warnings']
    mode=recipe['composition']['mode'];finishing=recipe['workflow']=='finishing'
    uses_lrgb2=needs_lrgb2(recipe)
    if uses_lrgb2 and not LRGB2_READY:
        errors.append(issue('finishing_lrgb_unverified','finishing','Paired L/RGB preparation is undergoing native verification. Keep the preserved baselines; no new processing has started.'))

    if recipe.get('calibration_policy',{}).get('mode')=='diagnostic' and not APPROXIMATE_CALIBRATION_READY:
        errors.append(issue('calibration_policy_unverified','calibration_policy','Approximate calibration is being verified. Strict matching remains available; no mismatch permission has been applied.'))
    if recipe['spcc']['enabled']:
        try:
            import spectral_catalog
            from engine import SPCC_LOCAL_ROUTE_READY
            if not SPCC_LOCAL_ROUTE_READY or not hasattr(spectral_catalog,'ensure_catalog'):raise ImportError('not ready')
        except ImportError:
            errors.append(issue('catalog_adapter_pending','spcc.enabled','Verified local spectral-catalog preparation is being connected. No unsafe remote cache path will be used.'))
    if recipe['registration']['backend']!='siril' or recipe['integration']['backend']!='siril' or recipe['spcc']['backend']!='siril':
        errors.append(issue('backend_unverified','backend','This PixInsight preprocessing backend is constructor-probed but not yet verified for execution. Siril remains the verified preprocessing route.'))
    if recipe['integration']['strategy']=='groups':
        from engine import GROUPED_INTEGRATION_READY
        if not GROUPED_INTEGRATION_READY:
            errors.append(issue('grouping_pending','integration.strategy','Grouped integration is being verified against explicit membership, native means and count-weight receipts. Single integration is available.'))
    for index,bg in enumerate(recipe['background_passes']):
        field=f'background_passes.{index}'
        if not isinstance(bg,dict):errors.append(issue('type',field,'Background pass must be an object'));continue
        scope=bg.get('scope');placement=bg.get('placement');selector=bg.get('selector',{})
        wanted=[x.get('channel') for x in recipe['inputs']]
        if result['execution']['pair_inputs']:wanted=['S','H','O'] if mode=='SHO' else ['H','O']
        if scope=='group':
            names=selector.get('groups',[]);valid=[g['id'] for g in recipe['groups']]
            if recipe['integration']['strategy']!='groups':errors.append(issue('missing_dependency',field,'Group background extraction requires explicit grouped integration.'))
            if not isinstance(names,list) or not names or len(set(map(str,names)))!=len(names) or any(n not in valid for n in names):
                errors.append(issue('background_selector',field+'.selector','Choose nonempty unique group IDs from the reviewed memberships.'))
            if placement!='after_integration':errors.append(issue('background_placement',field+'.placement','Group background extraction requires after_integration.'))
        elif scope in {'channel','aligned_channels'}:
            names=selector.get('channels',[])
            if not isinstance(names,list) or not names or len(set(map(str,names)))!=len(names) or any(n not in wanted for n in names):
                errors.append(issue('background_selector',field+'.selector','Select nonempty, unique science channel IDs from '+', '.join(wanted)))
            expected='after_integration' if scope=='channel' else 'after_alignment'
            if placement!=expected:errors.append(issue('background_placement',field+'.placement',scope+' requires '+expected))
            if finishing:errors.append(issue('background_placement',field,'The finishing workflow uses finishing scope.'))
            if scope=='channel' and recipe['crop_policy'].get('target_roi'):
                errors.append(issue('roi_grid',field,'A protected common-reference ROI cannot be applied to pre-alignment channel crops. Use the aligned-channel pass instead.'))
        elif scope=='composed':
            expected='composition' if placement=='after_composition' else 'spcc' if placement=='after_spcc' else None
            if not expected or selector.get('artifact_id')!=expected:errors.append(issue('background_selector',field,'Composed scope requires artifact_id composition / after_composition or spcc / after_spcc.'))
            if placement=='after_spcc' and not recipe['spcc']['enabled']:errors.append(issue('missing_dependency',field,'The requested SPCC output does not exist when SPCC is disabled.'))
            if finishing:errors.append(issue('background_placement',field,'Use finishing scope for processed input.'))
            if placement=='after_spcc':warnings.append(issue('post_spcc_background',field,'This derived background pass changes the SPCC baseline. The original calibrated baseline is preserved.'))
        elif scope=='finishing':
            if placement!='after_finishing' or selector.get('artifact_id')!='finishing':errors.append(issue('background_selector',field,'Finishing scope requires artifact_id finishing and placement after_finishing.'))
        else:errors.append(issue('background_scope',field,'Choose a supported background scope.'))
        try:
            if not 0<=float(bg.get('smoothing',.9))<=1:raise ValueError()
        except (ValueError,TypeError):errors.append(issue('range',field+'.smoothing','Background smoothing must be between 0 and 1'))
        if bg.get('backend') not in {'graxpert','siril'}:errors.append(issue('backend',field,'Choose actual GraXpert or Siril background extraction'))
        if bg.get('backend')=='graxpert':
            try:
                from graxpert_adapter import _model_path,numeric_backend_readiness
                _model_path(bg.get('model','1.0.1'))
                ready=numeric_backend_readiness()
                if not ready['ready']:errors.append(issue('numeric_backend_missing',field,ready['reason']))
            except Exception as exc:errors.append(issue('model_missing',field,str(exc)))
            if bg.get('provider','cpu')!='cpu':errors.append(issue('provider_unverified',field,'CoreML model execution has not yet been verified for this workflow. CPU is available.'))
    caps={r['id']:r for r in capability_list()};runtime_checks=[]
    errors.extend(finishing_state_errors(recipe,result['states'],caps))
    for index,operation in enumerate(recipe['finishing']):
        if not isinstance(operation,dict):errors.append(issue('type',f'finishing.{index}','Operation must be an object'));continue
        if not operation.get('enabled',True):continue
        process=operation.get('process');cap=caps.get(process)
        if not cap:errors.append(issue('process',f'finishing.{index}','Unknown native process'));continue
        if cap['status']!='verified_execution':errors.append(issue('native_unverified',f'finishing.{index}',process+': '+cap['reason']))
        try:
            parameters=normalize_parameters(process,operation.get('parameters',{}))
            if process in {'BlurXTerminator','NoiseXTerminator','StarXTerminator'}:
                readiness=runtime_readiness(process,parameters);runtime_checks.append(readiness)
                if not readiness['ready']:
                    errors.append(issue('native_runtime_unavailable',f'finishing.{index}',process+': '+readiness['reason']))
        except Exception as exc:errors.append(issue('parameters',f'finishing.{index}',str(exc)))
        if process=='LRGBCombination':warnings.append(issue('alignment_required',f'finishing.{index}','Luminance and RGB must already share a geometry. Independent distributed-star QA must pass at execution before fusion.'))
        if process=='SCNR' and mode=='SHO':warnings.append(issue('mapped_signal',f'finishing.{index}','SHO green contains mapped Ha signal; selective suppression is an explicit presentation change.'))
    if finishing:
        if not any(x.get('enabled',True) for x in recipe['finishing']):errors.append(issue('required','finishing','Choose at least one native finishing process'))
        steps=['Import the declared processed image without recalibration']+[x['process'] for x in recipe['finishing'] if x.get('enabled',True)]+['Validate and preserve the processed branch']
    elif not result['execution']['pair_inputs']:
        legacy=validate(config,allowed_roots,record_overrides=result['records'])
        errors.extend(issue('native_precondition','recipe',str(m)) for m in legacy['errors'])
        warnings.extend(issue('review','recipe',str(m)) for m in legacy['warnings'])
        steps=legacy['steps']
    else:
        steps=['Audit and align the two RGB parent masters','Verify common support and crop','Extract documented H/S/O contributions','Validate strict line-map composition']
    from plan import build_plan
    plan=[];plan_hash=None
    capacity=None
    if not errors:
        from resources import finishing_lrgb_capacity
        try:capacity=finishing_lrgb_capacity(config,path=PROJECT)
        except (ValueError,OSError,TypeError) as exc:
            errors.append(issue('capacity_unavailable','finishing','Cannot inspect finishing input/storage capacity: '+str(exc)))
    if not errors:
        plan,plan_hash=build_plan(recipe)
        steps=[n['label'] for n in plan]
    public={k:v for k,v in result.items() if k not in {'execution','records','states','recipe'}}
    public.update(ok=not errors,normalized_recipe=recipe,revision=recipe['revision'],errors=errors,warnings=warnings,steps=steps,plan=plan,
                  refreshed_records=refreshed_source_records(result['records'],result['source_identity']),
                  runtime_readiness_checks=runtime_checks,
                  plan_hash=plan_hash,estimated_resources={'policy':'one shared heavy stage','full_source_hash':'before native execution','pixel_peak':'stage-dependent; not yet benchmarked'})
    if capacity is not None:public['estimated_resources']['finishing_capacity']=capacity
    if not errors:
        ident=uuid.uuid4().hex
        entry={'id':ident,'created':time.time(),'recipe':deepcopy(recipe),'recipe_hash':result['recipe_hash'],
               'execution':deepcopy(config),'evidence':deepcopy(result),'public':deepcopy(public)}
        PREFLIGHTS[ident]=entry
        atomic_json(PROJECT/'diagnostics'/'preflights'/(ident+'.json'),entry,immutable=True)
        public['preflight_id']=ident
    return public
