'use strict';
/* Customer choices and durable submission identity; no model/agent dependency. */
const mosaicUI={revision:0,review:null,busy:false,pending:null,loadSerial:0,geometryResumeFrom:null,apertureRecovery:null};
const MOSAIC_PENDING='astroflow-mosaic-pending-v1';
const PHOTO_GMM_METHOD='shared_panel_photometric_gmm';
const PHOTO_GMM_VERSION='shared-photometric-gmm-v1';
function photoGMMInteger(id,label){
 const raw=$(id).value.trim(),v=Number(raw);
 if(raw===''||!Number.isSafeInteger(v))throw Error('Enter a whole number for '+label+'.');
 return v;
}
function photometricGMMRequest(hints){
 return {method:PHOTO_GMM_METHOD,version:PHOTO_GMM_VERSION,
  panel_job_ids:[$('mosaic-reference').value,$('mosaic-target').value],
  ...(mosaicUI.geometryResumeFrom?{resume_geometry_from:mosaicUI.geometryResumeFrom}:{}),
  settings:{alignment:{purpose:$('mosaic-shared-purpose').value,
    common_shift:$('mosaic-shared-shift').value,solver_hint_overrides:hints},
   gmm:{combination:$('mosaic-native-combination').value,
    shrink:photoGMMInteger('mosaic-native-shrink','edge removal'),
    feather:photoGMMInteger('mosaic-native-feather','join radius')},
   relative_offset:$('mosaic-photo-offset').value,
   photometry:{aperture_px:photoGMMInteger('mosaic-photo-aperture','aperture radius'),
    inner_px:photoGMMInteger('mosaic-photo-inner','inner sky radius'),
    outer_px:photoGMMInteger('mosaic-photo-outer','outer sky radius')}}};
}
function restorePhotometricGMMControls(r){
 if(r.version!==PHOTO_GMM_VERSION)throw Error('This submitted mosaic version is not supported. Its saved request has not been changed.');
 const s=r.settings;
 $('mosaic-photo-offset').value=s.relative_offset;
 $('mosaic-shared-purpose').value=s.alignment.purpose;
 $('mosaic-shared-shift').value=s.alignment.common_shift;
 for(const panel of ['panel1','panel2'])for(const key of ['ra','dec','resolution_deg_per_pixel','epoch_jd','xpixsz_um']){
  const v=s.alignment.solver_hint_overrides?.[panel]?.[key];
  $('mosaic-hint-'+panel+'-'+key).value=v===undefined?'':key==='resolution_deg_per_pixel'?v*3600:v;
 }
 $('mosaic-native-combination').value=s.gmm.combination;
 $('mosaic-native-shrink').value=s.gmm.shrink;
 $('mosaic-native-feather').value=s.gmm.feather;
 // A saved submission contains its original sparse settings. Defaults apply
 // only to omitted advanced fields in this version, never to another version.
 $('mosaic-photo-aperture').value=s.photometry.aperture_px??10;
 $('mosaic-photo-inner').value=s.photometry.inner_px??20;
 $('mosaic-photo-outer').value=s.photometry.outer_px??30;
}

