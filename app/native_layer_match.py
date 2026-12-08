"""Pure native renderer: align assembled mono color layers to retained L.

Reuses the captured stock SA parameter/open/capture helpers. No execution/IO.
"""
import json,re
from pathlib import PurePosixPath
from native_direct_sa import _SCRIPT

def render_layer_match(spec):
    if type(spec) is not dict or set(spec)!={'reference','layers','shape','output_dir','receipt','qualifications'}:
        raise ValueError('Exact reference/layers/shape/output_dir/receipt/qualifications required')
    def path(p):
        if type(p) is not str or not PurePosixPath(p).is_absolute() or '..' in PurePosixPath(p).parts or '\0' in p:
            raise ValueError('Absolute canonical path required')
        return p
    def row(k,r):
        if type(r) is not dict or set(r)!={'path','sha256'} or not re.fullmatch('[0-9a-f]{64}',r.get('sha256','')):
            raise ValueError('Canonical source path and SHA required')
        return dict(key=k,path=path(r['path']),sha256=r['sha256'])
    if type(spec['layers']) is not dict or set(spec['layers'])!={'R','G','B'}:raise ValueError('Three mono color layers required')
    rows=[row('reference',spec['reference'])]+[row(b,spec['layers'][b]) for b in 'RGB']
    if len({r['path'] for r in rows})!=4:raise ValueError('Distinct sources required')
    shape=spec['shape']
    if type(shape) is not list or len(shape)!=2 or any(type(n) is not int or n<1 for n in shape):raise ValueError('Positive reference height,width required')
    out,receipt=path(spec['output_dir']),path(spec['receipt'])
    if PurePosixPath(receipt).parent!=PurePosixPath(out):raise ValueError('Fresh owned direct receipt required')
    if any(PurePosixPath(out) in PurePosixPath(r['path']).parents for r in rows):raise ValueError('Sources cannot be inside output directory')
    quals=spec['qualifications']
    if type(quals) is not list or any(type(q) is not str or not q.strip() for q in quals):raise ValueError('Text qualifications required')
    packet=dict(inputs=rows,shape=shape,output_dir=out,receipt=receipt,qualifications=quals)
    prefix,marker,_=_SCRIPT.partition('try{\n if(ImageWindow.windows.length!==0)')
    if not marker:raise ValueError('Reviewed native helper boundary changed')
    return prefix.replace('__SPEC__',json.dumps(packet,ensure_ascii=True,allow_nan=False))+_MAIN

_MAIN=r'''
result.policy="native-sa-assembled-mono-RGB-to-retained-L-v1";
result.qualifications.push("Final per-layer native registration resamples the assembled layers; not a one-resampling-from-originals claim.");
try{
 if(ImageWindow.windows.length!==0)fail("Fresh owned empty native host required");
 if(File.directoryExists(spec.output_dir)||File.exists(spec.receipt))fail("Fresh output namespace required");
 File.createDirectory(spec.output_dir,true);console.beginLog(spec.output_dir+"/console.log");logging=true;
 reference=openSource("reference");
 if(reference.mainView.image.height!==spec.shape[0]||reference.mainView.image.width!==spec.shape[1])fail("Reference canvas differs");
 result.fixed_canvas={height:spec.shape[0],width:spec.shape[1],reference_id:reference.mainView.id,origin:"Retained L pixel canvas; no celestial WCS claim"};
 var bands=["R","G","B"];
 for(var b=0;b<bands.length;++b){var band=bands[b];
  var target=openSource(band);
  var match=runStage("final_"+band+"_to_L",reference,target,StarAlignment.prototype.RegisterMatch);
  if(match.images.length!==1)fail("Expected exactly one matched SCI for "+band);
  var w=match.images[0];
  if(w.mainView.image.width!==spec.shape[1]||w.mainView.image.height!==spec.shape[0])fail("Matched layer canvas differs");
  result.science[band]=outputRecord(match.stage,w);close(target);
  for(var c=0;c<match.created.length;++c)close(match.created[c]);
 }
 result.reference_after=record(reference);result.ok=true;
}catch(e){if(firstError===null)firstError=e;result.error=String(firstError);result.failed_stage=active?active.name:"setup_or_capture";
 if(active){active.status="failed";active.error=String(firstError);try{captureStage(active);}catch(c){result.partial_capture_error=String(c);}}
 console.criticalln(String(firstError));}
finally{
 if(firstError!==null)result.ok=false;
 for(var i=owned.length-1;i>=0;--i)close(owned[i]);
 if(logging){try{console.endLog();}catch(e){result.log_close_error=String(e);if(firstError===null)firstError=e;result.ok=false;}}
 if(File.directoryExists(spec.output_dir)){try{if(File.exists(spec.receipt))fail("Receipt exists");File.writeTextFile(spec.receipt,JSON.stringify(result,null,2));}catch(e){if(firstError===null)firstError=e;}}
}
if(firstError!==null)throw firstError;
'''
