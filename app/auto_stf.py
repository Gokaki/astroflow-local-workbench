"""Opt-in native AutoSTF-derived HT, preserving a separate linear baseline.

Algorithm: installed PCL2.9.4 DisplayFunction (2025-03-31) and bundled official
PJSR examples; design/evidence in docs/STF1_NATIVE_DESIGN.md. No native fallback
runner, GUI injection, source normalization or scientific state inference.
This product is based on software from the PixInsight project, developed by
Pleiades Astrophoto and its contributors (https://pixinsight.com/).
"""
from workbench_config import configured_path
from pathlib import Path
import copy,json,math,uuid
import numpy as np
from astropy.io import fits
try:
    from .resources import heavy_stage,require_disk,ResourceCancelled
    from .provenance import atomic_json,sha256_file,image_statistics,difference_statistics,utc_now
except ImportError:
    from resources import heavy_stage,require_disk,ResourceCancelled
    from provenance import atomic_json,sha256_file,image_statistics,difference_statistics,utc_now

try:
    from .native_fits_metadata import JS_LIBRARY as METADATA_JS,validate_metadata
except ImportError:
    from native_fits_metadata import JS_LIBRARY as METADATA_JS,validate_metadata

PROCESS='AutoSTFHistogramTransformation'
ALGORITHM='installed-pcl-2.9.4-displayfunction-20250331-v1'
PI=configured_path('PIXINSIGHT', 'unconfigured/PixInsight')
ARCHIVE=configured_path('ARCHIVE', 'inputs').resolve()
IDENTITY_STF=[0.,1.,.5,0.,1.]
IDENTITY_HT=[0.,.5,1.,0.,1.]

class AutoSTFError(RuntimeError):
    def __init__(self,message,receipt=None):
        super().__init__(message);self.receipt=receipt or {}

def normalize_parameters(parameters=None):
    if parameters is None:parameters={}
    if not isinstance(parameters,dict):raise ValueError('AutoSTF parameters must be an object')
    unknown=set(parameters)-{'rgb_linked','shadows_clipping','target_background'}
    if unknown:raise ValueError('Unsupported AutoSTF parameters: '+', '.join(sorted(unknown)))
    linked=parameters.get('rgb_linked',True)
    if type(linked) is not bool:raise ValueError('rgb_linked must be boolean')
    result={'rgb_linked':linked}
    for name,default,low,high in [('shadows_clipping',-2.8,-10.,0.),('target_background',.25,.01,.99)]:
        value=parameters.get(name,default)
        if type(value) not in (int,float) or not math.isfinite(value) or not low<=value<=high:
            raise ValueError(name+' must be finite and between '+str(low)+' and '+str(high))
        result[name]=float(value)
    return result

def mtf(m,x):
    if x<=0:return 0.
    if x>=1:return 1.
    m1=m-1.
    return m1*x/((m+m1)*x-m)

def automatic_stf(medians,mads,parameters=None):
    """Pure double oracle; statistics are supplied, never inferred from previews."""
    p=normalize_parameters(parameters);n=len(medians)
    if n not in (1,3) or len(mads)!=n:raise ValueError('Expected one or three nominal statistics')
    if not all(type(v) in (int,float) and math.isfinite(v) and 0<=v<=1 for v in medians):raise ValueError('Invalid input medians')
    if not all(type(v) in (int,float) and math.isfinite(v) and v>=0 for v in mads):raise ValueError('Invalid input MAD')
    sigma=[1.4826*float(v) for v in mads];usable=[1.+v!=1. for v in sigma]
    clamp=lambda v:min(1.,max(0.,v))
    rows=[IDENTITY_STF.copy() for _ in range(4)];branches=[]
    if p['rgb_linked']:
        inverted=all(v>.5 for v in medians);c=m=0.
        for u,s,ok in zip(medians,sigma,usable):
            c+=(u-p['shadows_clipping']*s if ok else 1.) if inverted else (u+p['shadows_clipping']*s if ok else 0.)
            m+=u  # Match ordered native double accumulation, not compensated sum.
        c=clamp(c/n)
        row=[0.,c,mtf(c-m/n,p['target_background']),0.,1.] if inverted else [c,1.,mtf(p['target_background'],m/n-c),0.,1.]
        rows[:3]=[row.copy() for _ in range(3)];branches=['inverted' if inverted else 'normal']*n
    else:
        for i,(u,s,ok) in enumerate(zip(medians,sigma,usable)):
            if u<.5:
                c=clamp(u+p['shadows_clipping']*s) if ok else 0.
                rows[i]=[c,1.,mtf(p['target_background'],u-c),0.,1.];branches.append('normal')
            else:
                c=clamp(u-p['shadows_clipping']*s) if ok else 1.
                rows[i]=[0.,c,mtf(c-u,p['target_background']),0.,1.];branches.append('inverted')
    for row in rows:
        if not all(math.isfinite(v) for v in row) or not 0<=row[0]<row[1]<=1 or not 0<=row[2]<=1:
            raise ValueError('Automatic STF produced an invalid interval or midtones')
    return dict(process_STF=rows,raw_MAD=list(mads),normalized_MAD=sigma,medians=list(medians),branches=branches,near_zero_scale_guard=[not v for v in usable])

