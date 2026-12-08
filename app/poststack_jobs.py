"""Offline candidate: independent, source-bound post-stack quality jobs.

No module import starts a job. The caller owns HTTP idempotency, Job's shared
permit/all-registry admission, execution and cancellation. Reports never replace
the already completed scientific image. Actual background sampling is separate.
"""
from copy import deepcopy
from pathlib import Path
import hashlib,json,math,re,time
from contextlib import contextmanager

from catalog import describe,image_header,bounded_header_identity
from provenance import atomic_json,sha256_file,utc_now
from poststack_quality import build_exposure_ledger,build_report,validate_report
from poststack_sampling import normalize_background_request
from poststack_native import POLICY as NATIVE_POLICY
from poststack_signed_noise import POLICY as SIGNED_NOISE_POLICY
from candidate_color_field import POLICY as COLOR_POLICY
from paired_color_sources import normalize_comparison, prepare_paired_color_sources, paired_color_candidates
from paired_color_field import POLICY as PAIRED_COLOR_POLICY
from paired_color_sampling import POLICY as PAIRED_SAMPLING_POLICY

POLICY='poststack-quality-job-paired-color-v4'
POSTSTACK_QUALITY_READY=True
TERMINAL={'completed','completed_with_warnings'}
STATES={'linear','nonlinear','unknown'}


def _json(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False)


def _text(value,label,limit=4096):
    if not isinstance(value,str) or not value.strip() or len(value)>limit or '\x00' in value:
        raise ValueError(label+' must be bounded nonempty text')
    return value


def _identity(path):
    s=path.stat()
    if not path.is_file():raise ValueError('Choose a regular scientific FITS image')
    return {'device':s.st_dev,'inode':s.st_ino,'bytes':s.st_size,'mtime_ns':s.st_mtime_ns}


def _declaration(value):
    if value is None:return {}
    if not isinstance(value,dict) or set(value)-{'stage','signal_linearity','acquisition_mode','evidence'}:
        raise ValueError('Unsupported image-state declaration')
    v=deepcopy(value)
    if v.get('stage','integrated')!='integrated':raise ValueError('Choose an integrated stack for this analysis')
    if v.get('signal_linearity','unknown') not in STATES:raise ValueError('Declare a known signal-state choice')
    if v.get('acquisition_mode','unknown') not in {'mono','osc','unknown'}:raise ValueError('Declare mono, OSC or unknown acquisition')
    if any(v.get(k) not in (None,'unknown') for k in ('stage','signal_linearity','acquisition_mode')):
        _text(v.get('evidence'),'Source-specific declaration evidence')
    return v


def documentary_source(project,row):
    """Server-maintained historical attribution, never a client assertion.

    This supports documentary lineage only. Current bytes are sealed by the Job;
    matching path/metadata cannot retrospectively prove an old file-copy hash.
    """
    registry=project/'docs/poststack-source-provenance.json'
    if not registry.exists():return None
    raw=registry.read_bytes()
    if len(raw)>1024*1024:raise ValueError('Documentary source registry exceeds capacity')
    matches=[r for r in json.loads(raw)['records'] if r['id']==row['id']]
    if not matches:return None
    if len(matches)!=1:raise ValueError('Ambiguous documentary source record')
    proof=matches[0]
    if proof['path']!=row['path'] or proof['bytes']!=row['bytes'] or any(row.get(k)!=v for k,v in proof['expected'].items()):
        raise ValueError('Historical source attribution no longer matches current metadata; review this changed source')
    evidence=[]
    for item in proof['evidence']:
        doc=(project/'docs'/item['document']).resolve()
        if not doc.is_relative_to((project/'docs').resolve()):raise ValueError('Invalid documentary source path')
        data=doc.read_bytes()
        if len(data)>2*1024*1024 or hashlib.sha256(data).hexdigest()!=item['sha256']:raise ValueError('Historical source attribution evidence changed')
        evidence.append('Server historical documentary attribution '+item['document']+' SHA256 '+item['sha256'])
    return {**proof,'resolved_evidence':evidence,'registry_sha256':hashlib.sha256(raw).hexdigest()}


