"""Source-only renderer: two fresh L solves, per-panel shared native astrometry.

Rendering reads installed vendor TEXT for manifest/exact BSD MBC excerpt, never
science. Caller alone binds originals, executes Job.command and owns admission.
"""
from workbench_config import configured_path
from pathlib import Path
import hashlib
import csv
import json
import math
import re
from native_mbc import _engine_text, vendor_sources, PINNED_VENDOR_SOURCES

POLICY = 'two-fresh-L-solves-shared-panel-astrometry-native-warp-v1'
KEYS = tuple(f'panel{p}_{b}' for p in (1,2) for b in ('L','R','G','B'))
VENDOR = configured_path('PI_ADP', 'unconfigured/pi-adp')
SOLVER = dict(version='6.3.1',useActive=True,files=[],catalogMode=0,
              magnitude=17,autoMagnitude=False,
              databasePath='',maxIterations=100,structureLayers=5,minStructureSize=0,
              hotPixelFilterRadius=1,noiseReductionFilterRadius=0,sensitivity=.5,peakResponse=.5,
              brightThreshold=3.,maxStarDistortion=.6,autoPSF=False,generateErrorImg=False,
              showStars=False,showStarMatches=False,showSimplifiedSurfaces=False,showDistortion=False,
              distortionCorrection=True,maxSplinePoints=4000,splineOrder=2,splineSmoothing=.005,
              enableSimplifier=True,simplifierRejectFraction=.1,outlierDetectionRadius=160,
              outlierDetectionMinThreshold=4.,outlierDetectionSigma=5.,generateDistortModel=False,
              outSuffix='_ast',projection=0,projectionOriginMode=0,restrictToHQStars=False,
              intersectionMode=1,tryApparentCoordinates=False,tryExhaustiveInitialAlignment=False)


def normalize_spec(value):
    fields={'items','same_grid_evidence','solver_hints','output_dir','receipt','max_output_pixels','qualifications','purpose','local_catalogs'}
    if type(value) is not dict or set(value)!=fields or value['purpose']!='quality_review':
        raise ValueError('Exact quality_review shared-astrometry packet required')
    def path(v):
        if type(v) is not str or not v or '\0' in v or not Path(v).is_absolute() or '..' in Path(v).parts:
            raise ValueError('Canonical absolute path required')
        return v
    def sha(v):
        if type(v) is not str or not re.fullmatch('[0-9a-f]{64}',v):raise ValueError('Expected complete SHA256 required')
        return v
    if type(value['items']) is not list or len(value['items'])!=8:raise ValueError('Eight original supplied mono masters required')
    rows={}
    for row in value['items']:
        if type(row) is not dict or set(row)!={'key','path','sha256','width','height'} or type(row['key']) is not str or row['key'] not in KEYS or row['key'] in rows:
            raise ValueError('Exact unique original key/path/sha256/width/height required')
        if any(type(row[k]) is not int or row[k]<32 for k in ('width','height')) or row['width']*row['height']>250_000_000:
            raise ValueError('Bounded source dimensions required')
        p=path(row['path'])
        if Path(p).suffix.lower()!='.xisf':raise ValueError('Original XISF masters required')
        rows[row['key']]=dict(row,path=p,sha256=sha(row['sha256']))
    if len({r['path'] for r in rows.values()})!=8:raise ValueError('Distinct original files required')
    for panel in ('panel1','panel2'):
        if len({(rows[panel+'_'+b]['width'],rows[panel+'_'+b]['height']) for b in 'LRGB'})!=1:
            raise ValueError('Panel band dimensions differ; cannot transfer one pixel model')
    e=value['same_grid_evidence']
    if type(e) is not dict or set(e)!={'path','sha256','acknowledged'} or e['acknowledged'] is not True:
        raise ValueError('Explicit immutable measured same-grid evidence acknowledgement required')
    evidence=dict(path=path(e['path']),sha256=sha(e['sha256']),acknowledged=True)
    hints=value['solver_hints']
    if type(hints) is not dict or set(hints)!={'panel1','panel2'}:raise ValueError('Exactly two solver hints required')
    clean={}
    for panel,h in hints.items():
        if type(h) is not dict or set(h)!={'ra','dec','resolution_deg_per_pixel','epoch_jd','xpixsz_um'}:
            raise ValueError('Exact explicit astrometric hint fields required')
        if any(type(v) not in (int,float) or not math.isfinite(v) for v in h.values()):raise ValueError('Finite hints required')
        if not 0<=h['ra']<360 or not -90<h['dec']<90 or not 0<h['resolution_deg_per_pixel']<1 or not 2_000_000<h['epoch_jd']<3_000_000 or not 0<h['xpixsz_um']<100:
            raise ValueError('Out-of-range astrometric hints')
        clean[panel]=dict(h)
    catalogs=value['local_catalogs']
    if type(catalogs) is not dict or set(catalogs)!={'panel1','panel2'}:
        raise ValueError('Explicit local_catalogs for panel1 and panel2 required')
    local_catalogs={}
    for panel,row in catalogs.items():
        if type(row) is not dict or set(row)!={'path','sha256'}:
            raise ValueError('Local catalog path and SHA256 required')
        catalog=Path(path(row['path']));expected=sha(row['sha256'])
        if not catalog.is_file():raise ValueError('Required local astrometry catalog is missing: '+str(catalog))
        digest=hashlib.sha256()
        with catalog.open('rb') as stream:
            for block in iter(lambda:stream.read(1024*1024),b''):digest.update(block)
        if digest.hexdigest()!=expected:raise ValueError('Local astrometry catalog SHA256 mismatch: '+str(catalog))
        with catalog.open(encoding='utf-8',newline='') as stream:
            first=stream.readline();delimiter='\t' if '\t' in first else ','
            headers=[h.strip() for h in next(csv.reader([first],delimiter=delimiter),[])]
            aliases={'name':'id','ra':'alpha','dec':'delta'}
            headers={aliases.get(h.lower(),h) for h in headers}
            if not {'id','alpha','delta'}<=headers or not any(line.strip() for line in stream):
                raise ValueError('Local astrometry catalog requires id, alpha, delta columns and data rows')
        local_catalogs[panel]=dict(path=str(catalog),sha256=expected)
    out,receipt=path(value['output_dir']),path(value['receipt'])
    if Path(receipt).parent!=Path(out) or Path(receipt).suffix!='.json':raise ValueError('Receipt directly inside fresh output required')
    if any(Path(out)==Path(r['path']) or Path(out) in Path(r['path']).parents for r in rows.values()):raise ValueError('Sources outside output required')
    cap=value['max_output_pixels']
    if type(cap) is not int or not 0<cap<=250_000_000:raise ValueError('Explicit output-pixel budget required')
    quals=value['qualifications']
    if type(quals) is not list or any(type(q) is not str or not q.strip() for q in quals):raise ValueError('Text qualifications required')
    return dict(items=[rows[k] for k in KEYS],same_grid_evidence=evidence,solver_hints=clean,local_catalogs=local_catalogs,
                output_dir=out,receipt=receipt,max_output_pixels=cap,qualifications=list(quals),purpose='quality_review',solver=dict(SOLVER))