def histogram_from_view(view_stf,channels,linked):
    if not isinstance(view_stf,list) or len(view_stf)!=4 or channels not in (1,3):raise ValueError('Unexpected View.stf shape')
    if any(not isinstance(row,list) or len(row)!=5 or any(type(v) not in (int,float) or not math.isfinite(v) for v in row) for row in view_stf):raise ValueError('Invalid View.stf values')
    h=[IDENTITY_HT.copy() for _ in range(5)]
    convert=lambda row:[row[1],row[0],row[2],row[3],row[4]]
    if channels==1 or linked:
        if channels==3 and any(row!=view_stf[0] for row in view_stf[1:3]):raise ValueError('Linked STF readback differs across RGB')
        h[3]=convert(view_stf[0])
    else:h[:3]=[convert(row) for row in view_stf[:3]]
    return h

def stored_stf(process_stf):
    """Current native STF process stores IEEE-F32, unlike JS calculation doubles.

    This is exact quantization established by the retained first native receipt,
    not a tolerance. HT must receive the subsequently read actual View values.
    """
    return np.asarray(process_stf,dtype=np.float32).astype(np.float64).tolist()

# Kept in one literal to let the one-host generated packet exercise the exact
# production math, constructor/readback/writer, without starting a host here.
JS_LIBRARY=METADATA_JS+r'''
function afFinite(x){return typeof x==="number" && isFinite(x);}
function afRows(a,n){if(!(a instanceof Array)||a.length!==n)throw new Error("Unexpected native table rows");for(var i=0;i<n;++i){if(!(a[i] instanceof Array)||a[i].length!==5)throw new Error("Unexpected native table columns");for(var j=0;j<5;++j)if(!afFinite(a[i][j]))throw new Error("Nonfinite native table");}return a;}
function afEqual(a,b){return JSON.stringify(a)===JSON.stringify(b);}
function afIdentityHT(){return [[0,.5,1,0,1],[0,.5,1,0,1],[0,.5,1,0,1],[0,.5,1,0,1],[0,.5,1,0,1]];}
function afIdentitySTF(){return [[0,1,.5,0,1],[0,1,.5,0,1],[0,1,.5,0,1],[0,1,.5,0,1]];}
function afStoredSTF(a){afRows(a,4);var b=[];for(var i=0;i<4;++i){var row=[];for(var j=0;j<5;++j){var f=new Float32Array(1);f[0]=a[i][j];row.push(Number(f[0]));}b.push(row);}return b;}
function afAuto(median,mad,p){
 var n=median.length,sigma=[],usable=[],branches=[],A=afIdentitySTF();
 for(var i=0;i<n;++i){if(!afFinite(median[i])||median[i]<0||median[i]>1||!afFinite(mad[i])||mad[i]<0)throw new Error("Invalid native Median/MAD");sigma.push(1.4826*mad[i]);usable.push(1+sigma[i]!==1);}
 if(p.rgb_linked){
  var inv=0,c=0,m=0;for(var i=0;i<n;++i)if(median[i]>.5)++inv;inv=inv===n;
  for(var i=0;i<n;++i){c+=inv?(usable[i]?median[i]-p.shadows_clipping*sigma[i]:1):(usable[i]?median[i]+p.shadows_clipping*sigma[i]:0);m+=median[i];branches.push(inv?"inverted":"normal");}
  c=Math.range(c/n,0,1);var row=inv?[0,c,Math.mtf(c-m/n,p.target_background),0,1]:[c,1,Math.mtf(p.target_background,m/n-c),0,1];
  A[0]=row.slice();A[1]=row.slice();A[2]=row.slice();
 }else{
  for(var i=0;i<n;++i){var u=median[i],c;if(u<.5){c=usable[i]?Math.range(u+p.shadows_clipping*sigma[i],0,1):0;A[i]=[c,1,Math.mtf(p.target_background,u-c),0,1];branches.push("normal");}else{c=usable[i]?Math.range(u-p.shadows_clipping*sigma[i],0,1):1;A[i]=[0,c,Math.mtf(c-u,p.target_background),0,1];branches.push("inverted");}}
 }
 afRows(A,4);for(var i=0;i<4;++i)if(!(A[i][0]>=0&&A[i][0]<A[i][1]&&A[i][1]<=1&&A[i][2]>=0&&A[i][2]<=1))throw new Error("Degenerate automatic STF");
 return {process_STF:A,medians:median,raw_MAD:mad,normalized_MAD:sigma,branches:branches,near_zero_scale_guard:usable.map(function(v){return !v;})};
}
function afHistogram(v,n,linked){
 afRows(v,4);var h=afIdentityHT();
 function cv(r){return [r[1],r[0],r[2],r[3],r[4]];}
 if(n===1||linked){if(n===3&&(!afEqual(v[0],v[1])||!afEqual(v[0],v[2])))throw new Error("Linked RGB STF readback differs");h[3]=cv(v[0]);}else{for(var i=0;i<3;++i)h[i]=cv(v[i]);}return h;
}
function afWrite(win,path,nonlinear,sourceKeywords){
 if(File.exists(path))throw new Error("Refusing to overwrite output");
 var F=new FileFormat(".fit",false,true),f=new FileFormatInstance(F);if(!f.create(path,""))throw new Error("FITS create failed");
 var d=new ImageDescription;d.bitsPerSample=32;d.ieeefpSampleFormat=true;if(!f.setOptions(d))throw new Error("FITS F32 options failed");
 var keywords=afOutputKeywords(win.keywords,sourceKeywords,nonlinear);
 if(nonlinear)keywords.push(new FITSKeyword("HISTORY","","AstroFlow applied HistogramTransformation from per-input AutoSTF; independent linear baseline preserved."));
 f.keywords=keywords;if(!f.writeImage(win.mainView.image))throw new Error("FITS write failed");f.close();
}
function afRun(source,output,screenOnly,uid,p){
 var opened=[],w=null;var result={ok:false,algorithm:"installed-pcl-2.9.4-displayfunction-20250331-v1",parameters:p};
 try{
  var S=new ScreenTransferFunction,H=new HistogramTransformation;afRows(S.STF,4);afRows(H.H,5);result.defaultSTFSource=S.toSource();result.defaultHTSource=H.toSource();
  var sourceKeywords=afCaptureFileKeywords(source);opened=ImageWindow.open(source);if(opened.length!==1)throw new Error("Expected one FITS image");var original=opened[0];var n=original.mainView.image.isColor?3:1;
  if(original.mainView.image.numberOfChannels!==n||original.mainView.image.bitsPerSample!==32)throw new Error("Expected mono/RGB F32 source without alpha");
  w=new ImageWindow(original.mainView.image.width,original.mainView.image.height,n,32,true,n===3,uid);
  w.mainView.beginProcess(UndoFlag_NoSwapFile);w.mainView.image.assign(original.mainView.image);w.mainView.endProcess();w.keywords=original.keywords;
  original.forceClose();opened=[];w.mainView.image.resetSelections();
  var med=w.mainView.computeOrFetchProperty("Median"),mad=w.mainView.computeOrFetchProperty("MAD"),u=[],d=[];
  for(var c=0;c<n;++c){u.push(med.at(c));d.push(mad.at(c));}
  result.statistics_method="fresh private pixel-only view; full-image native reserved Median/MAD estimators; installed small exact-selection / large histogram approximation";
  result.statistics_pixels_per_channel=w.mainView.image.width*w.mainView.image.height;
  result.statistics_estimator=result.statistics_pixels_per_channel<=4096?"installed exact-selection path (endpoint clipping policy native)":"installed iterative8192-bin median/MAD path (approximate median lower interval edge)";
  result.nominal_channels=n;result.calculation=afAuto(u,d,p);S.STF=result.calculation.process_STF;
  result.STFSource=S.toSource();result.STFExecuteOn=S.executeOn(w.mainView);if(result.STFExecuteOn!==true)throw new Error("Native STF executeOn failed");
  result.actual_process_STF=S.STF;result.actual_view_stf=w.mainView.stf;afRows(result.actual_view_stf,4);
  result.expected_stored_STF=afStoredSTF(result.calculation.process_STF);
  if(!afEqual(result.expected_stored_STF,result.actual_process_STF))throw new Error("Native process STF differs from the exact F32 storage oracle");
  var expectedView=[];for(var c=0;c<4;++c){var r=result.actual_process_STF[c];expectedView.push([r[2],r[0],r[1],r[3],r[4]]);}
  if(!afEqual(expectedView,result.actual_view_stf))throw new Error("Native View.stf differs from the actual stored process STF");
  afWrite(w,screenOnly,false,sourceKeywords);result.screen_only=screenOnly;
  H.H=afHistogram(result.actual_view_stf,n,p.rgb_linked);result.actual_HT=H.H;afRows(result.actual_HT,5);result.HTSource=H.toSource();
  result.HTExecuteOn=H.executeOn(w.mainView);if(result.HTExecuteOn!==true)throw new Error("Native HT executeOn failed");
  var reset=new ScreenTransferFunction;reset.STF=afIdentitySTF();result.STFResetExecuteOn=reset.executeOn(w.mainView);if(result.STFResetExecuteOn!==true)throw new Error("Native STF reset failed");
  result.reset_view_stf=w.mainView.stf;var id=[];for(var c=0;c<4;++c)id.push([.5,0,1,0,1]);if(!afEqual(result.reset_view_stf,id))throw new Error("Screen STF remains active after permanent HT");
  afWrite(w,output,true,sourceKeywords);result.ok=true;
 }catch(e){result.error=String(e);console.criticalln(result.error);}
 finally{if(w)w.forceClose();for(var i=0;i<opened.length;++i)opened[i].forceClose();}
 return result;
}
'''