def review_digest(config):
    return hashlib.sha256(_json({'request':config['poststack_request'],'bindings':config['source_bindings'],
        'artifact':config['poststack_artifact'],'policy':POLICY,
        'measurement_policies':config['poststack_measurement_policies'],
        'paired_comparison':config.get('poststack_comparison')}).encode()).hexdigest()


def prepare_poststack_quality(request,catalog,allowed_roots,project):
    """Resolve immutable product identity or an imported source, metadata only.

    Declarations remain user statements with visible qualifications. They do not
    override known publisher state or turn mapped mono RGB into an OSC capture.
    No absolute path, scalar measurement, client exposure total or arbitrary
    background sample is accepted from the browser as authenticated evidence.
    """
    if not isinstance(request,dict) or set(request)-{'source','declaration','background','reuse_report','comparison'}:
        raise ValueError('Choose a source and its explicit state declaration')
    background=normalize_background_request(request.get('background'))
    comparison=normalize_comparison(request.get('comparison'))
    source=request.get('source')
    if not isinstance(source,dict):raise ValueError('Choose one canonical image source')
    project=Path(project).resolve();roots=[Path(r).resolve(strict=True) for r in allowed_roots]
    decl=_declaration(request.get('declaration'));parent=None;product=None;expected=None;qualifications=[]
    canonical_stage='unknown';canonical_signal='unknown';canonical_acquisition='unknown';acq_evidence=[]
    if source.get('kind')=='product':
        if set(source)!={'kind','job_id','relative'}:raise ValueError('Use a published product reference')
        from product_library import product_source,parent_qualifications
        path,product,parent=product_source(project/'runs',source['job_id'],source['relative'],verify_bytes=False)
        path=path.resolve(strict=True);expected=product['sha256']
        canonical_signal=product['signal_linearity'];qualifications.extend(parent_qualifications(parent))
        recipe=parent.get('public_recipe') or {};mode=recipe.get('composition',{}).get('mode')
        acquisition=recipe.get('acquisition_mode')
        if acquisition=='mono_filters':canonical_acquisition='mono'
        elif acquisition=='osc_broadband' and mode=='OSC':canonical_acquisition='osc'
        if canonical_acquisition!='unknown':acq_evidence.append('Saved producer recipe '+source['job_id']+' acquisition_mode='+acquisition)
        # A representative exposure is a legitimate image, but not a stack.
        if re.search(r'\brepresentative input frame\b',str(product.get('label','')),re.I):
            raise ValueError('This product is a representative exposure; select its integrated master')
        if product.get('stage')=='source_inspection' or product.get('operation_class')=='representation_only':
            canonical_stage=product.get('processing_stage','unknown')
        else:
            canonical_stage='integrated'
        if mode in {'HOO','SHO'}:
            canonical_acquisition='unknown';acq_evidence=[]
            if decl.get('acquisition_mode')=='osc':raise ValueError('A mapped HOO/SHO result cannot be declared a broadband OSC stack')
    elif source.get('kind')=='catalog':
        if set(source)!={'kind','frame_id'} or not re.fullmatch('[0-9a-f]{20}',str(source.get('frame_id',''))):
            raise ValueError('Use one exact imported catalog identity')
        matches=[r for r in catalog.get('files',[]) if r.get('id')==source['frame_id']]
        if len(matches)!=1:raise ValueError('Catalog source is missing or ambiguous')
        path=Path(matches[0]['path']).resolve(strict=True)
        if path.is_relative_to(project/'runs'):
            raise ValueError('Select a saved image using its published run/product identity')
    else:raise ValueError('Choose a saved product or an imported stack')
    if not any(path.is_relative_to(r) for r in roots):raise ValueError('Stack source is outside imported folders')
    if path.suffix.lower() not in {'.fit','.fits','.fts'}:raise ValueError('Choose a canonical FITS stack; no implicit format conversion')
    before=_identity(path);header_before=bounded_header_identity(path);header=image_header(path)
    row=describe(path,primary_header=header);header_after=bounded_header_identity(path)
    if before!=_identity(path) or header_before!=header_after:raise ValueError('Source metadata changed while preparing the analysis')
    width,height,planes=header.get('NAXIS1'),header.get('NAXIS2'),header.get('NAXIS3',1)
    if header.get('NAXIS') not in (2,3) or any(type(v) is not int or v<=0 for v in (width,height,planes)) or planes not in (1,3):
        raise ValueError('Choose a two-dimensional mono or three-plane scientific primary')
    if row.get('processing_family')=='rendered_rgb':raise ValueError('Rendered pictures are not this scientific stack-quality family')
    layout='RGB' if planes==3 else 'CFA' if row.get('bayer') else 'mono'
    if layout=='CFA':raise ValueError('Choose a debayered OSC stack or a mono-channel stack; CFA samples are not silently debayered')
    if parent is not None and layout=='mono' and canonical_acquisition=='unknown':
        inputs=(parent.get('public_recipe') or {}).get('inputs',[])
        if inputs and all(i.get('declared_state',{}).get('channel_layout')=='mono' for i in inputs):
            canonical_acquisition='mono';acq_evidence.append('Saved producer records mono input channels '+source['job_id'])
    if parent is None:
        from folder_inspector import _inspect,_curated_records
        inspected=_inspect(row,_curated_records())
        if inspected is None:raise ValueError('Auxiliary masks/weight/rejection maps are not stack images')
        current=inspected.get('state',{})
        canonical_stage=current.get('processing_stage','unknown');canonical_signal=current.get('signal_linearity','unknown')
        proof=documentary_source(project,row)
        if proof:
            if canonical_signal!='unknown' and canonical_signal!=proof['signal_linearity']:raise ValueError('Current processing history contradicts documentary state')
            canonical_stage=proof['stage'];canonical_signal=proof['signal_linearity']
            canonical_acquisition=proof['acquisition_mode'];acq_evidence.extend(proof['resolved_evidence']);qualifications.extend(proof['qualifications'])
    if canonical_stage in {'raw','calibrated'}:raise ValueError('This source is recorded as an individual exposure rather than an integrated stack')
    if decl.get('signal_linearity') not in (None,'unknown') and canonical_signal!='unknown' and decl['signal_linearity']!=canonical_signal:
        raise ValueError('The declaration contradicts the canonical saved signal state')
    if decl.get('acquisition_mode') not in (None,'unknown') and canonical_acquisition!='unknown' and decl['acquisition_mode']!=canonical_acquisition:
        raise ValueError('The acquisition declaration contradicts the recorded producer')
    stage=canonical_stage if canonical_stage=='integrated' else decl.get('stage',canonical_stage)
    signal=canonical_signal if canonical_signal!='unknown' else decl.get('signal_linearity','unknown')
    acquisition=canonical_acquisition if canonical_acquisition!='unknown' else decl.get('acquisition_mode','unknown')
    if decl:
        qualifications.append('User source-specific declaration (not authenticated by image appearance): '+decl.get('evidence','Unknown state retained.'))
        if acquisition!='unknown' and not acq_evidence:
            qualifications.append('Acquisition declaration has no canonical producer or documentary lineage; capture identity stays unknown. Qualified current-output diagnostics are assessed separately.')
            acquisition='unknown'
    if acquisition=='osc' and layout!='RGB':raise ValueError('OSC stack measurement requires current debayered RGB, not a mono/CFA primary')
    if layout=='RGB' and acquisition=='mono':
        qualifications.append('RGB assembled from mono data retains its mono capture lineage. R/G/B diagnostics describe current output planes, not authenticated physical passbands or independent exposures.')
    target=str(row.get('object') or (parent or {}).get('public_recipe',{}).get('target') or 'Unknown target')
    filter_name=str(row.get('filter') or ('RGB' if layout=='RGB' else 'Unknown filter'))
    artifact={'id':row['id'],'path':str(path),'sha256':expected,'target':target,'filter':filter_name,
        'stage':stage,'signal_linearity':signal,'layout':layout,'spatial_shape':[height,width],
        'acquisition_mode':acquisition,'acquisition_evidence':acq_evidence,'qualifications':qualifications}
    if signal!='linear':qualifications.append('Scientific signal linearity is '+signal+'; metrics do not certify linear photometry.')
    binding={'path':str(path),**before,'header_identity':header_after}
    if expected:binding['expected_sha256']=expected
    # Header totals remain declarations. EXPTIME alone is never a stack total.
    declared=[]
    live=header.get('LIVETIME');count=header.get('STACKCNT',header.get('NCOMBINE'))
    if type(live) in (int,float) and math.isfinite(live) and live>0:
        claim={'id':'source-header-LIVETIME','basis':'header_declared','seconds':str(live),
            'evidence':['Current primary header '+header_after['sha256']+' LIVETIME; not independently verified retained members']}
        if type(count) is int and count>0:claim['frame_count']=str(count)
        declared.append(claim)
    digest=hashlib.sha256(_json(request).encode()).hexdigest()
    channel={'name':'image','lights':[str(path)],'input_stage':'integrated',
        **{r:{'files':[]} for r in ('bias','dark','flat','darkflat')}}
    config={'job_kind':'poststack_quality','workflow':'quality_analysis','mode':'RGB' if layout=='RGB' else 'Mono',
        'name':target+' · Stack quality','channels':[channel],'source_bindings':{row['id']:binding},
        'poststack_measurement_policies':{'native_adapter':NATIVE_POLICY,'supplemental_noise':SIGNED_NOISE_POLICY},
        'poststack_request':deepcopy(request),'poststack_artifact':artifact,'poststack_header_claims':declared,
        'poststack_parent':deepcopy(source), 'poststack_background':background,'recipe_hash':digest,'retry_policy':'fresh_run',
        'options':{'memory_ratio':.5},'scientific_qualifications':[{'code':'quality_source_qualification','field':'source','message':q} for q in qualifications]}
    evidence={'records':{str(path):row},'source_identity':{row['id']:binding},'recipe_hash':digest,
        'steps':['Verify source identity','Measure applicable native diagnostics','Assess supported background','Save report; preserve scientific image']}
    reuse=request.get('reuse_report')
    if reuse is not None:
        if not isinstance(reuse,dict) or set(reuse)!={'job_id','sha256'} or not re.fullmatch('[0-9a-f]{64}',str(reuse.get('sha256',''))):raise ValueError('Use one exact prior report reference')
        prior,prior_sha=load_poststack_report(project/'runs',reuse['job_id'],reuse['sha256'])
        if prior['artifact']['path']!=artifact['path'] or any(prior['artifact'][k]!=artifact[k] for k in ('id','signal_linearity','acquisition_mode','layout','spatial_shape')):
            raise ValueError('Prior measurement belongs to another image or state')
        if prior['tool_versions'].get('native_adapter')!=NATIVE_POLICY or (prior.get('supplemental_noise') and prior['supplemental_noise'].get('policy')!=SIGNED_NOISE_POLICY):
            raise ValueError('Prior measurement scope is not reusable. Choose Measure current image again, then review.')
        if expected and prior['artifact']['sha256']!=expected:raise ValueError('Prior report belongs to different image bytes')
        config['poststack_reuse']=deepcopy(reuse)
        config['source_bindings'][row['id']]['expected_sha256']=prior['artifact']['sha256']
    if comparison is not None:
        if source.get('kind')!='product' or layout!='RGB' or signal!='linear':
            raise ValueError('Paired comparison currently requires a published linear RGB product')
        paired=prepare_paired_color_sources(project,source,comparison)
        current=next(s for s in paired['stages'] if s['stage_id']==paired['current_stage_id'])
        if any(current[k]!=artifact[k] for k in ('path','sha256','spatial_shape','signal_linearity')):
            raise ValueError('Paired current stage differs from the quality source')
        expected_by_path={b['path']:b.get('expected_sha256') for b in config['source_bindings'].values()}
        for key,binding in paired['source_bindings'].items():
            old=expected_by_path.get(binding['path'])
            if old is not None and old!=binding['expected_sha256']:
                raise ValueError('Comparison has conflicting expected source content')
            config['source_bindings']['comparison_'+key]=binding
            expected_by_path[binding['path']]=binding['expected_sha256']
        for path,record in paired['records'].items():evidence['records'].setdefault(path,record)
        config['poststack_comparison']=paired
        config['scientific_qualifications'].extend({'code':'paired_color_qualification','field':'comparison','message':q} for q in paired['qualifications'])
        evidence['steps'].insert(-1,'Compare selected stages on a shared pixel mask')
    _json(config);_json(evidence)
    return config,evidence


