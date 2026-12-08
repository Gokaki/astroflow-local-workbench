'use strict';
/* Separate UI state; the service owns measurements, source identity and jobs. */
const stackQualityUI={seq:0,source:null,review:null,report:null,publication:null,busy:false,pending:null,forceFresh:false,loadingReport:false,excludedIds:[],excludedRectangles:[]};
const STACK_PENDING='astroflow-poststack-pending-v1';
const STACK_NATIVE_POLICY='poststack-native-pi31-component-range-v3';
function stackNativeCompatible(report){return report?.tool_versions?.native_adapter===STACK_NATIVE_POLICY;}
function stackFreshChoiceRequired(){return Boolean(stackQualityUI.report&&!stackQualityUI.forceFresh&&!stackNativeCompatible(stackQualityUI.report));}
function selectFreshStackMeasurement(){
 const q=stackQualityUI;
 if(q.busy||q.loadingReport||q.pending||!$('stack-dialog').open)throw Error('Recover the submitted analysis before choosing a new measurement.');
 if(!q.report||stableJSON(q.report.source_request.source)!==stableJSON(q.source))throw Error('Open the saved report for this source first.');
 q.forceFresh=true;stackInvalidated();stackActions();
 $('stack-status').textContent='Fresh measurement selected. The saved report remains below. Review before analyzing; unsupported diagnostics may still be unavailable.';
 $('stack-review').focus();
}
function restoreStackBackground(settings={}){
 stackQualityUI.excludedIds=copy(settings.excluded_ids||[]);stackQualityUI.excludedRectangles=copy(settings.excluded_rectangles||[]);
 $('stack-grid').value=String(settings.grid_size||5);$('stack-patch').value=String(settings.patch_size||32);
 $('stack-reviewed').checked=settings.review?.background==='user_reviewed';$('stack-diffuse').value=settings.review?.diffuse_emission||'unknown';$('stack-note').value=settings.review?.note||'';
}
function stackQualityAvailable(){return state.bootstrap?.features?.poststack_quality===true;}
function stackQualityProductButton(job,p){
 if(!stackQualityAvailable()||!['completed','completed_with_warnings'].includes(job.status)||p.processing_family==='rendered_rgb'||p.validation_status!=='technical_valid'||p.source_integrity!=='all selected original source hashes unchanged'||p.stages?.includes('input')||!/^channels\/|^products\//.test(p.relative||'')||!/\.(fit|fits|fts)$/i.test(p.relative))return '';
 return `<button class="button accent-soft" data-stack-product="${esc(p.relative)}" data-stack-run="${esc(job.id)}">Stack quality</button>`;
}
function stackQualityCatalogButton(row){return stackQualityAvailable()&&/\.(fit|fits|fts)$/i.test(row.name||'')&&(row.stage==='integrated'||Number(row.stack_count)>1)?`<button class="button secondary" data-stack-catalog="${esc(row.id)}">Stack quality</button>`:'';}
function stackQualityJob(job){
 const box=$('job-stack-quality');if(!box)return;
 box.hidden=job.job_kind!=='poststack_quality';
 if(box.hidden)return;
 const published=job.poststack_quality_report;
 const retry=$('job-retry'),help=$('job-retry-help');if(retry)retry.hidden=true;if(help)help.hidden=true;
 const html=published?`<button class="button primary" data-stack-report="${esc(job.id)}">View quality report</button><p>Analysis only · scientific image preserved.</p>`:'<p>Quality analysis creates a report. It does not create a new science image.</p>';
 const content=html+(['failed','cancelled','interrupted'].includes(job.status)?`<button class="button secondary" data-stack-fresh="${esc(job.id)}">Review new analysis</button>`:'');
 if(box.innerHTML!==content&&!box.contains(document.activeElement))box.innerHTML=content;
}
function stackPending(){
 try{const saved=JSON.parse(localStorage.getItem(STACK_PENDING)||'null');if(saved&&typeof saved.request_id==='string'&&saved.analysis&&typeof saved.review_token==='string')stackQualityUI.pending=saved;}catch{}
 return stackQualityUI.pending;
}
function stackSettings(){
 const prior=stackQualityUI.report,choices=[...document.querySelectorAll('[data-stack-patch-id]')];
 const analysis={source:copy(stackQualityUI.source),background:{grid_size:Number($('stack-grid').value),patch_size:Number($('stack-patch').value),
  excluded_ids:choices.length?choices.filter(e=>!e.checked).map(e=>e.dataset.stackPatchId):copy(stackQualityUI.excludedIds),excluded_rectangles:copy(stackQualityUI.excludedRectangles),
  review:{background:$('stack-reviewed').checked?'user_reviewed':'automatic_candidates',diffuse_emission:$('stack-diffuse').value,note:$('stack-note').value}}};
 if(prior&&!stackQualityUI.forceFresh){
  if(!stackNativeCompatible(prior))throw Error('This saved report uses an earlier measurement scope. Choose Measure current image again, then review.');
  analysis.reuse_report={job_id:prior.job_id,sha256:stackQualityUI.publication};
 }
 const comparison=stackComparisonContribution();if(comparison)analysis.comparison=comparison;
 return analysis;
}
function stackInvalidated(){stackQualityUI.seq++;stackQualityUI.review=null;$('stack-analyze').disabled=true;$('stack-status').textContent='Settings changed. Review before analyzing a new report.';}
function stackActions(){
 const q=stackQualityUI,pending=Boolean(q.pending);
 $('stack-review').disabled=q.busy||q.loadingReport||pending||stackFreshChoiceRequired()||!state.connected;
 $('stack-analyze').disabled=q.busy||q.loadingReport||pending||!q.review||!state.connected||!stackComparisonCanAnalyze();
 $('stack-reconnect').hidden=state.connected;
 $('stack-recover').hidden=!pending;$('stack-recover').disabled=q.busy||!state.connected;
 $('stack-settings').disabled=q.busy||q.loadingReport||pending;
 $('stack-measure-again').hidden=!q.report;
 $('stack-measure-again').disabled=q.busy||q.loadingReport||pending||q.forceFresh;
 renderStackComparisonControls();
}
async function openStackQuality(source,{jobId=null,freshNative=false,background=null,comparison=null}={}){
 const q=stackQualityUI,pending=stackPending();
 const ticket=++q.seq;q.source=copy(pending?.analysis?.source||source);q.review=null;q.report=null;q.publication=null;q.busy=false;q.loadingReport=false;q.forceFresh=Boolean(freshNative);
 $('stack-results').hidden=true;$('stack-background-image').innerHTML='';$('stack-sample-choices').innerHTML='';
 restoreStackBackground(pending?.analysis?.background||background||{});
 restoreStackComparison(pending?.analysis?.comparison||comparison||null);
 $('stack-source').textContent=q.source.kind==='product'?q.source.job_id+' / '+q.source.relative:(state.byId.get(q.source.frame_id)?.path||q.source.frame_id);
 $('stack-status').textContent=pending?'Recover the submitted analysis for this displayed source. Its settings are locked.':freshNative?'New measurement selected. Review the source and settings before analyzing. Scientific pixels stay unchanged.':'Review the source, then analyze. Scientific pixels stay unchanged.';
 $('stack-error').hidden=true;stackActions();
 for(const id of ['job-dialog','picker-dialog'])if($(id).open)closeDialog(id);
 showDialog('stack-dialog',pending?'stack-recover':'stack-review');
 // A pending UUID is authoritative. The failed-task fresh action is also
 // explicit: do not auto-load another saved report and reinstate its reuse.
 if(pending||freshNative)return;
 if(!jobId){const saved=state.jobs.find(j=>j.job_kind==='poststack_quality'&&j.poststack_quality_report&&stableJSON(j.poststack_request?.source)===stableJSON(q.source));jobId=saved?.id;}
 if(jobId)await loadStackReport(jobId,ticket);
}
async function loadStackReport(id,ticket=stackQualityUI.seq){
 const q=stackQualityUI;q.loadingReport=true;stackActions();
 try{
  const result=await api('poststack-quality/'+encodeURIComponent(id));
  if(ticket!==q.seq||!$('stack-dialog').open)return;
  const report=result.report;
  if(report.job_id!==id||stableJSON(report.source_request.source)!==stableJSON(q.source))throw Error('The report belongs to another source.');
  q.report=report;q.publication=result.sha256;
  restoreStackBackground(report.source_request.background||{});
  restoreStackComparison(report.source_request.comparison||null);
  renderStackReport(report,result.sha256);
  $('stack-status').textContent=stackFreshChoiceRequired()?'Saved report uses an earlier measurement scope. Choose Measure current image again before reviewing a new analysis.':'Saved report · revision '+report.measurement_revision+'. Background-only changes reuse these source-bound native measurements; choose Measure current image again to measure them afresh.';
 }catch(error){if(ticket===q.seq&&$('stack-dialog').open)throw error;}
 finally{if(ticket===q.seq){q.loadingReport=false;stackActions();}}
}
function stackValue(metric){return metric&&metric.value!==null?Number(metric.value).toLocaleString(undefined,{maximumSignificantDigits:6}):'Unavailable';}
function stackMetric(report,kind,channel){return report.metrics.find(m=>m.kind===kind&&(!channel||m.scope?.channel===channel));}
function stackColorNumber(value){
 return typeof value==='number'&&Number.isFinite(value)?value.toLocaleString(undefined,{maximumSignificantDigits:6}):'Not available';
}
function stackColorCount(value){
 return Number.isSafeInteger(value)&&value>=0?String(value):'Not recorded';
}
function stackColorArray(value){return Array.isArray(value)?value:[];}
function stackColorCardHTML(report){
 if(report.artifact?.layout!=='RGB')return '';
 const field=report.candidate_color_field;
 let body;
 if(!field){
  body='<p><strong>Not measured</strong></p><p class="field-help">This saved report has no shared-mask color measurement.</p>';
 }else{
  const color=field.normalized_color,span=stackColorArray(color?.spatial_p95_minus_p5_pp);
  const measured=field.status==='available_descriptive'&&color?.status==='available_descriptive'&&span.length===2&&span.every(v=>typeof v==='number'&&Number.isFinite(v));
  body=measured?
   '<p>Normalized R−G P95−P5: <strong>'+esc(stackColorNumber(span[0]))+' pp</strong><br>Normalized B−G P95−P5: <strong>'+esc(stackColorNumber(span[1]))+' pp</strong></p>':
   '<p><strong>Inconclusive</strong></p><p class="field-help">'+esc(field.reason||'A normalized color description is not available for these patches.')+'</p>';
  body+='<p>'+esc(stackColorCount(field.supported_patch_count))+' of '+esc(stackColorCount(field.patch_count))+' included patches supported.</p>';
 }
 return '<section aria-label="Candidate color variation"><h4>Candidate color variation</h4>'+body+
  '<p class="field-help">Descriptive candidate regions, not confirmed sky or SNR. Channel normalization depends on background offsets; no gradient or color correction is performed.</p></section>';
}
function stackColorDetailsHTML(report){
 if(report.artifact?.layout!=='RGB')return '';
 const field=report.candidate_color_field;
 if(!field)return '<p><strong>Shared-mask color patches</strong> · Not measured in this saved report.</p>';
 const raw=field.raw_patch_medians,spans=stackColorArray(raw?.p95_minus_p5),ranges=stackColorArray(raw?.range);
 const normal=stackColorArray(raw?.median_of_patch_medians),channels=['R','G','B'];
 const count=raw?stackColorArray(raw.patch_ids).length:field.supported_patch_count;
 let html='<h4>Shared-mask color patches</h4><p>'+esc(stackColorCount(field.supported_patch_count))+' of '+esc(stackColorCount(field.patch_count))+' included patches supported. These samples are separate from the unmasked background measurements above.</p>';
 html+=channels.map((name,i)=>'<p><strong>'+name+'</strong> · '+esc(stackColorCount(count))+' masked patch medians · P95−P5 '+esc(stackColorNumber(spans[i]))+' · range '+esc(stackColorNumber(ranges[i]))+' '+esc(raw?.unit||field.source?.unit||'unknown units')+' · median of patch medians '+esc(stackColorNumber(normal[i]))+'</p>').join('');
 if(raw?.status!=='available_descriptive')html+='<p class="field-help">Raw patch-distribution summary is not available. Retained support and reasons are recorded below.</p>';
 if(field.reason)html+='<p class="field-help">'+esc(field.reason)+'</p>';
 html+='<p class="field-help">Color uses the median of pixelwise R/normal_R−G/normal_G and B/normal_B−G/normal_G differences, with strictly positive finite channel normalizers. No epsilon or absolute-value replacement. pp means normalized-difference percentage points, not a percentage of sky error.</p>';
 const triple=value=>stackColorArray(value).map(stackColorCount).join(' / ')||'Not recorded';
 const rows=stackColorArray(field.patches);
 if(rows.length)html+='<div class="table-scroll"><table><thead><tr><th>Patch</th><th>Retained / total pixels</th><th>Finite RGB pixels</th><th>Negative R / G / B</th><th>Zero R / G / B</th><th>Nonfinite R / G / B</th><th>Status / reason</th></tr></thead><tbody>'+rows.map(p=>'<tr><td>'+esc(p.id||'Unknown patch')+'</td><td>'+esc(stackColorCount(p.retained_count))+' / '+esc(stackColorCount(p.total_pixels))+'</td><td>'+esc(stackColorCount(p.finite_rgb_count))+'</td><td>'+esc(triple(p.negative_by_channel))+'</td><td>'+esc(triple(p.zero_by_channel))+'</td><td>'+esc(triple(p.nonfinite_by_channel))+'</td><td>'+esc(p.reason||(p.status==='supported_descriptive'?'Supported descriptive patch':'Inconclusive'))+'</td></tr>').join('')+'</tbody></table></div>';
 html+='<p class="field-help">Negative, zero and nonfinite channel counts describe each decoded whole patch; finite RGB is the common channel intersection. Bright-outlier masking, dilation and support limits are engineering choices. Diffuse emission and source halos can remain.</p>';
 return html;
}

function renderStackReport(report,digest){
 const artifact=report.artifact,names=artifact.layout==='RGB'?['R','G','B']:['Mono'];
 const outputScope=report.measurement_scope?.basis==='current_stored_array';
 $('stack-summary').textContent=artifact.target+' · '+artifact.filter+' · '+(artifact.acquisition_mode==='osc'?'OSC RGB':artifact.layout)+' · '+artifact.signal_linearity+(outputScope?' · Current output channels · Acquisition '+artifact.acquisition_mode:'')+' · '+artifact.spatial_shape[1]+' × '+artifact.spatial_shape[0];
 const snr=report.metrics.filter(m=>m.kind==='snr'),allNoise=report.metrics.filter(m=>m.kind==='noise');
 const noise=names.map(name=>allNoise.find(m=>m.scope.channel===name&&m.value!==null)||allNoise.find(m=>m.scope.channel===name)).filter(Boolean);
 $('stack-snr').innerHTML=snr.map(m=>`<p><strong>${esc(m.scope.channel)} ${esc(stackValue(m))}</strong></p>`).join('')+'<p>PixInsight PSF SNR estimator</p><p class="field-help">Stellar diagnostic; not physical whole-nebula SNR.</p>';
 $('stack-noise').innerHTML=noise.map(m=>`<p>${esc(m.scope.channel)} ${m.estimator_id?.startsWith('siril.bgnoise')?'Siril noise':'PI noise'}: <strong>${esc(stackValue(m))}</strong> ${esc(m.value===null?'':m.unit==='native_intensity'?'stored intensity':m.unit)}</p>`).join('');
 if(snr.length&&snr.every(m=>m.value===null))$('stack-snr').innerHTML='<p><strong>Unavailable · '+esc(snr.map(m=>m.scope.channel).join(' / '))+'</strong></p><p>PixInsight PSF SNR estimator</p>';
 const missingSNR=snr.filter(m=>m.value===null);
 if(missingSNR.length)$('stack-snr').innerHTML+='<p class="field-help">'+missingSNR.map(m=>esc(m.scope.channel)+': '+esc(m.reason||'Native PSF SNR unavailable.')).join('<br>')+'</p>';
 if(noise.length&&noise.every(m=>m.value===null))$('stack-noise').innerHTML='<p>Native noise unavailable.</p>';
 const unavailableReasons=[...new Set(noise.filter(m=>m.value===null).map(m=>m.reason))];
 if(unavailableReasons.length)$('stack-noise').innerHTML+='<p class="field-help">'+unavailableReasons.map(esc).join('<br>')+'</p>';
 if(noise.some(m=>m.estimator_id?.startsWith('siril.bgnoise')&&m.value!==null))$('stack-noise').innerHTML+='<p class="field-help">Siril row-difference estimate · stored intensity · 4 significant digits. This supplies noise; it does not replace any unavailable PI PSF SNR.</p>';
 const ex=report.exposure,claims=ex.aggregate_claims||[];
 $('stack-exposure').innerHTML=ex.total_seconds!==null?`<p class="stack-number">${esc(ex.known_unique_hms)}</p><p>${esc(ex.unique_acquisitions_resolved)} retained acquisitions</p><p>${esc(ex.status.replaceAll('_',' '))}</p>`:
  `<p class="stack-number">${claims.length?esc(durationSeconds(claims[0].seconds)):'Unknown'}</p><p>${claims.length?'Recorded total · '+esc(claims[0].basis.replaceAll('_',' ')):'Retained acquisition time not established'}</p><p class="field-help">${ex.used_leaf_occurrences?esc(ex.used_leaf_occurrences)+' used member records; '+esc(ex.unresolved.length)+' unresolved identities or durations.':'Actual retained-member list unavailable.'} Unique total unverified.</p>`;
 if(claims.length)$('stack-exposure').innerHTML+='<details><summary>Exposure declarations</summary>'+claims.map(c=>'<p>'+esc(durationSeconds(c.seconds))+' · '+esc(c.basis.replaceAll('_',' '))+(c.frame_count?' · '+esc(c.frame_count)+' frames':'')+'</p>').join('')+'</details>';
 const exposureConflict=report.qualifications.find(q=>q.startsWith('Filename')&&q.includes('conflict'));if(exposureConflict)$('stack-exposure').innerHTML+='<p class="field-help">'+esc(exposureConflict)+'</p>';
 if(report.exposure_resolution&&ex.total_seconds===null)$('stack-exposure').innerHTML+='<details><summary>How to resolve this</summary><p>'+esc(report.exposure_resolution.next_action)+'</p><p>'+esc(report.exposure_resolution.processing_permission)+'</p></details>';
 const gradients=report.metrics.filter(m=>m.kind==='gradient'&&(!report.background_primary_metrics||m.metric_id===report.background_primary_metrics[m.scope.channel])),labels={potential_variation:'Potential variation',no_significant_trend_under_test:'No significant trend under this test',inconclusive:'Inconclusive'};
 $('stack-gradient').innerHTML=gradients.map(m=>`<p><strong>${esc(m.scope.channel)} · ${esc(labels[m.gradient.decision])}</strong></p><p class="field-help">${esc(m.reason)}</p>${m.value!==null?`<p>Model P95−P5: ${esc(stackValue(m))} ${esc(m.value===null?'':m.unit==='native_intensity'?'stored intensity':m.unit)}</p>`:''}`).join('')+'<p class="field-help">No background subtraction is performed.</p>';
 if(gradients.length&&gradients.every(m=>m.gradient.decision==='inconclusive'))$('stack-gradient').innerHTML='<p><strong>'+esc(gradients.map(m=>m.scope.channel).join(' / '))+' · Inconclusive</strong></p><p>A reliable background trend is not established. This is not a no-gradient result.</p><p class="field-help">Review the included locations and diffuse emission below. See method details for specific limits. Analysis never subtracts the background.</p>';
 $('stack-gradient').innerHTML+=stackColorCardHTML(report);
 $('stack-paired').innerHTML=stackPairedColorHTML(report);$('stack-paired').hidden=!$('stack-paired').innerHTML;
 $('stack-extra').innerHTML=report.metrics.filter(m=>!['snr','noise','gradient'].includes(m.kind)).map(m=>`<tr><td>${esc(m.scope.channel)}</td><td>${esc(m.label||m.kind)}</td><td>${esc(stackValue(m))} ${esc(m.unit)}</td></tr>`).join('');
 $('stack-export').href=artifactUrl(report.job_id,'poststack-quality.json')+'?download=1';
 $('stack-open-run').dataset.stackRunFolder=report.job_id;
 const source=report.source_request.source;
 $('stack-original-actions').innerHTML=`<button class="button secondary" data-stack-open-source="pixinsight" data-stack-source-job="${esc(report.job_id)}">Open image in PixInsight</button><button class="button secondary" data-stack-open-source="reveal" data-stack-source-job="${esc(report.job_id)}">Show image in folder</button>`;
 $('stack-conditions').innerHTML=report.qualifications.length?'<details><summary>Source and measurement limitations</summary>'+messageList(report.qualifications)+'</details>':'';
 $('stack-methods').textContent=JSON.stringify({tool_versions:report.tool_versions,metrics:report.metrics,exposure:report.exposure,timings:report.timings,native_receipt:report.native_receipt,supplemental_noise:report.supplemental_noise,measurement_scope:report.measurement_scope,primary_background_estimator:report.primary_background_estimator,descriptive_background_diagnostics:report.descriptive_background_diagnostics,exposure_resolution:report.exposure_resolution,candidate_color_field:report.candidate_color_field,paired_candidate_color_field:report.paired_candidate_color_field,paired_comparison_sources:report.paired_comparison_sources,paired_frame_evidence:report.paired_frame_evidence,sha256:digest},null,2);
 renderStackSamples(report,names);$('stack-results').hidden=false;
}
function durationSeconds(value){const seconds=Number(value);if(!Number.isFinite(seconds))return value+' s';const h=Math.floor(seconds/3600),m=Math.floor(seconds%3600/60),s=seconds%60;return `${h}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`;}
function renderStackSamples(report,names){
 const parts=report.background_sampling.components||[],first=parts[0],shape=report.artifact.spatial_shape;
 const overlay=first?.overlay||[];
 // Sampling geometry is rendered in exact array coordinates, x right / y down.
 $('stack-background-image').innerHTML=`<div class="stack-image"><img src="${esc(artifactUrl(report.job_id,report.preview.relative))}" alt="Display-only stack preview with background sample locations"><svg viewBox="0 0 ${shape[1]} ${shape[0]}" aria-label="Background sample positions; see checkboxes below" role="img" preserveAspectRatio="none">${overlay.map(p=>{const b=p.bounds||p;return `<rect x="${Number(b.x)||0}" y="${Number(b.y)||0}" width="${Number(b.width)||0}" height="${Number(b.height)||0}" fill="none" stroke="${p.accepted?'#63efbd':'#ffb766'}" stroke-width="${Math.max(shape[1]/550,2)}"/>`;}).join('')}</svg></div><p class="field-help">Array coordinates: x right, y down. Preview only; no sky subtraction. Background measurements use no automatic star mask.</p>`;
 const excluded=new Set(report.source_request.background?.excluded_ids||[]);
 $('stack-sample-choices').innerHTML=overlay.map(p=>`<label class="stack-patch-choice"><input type="checkbox" data-stack-patch-id="${esc(p.id)}" ${excluded.has(p.id)?'':'checked'}><span>${esc('Row '+(Number(p.id.match(/r(\d+)/)?.[1])+1)+' · Column '+(Number(p.id.match(/c(\d+)/)?.[1])+1))}${p.accepted?'':' · '+esc((p.rejection_reasons||[]).join(', ').replaceAll('_',' ')||'not accepted')}</span></label>`).join('');
 $('stack-patch-facts').innerHTML=parts.map(p=>{const d=p.descriptive_medians||{},v=x=>x==null?'Unavailable':Number(x).toLocaleString(undefined,{maximumSignificantDigits:6});return `<p><strong>${esc(p.artifact.channel)}</strong> · ${esc(d.count||0)} included patches · median P95−P5 ${esc(v(d.p95_minus_p5))} · range ${esc(v(d.range))} ${esc(d.unit||'')}</p>`;}).join('')+'<p class="field-help">These describe the included patch medians. They are not a gradient-model amplitude, noise or statistical significance.</p>';
 $('stack-patch-facts').innerHTML+=stackColorDetailsHTML(report);
}
async function reviewStack(){
 const q=stackQualityUI,analysis=stackSettings(),ticket=++q.seq;q.busy=true;q.review=null;$('stack-error').hidden=true;stackActions();
 try{const result=await api('poststack-review',{analysis});if(ticket!==q.seq||!$('stack-dialog').open)return;acceptStackComparisonCandidates(result,analysis,ticket);q.review={analysis,token:result.review_token};$('stack-source').textContent=result.artifact.path;$('stack-status').textContent='Ready to analyze '+result.artifact.target+' · '+result.artifact.filter+' · '+result.artifact.signal_linearity+'. No science image changes. '+(analysis.reuse_report?'Compatible saved native measurements will be reused.':'Applicable native diagnostics will be measured afresh.');$('stack-review-conditions').innerHTML=result.qualifications.length?'<details><summary>Source limitations</summary>'+messageList(result.qualifications)+'</details>':'';}
 catch(error){if(ticket===q.seq)throw error;}
 finally{if(ticket===q.seq){q.busy=false;stackActions();}}
}
async function analyzeStack(recover=false){
 const q=stackQualityUI,ticket=q.seq;if(!recover){if(!q.review)throw Error('Review the current settings first.');q.pending={request_id:'stack-'+uid(),analysis:q.review.analysis,review_token:q.review.token};try{localStorage.setItem(STACK_PENDING,JSON.stringify(q.pending));}catch{q.pending=null;throw Error('Cannot preserve request identity. Enable local storage before starting.');}}
 if(!q.pending)throw Error('No saved request is available to recover.');q.busy=true;stackActions();
 try{const expected=q.pending,job=await api('poststack-quality',expected);if(job.job_kind!=='poststack_quality'||job.poststack_request_id!==expected.request_id)throw Error('Returned job identity does not match the saved request.');if(q.pending?.request_id===expected.request_id){localStorage.removeItem(STACK_PENDING);q.pending=null;}if(ticket===q.seq)q.review=null;await refreshJobs();if(ticket===q.seq&&$('stack-dialog').open){closeDialog('stack-dialog');await openJob(job.id);}}
 catch(error){if(error.data?.not_started===true&&error.data?.code==='review_required'){localStorage.removeItem(STACK_PENDING);q.pending=null;q.review=null;if(ticket===q.seq)$('stack-status').textContent='No analysis started. Review the current source and settings again.';}else if(ticket===q.seq){$('stack-status').textContent='Request not confirmed. Recover the same request before starting another.';}if(ticket===q.seq)throw error;}
 finally{if(ticket===q.seq)q.busy=false;stackActions();}
}
function stackError(error){$('stack-error').hidden=false;$('stack-error').textContent=errorText(error);}
document.addEventListener('click',event=>{
 const el=event.target.closest('button,a');if(!el)return;
 let promise;
 if(el.dataset.stackProduct!==undefined)promise=openStackQuality({kind:'product',job_id:el.dataset.stackRun,relative:el.dataset.stackProduct});
 else if(el.dataset.stackCatalog)promise=openStackQuality({kind:'catalog',frame_id:el.dataset.stackCatalog});
 else if(el.dataset.stackOpenSource)promise=api('open-stack-source',{job_id:el.dataset.stackSourceJob,action:el.dataset.stackOpenSource});
 else if(el.dataset.stackFresh){const job=state.jobs.find(j=>j.id===el.dataset.stackFresh)||state.lastJobSeq.get(el.dataset.stackFresh)?.job;if(job?.poststack_request)promise=openStackQuality(job.poststack_request.source,{freshNative:true,background:job.poststack_request.background,comparison:job.poststack_request.comparison||null});}
 else if(el.id==='stack-reconnect')promise=connect().then(stackActions);
 else if(el.dataset.stackReport){const job=state.jobs.find(j=>j.id===el.dataset.stackReport)||state.lastJobSeq.get(el.dataset.stackReport)?.job;if(job?.poststack_request)promise=openStackQuality(job.poststack_request.source,{jobId:job.id});}
 else if(el.id==='stack-measure-again')promise=Promise.resolve().then(selectFreshStackMeasurement);
 else if(el.id==='stack-review')promise=reviewStack();
 else if(el.id==='stack-analyze')promise=analyzeStack();
 else if(el.id==='stack-recover')promise=analyzeStack(true);
 else if(el.dataset.stackRunFolder)promise=api('open-run',{id:el.dataset.stackRunFolder});
 if(promise)promise.catch(stackError);
});
document.addEventListener('input',event=>{if(event.target.closest('#stack-settings')&&!event.target.closest('#stack-comparison-settings'))stackInvalidated();});
document.addEventListener('change',event=>{try{if(handleStackComparisonChange(event))return;}catch(error){stackError(error);renderStackComparisonControls();return;}if(['stack-grid','stack-patch'].includes(event.target.id)){stackQualityUI.excludedIds=[];stackQualityUI.excludedRectangles=[];$('stack-sample-choices').innerHTML='';$('stack-background-image').innerHTML='';}if(event.target.closest('#stack-settings'))stackInvalidated();});
document.addEventListener('close',event=>{if(event.target.id==='stack-dialog'){stackQualityUI.seq++;stackQualityUI.review=null;}},true);

function stackComparisonRef(ref){
 if(!ref||typeof ref!=='object'||Array.isArray(ref)||Object.keys(ref).sort().join(',')!=='job_id,kind,relative'||ref.kind!=='product'||!['job_id','relative'].every(k=>typeof ref[k]==='string'&&ref[k].length>0&&ref[k].length<=4096&&!ref[k].includes('\0')))throw Error('A saved published-image reference is required for comparison.');
 return {kind:'product',job_id:ref.job_id,relative:ref.relative};
}
function stackComparisonKey(ref){return stableJSON(stackComparisonRef(ref));}
function stackComparisonNormalize(wire,source){
 if(wire==null)return null;
 if(wire.version!=='paired-color-v1'||Object.keys(wire).sort().join(',')!=='baseline_index,sources,version'||!Array.isArray(wire.sources)||wire.sources.length<2||wire.sources.length>4||!Number.isInteger(wire.baseline_index)||wire.baseline_index<0||wire.baseline_index>=wire.sources.length)throw Error('Comparison requires two to four stages and an explicit mask reference.');
 const refs=wire.sources.map(stackComparisonRef),keys=refs.map(stackComparisonKey),current=stackComparisonKey(source);
 if(new Set(keys).size!==keys.length||keys.filter(k=>k===current).length!==1)throw Error('Include the current published image exactly once, with no duplicate stages.');
 return {version:'paired-color-v1',sources:refs,baseline_index:wire.baseline_index};
}
function restoreStackComparison(wire=null){
 const q=stackQualityUI,normalized=stackComparisonNormalize(wire,q.source);
 q.comparison={enabled:Boolean(normalized),refs:normalized?copy(normalized.sources):[],baselineKey:normalized?stackComparisonKey(normalized.sources[normalized.baseline_index]):null,candidates:null};
 renderStackComparisonControls();
}
function stackComparisonContribution(){
 const q=stackQualityUI,c=q.comparison;
 if(!c?.enabled)return null;
 const wire=stackComparisonNormalize({version:'paired-color-v1',sources:c.refs,baseline_index:c.refs.findIndex(ref=>stackComparisonKey(ref)===c.baselineKey)},q.source);
 const known=c.candidates?.choices||[];
 if(wire.sources.some(ref=>known.some(choice=>stackComparisonKey(choice.ref)===stackComparisonKey(ref)&&choice.eligible!==true)))throw Error('A selected comparison stage is unavailable. Review its reason and change the selection.');
 return wire;
}
function stackComparisonCanAnalyze(){
 const q=stackQualityUI;
 try{return stableJSON(q.review?.analysis?.comparison||null)===stableJSON(stackComparisonContribution());}catch{return false;}
}
function acceptStackComparisonCandidates(result,analysis,ticket){
 const q=stackQualityUI;
 if(ticket!==q.seq||!$('stack-dialog').open||stableJSON(analysis.source)!==stableJSON(q.source))return;
 const envelope=result.comparison_candidates;
 if(envelope==null)return;
 if(!Array.isArray(envelope.choices)||envelope.choices.length>32||stackComparisonKey(envelope.current_ref)!==stackComparisonKey(q.source))throw Error('Related-stage response belongs to another source.');
 const keys=new Set();let current=0;
 const choices=envelope.choices.map(row=>{
  const ref=stackComparisonRef(row.ref),key=stackComparisonKey(ref);
  if(keys.has(key)||typeof row.label!=='string'||typeof row.reason!=='string'&&row.reason!==null||typeof row.current!=='boolean'||typeof row.eligible!=='boolean'||row.current!==(key===stackComparisonKey(q.source)))throw Error('Malformed related-stage response.');
  keys.add(key);if(row.current)current++;
  return {ref,label:row.label,reason:row.reason,current:row.current,eligible:row.eligible};
 });
 if(current!==1)throw Error('Related-stage response must identify this image exactly once.');
 if(!q.comparison)restoreStackComparison();
 q.comparison.candidates={current_ref:copy(envelope.current_ref),choices};
 // Discovery never selects/replaces a source or changes the user's baseline.
 renderStackComparisonControls();
}
function stackComparisonChoices(){
 const c=stackQualityUI.comparison,rows=copy(c?.candidates?.choices||[]);
 for(const ref of c?.refs||[]){
  const key=stackComparisonKey(ref);
  if(!rows.some(row=>stackComparisonKey(row.ref)===key))rows.push({ref:copy(ref),label:ref.job_id+' / '+ref.relative,reason:'Saved selection; availability will be checked at Review.',current:key===stackComparisonKey(stackQualityUI.source),eligible:null});
 }
 return rows;
}
function renderStackComparisonControls(){
 const q=stackQualityUI,c=q.comparison||{enabled:false,refs:[],baselineKey:null,candidates:null},locked=Boolean(q.busy||q.loadingReport||q.pending);
 const enabled=$('stack-compare-enabled'),choices=$('stack-comparison-choices'),baseline=$('stack-comparison-baseline');
 const product=q.source?.kind==='product',selected=new Set(c.refs.map(stackComparisonKey));
 const active=document.activeElement,focusKey=active?.dataset?.stackComparisonRef,focusBaseline=active===baseline;
 const currentEligible=c.candidates?.choices.find(row=>row.current)?.eligible;
 enabled.checked=c.enabled;enabled.disabled=locked||!product||(!c.candidates&&!c.enabled)||(currentEligible===false&&!c.enabled);
 $('stack-comparison-help').textContent=!product?'Comparison is available for published RGB products only.':!c.candidates&&!c.enabled?'Default off. Review this analysis to load related stages, then choose two to four and review again.':c.enabled?'Choose two to four stages, including this image. Changing a stage or mask reference requires a new Review.':'Comparison is off. Your previous selection is retained until this dialog is reopened.';
 choices.hidden=!c.enabled;baseline.closest('label').hidden=!c.enabled;
 choices.innerHTML=stackComparisonChoices().map(row=>{
  const key=stackComparisonKey(row.ref),checked=selected.has(key),disabled=locked||row.current||(row.eligible===false&&!checked);
  return '<label><input type="checkbox" data-stack-comparison-ref="'+esc(key)+'" '+(checked?'checked ':'')+(disabled?'disabled':'')+'><span>'+esc(row.label)+(row.current?' · Current image':'')+(row.reason?' · '+esc(row.reason):'')+'</span></label>';
 }).join('');
 baseline.innerHTML=c.refs.map(ref=>{
  const key=stackComparisonKey(ref),row=stackComparisonChoices().find(r=>stackComparisonKey(r.ref)===key);
  return '<option value="'+esc(key)+'" '+(key===c.baselineKey?'selected':'')+'>'+esc(row?.label||ref.job_id+' / '+ref.relative)+'</option>';
 }).join('');
 baseline.disabled=locked||!c.enabled||c.refs.length<2;
 if(focusKey){const target=[...choices.querySelectorAll('[data-stack-comparison-ref]')].find(el=>el.dataset.stackComparisonRef===focusKey);if(target&&!target.disabled)target.focus();}
 else if(focusBaseline&&!baseline.disabled)baseline.focus();
}
function handleStackComparisonChange(event){
 if(!event.target.closest('#stack-comparison-settings'))return false;
 const q=stackQualityUI,c=q.comparison;
 if(q.busy||q.loadingReport||q.pending){renderStackComparisonControls();return true;}
 if(!c)throw Error('Open and review this image before changing comparison stages.');
 if(event.target.id==='stack-compare-enabled'){
  if(event.target.checked){
   if(!c.candidates)throw Error('Review this analysis to load related stages first.');
   const current=stackComparisonRef(q.source);
   if(!c.refs.length)c.refs=[current];
   if(!c.baselineKey)c.baselineKey=stackComparisonKey(current);
  }
  c.enabled=event.target.checked;
 }else if(event.target.dataset.stackComparisonRef!==undefined){
  const key=event.target.dataset.stackComparisonRef,row=stackComparisonChoices().find(r=>stackComparisonKey(r.ref)===key);
  if(!row||row.current||(row.eligible===false&&event.target.checked))throw Error('This comparison stage cannot be selected.');
  if(event.target.checked){
   if(c.refs.length>=4){event.target.checked=false;throw Error('Choose at most four processing stages.');}
   if(!c.refs.some(ref=>stackComparisonKey(ref)===key))c.refs.push(copy(row.ref));
  }else{
   if(key===c.baselineKey){event.target.checked=true;throw Error('Choose another mask reference before removing this stage.');}
   c.refs=c.refs.filter(ref=>stackComparisonKey(ref)!==key);
  }
 }else if(event.target.id==='stack-comparison-baseline'){
  if(!c.refs.some(ref=>stackComparisonKey(ref)===event.target.value))throw Error('Select an included stage as mask reference.');
  c.baselineKey=event.target.value;
 }else return true;
 stackInvalidated();renderStackComparisonControls();stackActions();return true;
}

function stackPairedColorHTML(report){
 const paired=report.paired_candidate_color_field;
 if(!paired||report.artifact?.layout!=='RGB')return '';
 const labels=Array.isArray(report.paired_comparison_sources)?report.paired_comparison_sources:[];
 const name=id=>labels.find(row=>row.stage_id===id)?.label||id;
 const ids=(paired.descriptor?.stages||[]).map(row=>row.stage_id),base=paired.baseline_stage;
 const pair=v=>Array.isArray(v)&&v.length===2?v.map(stackColorNumber).join(' / '):'Not available';
 let html='<section aria-label="Paired processing-stage color variation"><h4>Same-pixel stage comparison</h4><p>Mask reference: '+esc(name(base))+' · '+esc(stackColorCount(paired.supported_patch_count))+' of '+esc(stackColorCount(paired.patch_count))+' compared patches supported.</p><p class="field-help">Same displayed grid; only complete patches inside the common stage overlap are compared.</p><div class="table-scroll"><table><thead><tr><th>Stage</th><th>Normalized R−G / B−G span · pp</th><th>Span change from reference · pp</th><th>Raw unit comparison</th><th>Reason</th></tr></thead><tbody>';
 html+=ids.map(id=>{
  const stage=paired.stages?.[id],delta=paired.baseline_comparisons?.[id],raw=delta?.raw_change;
  const rawText=id===base?'Reference · '+(stage?.source?.unit||'unknown units'):raw?.status==='available_descriptive'?'Available · '+raw.unit:'Not comparable';
  const reason=[stage?.reason,delta?.reason,raw?.reason].filter(Boolean).join(' ');
  return '<tr><td>'+esc(name(id))+(id===base?' · Mask reference':'')+'</td><td>'+esc(pair(stage?.normalized_color?.spatial_p95_minus_p5_pp))+'</td><td>'+esc(id===base?'Reference':pair(delta?.normalized_color_change?.target_minus_baseline_spatial_span_pp))+'</td><td>'+esc(rawText)+'</td><td>'+esc(reason||'Descriptive only')+'</td></tr>';
 }).join('');
 return html+'</tbody></table></div><p class="field-help">Same retained pixels and baseline mask; each stage has its own positive channel normalizers. Changes depend on background offsets and scaling, not confirmed sky improvement, significance, flux loss or SNR. Source halos and diffuse signal can remain.</p></section>';
}
