"""Pure typed generic two-panel mono-LRGB native StarAlignment renderer.

No source/image access, launch, installed-code change or GUI manipulation. The
caller owns canonical source bindings, Job.command and actual acceptance.
"""
import json
from native_direct_sa import normalize_request as _base_request, _SCRIPT

POLICY = 'native-sa-two-LRGB-union-per-band-reference-v1'
BANDS = ('R','G','B')


def normalize_generic_sa(value):
    required = {'inputs','output_dir','receipt','qualifications','per_band_reference'}
    if type(value) is not dict or set(value) != required:
        raise ValueError('Exact sources/output/receipt/qualifications/per_band_reference required')
    selection = value['per_band_reference']
    if type(selection) is not dict or set(selection) != set(BANDS):
        raise ValueError('Select one explicit reference for each R/G/B band')
    choices = {}
    for band in BANDS:
        mode = selection[band]
        if type(mode) is not str or mode not in ('common_luminance','same_filter'):
            raise ValueError('Band reference must be common_luminance or same_filter')
        choices[band] = mode
    base = _base_request({k:value[k] for k in required if k != 'per_band_reference'})
    return dict(base,per_band_reference=choices)


def render_generic_sa(value):
    spec = normalize_generic_sa(value)
    prefix, marker, unused = _SCRIPT.partition('try{\n if(ImageWindow.windows.length!==0)')
    if not marker:raise ValueError('Reviewed direct-SA helper boundary changed')
    return prefix.replace('__SPEC__',json.dumps(spec,ensure_ascii=True,allow_nan=False)) + _MAIN


_MAIN = r'''
result.policy="native-sa-two-LRGB-union-per-band-reference-v1";
result.per_band_reference=spec.per_band_reference;
result.planned_native_calls=7;
result.registration_strategy="L UnionSeparate; each original P1 color to L union; each original P2 color once to explicitly selected L/P1-color reference";
result.qualifications.push("Per-band reference choices are explicit registration inputs, not a recommendation or evidence of accepted geometry.");
result.qualifications.push("A retained reference template may be interpolated; no claim of reconstruction from unresampled reference pixels.");
function openOriginal(key){var w=openSource(key),r=result.source_views[key];
 if(!isFinite(r.minimum)||!isFinite(r.maximum)||r.minimum<0||r.maximum>1)
  fail("Original source outside this native [0,1] family; no rescale or clipping applied: "+key);
 return w;}
function requireCanvas(w){checkMono(w);
 if(w.mainView.image.width!==result.fixed_canvas.width||w.mainView.image.height!==result.fixed_canvas.height)
  fail("Native output differs from fixed L union canvas: "+w.mainView.id);}
function closeCreatedExcept(group,keep){for(var n=0;n<group.length;++n)if(group[n]!==keep)close(group[n]);}
try{
 if(ImageWindow.windows.length!==0)fail("Fresh owned empty native host required; existing windows untouched");
 if(File.directoryExists(spec.output_dir)||File.exists(spec.receipt))fail("Fresh owned output namespace required");
 File.createDirectory(spec.output_dir,true);console.beginLog(spec.output_dir+"/console.log");logging=true;
 var p1L=openOriginal("panel1_L"),p2L=openOriginal("panel2_L");
 var union=runStage("L_union",p1L,p2L,StarAlignment.prototype.RegisterUnionSeparate);
 if(union.images.length!==2)fail("UnionSeparate must return exactly two SCI images");
 var expected1=p2L.mainView.id+"_mosaic_1",expected2=p2L.mainView.id+"_mosaic_2";
 if(union.images[0].mainView.id!==expected1||union.images[1].mainView.id!==expected2)
  fail("Native union reference/target identity differs from captured interface");
 reference=union.images[0];result.fixed_canvas={width:reference.mainView.image.width,height:reference.mainView.image.height,
  reference_id:reference.mainView.id,origin:"Native P1L union pixel canvas; no hardcoded dimensions/hand shift/celestial WCS assertion"};
 requireCanvas(reference);requireCanvas(union.images[1]);
 result.science.panel1_L=outputRecord(union.stage,reference);
 result.science.panel2_L=outputRecord(union.stage,union.images[1]);
 closeCreatedExcept(union.created,reference);close(p1L);close(p2L);
 var bands=["R","G","B"];
 for(var k=0;k<bands.length;++k){var band=bands[k];
  var source1=openOriginal("panel1_"+band);
  var first=runStage("panel1_"+band+"_to_L",reference,source1,StarAlignment.prototype.RegisterMatch);
  if(first.images.length!==1)fail("Expected one P1 "+band+" SCI");
  var firstSCI=first.images[0];requireCanvas(firstSCI);
  result.science["panel1_"+band]=outputRecord(first.stage,firstSCI);
  closeCreatedExcept(first.created,firstSCI);close(source1);
  var selected=spec.per_band_reference[band]==="same_filter"?firstSCI:reference;
  if(selected===reference)close(firstSCI);
  var source2=openOriginal("panel2_"+band);
  var second=runStage("panel2_"+band+"_to_"+spec.per_band_reference[band],selected,source2,StarAlignment.prototype.RegisterMatch);
  if(second.images.length!==1)fail("Expected one P2 "+band+" SCI");
  requireCanvas(second.images[0]);result.science["panel2_"+band]=outputRecord(second.stage,second.images[0]);
  closeCreatedExcept(second.created,null);close(source2);close(firstSCI);
  // At this boundary only the fixed L reference is retained, not previous bands.
  var live=ImageWindow.windows;
  if(live.length!==1||live[0].mainView.id!==reference.mainView.id)
   fail("Unexpected live windows after completing band "+band);
 }
 result.outputs=[];
 var keys=["panel1_L","panel1_R","panel1_G","panel1_B","panel2_L","panel2_R","panel2_G","panel2_B"];
 for(var j=0;j<keys.length;++j){if(!result.science[keys[j]])fail("Missing captured "+keys[j]);
  result.outputs.push({key:keys[j],artifact:result.science[keys[j]]});}
 result.reference_after=record(reference);result.ok=result.outputs.length===8;
 if(!result.ok)fail("Eight SCI outputs required");
}catch(e){if(firstError===null)firstError=e;result.error=String(firstError);result.failed_stage=active?active.name:"setup_or_capture";
 if(active){active.status="failed";active.error=String(firstError);try{captureStage(active);}catch(c){result.partial_capture_error=String(c);}}
 console.criticalln(String(firstError));}
finally{
 if(firstError!==null)result.ok=false;
 for(var i=owned.length-1;i>=0;--i)close(owned[i]);
 if(logging){try{console.endLog();}catch(e){result.log_close_error=String(e);if(firstError===null)firstError=e;result.ok=false;}}
 if(File.directoryExists(spec.output_dir)){try{if(File.exists(spec.receipt))fail("Receipt exists");
 File.writeTextFile(spec.receipt,JSON.stringify(result,null,2));}catch(e){if(firstError===null)firstError=e;}}
}
if(firstError!==null)throw firstError;
'''