def comparison_candidates(config,project):
    """Optional bounded discovery; cannot block ordinary single-image quality."""
    source=config['poststack_parent'];artifact=config['poststack_artifact']
    if source.get('kind')!='product' or artifact['layout']!='RGB' or artifact['signal_linearity']!='linear':return None
    try:return paired_color_candidates(project,source)
    except (ValueError,OSError) as exc:
        return {'current_ref':source,'choices':[{'ref':source,'label':Path(artifact['path']).name,
            'reason':'Related-stage comparison unavailable: '+str(exc),'current':True,'eligible':False}]}


def needs_supplemental_noise(artifact,metrics,prior):
    """One automatic applicable fallback, never repeat a sealed failed attempt."""
    from poststack_native import component_plan
    from poststack_signed_noise import POLICY as SIGNED_POLICY
    plan=component_plan(artifact)
    if not plan['supported']:return False
    if prior and (prior.get('supplemental_noise') or {}).get('policy')==SIGNED_POLICY:return False
    return any(not any(m['kind']=='noise' and m['scope'].get('channel')==name and m['value'] is not None for m in metrics) for name in plan['components'])


def validate_background_primary(report):
    mapping=report.get('background_primary_metrics')
    if mapping is None:return report # Previously published reports stay readable.
    names=['R','G','B'] if report['artifact']['layout']=='RGB' else ['Mono']
    if not isinstance(mapping,dict) or set(mapping)!=set(names):raise ValueError('Primary background channel map is incomplete')
    for channel,ident in mapping.items():
        found=[m for m in report['metrics'] if m['metric_id']==ident]
        if len(found)!=1 or found[0]['kind']!='gradient' or found[0]['scope'].get('channel')!=channel or found[0]['estimator_id']!=report.get('primary_background_estimator'):
            raise ValueError('Primary background reference does not resolve to its declared channel and method')
    return report