function mosaicApertureRecoveryCurrent(){
 const r=mosaicUI.apertureRecovery;
 return Boolean(r&&r.geometry_origin_job_id===mosaicUI.geometryResumeFrom&&
  $('mosaic-method').value===PHOTO_GMM_METHOD&&
  r.panel_job_ids?.[0]===$('mosaic-reference').value&&
  r.panel_job_ids?.[1]===$('mosaic-target').value);
}
function mosaicApertureRecoveryActions(){
 const button=$('mosaic-apply-aperture-suggestion');
 if(button)button.disabled=mosaicUI.busy||Boolean(mosaicUI.pending)||
  !mosaicApertureRecoveryCurrent()||mosaicUI.apertureRecovery?.status!=='suggestion_available';
}
function clearMosaicApertureRecovery(){
 mosaicUI.apertureRecovery=null;
 const host=$('mosaic-aperture-recovery');if(host){host.replaceChildren();host.hidden=true;}
}
function showMosaicApertureRecovery(job){
 clearMosaicApertureRecovery();
 if(mosaicUI.pending)return; // Existing UUID recovery always takes priority.
 const r=job.aperture_recovery;
 if(!r||r.origin_job_id!==job.id||
  r.geometry_origin_job_id!==(job.mosaic_request?.resume_geometry_from||job.id))return;
 // Capture source IDs from the actual submitted request, never from summary text.
 mosaicUI.apertureRecovery={...copy(r),panel_job_ids:copy(job.mosaic_request.panel_job_ids)};
 if(!mosaicApertureRecoveryCurrent()){clearMosaicApertureRecovery();return;}
 const host=$('mosaic-aperture-recovery');if(!host)return;
 host.hidden=false;
 const add=(tag,text)=>{const n=document.createElement(tag);n.textContent=text;host.append(n);return n;};
 add('h4','Star measurement needs attention'+(r.band?' — '+r.band:''));
 const suggestion=r.status==='suggestion_available'?r.suggestion:null;
 const s=suggestion?.settings;
 add('p',s?'The aperture was too small for the recorded star widths.':
  (r.reason||'No relative brightness scale was available.'));
 const count=v=>Number.isSafeInteger(v)&&v>=0?String(v):'Not measured';
 if(r.counts){
  add('p','Pairs ready for photometry: '+count(r.counts.prepared_pairs)+
   '. Valid measured pairs: '+count(r.counts.valid_pairs)+
   '. Minimum required: '+count(r.counts.minimum_pairs)+'.');
 }
 if(s){
  add('p','Suggested radii: aperture '+s.aperture_px+' px; sky annulus '+
   s.inner_px+'–'+s.outer_px+' px.');
  add('p','Other support and measurement checks still apply.');
  const button=add('button','Use suggested radii');button.type='button';
  button.id='mosaic-apply-aperture-suggestion';button.className='button secondary';
  button.addEventListener('click',()=>mosaicAction(applyMosaicApertureSuggestion));
 }else{
  add('p','No supported radius change is suggested. Inspect the recorded reasons or adjust Star measurement, then review again.');
 }
 if(r.counts?.rejected_by_reason){
  const details=add('details',''),summary=document.createElement('summary');
  summary.textContent='Measurement details';details.append(summary);
  for(const value of [r.reason,suggestion?.basis,suggestion?.qualification]){
   if(value){const p=document.createElement('p');p.textContent=value;details.append(p);}
  }
  for(const [reason,value] of Object.entries(r.counts.rejected_by_reason)){
   const p=document.createElement('p');p.textContent=reason+': '+count(value);details.append(p);
  }
 }
 $('mosaic-photometry-fields').open=true;
 mosaicApertureRecoveryActions();
}
function applyMosaicApertureSuggestion(){
 if(mosaicUI.busy||mosaicUI.pending||!mosaicApertureRecoveryCurrent())
  throw Error('Recover the submitted task or reopen its continuation before changing these settings.');
 const r=mosaicUI.apertureRecovery,s=r.suggestion?.settings;
 if(r.status!=='suggestion_available'||!s||
  ![s.aperture_px,s.inner_px,s.outer_px].every(v=>Number.isSafeInteger(v))||
  !(1<=s.aperture_px&&s.aperture_px<s.inner_px&&s.inner_px<s.outer_px&&s.outer_px<=140))
  throw Error('No supported radius suggestion is available. Edit Star measurement and review again.');
 $('mosaic-photo-aperture').value=String(s.aperture_px);
 $('mosaic-photo-inner').value=String(s.inner_px);
 $('mosaic-photo-outer').value=String(s.outer_px);
 mosaicInvalidate(); // Exactly once; invalidates an existing Review/token.
 $('mosaic-photometry-fields').open=true;
 $('mosaic-status').textContent='Suggested radii applied. Review mosaic before starting. Saved alignment and its recorded limits are unchanged.';
 $('mosaic-photo-aperture').focus();
}