def native_script(source,output,screen_only,work,parameters,uid=None):
    params=normalize_parameters(parameters);uid=uid or 'AF_STF_'+uuid.uuid4().hex[:16]
    return ('#include <pjsr/UndoFlag.jsh>\n'+
        'console.beginLog('+json.dumps(str(Path(work)/'console.log'))+');\n'+JS_LIBRARY+
        '\nvar result=afRun('+','.join(json.dumps(str(v)) for v in (source,output,screen_only,uid))+','+json.dumps(params,allow_nan=False)+');\n'+
        'File.writeTextFile('+json.dumps(str(Path(work)/'native-receipt.json'))+',JSON.stringify(result,null,2));console.endLog();\n')

def _check_cancel(event):
    if event is not None and event.is_set():raise ResourceCancelled('Automatic STF verification cancelled')

def _expected_block(data,row):
    c0,m,c1,r0,r1=row
    if not 0<=c0<c1<=1 or not 0<=m<=1 or r0!=0 or r1!=1:raise AutoSTFError('Unsupported native HT interval/range')
    value=np.asarray(data,dtype=np.float64)
    if c0!=0 or c1!=1:value=np.where(value<=c0,0.,np.where(value>=c1,1.,(value-c0)/(c1-c0)))
    if m!=.5:
        inside=(value>0)&(value<1);out=np.where(value>=1,1.,0.)
        x=value[inside];m1=m-1.;out[inside]=m1*x/((m+m1)*x-m);value=out
    return value.astype(np.float32)