def exposure_resolution(exposure):
    """Actions follow actual evidence; filename never supplies retained members."""
    if exposure['total_seconds'] is not None:
        return {'basis':'resolved_members','message':'Use the resolved retained-acquisition total.',
                'next_action':'Member identities, durations and qualifications are retained in the exported report.'}
    return {'basis':'unverified_declarations','message':'Recorded totals are provisional; actual retained exposure is not verified.',
            'next_action':'Use the original integration log or actual accepted-frame list with per-frame exposure to reconcile counts. A filename or edited header cannot establish which frames were used.',
            'processing_permission':'Image analysis can continue unchanged. Do not use the provisional time as verified depth or rescale the image from the filename.'}


def portable_sampling_receipt(sampled):
    """Preserve exact identity integers as decimal text on browser report wire.

    Sampling/checking has finished with Python integers. This detached encoding
    never changes source audits, measurements or sampler's equality guards.
    """
    out=deepcopy(sampled)
    source=out['sampling_receipt']['source']
    for key in ('before','opened','after_fd','after_path'):
        identity=source[key]
        for field in ('device','inode','bytes','mtime_ns','observed_ctime_ns'):
            if field in identity:
                if type(identity[field]) is not int:raise ValueError('Sampler identity must be an exact integer before wire encoding')
                identity[field]=str(identity[field])
    out['sampling_receipt']['identity_integer_encoding']='exact_decimal_strings'
    return out