function renderMosaicEntry(){const photo=$('mosaic-method')?.querySelector('[value="shared_panel_photometric_gmm"]');if(photo)photo.disabled=state.bootstrap?.features?.photometric_gmm!==true;const option=$('mosaic-method')?.querySelector('[value="shared_panel_astrometry_overlap"]');if(option)option.disabled=state.bootstrap?.features?.shared_mosaic!==true;const reuse=$('mosaic-method')?.querySelector('[value="retained_shared_result"]');if(reuse)reuse.disabled=state.bootstrap?.features?.retained_shared_result!==true;const b=$('new-mosaic');if(b){b.hidden=state.bootstrap?.features?.mosaic!==true;b.disabled=!state.connected||state.busy;}}
function mosaicSettings(){
 if($('mosaic-method').value==='retained_shared_result')return {method:'retained_shared_result',origin_job_id:$('mosaic-saved-source').value,stage:'merged_linear',purpose:'inspection'};
 if(['shared_panel_astrometry_overlap',PHOTO_GMM_METHOD].includes($('mosaic-method').value)){
  const hints={};for(const panel of ['panel1','panel2']){hints[panel]={};for(const key of ['ra','dec','resolution_deg_per_pixel','epoch_jd','xpixsz_um']){const raw=$('mosaic-hint-'+panel+'-'+key).value.trim();if(raw!==''){const value=Number(raw);if(!Number.isFinite(value))throw Error('Solver hints must be finite numbers.');hints[panel][key]=key==='resolution_deg_per_pixel'?value/3600:value;}}}
  if($('mosaic-method').value===PHOTO_GMM_METHOD)return photometricGMMRequest(hints);
  const raw=$('mosaic-shared-feather').value.trim();if(raw==='')throw Error('Enter a blend width.');
  return {method:'shared_panel_astrometry_overlap',panel_job_ids:[$('mosaic-reference').value,$('mosaic-target').value],settings:{feather:Number(raw),purpose:$('mosaic-shared-purpose').value,common_shift:$('mosaic-shared-shift').value,solver_hint_overrides:hints}};
 }

 if($('mosaic-method').value==='pixinsight_gmm')return {method:'pixinsight_gmm',panel_job_ids:[$('mosaic-reference').value,$('mosaic-target').value],native_settings:{combination:$('mosaic-native-combination').value,shrink:Number($('mosaic-native-shrink').value),feather:Number($('mosaic-native-feather').value)}};
 if($('mosaic-method').value!=='anchored')throw Error('This mosaic method is not available yet. No task was started.');
 const mode=$('mosaic-matching').value,accepted=$('mosaic-accepted').checked;
 const blend={feather_width:Number($('mosaic-feather').value),matching:{mode,gain:1,review:{accepted,note:$('mosaic-note').value},grid_size:7,patch_size:32,excluded_ids:[],excluded_rectangles:[]}};
 const band_settings={};for(const band of ['L','R','G','B']){const gain=Number($('mosaic-gain-'+band).value);if(gain!==1){band_settings[band]=copy(blend);band_settings[band].matching.gain=gain;}}
 return {...(mosaicUI.inspectionOf?{inspection_of:mosaicUI.inspectionOf,inspection_ack:$('mosaic-inspection-ack').checked}:{}),alignment:$('mosaic-alignment').value,panel_job_ids:[$('mosaic-reference').value,$('mosaic-target').value],blend,band_settings};
}
function mosaicActions(){const q=mosaicUI;for(const id of ['mosaic-method','mosaic-reference','mosaic-target'])$(id).disabled=q.busy||Boolean(q.pending)||Boolean(q.geometryResumeFrom);for(const n of $('mosaic-shared-fields').querySelectorAll('input,select'))n.disabled=q.busy||Boolean(q.pending)||Boolean(q.geometryResumeFrom);$('mosaic-saved-source').disabled=q.busy||q.loading||Boolean(q.pending);$('mosaic-inspection-ack').disabled=q.busy||Boolean(q.pending);$('mosaic-fields').disabled=q.busy||Boolean(q.pending);$('mosaic-review').disabled=q.busy||q.loading||Boolean(q.pending)||!state.connected;$('mosaic-start').disabled=q.busy||q.loading||Boolean(q.pending)||!q.review||!state.connected;$('mosaic-recover').hidden=!q.pending;$('mosaic-recover').disabled=q.busy||!state.connected;mosaicApertureRecoveryActions();}
function mosaicInvalidate(){mosaicUI.revision++;mosaicUI.review=null;$('mosaic-status').textContent='Settings changed. Review before starting.';mosaicActions();}
async function openMosaic(){
 clearMosaicApertureRecovery();
 mosaicUI.loadSerial++;mosaicUI.loading=false;mosaicUI.retainedResults=null;mosaicUI.geometryResumeFrom=null;
 $('mosaic-method').value=state.bootstrap?.features?.shared_mosaic===true?'shared_panel_astrometry_overlap':'pixinsight_gmm';$('mosaic-shared-purpose').value='strict';$('mosaic-shared-shift').value='native_l_translation';$('mosaic-shared-feather').value='64';for(const node of document.querySelectorAll('[id^="mosaic-hint-"]'))node.value='';$('mosaic-native-combination').value='Average';$('mosaic-native-shrink').value='3';$('mosaic-native-feather').value='16';$('mosaic-photo-offset').value='reviewed_overlap_constant';$('mosaic-photo-aperture').value='10';$('mosaic-photo-inner').value='20';$('mosaic-photo-outer').value='30';mosaicMethodChanged(false);
 $('mosaic-alignment').value='stellar_affine';$('mosaic-matching').value='none';$('mosaic-feather').value='64';$('mosaic-accepted').checked=false;$('mosaic-note').value='';for(const b of ['L','R','G','B'])$('mosaic-gain-'+b).value='1';
 mosaicUI.revision++;mosaicUI.review=null;mosaicUI.busy=false;mosaicUI.pending=null;mosaicUI.inspectionOf=null;$('mosaic-inspection-choice').hidden=true;$('mosaic-inspection-ack').checked=false;$('mosaic-title').textContent='Build a mosaic';$('mosaic-start').textContent='Build mosaic';
 let recoveryError=null;try{const p=JSON.parse(localStorage.getItem(MOSAIC_PENDING)||'null');if(p?.request_id&&p.mosaic&&p.review_token){mosaicUI.pending=p;restoreMosaicRequest(p.mosaic);}}catch(err){recoveryError=err;}
 $('mosaic-error').hidden=true;$('mosaic-review-result').innerHTML='';$('mosaic-status').textContent=mosaicUI.pending?'Recover the submitted task: '+mosaicRequestSources(mosaicUI.pending.mosaic)+'. Its settings are locked.':'Choose two supplied-master source bundles. Original astrometry is used; earlier panel alignment is preserved separately.';
 if(recoveryError){$('mosaic-error').hidden=false;$('mosaic-error').textContent=errorText(recoveryError);}
 showDialog('mosaic-dialog','mosaic-reference');mosaicActions();
}
async function reviewMosaic(){
 const q=mosaicUI,ticket=q.revision,request=mosaicSettings();q.busy=true;mosaicActions();
 try{const result=await api('mosaic-review',{mosaic:request});if(ticket!==q.revision||!$('mosaic-dialog').open)return;q.review={request,token:result.review_token,revision:ticket};$('mosaic-review-result').innerHTML=(result.retained_shared_result?'<p><strong>Reuse completed result</strong></p><p>No new calibration, solve, projection, merge or background subtraction.</p><p class="notice warning">Alignment is not accepted; inherited quality limits remain.</p>':result.panels.map((p,i)=>'<p><strong>Panel '+(i+1)+'</strong>'+(p.supplied_integrated?' · Supplied integrated masters; upstream calibration qualified':p.calibration_applied?' · Calibration record retained':' · Uncalibrated diagnostic')+'<br>'+['L','R','G','B'].map(b=>esc(b)+' '+(p.exposure[b].known_seconds===null?'upstream exposure not re-audited':esc(durationSeconds(p.exposure[b].known_seconds))+(p.exposure[b].complete?'':' known'))).join(' · ')+'</p>').join('')+'<p class="field-help">Panel times vary across the mosaic. Relative matching does not replace flat-field correction.</p>')+(result.photometric_gmm?'<p><strong>Star brightness will be measured during processing.</strong> No scale is known yet.</p><p>'+esc(result.photometric_gmm.relative_offset==='none'?'Preserve scaled overlap levels.':'Match one measured relative overlap level.')+' '+esc(result.photometric_gmm.gmm.combination)+' gradient merge.</p>':'')+(result.shared_geometry_resume?'<p><strong>Reuse saved alignment.</strong> No new solve, projection, panel shift or alignment measurement.</p>':'')+'<details><summary>Source limitations and processing steps</summary>'+messageList(result.qualifications)+messageList(result.steps)+'</details>';$('mosaic-status').textContent=result.retained_shared_result?'Reviewed. A new run will preserve and publish the saved RGB and luminance outputs.':result.photometric_gmm?(result.shared_geometry_resume?'Reviewed. Reuse saved alignment, measure relative star brightness, then gradient merge. Recorded alignment and calibration limits remain.':'Reviewed. Measure relative star brightness, match the selected overlap level, then gradient merge. Alignment and calibration limits remain.'):result.shared_panel_astrometry?'Reviewed. Fresh luminance solutions, shared panel projection, then overlap matching. Alignment and calibration qualifications remain visible.':result.native_pixinsight?'Reviewed. Use the eight original XISF masters with native PixInsight geometry and gradient merging.':result.inspection_copy?'Reviewed. Create an inspection copy; alignment remains not accepted.':result.stellar_refinement?'Reviewed. Refine all four bands from overlap stars, then check alignment.':result.projection_reuse?'Reviewed. Reuse saved projection; all four bands will be checked again.':'Reviewed. A new run preserves both input panels.';}
 catch(err){if(ticket===q.revision)throw err;}finally{if(ticket===q.revision){q.busy=false;mosaicActions();}}
}
async function startMosaic(recover=false){
 const q=mosaicUI;
 if(!recover){if(!q.review||q.review.revision!==q.revision)throw Error('Review these panels and settings first.');const request={request_id:'mosaic-'+uid(),mosaic:q.review.request,review_token:q.review.token};localStorage.setItem(MOSAIC_PENDING,JSON.stringify(request));q.pending=request;}
 if(!q.pending)throw Error('No saved mosaic request to recover.');const submitted=copy(q.pending),ticket=q.revision;q.busy=true;mosaicActions();
 try{const job=await api('mosaics',submitted);if(JSON.parse(localStorage.getItem(MOSAIC_PENDING)||'null')?.request_id===submitted.request_id)localStorage.removeItem(MOSAIC_PENDING);if(ticket!==q.revision||q.pending?.request_id!==submitted.request_id)return;q.pending=null;closeDialog('mosaic-dialog');await refreshJobs();await openJob(job.id);}
 catch(err){if(err.data?.not_started===true){if(JSON.parse(localStorage.getItem(MOSAIC_PENDING)||'null')?.request_id===submitted.request_id)localStorage.removeItem(MOSAIC_PENDING);if(ticket===q.revision&&q.pending?.request_id===submitted.request_id){q.pending=null;q.review=null;}}if(ticket===q.revision)throw err;}
 finally{if(ticket===q.revision){q.busy=false;mosaicActions();}}
}
document.addEventListener('DOMContentLoaded',()=>{
 $('mosaic-dialog')?.addEventListener('close',clearMosaicApertureRecovery);
 $('mosaic-method')?.addEventListener('change',()=>{mosaicInvalidate();mosaicMethodChanged();});
 document.addEventListener('click',event=>{const resume=event.target.closest('[data-mosaic-resume]');if(resume){const j=state.lastJobSeq.get(resume.dataset.mosaicResume)?.job||state.jobs.find(j=>j.id===resume.dataset.mosaicResume);if(j)mosaicAction(()=>openMosaicResume(j));return;}const b=event.target.closest('[data-mosaic-inspection]');if(b){const job=state.lastJobSeq.get(b.dataset.mosaicInspection)?.job||state.jobs.find(j=>j.id===b.dataset.mosaicInspection);if(job)mosaicAction(()=>openMosaicInspection(job));}});
 $('new-mosaic')?.addEventListener('click',()=>mosaicAction(openMosaic));
 $('mosaic-fields')?.addEventListener('input',mosaicInvalidate);$('mosaic-inspection-ack')?.addEventListener('change',mosaicInvalidate);
 $('mosaic-review')?.addEventListener('click',()=>mosaicAction(reviewMosaic));
 $('mosaic-start')?.addEventListener('click',()=>mosaicAction(()=>startMosaic()));
 $('mosaic-recover')?.addEventListener('click',()=>mosaicAction(()=>startMosaic(true)));
});
async function mosaicAction(fn){$('mosaic-error').hidden=true;try{await fn();}catch(err){$('mosaic-error').hidden=false;$('mosaic-error').textContent=errorText(err);}}