def validate_native(native,params,channels):
    if native.get('ok') is not True or any(native.get(k) is not True for k in ('STFExecuteOn','HTExecuteOn','STFResetExecuteOn')):
        raise AutoSTFError('Native automatic STF/HT failed: '+str(native.get('error','completion evidence missing')))
    if native.get('algorithm')!=ALGORITHM or native.get('parameters')!=params or native.get('nominal_channels')!=channels:
        raise AutoSTFError('Native input/algorithm/parameter identity differs')
    calc=native.get('calculation',{})
    expected=automatic_stf(calc.get('medians',[]),calc.get('raw_MAD',[]),params)
    if expected!=calc:raise AutoSTFError('Native adaptive calculation differs from the source-derived oracle')
    process=stored_stf(calc['process_STF']);view=[[r[2],r[0],r[1],r[3],r[4]] for r in process]
    if native.get('expected_stored_STF')!=process or native.get('actual_process_STF')!=process or native.get('actual_view_stf')!=view:
        raise AutoSTFError('Applied STF readback/order/precision is inconsistent')
    h=histogram_from_view(view,channels,params['rgb_linked'])
    if native.get('actual_HT')!=h:raise AutoSTFError('Native HT does not transfer the actual STF exactly once')
    if native.get('reset_view_stf')!=[[.5,0.,1.,0.,1.] for _ in range(4)]:raise AutoSTFError('STF reset is not identity')
    if any(not isinstance(native.get(k),str) or not native[k].strip() for k in ('STFSource','HTSource','defaultSTFSource','defaultHTSource')):
        raise AutoSTFError('Native toSource evidence is missing')
    return h

