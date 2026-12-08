"""Pure renderer for one privately owned native StarAlignment investigation.

No launch, image access, vendor source or process/global preference changes.
Caller supplies canonical source seals and owns Job.command, audit, heavy permit,
all seven registries, output QA and private process-group drain.
"""
import json
import re
from pathlib import PurePosixPath

POLICY = 'native-sa-union-L-then-original-colors-match-v1'
KEYS = tuple(f'panel{p}_{b}' for p in (1, 2) for b in ('L', 'R', 'G', 'B'))


def normalize_request(spec):
    if type(spec) is not dict or set(spec) != {'inputs', 'output_dir', 'receipt', 'qualifications'}:
        raise ValueError('Expected inputs/output_dir/receipt/qualifications')
    def path(value):
        if (type(value) is not str or not value or '\x00' in value
                or not PurePosixPath(value).is_absolute() or '..' in PurePosixPath(value).parts):
            raise ValueError('Absolute caller-owned canonical paths required')
        return value
    rows = spec['inputs']
    if type(rows) is not list or len(rows) != 8:
        raise ValueError('Exactly eight original mono inputs required')
    inputs = {}
    for row in rows:
        if type(row) is not dict or set(row) != {'key', 'path', 'sha256'}:
            raise ValueError('Each input requires key/path/sha256')
        key = row['key']
        if type(key) is not str or key not in KEYS or key in inputs:
            raise ValueError('Exact unique panel1/2 L/R/G/B keys required')
        if type(row['sha256']) is not str or not re.fullmatch('[0-9a-f]{64}', row['sha256']):
            raise ValueError('Canonical declared source SHA256 required')
        inputs[key] = dict(row, path=path(row['path']))
    out, receipt = path(spec['output_dir']), path(spec['receipt'])
    if PurePosixPath(receipt).parent != PurePosixPath(out):
        raise ValueError('Receipt must be directly inside the fresh output directory')
    if len({row['path'] for row in inputs.values()}) != 8:
        raise ValueError('Distinct original sources required')
    for row in inputs.values():
        if PurePosixPath(out) == PurePosixPath(row['path']) or PurePosixPath(out) in PurePosixPath(row['path']).parents:
            raise ValueError('Source must not be inside owned output directory')
    quals = spec['qualifications']
    if type(quals) is not list or any(type(q) is not str or not q.strip() for q in quals):
        raise ValueError('Qualifications must be nonempty text entries')
    return {'inputs': [inputs[k] for k in KEYS], 'output_dir': out,
            'receipt': receipt, 'qualifications': list(quals)}


def render_direct_sa(spec):
    encoded = json.dumps(normalize_request(spec), ensure_ascii=True, allow_nan=False)
    return _SCRIPT.replace('__SPEC__', encoded)