async function openMosaicInspection(job){
 closeDialog('job-dialog');await openMosaic();mosaicUI.inspectionOf=job.id;
 $('mosaic-method').value='anchored';mosaicMethodChanged(false);
 const r=job.mosaic_request;$('mosaic-reference').value=r.panel_job_ids[0];$('mosaic-target').value=r.panel_job_ids[1];$('mosaic-alignment').value=r.alignment||'astrometric';
 $('mosaic-title').textContent='Create inspection copy';$('mosaic-start').textContent='Create inspection copy';$('mosaic-inspection-choice').hidden=false;
 $('mosaic-status').textContent='Alignment was not accepted. Reuse the saved projection to inspect a separate mosaic; no registration is repeated.';
 mosaicInvalidate();
}

function mosaicMethodChanged(preserve=true){
 clearMosaicApertureRecovery();
 mosaicUI.loadSerial++;mosaicUI.loading=false;
 const photo=$('mosaic-method').value===PHOTO_GMM_METHOD,retained=$('mosaic-method').value==='retained_shared_result',shared=photo||$('mosaic-method').value==='shared_panel_astrometry_overlap',native=shared||$('mosaic-method').value==='pixinsight_gmm';
 $('mosaic-retained-fields').hidden=!retained;for(const id of ['mosaic-reference','mosaic-target'])$(id).closest('label').hidden=retained;$('mosaic-fields').querySelector('legend').textContent=retained?'Saved mosaic result':'Two L/R/G/B panels';$('mosaic-start').textContent=retained?'Use saved outputs':mosaicUI.inspectionOf?'Create inspection copy':'Build mosaic';if(retained&&!mosaicUI.pending&&!mosaicUI.retainedResults&&!mosaicUI.loading)loadRetainedMosaicResults();
 const eligible=state.jobs.filter(j=>native?
  ['completed','completed_with_warnings','failed','cancelled','interrupted'].includes(j.status)&&j.public_recipe?.composition?.mode==='LRGB'&&j.public_recipe?.inputs?.length===4&&j.public_recipe.inputs.every(i=>i.declared_state?.processing_stage==='integrated'&&i.declared_state?.channel_layout==='mono'):
  ['completed','completed_with_warnings'].includes(j.status)&&['L','R','G','B'].every(b=>j.mixing_sources?.[b]));
 const options=eligible.map(j=>`<option value="${esc(j.id)}">${esc(j.name)} · ${esc(j.id)}</option>`).join('');
 for(const id of ['mosaic-reference','mosaic-target']){const previous=preserve?$(id).value:'';$(id).innerHTML='<option value="">Choose panel source bundle</option>'+options;if(eligible.some(j=>j.id===previous))$(id).value=previous;}
 const nativeHelp=$('mosaic-native-help');if(!nativeHelp.dataset.originalHelp)nativeHelp.dataset.originalHelp=nativeHelp.textContent;nativeHelp.textContent=photo?(mosaicUI.geometryResumeFrom?'Uses saved alignment and its recorded checks, then measures relative star brightness and gradient merges. No new solve, projection or alignment measurement.':'Uses fresh luminance solutions shared across each panel’s aligned channels, then measured relative star brightness and native gradient merging. Background extraction and color calibration follow separately.'):nativeHelp.dataset.originalHelp;const sharedHelp=$('mosaic-shared-help');if(!sharedHelp.dataset.originalHelp)sharedHelp.dataset.originalHelp=sharedHelp.textContent;sharedHelp.textContent=mosaicUI.geometryResumeFrom?'Reuses the saved common grid, panel positioning and alignment checks. Their original quality limits remain.':sharedHelp.dataset.originalHelp;
 $('mosaic-shared-fields').hidden=!shared;$('mosaic-native-fields').hidden=!native||(shared&&!photo);$('mosaic-photometry-fields').hidden=!photo;$('mosaic-shared-feather').closest('label').hidden=photo;$('mosaic-existing-fields').hidden=native||retained;
 mosaicActions();
}