def verify_effect(source,output,h,*,cancel_event=None,rows=128):
    """Full finite strict F32 formula and channel endpoints, bounded row memory."""
    checks=[];mismatch=sample_count=0;maximum=0.
    with fits.open(source,memmap=False) as a,fits.open(output,memmap=False) as b:
        shape=tuple(int(a[0].header['NAXIS'+str(i)]) for i in range(int(a[0].header['NAXIS']),0,-1))
        channels=3 if len(shape)==3 else 1
        for _ in range(channels):checks.append(dict(before_zero=0,before_one=0,after_zero=0,after_one=0,new_zero=0,new_one=0))
        for y in range(0,shape[-2],rows):
            _check_cancel(cancel_event);sl=(slice(y,y+rows),slice(None)) if channels==1 else (slice(None),slice(y,y+rows),slice(None))
            original=np.asarray(a[0].section[sl],dtype=np.float32);actual=np.asarray(b[0].section[sl],dtype=np.float32)
            if original.shape!=actual.shape or not np.isfinite(actual).all():raise AutoSTFError('Output geometry/finite samples invalid')
            for c in range(channels):
                x=original if channels==1 else original[c];z=actual if channels==1 else actual[c]
                row=h[3] if channels==1 or h[3]!=IDENTITY_HT else h[c]
                if channels==3 and h[3]!=IDENTITY_HT and h[c]!=IDENTITY_HT:raise AutoSTFError('Two nonidentity HT rows would stretch twice')
                want=_expected_block(x,row);mismatch+=int(np.count_nonzero(want!=z));sample_count+=z.size
                maximum=max(maximum,float(np.max(np.abs(want.astype(np.float64)-z))))
                q=checks[c]
                for name,mask in [('before_zero',x==0),('before_one',x==1),('after_zero',z==0),('after_one',z==1),('new_zero',(x!=0)&(z==0)),('new_one',(x!=1)&(z==1))]:q[name]+=int(np.count_nonzero(mask))
    result=dict(sample_count=sample_count,exact_mismatches=mismatch,max_abs_difference=maximum,per_channel=checks,coverage='full image, bounded row stream; F64 formula to F32')
    if mismatch:raise AutoSTFError('Native HT differs from the strict full-pixel formula',result)
    return result