def bound_candidate_color(sampled,artifact):
    """Validate this optional descriptor against the current sampler/source.

    The pure helper does not authenticate client/source statements. The caller
    owns the complete before/after audits and immutable report publication.
    """
    color=sampled.get('candidate_color_field')
    if artifact['layout']!='RGB':
        if color is not None:raise ValueError('RGB color descriptor cannot describe a mono source')
        return None
    if not isinstance(color,dict) or color.get('policy')!=COLOR_POLICY or color.get('physical_claim') is not False:
        raise ValueError('Current RGB candidate descriptor is incomplete')
    expected=dict(artifact_id=artifact['id'],sha256=artifact['sha256'],spatial_shape=artifact['spatial_shape'],
        signal_linearity=artifact['signal_linearity'],unit=sampled['sampling_receipt']['source']['unit'],
        request_sha256=sampled['request_sha256'],coordinate_system=sampled['sampling_receipt']['coordinate_system'])
    if color.get('source')!=expected or color.get('channels')!=['R','G','B']:
        raise ValueError('Candidate color descriptor differs from the current source/request')
    included=[row for row in sampled['components'][0]['overlay'] if not any(r.startswith('user_excluded_') for r in row['rejection_reasons'])]
    records=color.get('patches')
    if not isinstance(records,list) or color.get('patch_count')!=len(included) or len(records)!=len(included):
        raise ValueError('Candidate color support differs from selected patches')
    if any(row.get('id')!=old['id'] or row.get('bounds')!=old['bounds'] or row.get('center')!=old['center'] for row,old in zip(records,included)):
        raise ValueError('Candidate color coordinates differ from current selected patches')
    _json(color)
    return color