def _dependencies():
    """Pin transitive installed TEXT includes; never run or alter vendor files."""
    result={};pending=[VENDOR/n for n in ('ImageSolver.js','MosaicByCoordinates.js','WCSmetadata.jsh','WarpImage.js','AstronomicalCatalogs.jsh')]
    while pending:
        p=pending.pop().resolve()
        if str(p) in result:continue
        raw=p.read_bytes();result[str(p)]=hashlib.sha256(raw).hexdigest();text=raw.decode('utf-8')
        for delim,name in re.findall(r'^\s*#include\s+([<\"])([^>\"]+)[>\"]',text,re.M):
            child=configured_path('PI_INCLUDE', 'unconfigured/pi-include')/name if delim=='<' else p.parent/name
            if not child.is_file():raise ValueError('Installed include missing: '+str(child))
            pending.append(child)
    return result


def render_shared_panel_astrometry(spec):
    config=normalize_spec(spec)
    if vendor_sources()!=PINNED_VENDOR_SOURCES:raise ValueError('Reviewed MBC dependency changed')
    license_text,engine,extraction=_engine_text();dependencies=_dependencies()
    source=(VENDOR/'ImageSolver.js').read_text()
    if '#define SOLVERVERSION "6.3.1"' not in source:raise ValueError('Unsupported installed ImageSolver')
    manifest=dict(policy=POLICY,vendor_sources=dependencies,engine_excerpt=extraction,
                  solver_version='6.3.1',solver_config=config['solver'],
                  science_kernel='native WarpImage Lanczos3/.3',mask_kernel='native nearest-neighbor',
                  mask_storage='ordinary UInt8 FITS stored0/255, top-down; native source mask F32 exact0/1',
                  no_native_execution=True)
    config['source_manifest']=manifest
    prefix=r'''// All vendor application files remain unchanged. Native functions only.
// Based on BSD-licensed PixInsight project software; upstream MBC license below.
#include <pjsr/DataType.jsh>
#include <pjsr/Interpolation.jsh>
#include <pjsr/UndoFlag.jsh>
#define SETTINGS_MODULE "AstroFlowSharedPanelAstrometry"
#define TITLE "AstroFlow shared panel astrometry"
#define STAR_CSV_FILE afStarCsvPath
#include "__ASTROFLOW_PI_ADP__/WCSmetadata.jsh"
#include "__ASTROFLOW_PI_ADP__/AstronomicalCatalogs.jsh"
#define USE_SOLVER_LIBRARY
#include "__ASTROFLOW_PI_ADP__/ImageSolver.js"
#include "__ASTROFLOW_PI_ADP__/WarpImage.js"
function ErrorPolicy(){}
ErrorPolicy.prototype.Continue=0;ErrorPolicy.prototype.Abort=1;ErrorPolicy.prototype.Ask=2;
var jsAbortable=false,afStarCsvPath="";
'''
    prefix=prefix.replace('__ASTROFLOW_PI_ADP__', str(VENDOR))
    return dict(script=prefix+'\n'+license_text+'\n'+engine+'\n'+_SCRIPT.replace('__SPEC__',json.dumps(config,ensure_ascii=True,allow_nan=False,indent=2).replace('/',r'\/')),manifest=manifest,config=config)