function renderMosaicGeometry(job){
 const node=$('job-mosaic-geometry');if(!node)return;
 node.hidden=job.job_kind!=='mosaic';if(node.hidden)return;
 if(job.mosaic_request?.method==='retained_shared_result'){node.innerHTML='<p class="notice warning"><strong>Saved inspection output.</strong> No new alignment measurements were made. The original recorded limitations remain in the run details.</p>';return;}
 const reports=Array.isArray(job.geometry_qa)?job.geometry_qa:[],terminal=['completed','completed_with_warnings','failed','cancelled','interrupted'].includes(job.status);
 const number=value=>typeof value==='number'&&Number.isFinite(value)?value.toFixed(3)+' px':'Unavailable';
 const cards=['L','R','G','B'].map(band=>{
  const qa=reports.filter(item=>item.mosaic_overlap?.band===band).at(-1);
  const label=qa?(qa.acceptable?'Passed':'Not accepted'):(terminal?'Not checked':'Waiting');
  const badge=qa?(qa.acceptable?'success':'warning'):'neutral';
  return '<div class="mosaic-geometry-card"><h4>'+band+' <span class="badge '+badge+'">'+label+'</span></h4>'+(qa?
   '<dl><div><dt>Matched stars</dt><dd>'+esc(qa.matched_stars??'Unavailable')+'</dd></div><div><dt>Median offset</dt><dd>'+number(qa.median_px)+'</dd></div><div><dt>95th percentile</dt><dd>'+number(qa.p95_px)+'</dd></div></dl>':
   '<p class="subtle">'+(terminal?'This channel has no completed overlap check.':'The overlap check has not finished.')+'</p>')+'</div>';
 }).join('');
 const inspection=job.mosaic_purpose==='quality_review_copy';
 const recovery=job.status==='failed'&&String(job.error||'').startsWith('Mosaic overlap geometry was not accepted')?'<p><button class="button secondary" data-mosaic-inspection="'+esc(job.id)+'">Create inspection mosaic</button></p>':'';
 const resume=job.mosaic_request?.method===PHOTO_GMM_METHOD&&job.mosaic_report&&['failed','cancelled'].includes(job.status)?'<p><button class="button secondary" data-mosaic-resume="'+esc(job.id)+'">Continue mosaic</button></p>':'';
 const html=resume+(inspection?'<p class="notice warning"><strong>Inspection copy — alignment not accepted.</strong> Inspect overlap stars and color edges before further processing.</p>':'')+recovery+'<h3>Panel alignment</h3><p class="subtle">Independent overlap stars. Missing checks are not passes.</p><div class="mosaic-geometry-grid">'+cards+'</div>';
 if(node.innerHTML!==html)node.innerHTML=html;
}