@contextmanager
def measured(timings,name):
    start=time.perf_counter_ns();cpu=time.process_time_ns()
    try:yield
    finally:timings.append({'stage':name,'wall_seconds':(time.perf_counter_ns()-start)/1e9,
        'python_process_cpu_seconds':(time.process_time_ns()-cpu)/1e9,
        'cpu_scope':'Python process including concurrent service work; excludes native child CPU'})


def run_poststack_quality(job):
    """Shared permit/all7/source audit owned by Job; analysis never changes image."""
    from poststack_native import analyze_artifact
    from poststack_background import diagnose_background,VERSION
    from poststack_sampling import sample_background
    from poststack_exposure import exposure_inputs
    from poststack_signed_noise import analyze_signed_noise,POLICY as SIGNED_POLICY
    from descriptive_background import diagnose_descriptive_background,VERSION as DESCRIPTIVE_VERSION
    from engine import render_preview
    if job.config.get('job_kind')!='poststack_quality':raise ValueError('Typed stack-quality job required')
    if job.config.get('poststack_measurement_policies')!={'native_adapter':NATIVE_POLICY,'supplemental_noise':SIGNED_NOISE_POLICY}:
        raise ValueError('Measurement policy changed; review a fresh analysis before execution')
    timings=deepcopy(getattr(job,'poststack_stage_timings',[]));artifact=deepcopy(job.config['poststack_artifact'])
    audit=json.loads((job.dir/'source-content-before.json').read_text())
    rows=[r for r in audit if r.get('path')==artifact['path']]
    if len(rows)!=1:raise ValueError('One exact current source audit is required')
    if artifact['sha256'] is not None and artifact['sha256']!=rows[0]['sha256']:raise ValueError('Published artifact changed before quality analysis')
    artifact['sha256']=rows[0]['sha256'];job.check_cancel()
    job.log('Analyzing the saved stack; scientific pixels stay unchanged','Stack quality')
    reuse=job.config.get('poststack_reuse');prior=None
    if reuse:
        with measured(timings,'load_content_bound_prior_measurement'):
            prior,digest=load_poststack_report(job.dir.parent,reuse['job_id'],reuse['sha256'])
            if prior['artifact']['sha256']!=artifact['sha256']:raise ValueError('Current image differs from prior measured bytes')
            metrics=[deepcopy(m) for m in prior['metrics'] if m['kind']!='gradient']
            exposure=deepcopy(prior['exposure']);native_status=prior['native_status']
            native_ref={'job_id':reuse['job_id'],'report_sha256':digest,'native_receipt':prior['native_receipt']}
            quals=deepcopy(prior['qualifications'])+deepcopy(artifact['qualifications'])+['Native diagnostics and exposure reused from a source-content-bound report; background samples are a fresh revision.']
            revision=prior['measurement_revision']+1
            exposure_provenance=deepcopy(prior.get('exposure_provenance',{}))
    else:
        with measured(timings,'native_adapter_total_including_plane_io_and_integrity'):
            native=analyze_artifact(job,artifact)
        metrics=list(native['metrics']);native_status=native['status'];quals=native['qualifications'];revision=1
        native_ref={'job_id':job.id,'path':str(Path(native['receipt_path']).relative_to(job.dir)),'sha256':native['receipt_sha256']}
        with measured(timings,'retained_exposure_metadata'):
            data=exposure_inputs(job.dir.parent.parent,artifact,job.config['poststack_parent'],cancel_event=job.cancel_event)
            exposure=build_exposure_ledger(members=data['members'],acquisition_mode={'kind':artifact['acquisition_mode'],'evidence':artifact['acquisition_evidence']},
                header_declarations=job.config['poststack_header_claims'],historical_claims=data.get('historical_claims',[]))
            quals=list(quals)+data.get('qualifications',[])
            exposure_provenance={k:data.get(k) for k in ('evidence','timing')}
    supplemental=deepcopy(prior.get('supplemental_noise')) if prior else None
    if needs_supplemental_noise(artifact,metrics,prior):
        job.log('Using applicable Siril noise measurement; preserving stored samples','Supplemental noise')
        with measured(timings,'signed_noise_adapter_total_including_exact_copy'):
            signed=analyze_signed_noise(job,artifact)
        metrics.extend(signed['metrics']);quals=list(quals)+signed['qualifications']
        supplemental={'policy':SIGNED_POLICY,'status':signed['status'],'job_id':job.id,
            'relative':str(Path(signed['receipt_path']).relative_to(job.dir)),'sha256':signed['receipt_sha256'],
            'meaning':'Siril row-difference background-noise estimate, four-significant-digit native console value; not PI PSF SNR.'}
    job.check_cancel();job.log('Sampling current pixels for background review','Background samples')
    with measured(timings,'background_sampling_and_diagnostic'):
        sampled=portable_sampling_receipt(sample_background(job,artifact,job.config['poststack_background']))
        candidate_color=bound_candidate_color(sampled,artifact)
        diagnostics=[];descriptive_diagnostics=[]
        for part in sampled['components']:
            if any(part['artifact'][k]!=artifact[k] for k in ('id','sha256','spatial_shape','signal_linearity')) or part['context']['artifact_sha256']!=artifact['sha256']:
                raise ValueError('Background component differs from the current sealed source')
            item=part['assessment']
            metrics.append(item['metric']);diagnostics.append(item['diagnostic'])
            descriptive=diagnose_descriptive_background(artifact=part['artifact'],samples=part['samples'],context=part['context'],cancel_event=job.cancel_event)
            metrics.append(descriptive['metric']);descriptive_diagnostics.append(descriptive['diagnostic'])
        quals=list(quals)+sampled.get('qualifications',[])
        quals.append('Any earlier statement that the gradient decision remains inconclusive applies to the uncertainty-based assessment. The separate descriptive plane has no statistical significance or causal claim.')
    paired_color=None;paired=job.config.get('poststack_comparison')
    if paired is not None:
        from paired_color_sampling import sample_paired_color
        job.log('Comparing selected processing stages on the same retained pixels','Paired color samples')
        with measured(timings,'paired_color_sampling_and_diagnostic'):
            paired_color=sample_paired_color(job,artifact,paired,job.config['poststack_background'])
        quals=list(quals)+paired['qualifications']+paired_color['qualifications']
    with measured(timings,'screen_preview'):
        transform=render_preview(Path(artifact['path']),job.dir/'stack.preview.jpg')
    job.check_cancel()
    with measured(timings,'final_source_integrity'):
        job.verify_sources()
    report=build_report(report_id=job.id,measurement_revision=revision,artifact=artifact,metrics=metrics,exposure=exposure,
        tool_versions={'poststack_jobs':POLICY,'native_adapter':NATIVE_POLICY,'background':VERSION,'sampler':sampled['policy'],'descriptive_background':DESCRIPTIVE_VERSION,**({'supplemental_noise':SIGNED_POLICY} if supplemental else {}),**({'candidate_color_field':COLOR_POLICY} if candidate_color is not None else {}),**({'paired_candidate_color_field':PAIRED_COLOR_POLICY,'paired_sampling':PAIRED_SAMPLING_POLICY} if paired_color is not None else {})},
        qualifications=list(dict.fromkeys(list(quals)+artifact['qualifications'])))
    from poststack_native import component_plan
    report.update(job_id=job.id,created_at=utc_now(),native_receipt=native_ref,native_status=native_status,
        measurement_scope=deepcopy(component_plan(artifact)['measurement_scope']),
        background_diagnostics=diagnostics,descriptive_background_diagnostics=descriptive_diagnostics,
        primary_background_estimator=DESCRIPTIVE_VERSION,background_primary_metrics={d['artifact']['channel']:'background_descriptive_plane_'+d['artifact']['channel'] for d in descriptive_diagnostics},supplemental_noise=supplemental,
        exposure_resolution=exposure_resolution(exposure),background_sampling=sampled,exposure_provenance=exposure_provenance,source_request=job.config['poststack_request'],
        preview={'relative':'stack.preview.jpg','display_only':True,'transform':transform},timings=timings,
        **({'candidate_color_field':candidate_color} if candidate_color is not None else {}),
        **({'paired_candidate_color_field':paired_color,
            'paired_comparison_sources':[{k:s[k] for k in ('stage_id','ref','label')} for s in paired['stages']],
            'paired_frame_evidence':paired['frame_evidence']} if paired_color is not None else {}),
        timing_scope='Native adapter total includes component preparation and integrity. Native child durations are separately recorded in native command receipts; do not add nested durations.')
    report=validate_background_primary(validate_report(report))
    path=job.dir/'poststack-quality.json';atomic_json(path,report,immutable=True)
    publication={'relative':'poststack-quality.json','sha256':sha256_file(path),'artifact':artifact,
        'metric_count':len(metrics),'measurement_revision':revision,'native_status':native_status,'qualifications':report['qualifications']}
    with job.state_lock:
        job.check_cancel();job.poststack_quality_report=publication
        job.status='completed_with_warnings' if report['qualifications'] or any(m['status']!='measured' for m in metrics) else 'completed'
        job.log('Quality report saved; scientific image unchanged','Quality report ready')
    return report