_SCRIPT = r'''// Native process only. Fresh private Job.command host required.
var spec=__SPEC__;
var result={schema_version:1,policy:"native-sa-union-L-then-original-colors-match-v1",ok:false,
 inputs:spec.inputs,stages:[],science:{},qualifications:spec.qualifications.concat([
 "Native StarAlignment success is not independent geometric acceptance.",
 "Native masks and graphical distortion maps are diagnostics, not independent full-kernel support certificates.",
 "Prior target resampling clipped signed/>1 samples; no-normalize import does not guarantee no-clipping resampling.",
 "No photometric frame adaptation, DBE, SPCC, STF, rescaling or source recalibration requested.",
 "Declared input SHA256 values are caller evidence; this PJSR does not compute file hashes."
 ]),full_nonlinear_domain_propagation_verified:false};
var owned=[],logging=false,firstError=null,active=null,reference=null;
function fail(s){throw new Error(s);}
function ids(){return ImageWindow.windows.map(function(w){return w.mainView.id;});}
function retain(w){if(owned.indexOf(w)<0)owned.push(w);return w;}
function close(w){try{if(w&&!w.isNull)w.forceClose();}catch(e){result.cleanup_errors=(result.cleanup_errors||[]).concat([String(e)]);}}
function record(w){var i=w.mainView.image;return {id:w.mainView.id,width:i.width,height:i.height,
 channels:i.numberOfChannels,is_color:i.isColor,bits_per_sample:i.bitsPerSample,is_real:i.isReal,
 minimum:i.minimum(),maximum:i.maximum()};}
function checkMono(w){var i=w.mainView.image;
 if(i.isColor||i.numberOfChannels!==1||!i.isReal||i.bitsPerSample!==32)fail("Expected native Float32 mono SCI: "+w.mainView.id);}
function openSource(key){var row=null;
 for(var i=0;i<spec.inputs.length;++i)if(spec.inputs[i].key===key)row=spec.inputs[i];
 if(row===null)fail("Missing original source "+key);
 var a=ImageWindow.open(row.path,"","no-normalize",true);
 if(a.length<1)fail("No primary source "+key);
 for(var n=0;n<a.length;++n)retain(a[n]);
 for(var n=1;n<a.length;++n)close(a[n]);
 var w=a[0];checkMono(w);w.mainView.id="AF_DIRECT_"+key;
 result.source_views=result.source_views||{};result.source_views[key]=record(w);return w;
}
function writeFITS(w,path){if(File.exists(path))fail("Refuse existing FITS "+path);
 var f=new FileFormatInstance(new FileFormat(".fit",false,true));
 if(!f.create(path,""))fail("Cannot create FITS");
 try{var d=new ImageDescription;d.bitsPerSample=w.mainView.image.bitsPerSample;
 d.ieeefpSampleFormat=w.mainView.image.isReal;if(!f.setOptions(d))fail("FITS options refused");
 f.keywords=w.keywords;if(!f.writeImage(w.mainView.image))fail("FITS write failed");}finally{f.close();}}
function capture(w,prefix){var r=record(w),base=spec.output_dir+"/"+prefix;
 r.xisf=base+".xisf";r.fits=base+".fit";
 if(File.exists(r.xisf)||File.exists(r.fits))fail("Refuse existing capture "+base);
 if(!w.saveAs(r.xisf,false,false,false,false))fail("XISF save failed");writeFITS(w,r.fits);return r;}
function newWindows(before){return ImageWindow.windows.filter(function(w){return before.indexOf(w.mainView.id)<0;});}
function captureStage(s){var fresh=newWindows(s.before_ids);s.created_ids=fresh.map(function(w){retain(w);return w.mainView.id;});
 s.outputs=s.outputs||[];
 for(var i=0;i<fresh.length;++i){var id=fresh[i].mainView.id;
 if(s.outputs.some(function(r){return r.id===id;}))continue;
 try{s.outputs.push(capture(fresh[i],s.name+"__"+id.replace(/[^A-Za-z0-9_]/g,"_")));}
 catch(e){s.capture_errors=(s.capture_errors||[]).concat([{id:id,error:String(e)}]);if(firstError===null)firstError=e;}}
 return fresh;}
function processFor(ref,mode){if(typeof mode!=="number"||!isFinite(mode))fail("Installed StarAlignment mode unavailable");var P=new StarAlignment;
 P.referenceImage=ref.mainView.id;P.referenceIsFile=false;P.targets=[];P.mode=mode;
 P.distortionCorrection=true;P.rbfType=StarAlignment.prototype.DDMThinPlateSpline;
 P.maxSplinePoints=4000;P.splineOrder=2;P.splineSmoothness=0.005;
 P.restrictToPreviews=false;P.frameAdaptation=false;P.randomizeMosaic=false;
 P.generateMasks=true;P.generateDrizzleData=true;P.generateDistortionMaps=true;
 P.generateHistoryProperties=true;P.inheritAstrometricSolution=false;
 P.pixelInterpolation=StarAlignment.prototype.Lanczos4;P.clampingThreshold=0.30;
 P.outputSampleFormat=StarAlignment.prototype.f32;P.outputDirectory=spec.output_dir;
 P.outputExtension=".xisf";P.outputPrefix="native-";P.outputPostfix="_r";
 P.maskPostfix="_m";P.distortionMapPostfix="_dm";P.overwriteExistingFiles=false;return P;}
function actual(P){return {referenceImage:P.referenceImage,referenceIsFile:P.referenceIsFile,mode:P.mode,
 distortionCorrection:P.distortionCorrection,rbfType:P.rbfType,maxSplinePoints:P.maxSplinePoints,
 splineOrder:P.splineOrder,splineSmoothness:P.splineSmoothness,frameAdaptation:P.frameAdaptation,
 pixelInterpolation:P.pixelInterpolation,clampingThreshold:P.clampingThreshold,outputSampleFormat:P.outputSampleFormat,
 generateMasks:P.generateMasks,generateDrizzleData:P.generateDrizzleData,generateDistortionMaps:P.generateDistortionMaps};}
function runStage(name,ref,target,mode){var s={name:name,before_ids:ids(),target:target.mainView.id,
 reference:ref.mainView.id,status:"running"};result.stages.push(s);active=s;
 var P=processFor(ref,mode);s.process_source_before=P.toSource();s.actual_before=actual(P);
 var ok=P.executeOn(target.mainView,false)===true;
 s.executeOn=ok;s.process_source_after=P.toSource();s.actual_after=actual(P);s.outputData=P.outputData;
 var fresh=captureStage(s);if(firstError!==null)throw firstError;if(!ok)fail("StarAlignment executeOn returned false: "+name);
 if(!P.outputData||P.outputData.length!==1||typeof P.outputData[0][0]!=="string")fail("Native outputData image identities unavailable: "+name);
 var scienceIds=P.outputData[0][0].trim().split(/\s+/);s.science_ids=scienceIds;
 var images=[];
 for(var i=0;i<scienceIds.length;++i){var matches=fresh.filter(function(w){return w.mainView.id===scienceIds[i];});
 if(matches.length!==1)fail("Native SCI identity missing/ambiguous: "+scienceIds[i]);checkMono(matches[0]);images.push(matches[0]);}
 s.status="captured_pending_independent_QA";active=null;return {images:images,created:fresh,stage:s};}
function outputRecord(s,w){var a=s.outputs.filter(function(r){return r.id===w.mainView.id;});if(a.length!==1)fail("Missing captured SCI");return a[0];}
try{
 if(ImageWindow.windows.length!==0)fail("Fresh owned empty native host required; existing windows untouched");
 if(File.directoryExists(spec.output_dir)||File.exists(spec.receipt))fail("Fresh owned output namespace required");
 File.createDirectory(spec.output_dir,true);console.beginLog(spec.output_dir+"/console.log");logging=true;
 var p1=openSource("panel1_L"),p2=openSource("panel2_L");
 var union=runStage("L_union",p1,p2,StarAlignment.prototype.RegisterUnionSeparate);
 if(union.images.length!==2)fail("UnionSeparate must return two SCI images");
 // This suffix/order is captured in the previous actual native interface receipt.
 var expected1=p2.mainView.id+"_mosaic_1",expected2=p2.mainView.id+"_mosaic_2";
 if(union.images[0].mainView.id!==expected1||union.images[1].mainView.id!==expected2)fail("Native union reference/target identity differs");
 reference=union.images[0];result.science.panel1_L=outputRecord(union.stage,reference);
 result.science.panel2_L=outputRecord(union.stage,union.images[1]);
 result.fixed_canvas={width:reference.mainView.image.width,height:reference.mainView.image.height,
 reference_id:reference.mainView.id,origin:"native union reference; no hand shift or crop"};
 for(var j=0;j<union.created.length;++j)if(union.created[j]!==reference)close(union.created[j]);close(p1);close(p2);
 var keys=["panel1_R","panel1_G","panel1_B","panel2_R","panel2_G","panel2_B"];
 for(var k=0;k<keys.length;++k){var source=openSource(keys[k]);
 var match=runStage(keys[k]+"_match",reference,source,StarAlignment.prototype.RegisterMatch);
 if(match.images.length!==1)fail("RegisterMatch must return exactly one SCI");var w=match.images[0];
 if(w.mainView.image.width!==result.fixed_canvas.width||w.mainView.image.height!==result.fixed_canvas.height)
 fail("RegisterMatch output differs from fixed union canvas");
 result.science[keys[k]]=outputRecord(match.stage,w);
 for(var c=0;c<match.created.length;++c)close(match.created[c]);close(source);}
 result.reference_after=record(reference);result.ok=Object.keys(result.science).length===8;
 if(!result.ok)fail("Eight SCI captures required");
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
