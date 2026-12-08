"""Narrow source-bound continuation of ordinary shared geometry.

No legacy/root diagnostic cache, source remapping, payload IO, geometry call or
QA rerun in prepare. Runtime uses the normal Job's fresh full source audit.
"""
from pathlib import Path
from copy import deepcopy
import hashlib
import json
import re

POLICY = 'ordinary-shared-geometry-resume-v1'
CONTEXT_POLICY = 'bound-shared-geometry-source-v1'
METHOD = 'shared_panel_photometric_gmm'
VERSION = 'shared-photometric-gmm-v1'
SHARED_POLICY = 'shared-panel-two-L-native-overlap-v1'
ROW_FIELDS = ('path','sha256','kind','mask_path','mask_sha256')
BANDS = ('L','R','G','B')
KEYS = {p+'_'+b for p in ('panel1','panel2') for b in BANDS}
MAX_JSON = 32*1024**2
GEOMETRY_APP = {'shared_mosaic_jobs.py','shared_panel_astrometry.py','native_mbc.py',
 'native_shift_fit.py','native_affine_roi.py','mosaic_affine_refinement.py',
 'shared_shift_apply.py','siril_compressed_overlap.py','siril_overlap.py',
 'native_xisf.py','registration_qa.py','mosaic_output.py','native_mosaic_jobs.py'}


def canonical(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False)


def review_digest(config):
    """Bind the existing shared Review plus this server-created component."""
    from shared_mosaic_jobs import review_digest as shared_review_digest
    return hashlib.sha256(canonical({
        'shared_review_digest': shared_review_digest(config),
        'geometry_resume': config['shared_geometry_resume']
    }).encode()).hexdigest()


def _sha(value):
    if type(value) is not str or re.fullmatch('[0-9a-f]{64}',value) is None:
        raise ValueError('Exact retained content identity required')
    return value


def _stamp(path):
    s=path.stat()
    return dict(device=s.st_dev,inode=s.st_ino,bytes=s.st_size,mtime_ns=s.st_mtime_ns)


def _metadata(path,scope,expected=None):
    p=Path(path).resolve(strict=True)
    if not p.is_file() or not p.is_relative_to(scope):raise ValueError('Retained metadata escapes origin run')
    before=_stamp(p)
    with p.open('rb') as stream:raw=stream.read(MAX_JSON+1)
    if len(raw)>MAX_JSON or before!=_stamp(p):raise ValueError('Retained metadata changed/exceeds bounded profile')
    digest=hashlib.sha256(raw).hexdigest()
    if expected is not None and digest!=_sha(expected):raise ValueError('Retained metadata content changed')
    return json.loads(raw),dict(path=str(p),expected_sha256=digest,**before)


def _geometry_dependencies(mapping,project):
    app=Path(__file__).resolve().parent;result={}
    for name,digest in mapping.items():
        p=Path(name)
        if not p.is_relative_to(app) or p.name in GEOMETRY_APP:result[name]=_sha(digest)
    if not GEOMETRY_APP <= {Path(p).name for p in result}:raise ValueError('Geometry implementation identities incomplete')
    return result