_SCRIPT=r'''
var spec=__SPEC__,owned=[],firstError=null,active="setup",logging=false;
var result={schema_version:1,policy:"two-fresh-L-solves-shared-panel-astrometry-native-warp-v1",ok:false,
 purpose:spec.purpose,accepted_mosaic:false,inputs:spec.items,same_grid_evidence:spec.same_grid_evidence,
 source_manifest:spec.source_manifest,solves:[],outputs:[],source_views:{},source_after:{},local_catalogs:spec.local_catalogs,
 requested_native_L_solves:2,executed_native_L_solves:0,metadata_transfer_attempts:[],
 output_hints:"compression-codec zlib+sh compression-level 50 checksums sha256",
 qualifications:spec.qualifications.concat([
 "Quality review only; original same-grid screen outcomes are retained and do not establish exact pixel identity.",
 "One new L-derived astrometric model is shared per panel; color channels are not independently solved.",
 "Each original SCI is projected once by native WarpImage Lanczos3/.3; no postfit or assembled-layer resampling.",
 "Binary support describes available integrated-master rectangle eroded4 pixels, not all raw exposure or exact native-kernel certification.",
 "Representative solver epoch is model metadata, never substituted for color-photon acquisition metadata.",
 "Native [0,1] range and view statistics are observations, not a complete source bit-identity proof; caller owns full file audits.",
 "No merge/DBE/SPCC/stretch/recalibration; inherited upstream calibration/filter/geometry qualifications remain."])};
function fail(s){throw new Error(s);}
function matrix3(m){var a=[];for(var y=0;y<3;++y){var r=[];for(var x=0;x<3;++x){var v=m.at(y,x);need(isFinite(v),"Nonfinite geometry matrix");r.push(v);}a.push(r);}return a;}
function need(v,s){if(!v)fail(s);}
function check(){processEvents();if(console.abortRequested)fail("Cancelled by native console");}
function retain(w){if(owned.indexOf(w)<0)owned.push(w);return w;}
function close(w){try{if(w&&!w.isNull)w.forceClose();}catch(e){result.cleanup_errors=(result.cleanup_errors||[]).concat([String(e)]);if(firstError===null)firstError=e;}}
function processView(view,flags,body){view.beginProcess(flags);var error=null;
 try{return body();}catch(e){error=e;throw e;}finally{try{view.endProcess();}catch(e){result.process_end_errors=(result.process_end_errors||[]).concat([String(e)]);if(error===null)throw e;}}}
function stats(w,binary){var im=w.mainView.image;need(im.numberOfChannels===1&&im.isReal&&im.bitsPerSample===32,"MonoF32 required");
 var s={width:im.width,height:im.height,sample_count:im.width*im.height,finite_count:0,zero_count:0,negative_count:0,over_one_count:0,minimum:null,maximum:null};
 for(var y=0;y<im.height;y+=64){check();var y1=Math.min(y+64,im.height),a=new Float32Array(im.width*(y1-y));im.getSamples(a,new Rect(0,y,im.width,y1));
  for(var i=0;i<a.length;++i){var v=Number(a[i]);need(isFinite(v),"Nonfinite native view");++s.finite_count;if(v===0)++s.zero_count;if(v<0)++s.negative_count;if(v>1)++s.over_one_count;
   if(s.minimum===null||v<s.minimum)s.minimum=v;if(s.maximum===null||v>s.maximum)s.maximum=v;if(binary)need(v===0||v===1,"Nonbinary projected domain");}}
 need(s.negative_count===0&&s.over_one_count===0,"Outside qualified native [0,1] family");return s;}
function item(key){for(var i=0;i<spec.items.length;++i)if(spec.items[i].key===key)return spec.items[i];fail("Missing source "+key);}
function openOriginal(row){var a=ImageWindow.open(row.path,"","no-normalize",true);need(a.length>0,"No source primary");
 for(var i=0;i<a.length;++i)retain(a[i]);for(var i=1;i<a.length;++i)close(a[i]);if(firstError!==null)throw firstError;
 var w=a[0];need(w.mainView.image.width===row.width&&w.mainView.image.height===row.height,"Original shape differs");w.mainView.id="AF_SHARED_"+row.key;
 result.source_views[row.key]=stats(w,false);return w;}
function captureKeywords(w){return w.keywords.filter(function(k){var n=k.name.toUpperCase();
 // Drop serialized celestial transforms, including alternate WCS and obsolete spline/SIP/distortion cards.
 return !/^(WCSAXES|WCSNAME|CTYPE[0-9]+|CUNIT[0-9]+|CRPIX[0-9]+|CRVAL[0-9]+|CDELT[0-9]+|CROTA[0-9]+|CNAME[0-9]+|CRDER[0-9]+|CSYER[0-9]+|CD[0-9]+_[0-9]+|PC[0-9]+_[0-9]+|PV[0-9]+_[0-9]+|PS[0-9]+_[0-9]+|LONPOLE|LATPOLE|RADESYS|RADECSYS|EQUINOX|EPOCH|POLYNDEG|REFSPLIN|REFSPLINE|A_ORDER|B_ORDER|AP_ORDER|BP_ORDER|[AB]P?_[0-9]+_[0-9]+|LTV[0-9]+|LTM[0-9]+_[0-9]+)[A-Z]?$/.test(n)
  && !/^(CPDIS|CQDIS|DP[0-9]|DQ[0-9]|D2IM|DET2IM)/.test(n);
 }).map(function(k){return new FITSKeyword(k.name,k.value,k.comment);});}
function acqSnapshot(w){var names=["Instrument:Sensor:XPixelSize","Instrument:Sensor:YPixelSize","Instrument:ExposureTime",
 "Observation:Time:Start","Observation:Time:End","Observation:Location:Longitude","Observation:Location:Latitude","Observation:Location:Elevation"],
 derived=["Instrument:Telescope:FocalLength","Observation:Center:RA","Observation:Center:Dec","Observation:Center:X","Observation:Center:Y"],
 r={properties:{},keywords:[],derived_geometry:{properties:{},keywords:[]}};
 function values(ids,target){for(var i=0;i<ids.length;++i){var id=ids[i],v=w.mainView.hasProperty(id)?w.mainView.propertyValue(id):null;
  target[id]=v&&typeof v.toISOString==="function"?v.toISOString():v;}}
 values(names,r.properties);values(derived,r.derived_geometry.properties);
 var keys=["DATE-OBS","DATE-END","DATE-AVG","MJD-OBS","MJD-END","MJD-AVG","EXPTIME","EXPOSURE","FILTER","GAIN","OFFSET","XPIXSZ","YPIXSZ","XBINNING","YBINNING","INSTRUME","TELESCOP","BUNIT","OBJECT"],derivedKeys=["FOCALLEN","RA","DEC","OBJCTRA","OBJCTDEC"];
 for(var i=0;i<w.keywords.length;++i){var k=w.keywords[i];if(keys.indexOf(k.name)>=0)r.keywords.push([k.name,k.value,k.comment]);
  else if(derivedKeys.indexOf(k.name)>=0)r.derived_geometry.keywords.push([k.name,k.value,k.comment]);}return r;}
function keywordValue(name,value){var raw=String(value).trim(),numeric=["MJD-OBS","MJD-END","MJD-AVG","EXPTIME","EXPOSURE","GAIN","OFFSET","XPIXSZ","YPIXSZ","XBINNING","YBINNING"];
 if(numeric.indexOf(name)>=0&&/^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eEdD][+-]?[0-9]+)?$/.test(raw)){
  // Number screens the supported finite domain only; equality never uses binary64 rounded values.
  var n=Number(raw.replace(/[dD]/,"E")),parts=/^([+-]?)([0-9]*)(?:\.([0-9]*))?(?:[eEdD]([+-]?[0-9]+))?$/.exec(raw),exponentText=(parts[4]||"0"),
   exponentDigits=exponentText.replace(/^[+-]/,"").replace(/^0+/,"")||"0";
  if(isFinite(n)&&exponentDigits.length<=6){var exponent=Number(exponentText),fraction=parts[3]||"",digits=(parts[2]+fraction).replace(/^0+/,"");
   if(!digits)return {kind:"exact_decimal",sign:0,digits:"0",exponent10:0};
   var significant=digits.replace(/0+$/,"");return {kind:"exact_decimal",sign:parts[1]==="-"?-1:1,digits:significant,exponent10:exponent-fraction.length+digits.length-significant.length};}}

 if(["DATE-OBS","DATE-END","DATE-AVG"].indexOf(name)>=0){var text=raw;
  if(text.length>=2&&text.charAt(0)==="'"&&text.charAt(text.length-1)==="'")text=text.substring(1,text.length-1);
  var m=/^([0-9]{4})-([0-9]{2})-([0-9]{2})[T ]([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.([0-9]+))?Z?$/.exec(text);
  if(m){var y=Number(m[1]),mo=Number(m[2]),d=Number(m[3]),h=Number(m[4]),mi=Number(m[5]),se=Number(m[6]),
   days=[31,(y%4===0&&(y%100!==0||y%400===0))?29:28,31,30,31,30,31,31,30,31,30,31];
   if(mo>=1&&mo<=12&&d>=1&&d<=days[mo-1]&&h<24&&mi<60&&se<60)
    return {kind:"UTC_calendar_exact_fraction",value:m[1]+"-"+m[2]+"-"+m[3]+"T"+m[4]+":"+m[5]+":"+m[6],fraction:(m[7]||"").replace(/0+$/,"")};}
 }
 // Unsupported numeric/date syntax remains exact raw evidence, never guessed or rounded into compatibility.
 return {kind:"raw",value:value};}
function keywordDictionary(rows){var names=[],d={};rows.forEach(function(k){if(names.indexOf(k[0])<0){names.push(k[0]);d[k[0]]=[];}
 d[k[0]].push(JSON.stringify(keywordValue(k[0],k[1])));});names.sort();return names.map(function(n){return [n,d[n].sort()];});}
function photonComparison(a){return {properties:a.properties,keywords_by_name_value:keywordDictionary(a.keywords)};}
function samePhotonMetadata(a,b){return JSON.stringify(photonComparison(a))===JSON.stringify(photonComparison(b));}
function metadataChanges(a,b){var changes={photon:[],derived_geometry:[],raw_keyword_fields:[]};
 function compare(x,y,out){var keys=Object.keys(x.properties);for(var k in y.properties)if(keys.indexOf(k)<0)keys.push(k);
  keys.forEach(function(k){if(JSON.stringify(x.properties[k])!==JSON.stringify(y.properties[k]))out.push("property:"+k);});
  var names=[];x.keywords.concat(y.keywords).forEach(function(k){if(names.indexOf(k[0])<0)names.push(k[0]);});
  names.forEach(function(n){if(JSON.stringify(x.keywords.filter(function(k){return k[0]===n;}))!==JSON.stringify(y.keywords.filter(function(k){return k[0]===n;})))out.push("keyword:"+n);});}
 compare(a,b,changes.photon);compare(a.derived_geometry,b.derived_geometry,changes.derived_geometry);
 changes.raw_keyword_fields=changes.photon.filter(function(n){return n.indexOf("keyword:")===0;});
 changes.photon=changes.photon.filter(function(n){if(n.indexOf("keyword:")!==0)return true;var name=n.substr(8);
  return JSON.stringify(keywordDictionary(a.keywords.filter(function(k){return k[0]===name;})))!==JSON.stringify(keywordDictionary(b.keywords.filter(function(k){return k[0]===name;})));});return changes;}
function modelFrom(window,md){var v=window.mainView,fields=[
 ["ProjectionSystem",PropertyType_String8],["ReferenceCelestialCoordinates",PropertyType_F64Vector],
 ["ReferenceImageCoordinates",PropertyType_F64Vector],["LinearTransformationMatrix",PropertyType_F64Matrix],
 ["ReferenceNativeCoordinates",PropertyType_F64Vector],["CelestialPoleNativeCoordinates",PropertyType_F64Vector]];
 var rows=[];for(var i=0;i<fields.length;++i){var id="PCL:AstrometricSolution:"+fields[i][0];need(v.hasProperty(id),"Missing solved model property "+id);rows.push({id:id,value:v.propertyValue(id),type:fields[i][1]});}
 need(md.controlPoints&&md.controlPoints.pI&&md.controlPoints.pG&&md.ref_I_G instanceof ReferSpline,"Fresh distorted solution lacks source-native control points");
 var count=0,samples=[];for(var i=0;i<md.controlPoints.pI.length;++i)if(md.controlPoints.pI[i]&&md.controlPoints.pG[i]){++count;
  if(samples.length<8)samples.push({candidate_index:i,image_x:md.controlPoints.pI[i].x,image_y:md.controlPoints.pI[i].y,projection_x:md.controlPoints.pG[i].x,projection_y:md.controlPoints.pG[i].y});}
 need(count>=6,"Insufficient paired native control points");
 return {metadata:md,rows:rows,referenceSystem:md.referenceSystem,summary:window.astrometricSolutionSummary(),control_point_count:count,
 candidate_array_length:md.controlPoints.pI.length,diagnostic:{projection_code:md.projection.projCode,linear_image_to_projection:matrix3(md.ref_I_G_linear),
 control_point_count:count,candidate_array_length:md.controlPoints.pI.length,first_valid_control_points:samples,control_point_scope:"Both pI and pG present, same filter as native saveControlPoints; not held-out geometry QA"}};}
function transfer(model,w){var before=acqSnapshot(w),view=w.mainView,attempt={view_id:view.id,status:"started",acquisition_before:before,
 model_control_points:model.control_point_count,model_diagnostic:model.diagnostic,derived_geometry_policy:"Native regenerated focal/center metadata is fitted geometry, not physical focal-length or photon-identity validation"};
 attempt.photon_comparison_policy="keyword-name/value multiset; ignore comment/order, exact decimal numeric equality, exact UTC calendar/fraction; properties strict";
 result.metadata_transfer_attempts.push(attempt);
 try{processView(view,UndoFlag_Keywords|UndoFlag_AstrometricSolution,function(){var names=view.properties.slice();for(var i=0;i<names.length;++i)if(names[i].indexOf("PCL:AstrometricSolution:")===0||names[i]==="Transformation_ImageToProjection")view.deleteProperty(names[i]);
  for(var i=0;i<model.rows.length;++i){var r=model.rows[i];view.setPropertyValue(r.id,r.value,r.type,PropertyAttribute_Storable|PropertyAttribute_Permanent);}
  view.setPropertyValue("Observation:CelestialReferenceSystem",model.referenceSystem,PropertyType_String8,PropertyAttribute_Storable|PropertyAttribute_Permanent);
  view.setPropertyValue("Observation:Equinox",2000,PropertyType_Float64,PropertyAttribute_Storable|PropertyAttribute_Permanent);
  // saveControlPoints writes only typed PCL astrometric spline/control-point fields.
  model.metadata.saveControlPoints(w);
  // Native typed PCL model is authoritative; do not call ineffective local-array keyword updater.
  w.regenerateAstrometricSolution();
 });
 need(w.hasAstrometricSolution,"Shared source core solution unavailable");attempt.acquisition_after=acqSnapshot(w);attempt.changed_fields=metadataChanges(before,attempt.acquisition_after);
 attempt.photon_comparison_before=photonComparison(before);attempt.photon_comparison_after=photonComparison(attempt.acquisition_after);
 attempt.photon_metadata_unchanged=samePhotonMetadata(before,attempt.acquisition_after);need(attempt.photon_metadata_unchanged,"Per-color photon acquisition metadata changed");
 attempt.astrometric_solution=w.astrometricSolutionSummary();attempt.status="transferred";return attempt;
 }catch(e){attempt.error=String(e);attempt.status="failed";if(!attempt.acquisition_after)try{attempt.acquisition_after=acqSnapshot(w);attempt.changed_fields=metadataChanges(before,attempt.acquisition_after);
 attempt.photon_metadata_unchanged=samePhotonMetadata(before,attempt.acquisition_after);}catch(x){attempt.snapshot_error=String(x);}throw e;}}
function freshSolve(panel,source){var h=spec.solver_hints[panel],im=source.mainView.image;
 var clone=retain(new ImageWindow(im.width,im.height,1,32,true,false,"AF_SOLVE_"+panel));
 try{processView(clone.mainView,UndoFlag_NoSwapFile,function(){clone.mainView.image.assign(im);});
  var before=stats(clone,false);need(JSON.stringify(before)===JSON.stringify(result.source_views[panel+"_L"]),"In-memory L clone differs by full statistics");
  var solver=new ImageSolver();for(var k in spec.solver)solver.solverCfg[k]=spec.solver[k];solver.solverCfg.rbfType=WCS_DEFAULT_RBF_TYPE;
  need(File.exists(spec.local_catalogs[panel].path),"Required local astrometry catalog is missing: "+panel);
  solver.solverCfg.catalogMode=CatalogMode.prototype.LocalText;solver.solverCfg.databasePath=spec.local_catalogs[panel].path;
  var md=new ImageMetadata();md.width=im.width;md.height=im.height;md.ra=h.ra;md.dec=h.dec;md.referenceSystem="ICRS";
  md.resolution=h.resolution_deg_per_pixel;md.useFocal=false;md.xpixsz=h.xpixsz_um;md.focal=h.xpixsz_um/md.resolution*.18/Math.PI;
  md.epoch=h.epoch_jd;md.observationTime=h.epoch_jd;md.endTime=null;md.topocentric=false;md.obsLongitude=md.obsLatitude=md.obsHeight=null;
  solver.metadata=md;afStarCsvPath=spec.output_dir+"/"+panel+"_solver-stars.csv";
  var entry={panel:panel,status:"running",hint:h,local_catalog:spec.local_catalogs[panel],solver_config:spec.solver,rbf_type:solver.solverCfg.rbfType,source_before:before,star_csv:{path:afStarCsvPath,role:"owned native internal temporary catalog CSV",preservation:"ImageSolver DoIterationSA finally removes this path; not a promised retained artifact"}};result.solves.push(entry);++result.executed_native_L_solves;
  var solved=solver.SolveImage(clone);entry.star_csv.exists_after_solve=File.exists(afStarCsvPath);need(solved===true,"Native ImageSolver failed: "+panel);need(clone.hasAstrometricSolution,"Fresh L solve missing core solution");
  entry.source_after=stats(clone,false);need(JSON.stringify(entry.source_before)===JSON.stringify(entry.source_after),"Solver changed L clone statistics");
  need(solver.catalog&&solver.catalog.objects&&solver.catalog.objects.length>0&&solver.catalog.objects.length<100000,"Catalog absent or possibly truncated");
  entry.catalog_count=solver.catalog.objects.length;entry.catalog_name=solver.catalog.name;entry.actual_limit_magnitude=solver.limitMagnitude;
  entry.status="fresh_solve_metadata_only";var model=modelFrom(clone,solver.metadata);entry.astrometric_summary=model.summary;entry.control_point_count=model.control_point_count;entry.candidate_array_length=model.candidate_array_length;entry.model_diagnostic=model.diagnostic;return model;
 }catch(e){if(firstError===null)firstError=e;throw firstError;}finally{close(clone);}}
function writeCompressed(w,path,keywords,binary){need(!File.exists(path),"Refuse existing native capture");var s=stats(w,binary),f=new FileFormatInstance(new FileFormat(".xisf",false,true));
 need(f.create(path,result.output_hints),"XISF create failed");var error=null;
 try{var d=new ImageDescription;d.bitsPerSample=32;d.ieeefpSampleFormat=true;need(f.setOptions(d),"F32 options refused");f.keywords=keywords;need(f.writeImage(w.mainView.image),"Native XISF write failed");}
 catch(e){error=e;throw e;}finally{try{if(f.close()===false)fail("Native format close failed");}catch(e){result.format_close_errors=(result.format_close_errors||[]).concat([String(e)]);if(error===null)throw e;}}
 return {path:path,stats:s,profile:{sample_format:"Float32",channels:1,compression:"zlib+sh",compression_level:50,checksum:"sha256"},native_after_capture:stats(w,binary)};}
function writeMask(w,path,keywords){need(!File.exists(path),"Refuse existing binary mask capture");var s=stats(w,true),f=new FileFormatInstance(new FileFormat(".fit",false,true));
 need(f.create(path,"top-down unsigned"),"Mask FITS create failed");var error=null;
 try{var d=new ImageDescription;d.bitsPerSample=8;d.ieeefpSampleFormat=false;need(f.setOptions(d),"UInt8 FITS options refused");
 f.keywords=keywords;need(f.writeImage(w.mainView.image),"UInt8 mask FITS write failed");}
 catch(e){error=e;throw e;}finally{try{if(f.close()===false)fail("Native format close failed");}catch(e){result.format_close_errors=(result.format_close_errors||[]).concat([String(e)]);if(error===null)throw e;}}
 return {path:path,native_source_stats:s,profile:{container:"ordinary primary FITS",sample_format:"UInt8",channels:1,
 stored_false:0,stored_true:255,output_hints:"top-down unsigned",compression:false},native_after_capture:stats(w,true),
 verification_scope:"Caller verifies actual BITPIX8, full shape, all stored values0/255, counts and source-bound orientation; not yet executed"};}
function domainFor(source,model,key){var im=source.mainView.image,w=retain(new ImageWindow(im.width,im.height,1,32,true,false,"AF_DOMAIN_"+key));
 check();processView(w.mainView,UndoFlag_NoSwapFile,function(){w.mainView.image.fill(0);for(var y=4;y<im.height-4;y+=64){if(console.abortRequested)fail("Cancelled by native console");var y1=Math.min(y+64,im.height-4),a=new Float32Array((im.width-8)*(y1-y));
 for(var i=0;i<a.length;++i)a[i]=1;w.mainView.image.setSamples(a,new Rect(4,y,im.width-4,y1));}});check();
 transfer(model,w);return w;}
try{
 need(ImageWindow.windows.length===0,"Fresh empty owned host required");need(!File.directoryExists(spec.output_dir)&&!File.exists(spec.receipt),"Fresh namespace required");
 File.createDirectory(spec.output_dir,true);console.beginLog(spec.output_dir+"/console.log");logging=true;console.abortEnabled=true;Parameters.set("non_interactive",true);
 var ls={},models={},engine=new MosaicByCoordinatesEngine();engine.files=[];engine.metadataCache={};
 for(var p=1;p<=2;++p){var panel="panel"+p;active=panel+"_fresh_L_solve";ls[panel]=openOriginal(item(panel+"_L"));models[panel]=freshSolve(panel,ls[panel]);
  result.source_after[panel+"_L_before_model"]=stats(ls[panel],false);result.solves[p-1].transfer_to_original_L=transfer(models[panel],ls[panel]);
  // Use the fresh solved model directly; do not re-read potentially stale original WCS keyword cards.
  engine.files.push(item(panel+"_L").path);engine.metadataCache[item(panel+"_L").path]=models[panel].metadata;}
 active="two_L_common_geometry";engine.CalculateAutoParameters();
 need(isFinite(engine.width)&&isFinite(engine.height)&&engine.width>0&&engine.height>0&&engine.width*engine.height<=spec.max_output_pixels,"Output canvas exceeds pixel budget");
 var reference=engine.CreateMetadata(engine.width,engine.height);if(typeof reference.ra!=="number"||!isFinite(reference.ra))reference.ra=engine.centerRA;
 need(reference.projection.projCode==="TAN","First shared native family requires TAN");
 var fitsPoints=[[1,1],[engine.width,1],[1,engine.height],[engine.width,engine.height],
  [engine.width/2+.5,engine.height/2+.5]],referenceSamples=[];
 for(var si=0;si<fitsPoints.length;++si){var fx=fitsPoints[si][0],fy=fitsPoints[si][1],nx=fx-.5,ny=engine.height+.5-fy;
  var rd=reference.Convert_I_RD(new Point(nx,ny),true);need(rd&&isFinite(rd.x)&&isFinite(rd.y),"Invalid common-grid reference coordinate");
  referenceSamples.push({fits_x:fx,fits_y:fy,native_x:nx,native_y:ny,ra_deg:rd.x,dec_deg:rd.y});}
 result.geometry={width:engine.width,height:engine.height,center_ra_deg:engine.centerRA,center_dec_deg:engine.centerDec,
 projection_identifier:reference.projection.identifier,projection_code:reference.projection.projCode,
 projection_ra0_deg:Math.deg(reference.projection.ra0),projection_dec0_deg:Math.deg(reference.projection.dec0),
 reference_samples:referenceSamples,reference_sample_convention:"FITS one-based (fx,fy); native=(fx-0.5,height+0.5-fy); sky degrees",
 ref_I_G:matrix3(reference.ref_I_G),ref_G_I:matrix3(reference.ref_G_I),
 resolution_deg_per_pixel:engine.resolution,rotation_deg:engine.rotation,projection:"TAN",source_models:["panel1_L","panel2_L"],fixed_for_all_8:true,
 serialized_celestial_header:false,authority:"Native receipt matrices and five landmarks; no inherited SCI or mask WCS claim"};
 for(var i=0;i<spec.items.length;++i){var row=spec.items[i],panel=row.key.split("_")[0],source=null,science=null,domain=null,mask=null;
  var entry={key:row.key,source:row.path,source_sha256_declared:row.sha256,ok:false,model_from:panel+"_L"};result.outputs.push(entry);active=row.key+"_projection";
  try{source=row.key===panel+"_L"?ls[panel]:openOriginal(row);entry.source_before=stats(source,false);entry.acquisition_before=acqSnapshot(source);
   entry.model_transfer=row.key===panel+"_L"?result.solves[Number(panel.substr(5))-1].transfer_to_original_L:transfer(models[panel],source);
   science=retain((new WarpImage(Interpolation_Lanczos3,.3,"_shared")).reprojectedImage(reference,source));need(science&&!science.isNull,"Native SCI warp failed");
   entry.science_path=spec.output_dir+"/"+row.key+"_common.xisf";var keywords=captureKeywords(source);
   keywords.push(new FITSKeyword("AFWCS","'RECEIPT_ONLY'","No serialized celestial WCS; authoritative common grid in receipt"));
   keywords.push(new FITSKeyword("AFQUAL","'NOT_ACCEPTED'","Shared native astrometry quality review"));
   entry.science=writeCompressed(science,entry.science_path,keywords,false);close(science);science=null;
   domain=domainFor(source,models[panel],row.key);mask=retain((new WarpImage(Interpolation_NearestNeighbor,.3,"_domain")).reprojectedImage(reference,domain));need(mask&&!mask.isNull,"Native domain warp failed");
   entry.domain_path=spec.output_dir+"/"+row.key+"_domain.fit";var maskKeys=[];
   maskKeys.push(new FITSKeyword("AFDOMAIN","'INTEGRATED_RECT_ERODE4'","Not all-raw/kernel certificate"));entry.domain=writeMask(mask,entry.domain_path,maskKeys);
   entry.domain_definition={source_shape:[row.height,row.width],erosion_pixels:4,interpolation:"NearestNeighbor",science_interpolation:"Lanczos3/.3",scope:"available integrated-master rectangle, not all-raw/native kernel certificate"};
   entry.source_after=stats(source,false);entry.acquisition_after=acqSnapshot(source);need(JSON.stringify(entry.source_before)===JSON.stringify(entry.source_after),"Source view statistics changed");
   need(samePhotonMetadata(entry.acquisition_before,entry.acquisition_after),"Source photon acquisition metadata changed during warp");entry.ok=true;result.source_after[row.key]=entry.source_after;
  }catch(e){if(firstError===null)firstError=e;entry.error=String(firstError);throw firstError;}
  finally{if(source&&!source.isNull&&!entry.source_after)try{entry.source_after=stats(source,false);result.source_after[row.key]=entry.source_after;entry.acquisition_after=acqSnapshot(source);}
   catch(e){entry.source_after_error=String(e);if(firstError===null)firstError=e;}
   close(mask);close(domain);close(science);if(source&&source!==ls[panel])close(source);}
 }
 result.ok=result.executed_native_L_solves===2&&result.outputs.length===8&&result.outputs.every(function(r){return r.ok;});
}catch(e){if(firstError===null)firstError=e;result.error=String(firstError);result.failed_stage=active;console.criticalln(String(firstError));}
finally{var windows=ImageWindow.windows;for(var i=0;i<windows.length;++i)retain(windows[i]);for(var i=owned.length-1;i>=0;--i)close(owned[i]);
 if(logging)try{console.endLog();}catch(e){result.log_error=String(e);if(firstError===null)firstError=e;}
 if(firstError!==null){result.ok=false;result.error=String(firstError);}
 if(File.directoryExists(spec.output_dir))try{need(!File.exists(spec.receipt),"Refuse existing receipt");File.writeTextFile(spec.receipt,JSON.stringify(result,null,2));}catch(e){if(firstError===null)firstError=e;}}
if(firstError!==null)throw firstError;
'''