def load_poststack_report(runs,ident,expected_sha=None):
    from recovery import parent_run
    from poststack_quality import validate_report
    run=parent_run(runs,ident);state=json.loads((run/'status.json').read_text())
    if state.get('job_kind')!='poststack_quality' or state.get('status') not in TERMINAL:
        raise ValueError('Choose a completed stack-quality report')
    publication=state.get('poststack_quality_report') or {};path=run/'poststack-quality.json'
    if publication.get('relative')!='poststack-quality.json':raise ValueError('No canonical report publication')
    raw=path.read_bytes();digest=hashlib.sha256(raw).hexdigest()
    if digest!=publication.get('sha256') or expected_sha is not None and digest!=expected_sha:
        raise ValueError('The saved quality report changed')
    report=validate_background_primary(validate_report(json.loads(raw)));after=json.loads((run/'source-content-after.json').read_text())
    if report['report_id']!=ident or report.get('job_id')!=ident:raise ValueError('Report identity differs from the selected task')
    artifact=report['artifact'];matches=[r for r in after if r.get('path')==artifact['path']]
    if len(matches)!=1 or matches[0].get('unchanged') is not True or matches[0].get('sha256')!=artifact['sha256']:
        raise ValueError('Report lacks its completed source-preservation audit')
    return report,digest