def prepare_shared_geometry_resume(origin_id,config,evidence,project):
    """Amend only NEW prepared config/evidence; metadata and stat only.

    Call after normal prepare_photometric_mosaic, before Review digest/Job.
    Its normalized mosaic_request already retains resume_geometry_from.
    All required current bytes are audited by ordinary Job.audit_sources later.
    """
    if type(origin_id) is not str or re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{6}',origin_id) is None:
        raise ValueError('Choose a saved ordinary mosaic run')
    project=Path(project).resolve(strict=True);origin=(project/'runs'/origin_id).resolve(strict=True)
    if origin.parent!=project/'runs':raise ValueError('Origin is not a canonical production run')
    state,sb=_metadata(origin/'status.json',origin)
    producer,eb=_metadata(origin/'execution.json',origin)
    if state.get('id')!=origin_id or state.get('job_kind')!='mosaic' or state.get('status') not in ('failed','cancelled'):
        raise ValueError('Resume only a stopped ordinary mosaic with completed retained geometry')
    old=producer.get('mosaic_request',{});new=config['mosaic_request']
    if (old.get('method')!=METHOD or old.get('version')!=VERSION
        or new.get('method')!=METHOD or new.get('version')!=VERSION
        or old.get('panel_job_ids')!=new.get('panel_job_ids')
        or old.get('settings',{}).get('alignment')!=new.get('settings',{}).get('alignment')):
        raise ValueError('Saved geometry requires the same panels and alignment settings; choose a fresh mosaic to change them')
    for key in ('shared_mosaic_policy','shared_solver_hints','shared_original_profiles','shared_measurement_policy','mosaic_band_units'):
        if producer.get(key)!=config.get(key):raise ValueError('Original profile/hints/geometry policy differs: '+key)
    if producer.get('shared_mosaic_policy')!=SHARED_POLICY:raise ValueError('Unsupported saved geometry policy')
    if _geometry_dependencies(producer['shared_dependencies'],project)!=_geometry_dependencies(config['shared_dependencies'],project):
        raise ValueError('Geometry implementation changed; saved geometry is not compatible')
    for key in KEYS:
        before=producer['source_bindings'][key];current=config['source_bindings'][key]
        if any(before.get(f)!=current.get(f) for f in ('path','expected_sha256','header_identity')):
            raise ValueError('Selected original source identity differs from saved geometry')
    pointer=state.get('mosaic_report',{})
    if pointer.get('relative')!='shared_mosaic/report.json':raise ValueError('Ordinary shared report is missing')
    report,rb=_metadata(origin/pointer['relative'],origin,pointer['sha256'])
    if (report.get('request')!=old or report.get('sources_unchanged') is not True
        or any(report.get(k) for k in ('source_after_error','admission_after_error'))):
        raise ValueError('Retained stage lacks an unchanged source/final-audit result')
    bindings={b['path']:b for b in (sb,eb,rb)}
    def metadata(path,expected=None):
        value,binding=_metadata(path,origin,expected);bindings[binding['path']]=binding;return value
    after=metadata(origin/'source-content-after.json')
    if type(after) is not list:raise ValueError('Original after-audit is missing')
    observed={r['path']:r for r in after}
    for key in KEYS:
        source=producer['source_bindings'][key];row=observed.get(source['path'],{})
        if row.get('sha256')!=source['expected_sha256'] or row.get('unchanged') is not True:
            raise ValueError('An original lacks the retained unchanged after-audit')
    admission=metadata(origin/'shared_mosaic/admission-after.json')
    if (admission.get('status')!='passed' or admission.get('permit_held') is not True
        or len(admission.get('registries',[]))!=7 or any(r.get('status')!='clear' for r in admission['registries'])):
        raise ValueError('Origin native admission did not close cleanly')
    native_state=metadata(origin/'active-native.json')
    if native_state.get('status')!='stopped' or native_state.get('remaining_members')!=[]:
        raise ValueError('Origin native teardown is not recorded stopped')
    def component(name):
        ref=report[name];value=metadata(ref['receipt'],ref['receipt_sha256'])
        if value!={k:v for k,v in ref.items() if k not in ('receipt','receipt_sha256')}:
            raise ValueError('Bound geometry component differs from report: '+name)
        return value
    original=component('original_grid');initial=component('initial_geometry');final=component('final_geometry')
    if (original.get('policy')!='original-same-panel-four-corner-measurement-v1'
        or len(original.get('qa',{}))!=24 or set(original.get('sources',{}))!=KEYS):
        raise ValueError('Completed ordinary original-grid phase required')
    final_keys={'overlap_'+b for b in BANDS}|{p+'_'+b for p in ('panel1','panel2') for b in ('R','G','B')}
    if set(final.get('qa',{}))!=final_keys:raise ValueError('Completed ten-screen final geometry required')
    for q in list(original['qa'].values())+list(final['qa'].values()):
        if type(q.get('acceptable')) is not bool or q.get('status') not in ('passed','failed','qualified'):
            raise ValueError('Malformed retained geometry screen')
    if set(report.get('outputs_before_merge',{}))!=KEYS:raise ValueError('Complete premerge SCI/domain stage required')
    grid=report['grid'];shape=grid['shape']
    if grid.get('sha256')!=grid.get('grid_sha256'):raise ValueError('Saved grid identity differs')
    _sha(grid['sha256'])
    def artifact(path,digest):
        p=Path(path).resolve(strict=True)
        if not p.is_file() or not p.is_relative_to(origin) or str(p)!=path:raise ValueError('Derived artifact escapes canonical origin run')
        item=dict(path=str(p),expected_sha256=_sha(digest),**_stamp(p))
        if str(p) in bindings and bindings[str(p)]['expected_sha256']!=digest:raise ValueError('Conflicting retained source seal')
        bindings[str(p)]=item
    rows=deepcopy(report['outputs_before_merge'])
    for key,row in rows.items():
        if not set(ROW_FIELDS)<=set(row) or row['kind'] not in ('fits','xisf'):raise ValueError('Incomplete canonical derived row')
        artifact(row['path'],row['sha256']);artifact(row['mask_path'],row['mask_sha256'])
        if final['source_seals'].get(key)!={f:row[f] for f in ('path','sha256','mask_path','mask_sha256')}:
            raise ValueError('Final QA belongs to different derived sources')
    projection=report['projection'];pn=metadata(projection['receipt'],projection['receipt_sha256'])
    if pn.get('ok') is not True or pn.get('executed_native_L_solves')!=2 or len(pn.get('outputs',[]))!=8:
        raise ValueError('Completed native projection receipt required')
    shift=new['settings']['alignment']['common_shift']
    if shift=='native_l_translation':
        fit=report['translation_fit'];f=metadata(fit['receipt'],fit['receipt_sha256'])
        apply=report['translation_application'];a=metadata(apply['receipt'],apply['receipt_sha256'])
        if (f.get('status')!='completed_pending_independent_geometry' or a.get('status')!='completed_pending_independent_geometry'
            or f.get('array_correction')!=apply.get('array_correction') or a.get('outputs')!=rows
            or a.get('canvas_shape')!=shape or not isinstance(a.get('source_after'),list) or not a['source_after']
            or any(r.get('unchanged') is not True for r in a['source_after'])):
            raise ValueError('Completed common L shift/application evidence required')
    for band in BANDS:
        for panel in ('panel1','panel2'):
            key=panel+'_'+band;proxy=final['proxies'][key+'_overlap'];row=rows[key]
            if (proxy['box']!=final['boxes']['overlap'] or proxy['source_path']!=row['path']
                or proxy['source_sha256']!=row['sha256']):raise ValueError('Overlap proxy/full-source lineage differs')
            artifact(proxy['path'],proxy['sha256'])
        path=Path(report['final_geometry']['receipt']).parent/('qa_overlap_'+band)/'registration-qa.json'
        qa=metadata(path)
        if qa!={k:v for k,v in final['qa']['overlap_'+band].items() if k!='mosaic_overlap'}:
            raise ValueError('Standalone overlap QA differs from final component')
    geometry_root=str(Path(report['final_geometry']['receipt']).parent)
    context=dict(policy=CONTEXT_POLICY,origin_job_id=origin_id,source_root=geometry_root,
        geometry_receipt=dict(path=report['final_geometry']['receipt'],sha256=report['final_geometry']['receipt_sha256']),
        allowed_inputs={p:b['expected_sha256'] for p,b in bindings.items()})
    descriptor=dict(policy=POLICY,origin_job_id=origin_id,origin_report=dict(path=rb['path'],sha256=rb['expected_sha256']),
        geometry_context=context,grid=deepcopy(grid),geometry_accepted=report['geometry_accepted'],accepted_mosaic=False,
        geometry_dependencies=_geometry_dependencies(producer['shared_dependencies'],project),
        source_bindings=list(bindings.values()),scope='Completed original/final alignment evidence reused; no new geometry/detection/interpolation')
    descriptor['digest']=hashlib.sha256(canonical(descriptor).encode()).hexdigest()
    config['shared_geometry_resume']=descriptor
    for i,(path,binding) in enumerate(sorted(bindings.items())):
        config['source_bindings']['geometry_resume_'+str(i)]=binding
        evidence['records'][path]=dict(path=path,role='bound_saved_geometry_input')
    evidence['geometry_resume']=dict(origin_job_id=origin_id,geometry_accepted=report['geometry_accepted'],
        original_nonaccepted=sum(not q['acceptable'] for q in original['qa'].values()),
        final_nonaccepted=sum(not q['acceptable'] for q in final['qa'].values()),scope=descriptor['scope'])
    return descriptor