function restoreMosaicRequest(r){
 mosaicUI.geometryResumeFrom=r.method===PHOTO_GMM_METHOD?(r.resume_geometry_from||null):null;
 $('mosaic-method').value=r.method||'anchored';mosaicMethodChanged(false);
 for(const [i,id] of ['mosaic-reference','mosaic-target'].entries()){const value=r.panel_job_ids?.[i]||'';if(value&&![...$(id).options].some(o=>o.value===value))$(id).add(new Option('Submitted source · '+value,value));$(id).value=value;}
 if(r.method==='retained_shared_result'){
  const id=r.origin_job_id;if(![...$('mosaic-saved-source').options].some(o=>o.value===id))$('mosaic-saved-source').add(new Option('Submitted saved result · '+id,id));$('mosaic-saved-source').value=id;
 }else if(r.method===PHOTO_GMM_METHOD){
  restorePhotometricGMMControls(r);
 }else if(r.method==='shared_panel_astrometry_overlap'){
  $('mosaic-shared-purpose').value=r.settings.purpose;$('mosaic-shared-shift').value=r.settings.common_shift;$('mosaic-shared-feather').value=r.settings.feather;
  for(const panel of ['panel1','panel2'])for(const key of ['ra','dec','resolution_deg_per_pixel','epoch_jd','xpixsz_um']){const v=r.settings.solver_hint_overrides?.[panel]?.[key];$('mosaic-hint-'+panel+'-'+key).value=v===undefined?'':key==='resolution_deg_per_pixel'?v*3600:v;}
 }else if(r.method==='pixinsight_gmm'){
  $('mosaic-native-combination').value=r.native_settings.combination;$('mosaic-native-shrink').value=r.native_settings.shrink;$('mosaic-native-feather').value=r.native_settings.feather;
 }else{
  $('mosaic-alignment').value=r.alignment||'astrometric';$('mosaic-matching').value=r.blend.matching.mode;$('mosaic-feather').value=r.blend.feather_width;$('mosaic-accepted').checked=r.blend.matching.review.accepted;$('mosaic-note').value=r.blend.matching.review.note;
  for(const band of ['L','R','G','B'])$('mosaic-gain-'+band).value=r.band_settings?.[band]?.matching?.gain??1;
  if(r.inspection_of){mosaicUI.inspectionOf=r.inspection_of;$('mosaic-inspection-choice').hidden=false;$('mosaic-inspection-ack').checked=r.inspection_ack===true;}
 }
 $('mosaic-review-result').textContent='Submitted source bundles: '+mosaicRequestSources(r);
}

