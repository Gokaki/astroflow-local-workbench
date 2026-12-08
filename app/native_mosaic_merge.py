"""Offline stock GradientMergeMosaic script renderer; no vendor code included.

The caller owns canonical source/grid/range auditing, heavy permit/all registries,
Job.command, private host, full output/source-after QA and publication. This file
never launches a process. Native API execution is NOT verified by source rendering.
"""
import json
import math
from pathlib import PurePath
import re

POLICY = 'stock-gradientmergemosaic-two-mono-v1'


def normalize_request(value):
    if not isinstance(value, dict):
        raise ValueError('Native merge request must be an object')
    keys = {'inputs', 'output', 'mask_output', 'receipt', 'shape', 'band', 'parameters', 'qualifications'}
    if set(value) != keys:
        raise ValueError('Native merge request fields differ from the typed contract')
    def path(v):
        if not isinstance(v, str) or not v or '\x00' in v or not PurePath(v).is_absolute() or '..' in PurePath(v).parts:
            raise ValueError('Use absolute, canonical caller-owned paths')
        return v
    inputs = value['inputs']
    if not isinstance(inputs, list) or len(inputs) != 2:
        raise ValueError('Exactly two same-filter registered mono tiles are required')
    rows = []
    for item in inputs:
        if (not isinstance(item, dict) or set(item) != {'path', 'sha256', 'signal_linearity', 'grid_sha256'}
                or item['signal_linearity'] != 'linear'):
            raise ValueError('Canonical linear input metadata is required')
        for k in ('sha256', 'grid_sha256'):
            if not isinstance(item[k], str) or not re.fullmatch('[0-9a-f]{64}', item[k]):
                raise ValueError('Missing canonical input/grid seal')
        rows.append({**item, 'path': path(item['path'])})
    if rows[0]['grid_sha256'] != rows[1]['grid_sha256']:
        raise ValueError('Native merge requires one common projected grid')
    output, mask, receipt = (path(value[k]) for k in ('output', 'mask_output', 'receipt'))
    if len({rows[0]['path'], rows[1]['path'], output, mask, receipt}) != 5:
        raise ValueError('Sources and three owned outputs must be distinct')
    shape = value['shape']
    if not isinstance(shape, list) or len(shape) != 2 or any(type(n) is not int or not 1 <= n <= 2**31-1 for n in shape):
        raise ValueError('Shape must be positive [height,width] integers')
    if not isinstance(value['band'], str) or not re.fullmatch('[A-Za-z0-9_-]{1,24}', value['band']):
        raise ValueError('Choose one explicit same-filter band')
    params = value['parameters']
    if not isinstance(params, dict) or set(params) - {'combination', 'shrink_radius', 'feather_radius'}:
        raise ValueError('Unsupported native merge control')
    mode = params.get('combination', 'average')
    if not isinstance(mode, str) or mode not in ('average', 'overlay'):
        raise ValueError('Choose Average or Overlay explicitly')
    shrink, feather = params.get('shrink_radius', 1), params.get('feather_radius', 10)
    # Product bounds, not a claim about the native parameter limits/defaults.
    if type(shrink) is not int or not 0 <= shrink <= 64 or type(feather) is not int or not 0 <= feather <= 1024:
        raise ValueError('Shrink/feather must be bounded integer pixel radii')
    quals = value['qualifications']
    if not isinstance(quals, list) or any(not isinstance(q, str) or not q.strip() for q in quals):
        raise ValueError('Qualifications must be nonempty text entries')
    return {**value, 'inputs': rows, 'shape': list(shape), 'qualifications': list(quals),
            'parameters': {'combination': mode, 'shrink_radius': shrink,
                           'feather_radius': feather, 'black_point': 0, 'generate_mask': True}}