def run_shared_geometry_resume(job):
    """No geometry/native catalog/QA calls; existing merge plus private publish.

    Root must port merge_and_export's optional geometry_context forwarding and
    the matching narrow radiometry guard before this source can be integrated.
    """
    from provenance import atomic_json,utc_now
    from resources import retained_native_admission,ResourceCancelled
    from engine import Cancelled
    from native_xisf import XISFCancelled
    from shared_mosaic_jobs import _dependencies,_gate,_crop_union,_seal
    from photometric_mosaic import POLICY as MERGE_POLICY,extra_dependencies,merge_and_export
    cfg=job.config;component=cfg.get('shared_geometry_resume',{})
    if component.get('policy')!=POLICY or cfg.get('photometric_gmm_policy')!=MERGE_POLICY:
        raise ValueError('Reviewed ordinary shared geometry component required')
    dependencies=_dependencies();dependencies.update(extra_dependencies())
    if cfg['shared_dependencies']!=dependencies:raise ValueError('Reviewed implementation changed; Review again')
    origin=job.dir.parent/component['origin_job_id']
    old,_=_metadata(component['origin_report']['path'],origin,component['origin_report']['sha256'])
    root=job.dir/'shared_mosaic_resume';root.mkdir(exist_ok=False)
    rows=deepcopy(old['outputs_before_merge']);grid=old['grid'];shape=grid['shape']
    report=dict(policy=MERGE_POLICY,started=utc_now(),status='running',request=deepcopy(cfg['mosaic_request']),
        geometry_resume=deepcopy(component),geometry_accepted=False,accepted_mosaic=False,
        parent_quality=deepcopy(cfg['shared_parent_quality']),shared_solver_hints=deepcopy(cfg['shared_solver_hints']),
        original_grid=deepcopy(old['original_grid']),initial_geometry=deepcopy(old['initial_geometry']),
        final_geometry=deepcopy(old['final_geometry']),projection=deepcopy(old['projection']),grid=deepcopy(grid),
        outputs_before_merge=deepcopy(rows),stages={},new_geometry_calls=0,new_QA_calls=0,
        absolute_background_removed=False,spcc_performed=False,permanent_stretch=False,luminance_fused=False)
    if 'translation_application' in old:report['translation_application']=deepcopy(old['translation_application'])
    if 'translation_fit' in old:report['translation_fit']=deepcopy(old['translation_fit'])
    purpose=cfg['photometric_gmm_settings']['alignment']['purpose']
    failure=None;candidates=[];sources_verified=False;after_attempted=False
    try:
        job.check_cancel()
        for q in old.get('qualifications',[]):
            if q not in job.quality_warnings:job.quality_warnings.append(q)
        # Metadata-only enforcement of the retained same-purpose outcomes.
        original_ok=_gate(old['original_grid']['qa'],purpose,'Saved original same-panel grid',job)
        final_ok=_gate(old['final_geometry']['qa'],purpose,'Saved final geometry',job)
        report['geometry_accepted']=original_ok and final_ok
        job.geometry_qa=deepcopy(old.get('geometry_qa',[]))
        job.log('Reuse saved alignment from '+component['origin_job_id']+'; no new projection or alignment tests','Saved alignment')
        exported=merge_and_export(job,rows,shape,grid['sha256'],old['final_geometry'],root,report,
                                  geometry_context=component['geometry_context'])
        report['export']=exported;report['independent_crop_domain']=_crop_union(job,exported,rows,shape,root)
        runtime_quals=list(dict.fromkeys(job.quality_warnings+exported['qualifications']))
        for q in runtime_quals:
            if q not in job.quality_warnings:job.quality_warnings.append(q)
        for name,label in [('RGB','Linear RGB photometric GMM mosaic'),('L','Separate linear luminance')]:
            row=exported[name];p=Path(row['path'])
            if _seal(p,job.check_cancel)['sha256']!=row['sha256']:raise RuntimeError('Private export changed')
            product=job.add_product(p,label+' — saved alignment, qualified',stage='shared_mosaic',
                publish=False,image_hdu=1,signal_linearity='linear')
            product.update(purpose='quality_review_copy' if purpose=='inspection' else 'strict',
                accepted_mosaic=False,geometry_acceptance='accepted_engineering_screen' if report['geometry_accepted'] else 'not_accepted',
                geometry_scope='Retained sparse original/final screens; no fresh geometry measurements in this run',
                geometry_origin_job_id=component['origin_job_id'],
                celestial_wcs='not_serialized; authoritative retained common-grid geometry and integer crop in report',
                own_crop_receipt=exported['own_crop_receipt'],own_crop_receipt_sha256=exported['own_crop_receipt_sha256'],
                scientific_qualifications=deepcopy(cfg['scientific_qualifications'])+[
                    dict(code='shared_mosaic_runtime_qualification',field='quality',message=q) for q in runtime_quals])
            candidates.append(product)
        job.verify_sources(cancellable=False);sources_verified=True
        for product in candidates:
            if _seal(job.dir/product['relative'],job.check_cancel)['sha256']!=product['sha256']:
                raise RuntimeError('Output changed during private publication preparation')
            product['source_integrity']='all selected original source hashes unchanged'
        after_attempted=True
        retained_native_admission(root/'admission-after.json',project=job.dir.parent.parent)
        job.check_cancel();report['status']='publication_ready'
    except BaseException as exc:
        failure=exc;report.update(status='cancelled' if isinstance(exc,(Cancelled,ResourceCancelled,XISFCancelled)) else 'failed',error=str(exc),error_type=type(exc).__name__)
    finally:
        if not sources_verified:
            try:job.verify_sources(cancellable=False);report['sources_unchanged']=True
            except BaseException as exc:
                report['source_after_error']=str(exc)
                if failure is None:failure=exc
                else:failure.add_note('Resume source audit also failed: '+str(exc))
        else:report['sources_unchanged']=True
        if not after_attempted:
            after_attempted=True
            try:retained_native_admission(root/'admission-after.json',project=job.dir.parent.parent)
            except BaseException as exc:
                report['admission_after_error']=str(exc)
                if failure is None:failure=exc
                else:failure.add_note('Resume admission-after also failed: '+str(exc))
        report.update(finished=utc_now(),qualifications=list(job.quality_warnings),geometry_qa=deepcopy(job.geometry_qa))
        if failure is not None:
            report.update(status='cancelled' if isinstance(failure,(Cancelled,ResourceCancelled,XISFCancelled)) else 'failed',
                error=str(failure),error_type=type(failure).__name__,error_notes=list(getattr(failure,'__notes__',[])))
        try:
            path=root/'report.json';atomic_json(path,report,immutable=True)
            job.mosaic_report=dict(relative=str(path.relative_to(job.dir)),sha256=_seal(path,lambda:None)['sha256'])
        except BaseException as exc:
            if failure is None:failure=exc
            else:failure.add_note('Resume report retention also failed: '+str(exc))
    if failure is not None:raise failure
    with job.state_lock:
        job.check_cancel();prior=list(job.products);job.products.extend(candidates)
        try:
            job.status='completed_with_warnings' if job.quality_warnings else 'completed'
            job.log('Linear RGB and independent L saved using the retained alignment; inherited limits remain','Mosaic completed')
        except BaseException:
            job.products[:]=prior
            raise
    return report