function mosaicRequestSources(r){return r.method==='retained_shared_result'?r.origin_job_id:(r.panel_job_ids||[]).join(' + ');}
async function loadRetainedMosaicResults(){
 const q=mosaicUI,ticket=q.revision,load=++q.loadSerial;q.loading=true;mosaicActions();
 try{const result=await api('retained-shared-results');if(load!==q.loadSerial||ticket!==q.revision||!$('mosaic-dialog').open||$('mosaic-method').value!=='retained_shared_result')return;q.retainedResults=result.results;const node=$('mosaic-saved-source');node.innerHTML='<option value="">Choose a saved mosaic result</option>'+result.results.map(r=>'<option value="'+esc(r.origin_job_id)+'">'+esc(r.name)+' · '+esc(r.origin_job_id)+'</option>').join('');$('mosaic-status').textContent=result.results.length?'Choose one completed saved result, then review.':'No supported saved mosaic result is available. Existing image products remain in Results.';}
 catch(err){if(load===q.loadSerial&&ticket===q.revision){$('mosaic-error').textContent=errorText(err);$('mosaic-error').hidden=false;}}
 finally{if(load===q.loadSerial){q.loading=false;mosaicActions();}}
}


async function openMosaicResume(job){
 if(job.mosaic_request?.method!==PHOTO_GMM_METHOD)throw Error('This run does not contain a supported photometric mosaic request.');
 closeDialog('job-dialog');await openMosaic();
 if(mosaicUI.pending){$('mosaic-status').textContent='Recover the existing submitted mosaic before reviewing another continuation.';return;}
 const saved=copy(job.mosaic_request);saved.resume_geometry_from=job.mosaic_request.resume_geometry_from||job.id;
 restoreMosaicRequest(saved);mosaicUI.review=null;mosaicUI.revision++;
 $('mosaic-title').textContent='Continue mosaic';$('mosaic-start').textContent='Continue mosaic';
 $('mosaic-status').textContent='Review the saved alignment before continuing. Panel sources and alignment stay fixed; star measurement and blending can be adjusted.';
 showMosaicApertureRecovery(job);
 mosaicActions();
}