def render_native_merge(value):
    """Return standalone PJSR. No process, filesystem or image access here."""
    spec = normalize_request(value)
    encoded = json.dumps(spec, ensure_ascii=True, allow_nan=False)
    return r'''// Owned wrapper; stock native process, no PMM/Trim source included.
#include <pjsr/StdIcon.jsh>
var spec=__SPEC__;
function writeJson(path,v){if(File.exists(path))throw new Error("Receipt exists");var f=new File;f.createForWriting(path);f.outText(JSON.stringify(v,null,2));f.close();}
function saveFloat32(w,path){
 if(File.exists(path))throw new Error("Refusing existing output");
 var f=new FileFormatInstance(new FileFormat(".fit",false,true));
 if(!f.create(path,""))throw new Error("Cannot create FITS");
 try{var d=new ImageDescription;d.bitsPerSample=32;d.ieeefpSampleFormat=true;
 if(!f.setOptions(d))throw new Error("F32 options refused");f.keywords=w.keywords;
 if(!f.writeImage(w.mainView.image))throw new Error("FITS write failed");}finally{f.close();}
}
function mono(w){var i=w.mainView.image;return !i.isColor&&i.numberOfChannels===1&&i.width===spec.shape[1]&&i.height===spec.shape[0];}
var result={policy:"stock-gradientmergemosaic-two-mono-v1",ok:false,inputs:spec.inputs,band:spec.band,
 requested:spec.parameters,qualifications:spec.qualifications,
 scientific_scope:"Linear-domain native gradient merge; no geometric acceptance, physical photometry or noise-removal claim",
 support_semantics:"Native samples <=0 are transparent; not an independent exact scientific support mask"};
var fresh=[],failure=null;
try{
 if(File.exists(spec.output)||File.exists(spec.mask_output)||File.exists(spec.receipt))throw new Error("Owned output already exists");
 var prior=ImageWindow.windows.map(function(w){return w.mainView.fullId;});
 var P=new GradientMergeMosaic;
 for(var key of ["targetFrames","type","nShrinkCount","nFeatherRadius","blackPoint","generateMask"])
  if(typeof P[key]==="undefined")throw new Error("Installed GMM parameter unavailable: "+key);
 var mode=spec.parameters.combination==="average"?P.Average:P.Overlay;
 if(typeof mode!=="number"||!isFinite(mode))throw new Error("Installed GMM enum unavailable");
 P.targetFrames=[[true,spec.inputs[0].path],[true,spec.inputs[1].path]];
 P.type=mode;P.nShrinkCount=spec.parameters.shrink_radius;P.nFeatherRadius=spec.parameters.feather_radius;
 P.blackPoint=0;P.generateMask=true;
 result.process_source=P.toSource();result.actual={targetFrames:P.targetFrames,type:P.type,
 nShrinkCount:P.nShrinkCount,nFeatherRadius:P.nFeatherRadius,blackPoint:P.blackPoint,generateMask:P.generateMask};
 if(JSON.stringify(P.targetFrames)!==JSON.stringify([[true,spec.inputs[0].path],[true,spec.inputs[1].path]])||P.type!==mode||
 P.nShrinkCount!==spec.parameters.shrink_radius||P.nFeatherRadius!==spec.parameters.feather_radius||P.blackPoint!==0||P.generateMask!==true)
  throw new Error("Native parameter readback differs");
 result.executeGlobal=P.executeGlobal();if(result.executeGlobal!==true)throw new Error("GMM executeGlobal failed");
 fresh=ImageWindow.windows.filter(function(w){return prior.indexOf(w.mainView.fullId)<0;});
 result.created_ids=fresh.map(function(w){return w.mainView.fullId;});
 var science=fresh.filter(function(w){return /^MergeMosaic(?:[0-9_].*)?$/.test(w.mainView.id);});
 var masks=fresh.filter(function(w){return /^MergeMosaicMask(?:[0-9_].*)?$/.test(w.mainView.id);});
 if(fresh.length!==2||science.length!==1||masks.length!==1)throw new Error("Native output identities ambiguous");
 if(!mono(science[0])||!mono(masks[0])||!science[0].mainView.image.isReal)throw new Error("Native output geometry/layout differs");
 result.output_view=science[0].mainView.fullId;result.mask_view=masks[0].mainView.fullId;
 result.prewrite_range={minimum:science[0].mainView.image.minimum(),maximum:science[0].mainView.image.maximum()};
 if(!isFinite(result.prewrite_range.minimum)||!isFinite(result.prewrite_range.maximum))throw new Error("Native endpoint nonfinite");
 saveFloat32(science[0],spec.output);saveFloat32(masks[0],spec.mask_output);
 result.output=spec.output;result.mask_output=spec.mask_output;result.ok=true;
}catch(e){failure=e;result.error=String(e);}
finally{
 try{writeJson(spec.receipt,result);}catch(e){if(failure===null)failure=e;}
 for(var w of fresh)try{w.forceClose();}catch(e){if(failure===null)failure=e;}
}
if(failure!==null)throw failure;
'''.replace('__SPEC__', encoded)