def run_auto_stf(input_path,output_path,work_dir,*,input_state,run_command,parameters=None,timeout=3600,cancel_event=None,on_wait=None):
    """A trusted caller MUST pass its registered Job.command; never spawns itself.

    On no measured effect, output/receipt.output_state retain the source/linear
    state; the native file is retained only as a diagnostic, not an HDR source.
    """
    params=normalize_parameters(parameters)
    if not callable(run_command):raise ValueError('A registered native Job.command callback is required')
    if not isinstance(input_state,dict) or input_state.get('signal_linearity')!='linear' or input_state.get('processing_family','scientific')!='scientific':
        raise ValueError('Automatic STF requires documented scientific linear input')
    if input_state.get('channel_layout') not in ('mono','RGB'):raise ValueError('Declare mono or RGB layout')
    source=Path(input_path).resolve(strict=True);output=Path(output_path).resolve();work=Path(work_dir).resolve()
    if any(p==ARCHIVE or ARCHIVE in p.parents for p in (output,work)):raise ValueError('Output/work must be outside the original archive')
    if work.exists() or output.exists():raise FileExistsError('Fresh work and output paths are required')
    if source==output or output.suffix.lower() not in ('.fit','.fits'):raise ValueError('Choose a new FITS output')
    screen=work/'screen-only.fit'
    if output==screen:raise ValueError('Output collides with the screen-only diagnostic')
    work.mkdir(parents=True);output.parent.mkdir(parents=True,exist_ok=True)
    receipt=dict(schema_version=2,process=PROCESS,algorithm=ALGORITHM,parameters=params,input=str(source),input_state=copy.deepcopy(input_state),
        output=str(output),start=utc_now(),status='running',applied=False,
        scope='Opt-in mechanical nonlinear tone mapping; independent linear baseline retained; no photometric/aesthetic endorsement')
    runner_failed=False
    try:
        with heavy_stage(cancel_event=cancel_event,on_wait=on_wait,label='PixInsight automatic STF permanent stretch'):
            _check_cancel(cancel_event);require_disk(source.stat().st_size*4,path=work,reserve_bytes=6*1024**3)
            source_sha=sha256_file(source);before=image_statistics(source,allow_constant=True)
            channels=3 if len(before['shape'])==3 and before['shape'][0]==3 else 1
            if before['bitpix']!=-32 or (len(before['shape'])!=2 and not(channels==3 and len(before['shape'])==3)):
                raise AutoSTFError('Expected mono/RGB F32 FITS')
            if input_state['channel_layout']!=('RGB' if channels==3 else 'mono'):raise AutoSTFError('Declared layout conflicts with FITS geometry')
            with fits.open(source,memmap=False) as f:
                header=f[0].header
                if header.get('BSCALE',1)!=1 or header.get('BZERO',0)!=0:raise AutoSTFError('Scaled FITS samples are unsupported; no implicit rescale')
                if header.get('AF_FAM')=='rendered_rgb' or str(header.get('AF_LIN','')).lower()=='nonlinear' or header.get('LINEAR') is False:
                    raise AutoSTFError('Current FITS state contradicts scientific linear input')
            if before['minimum']<0 or before['maximum']>1:raise AutoSTFError('Automatic STF requires [0,1] samples; no implicit clipping/rescale')
            receipt.update(source_sha256=source_sha,before=before)
            script=work/'auto-stf.js';script.write_text(native_script(source,output,screen,work,params))
            argv=[PI,'--new','--automation-mode','--no-startup-scripts','--no-startup-check-updates','--no-startup-gui-messages','--no-splash','--run='+str(script),'--force-exit']
            receipt.update(argv=[str(v) for v in argv],script_sha256=sha256_file(script),native_log=str(work/'console.log'))
            try:runner=run_command(argv,work,work/'stdout.log',timeout=timeout)
            except BaseException:runner_failed=True;raise
            if isinstance(runner,dict):receipt['runner']=runner
            native_path=work/'native-receipt.json'
            if not native_path.is_file():raise AutoSTFError('Native automatic STF receipt is missing')
            native=json.loads(native_path.read_text());receipt['native']=native;h=validate_native(native,params,channels)
            if native.get('screen_only')!=str(screen):raise AutoSTFError('Screen-only diagnostic identity differs')
            if not screen.is_file() or not output.is_file():raise AutoSTFError('Native automatic STF output is missing')
            screen_stats=image_statistics(screen,allow_constant=True);screen_diff=difference_statistics(source,screen)
            if screen_stats['bitpix']!=-32 or screen_stats['shape']!=before['shape'] or screen_diff['changed_samples']:
                raise AutoSTFError('Screen STF altered scientific samples or geometry')
            after=image_statistics(output,allow_constant=True);diff=difference_statistics(source,output)
            if after['bitpix']!=-32 or after['shape']!=before['shape'] or after['minimum']<0 or after['maximum']>1:
                raise AutoSTFError('Permanent HT output changed supported geometry/type/range')
            with fits.open(output,memmap=False) as f:
                header=f[0].header
                if header.get('LINEAR') is not False or header.get('AF_LIN')!='nonlinear' or header.get('BSCALE',1)!=1 or header.get('BZERO',0)!=0:
                    raise AutoSTFError('Permanent HT FITS metadata/scaling is inconsistent')
            formula=verify_effect(source,output,h,cancel_event=cancel_event)
            if sha256_file(source)!=source_sha:raise AutoSTFError('Preserved linear source changed')
            metadata_continuity=dict(screen=validate_metadata(source,screen,nonlinear=False,cancel_event=cancel_event),output=validate_metadata(source,output,nonlinear=True,cancel_event=cancel_event))
            output_sha=sha256_file(output);applied=diff['changed_samples']>0 and any(row!=IDENTITY_HT for row in h)
            warnings=[]
            if any(native['calculation']['near_zero_scale_guard']):warnings.append('Some channels have zero/negligible MAD; native fallback was used. Inspect quantization and endpoint effects.')
            if any(q['new_zero'] or q['new_one'] for q in formula['per_channel']):warnings.append('The permanent automatic stretch creates endpoint samples. Review measured clipping; no physical/aesthetic acceptance is implied.')
            if not applied:warnings.append('Native automatic STF/HT had no measured pixel effect; the linear baseline remains the result. No new nonlinear source is accepted.')
            state=dict(input_state,processing_stage='postprocessed',signal_linearity='nonlinear') if applied else copy.deepcopy(input_state)
            actual_output=output if applied else source
            artifacts=[dict(path=str(actual_output),role='auto_stretched' if applied else 'linear_baseline',state=state,applied_operation_class='automatic_nonlinear_stretch' if applied else 'representation_only')]
            receipt.update(status='validated',end=utc_now(),applied=applied,output=str(actual_output),output_state=state,
                output_sha256=output_sha if applied else source_sha,native_output=str(output),native_output_sha256=output_sha,
                screen_only_sha256=sha256_file(screen),screen_only_statistics=screen_stats,screen_only_difference=screen_diff,
                after=after,difference=diff,formula_validation=formula,metadata_continuity=metadata_continuity,warnings=warnings,artifacts=artifacts)
            _check_cancel(cancel_event);atomic_json(work/'receipt.json',receipt,immutable=True)
            return dict(output=actual_output,artifacts=artifacts,receipt=receipt,applied=applied,output_state=state)
    except BaseException as exc:
        receipt.update(status='failed',end=utc_now(),error=str(exc),exception_type=type(exc).__name__)
        if isinstance(exc,AutoSTFError) and exc.receipt:receipt['validation_failure']=exc.receipt
        atomic_json(work/'failure-receipt.json',receipt,immutable=True)
        if runner_failed or isinstance(exc,(ResourceCancelled,KeyboardInterrupt,SystemExit)):raise
        raise AutoSTFError(str(exc),receipt) from exc
