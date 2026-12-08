"""Fresh-instance native PixInsight finishing with immutable-source receipts.

No IPC yield, license changes, arbitrary JS parameters or silent substitute.
The caller owns workflow/crop/registration validation; this module enforces
input-family and native-effect contracts as an additional boundary.
"""
from __future__ import annotations
from workbench_config import configured_path
from pathlib import Path
import copy
import json
import math
import os
import signal
import subprocess
import time
import xml.etree.ElementTree as ET
import numpy as np
from astropy.io import fits
try:
    from .resources import heavy_stage, require_disk, ResourceCancelled
    from .provenance import sha256_file, image_statistics, difference_statistics, atomic_json, utc_now
except ImportError:
    from resources import heavy_stage, require_disk, ResourceCancelled
    from provenance import sha256_file, image_statistics, difference_statistics, atomic_json, utc_now

PI = configured_path('PIXINSIGHT', 'unconfigured/PixInsight')
RC_PROFILE = configured_path('PI_PROFILE', 'unconfigured/pixinsight.settings')
RC_LIBRARY = configured_path('PI_LIBRARY', 'unconfigured/pi-library')
PROJECT = configured_path('WORKSPACE', '.local')
CAPABILITY_RECEIPT = PROJECT / 'diagnostics' / 'pixinsight-capabilities.json'
ARCHIVE = configured_path('ARCHIVE', 'inputs').resolve()

class PixInsightError(RuntimeError):
    def __init__(self, message, receipt=None):
        super().__init__(message)
        self.receipt = receipt or {}

class PixInsightBusyError(PixInsightError):
    """Existing user host is preserved; retry when its configured slot is free."""

def profile_readiness(process=None):
    """Inspect setting presence only; never export credential values."""
    expected = (Path.home() / 'Library/PixInsight/core-001-pxi.settings').resolve()
    if RC_PROFILE != expected:
        raise ValueError('Configured profile must match the current macOS account instance001 settings used by --new=1')
    names=[process] if process else sorted(_RC)
    result={'instance':1,'path':str(RC_PROFILE),'exists':RC_PROFILE.is_file(),
            'credential_values_exported':False,'processes':{}}
    if not result['exists']:return result
    root=ET.parse(RC_PROFILE).getroot()
    for name in names:
        keys={e.attrib.get('k'):bool((e.text or '').strip()) for e in root.iter()
              if e.tag.endswith('}v') and e.attrib.get('k') in [name+'.email',name+'.license']}
        result['processes'][name]={'existing_configuration_present':all(keys.get(name+'.'+k,False) for k in ['email','license'])}
    stat=RC_PROFILE.stat();result.update(bytes=stat.st_size,mtime_ns=stat.st_mtime_ns)
    return result

def _existing_pixinsight():
    # Only PID and executable identity are inspected. No process environment,
    # credential arguments or unrelated command lines are captured in receipts.
    p=subprocess.run(['/bin/ps','-axo','pid=,comm='],capture_output=True,text=True,timeout=5,check=True)
    if (p.returncode or not isinstance(p.stdout,str) or not isinstance(p.stderr,str)
            or p.stderr.strip() or not p.stdout.strip()):
        raise PixInsightError('Existing PixInsight processes could not be inspected reliably')
    found=[]
    for line in p.stdout.splitlines():
        if not line.strip():continue
        fields=line.strip().split(None,1)
        if len(fields)!=2 or not fields[0].isdigit() or not fields[1].strip():
            raise PixInsightError('Existing PixInsight process inspection has an unsupported format')
        if fields[1]==str(PI) or fields[1].endswith('/PixInsight.app/Contents/MacOS/PixInsight'):
            pid=int(fields[0])
            if pid<=0:raise PixInsightError('Existing PixInsight process identity is incomplete')
            found.append({'pid':pid,'executable':fields[1]})
    return found

def _p(path, label, typ, default, **kw):
    return dict(path=path, label=label, type=typ, default=default, **kw)

_DESCRIPTORS = [
    dict(id='AutoSTFHistogramTransformation',label='PixInsight automatic permanent STF stretch',input_states=['linear'],output_signal_linearity='nonlinear',parameters=[
        _p('rgb_linked','Use the same transform for RGB channels','boolean',True),
        _p('shadows_clipping','Shadows clipping (normalized MAD units)','number',-2.8,min=-10,max=0,step=.1),
        _p('target_background','Automatic background target','number',.25,min=.01,max=.99,step=.01,help='Optional permanent nonlinear result; linear baseline retained. Computed per input, not copied from the screen. Product ranges; no photometric/color-calibration claim.')]),
    dict(id='SCNR', label='PixInsight selective color noise reduction', input_states=['linear','nonlinear'], parameters=[
        _p('amount','Amount','number',.5,min=0,max=1,step=.05),
        _p('colorToRemove','Color to suppress','select','Green',options=['Red','Green','Blue']),
        _p('preserveLightness','Preserve lightness','boolean',True),
        _p('protectionMethod','Protection','select','AverageNeutral',options=['AverageNeutral'],help='Explicit selective suppression. Green can represent real Ha in SHO; never applied automatically.')]),
    dict(id='HDRMultiscaleTransform',label='PixInsight multiscale dynamic range compression',input_states=['nonlinear'],parameters=[
        _p('numberOfLayers','Scale layers','integer',6,min=3,max=8,step=1),
        _p('numberOfIterations','Iterations','integer',1,min=1,max=3,step=1),
        _p('invertedIterations','Inverted iterations','boolean',True),
        _p('overdrive','Overdrive','number',0.,min=0,max=1,step=.05),
        _p('toLightness','Process lightness','boolean',True),
        _p('preserveHue','Preserve hue','boolean',True),
        _p('lightnessMask','Lightness mask','boolean',True,help='Compresses existing structure. This is not HDRComposition and cannot recover clipped data.')]),
    dict(id='LRGBCombination',label='PixInsight perceptual LRGB combination',input_states=['nonlinear'],parameters=[
        _p('luminance_weight','Independent L contribution','number',1.,min=0,max=1,step=.05,help='Source L versus target RGB lightness ratio. Zero contributes no independent L. Target-only sRGB-D50 working-space assumption is recorded; this is not physical color calibration.'),
        _p('mL','Luminance transfer midtones','number',.5,min=.01,max=.99,step=.01),
        _p('mc','Chrominance transfer midtones','number',.5,min=.01,max=.99,step=.01),
        _p('clipHighlights','Clip highlights','boolean',False),
        _p('noiseReduction','Chrominance noise reduction','boolean',False),
        _p('layersRemoved','Noise layers removed','integer',4,min=1,max=6,step=1),
        _p('layersProtected','Layers protected','integer',2,min=0,max=5,step=1,help='Requires a separately aligned mono luminance and nonlinear RGB. Preserves the independent linear baseline.')]),
    dict(id='MultiscaleLinearTransform',label='PixInsight multiscale noise reduction',input_states=['linear','nonlinear'],parameters=[
        _p('noise_layers','Fine scales to denoise','integer',2,min=1,max=4,step=1),
        _p('threshold','Noise threshold','number',3.,min=.5,max=5,step=.1),
        _p('amount','Noise reduction amount','number',.4,min=0,max=1,step=.05),
        _p('iterations','Noise iterations','integer',1,min=1,max=3,step=1,help='Actual stock PI wavelet denoising; distinct from NoiseXTerminator.')]),
    dict(id='BlurXTerminator',label='BlurXTerminator',input_states=['linear'],parameters=[
        _p('ai_file','AI model','select','BlurXTerminator.4.mlpackage',options=['BlurXTerminator.4.mlpackage']),
        _p('correct_only','Correct only','boolean',True),
        _p('sharpen_stars','Star sharpening','number',.5,min=0,max=1,step=.01),
        _p('sharpen_nonstellar','Nonstellar sharpening','number',.5,min=0,max=1,step=.01),
        _p('adjust_halos','Halo adjustment','number',0.,min=-1,max=1,step=.01),
        _p('lum_only','Luminance only','boolean',True)]),
    dict(id='NoiseXTerminator',label='NoiseXTerminator',input_states=['linear','nonlinear'],parameters=[
        _p('ai_file','AI model','select','NoiseXTerminator.3.mlpackage',options=['NoiseXTerminator.3.mlpackage']),
        _p('denoise','Denoise','number',.5,min=0,max=1,step=.01),
        _p('iterations','Iterations','integer',1,min=1,max=5,step=1),
        _p('enable_color_separation','Separate intensity and color','boolean',False),
        _p('enable_frequency_separation','Separate high and low frequencies','boolean',False),
        _p('denoise_color','Color denoise','number',.9,min=0,max=1,step=.01,help='Used only when intensity/color separation is enabled.'),
        _p('denoise_lf','Low-frequency intensity denoise','number',.5,min=0,max=1,step=.01,help='Used only when frequency separation is enabled.'),
        _p('denoise_lf_color','Low-frequency color denoise','number',.9,min=0,max=1,step=.01,help='Used only when both separations are enabled.'),
        _p('frequency_scale','High/low-frequency scale','number',5.,min=1,max=10,step=.5,help='Used only when frequency separation is enabled; size in pixels.')]),
    dict(id='StarXTerminator',label='StarXTerminator',input_states=['linear','nonlinear'],parameters=[
        _p('ai_file','AI model','select','StarXTerminator.11.mlpackage',options=['StarXTerminator.11.mlpackage','StarXTerminator.lite.nonoise.11.mlpackage'],help='Full AI11 preserves noise matching. The faster lite.nonoise model changes noise statistics in replaced areas.'),
        _p('overlap','Overlap','number',.2,min=.1,max=.5,step=.05,help='Saves a separate additive star layer and verifies reconstruction. Nonlinear unscreen is not yet verified.')]),
]
_BY_ID = {d['id']:d for d in _DESCRIPTORS}
_RC = {'BlurXTerminator','NoiseXTerminator','StarXTerminator'}

def capability_list():
    """Schema descriptors; execution status comes only from durable native QA."""
    evidence = {};revision=None
    if CAPABILITY_RECEIPT.is_file():
        try:
            snapshot=json.loads(CAPABILITY_RECEIPT.read_text());evidence=snapshot.get('processes',{});revision=snapshot.get('capability_revision')
        except (OSError,ValueError): pass
    rows=copy.deepcopy(_DESCRIPTORS)
    for d in rows:
        e=evidence.get(d['id'],{})
        d.update(status=e.get('status','blocked_dependency' if d['id'] in _RC else 'available_unverified'),
                 reason=e.get('reason','Native execution reports a license is required; no bypass.' if d['id'] in _RC else 'Constructor/toSource probed; native input-family verification pending.'),
                 evidence=e.get('evidence'), verified_input_families=e.get('verified_families',[]), version='PixInsight 1.9.3 installed')
        if d['id']=='AutoSTFHistogramTransformation' and not e:
            d.update(reason='Installed AutoSTF algorithm and table mapping reviewed; exact native constructor/float proof and real HTML verification are pending.',native_processes=['ScreenTransferFunction','HistogramTransformation'])
        if d['id'] in _RC:
            d['runtime_profile']={'instance':1,'path':str(RC_PROFILE),'existing_user_instance_policy':'busy; never inject or terminate'}
            d['capability_revision']=revision
            expected=e.get('module_identity',{})
            if expected:
                try:
                    st=Path(expected['path']).stat()
                    unchanged=(st.st_size,st.st_mtime_ns)==(expected['bytes'],expected['mtime_ns'])
                except (OSError,KeyError):unchanged=False
                if not unchanged:d.update(status='available_unverified',reason='Installed module identity changed after the recorded native verification; recheck tools before processing.')
    return rows

def pipeline_capability_list():
    return [dict(id=x,label='PixInsight '+x,status='available_unverified',reason=('Installed constructor/toSource probed; backend execution is unverified.' if x!='SpectrophotometricColorCalibration' else 'PI SPCC constructor/parameters and execution are not yet probed.'),input_states=['linear'],parameters=[])
            for x in ['ImageCalibration','StarAlignment','ImageIntegration','SpectrophotometricColorCalibration']]

def normalize_parameters(process, parameters=None):
    if process not in _BY_ID: raise ValueError('Unsupported native process: '+str(process))
    supplied=parameters or {}
    if not isinstance(supplied,dict):raise ValueError('Process parameters must be an object')
    if process=='StarXTerminator' and 'unscreen' in supplied:
        if supplied['unscreen'] is not False:raise ValueError('Only verified additive star separation is supported; unscreen is unavailable')
        supplied={k:v for k,v in supplied.items() if k!='unscreen'}
    specs={p['path']:p for p in _BY_ID[process]['parameters']}
    unknown=set(supplied)-set(specs)
    if unknown:raise ValueError('Unsupported parameters: '+', '.join(sorted(unknown)))
    out={}
    for key,s in specs.items():
        v=supplied.get(key,s['default']);t=s['type']
        if t=='boolean':
            if type(v) is not bool:raise ValueError(key+' must be boolean')
        elif t in ('number','integer'):
            if type(v) not in (int,float) or not math.isfinite(v):raise ValueError(key+' must be finite numeric')
            if t=='integer' and int(v)!=v:raise ValueError(key+' must be an integer')
            if not s['min']<=v<=s['max']:raise ValueError(key+' is outside the supported range')
            v=int(v) if t=='integer' else float(v)
        elif v not in s['options']:raise ValueError(key+' is not a supported option')
        out[key]=v
    if process=='LRGBCombination' and out['noiseReduction'] and out['layersProtected']>=out['layersRemoved']:
        raise ValueError('Protected noise layers must be fewer than removed layers')
    return out

def runtime_readiness(process, parameters=None):
    """Read-only current readiness, separate from durable execution evidence.

    Stock processes use a fresh instance. RC processes require configured normal
    profile001 to be provably unoccupied under the existing conservative policy.
    No activation, process launch, preference edit or credential value is exposed.
    The real runner must repeat ownership/model/configuration checks at execution.
    """
    result={'process':process,'ready':False,'status':'inspection_required',
            'reason':'Runtime availability has not been established.','checked_at':utc_now(),
            'scope':'Read-only availability snapshot; not native execution or scientific acceptance'}
    def finish(status,reason):
        result.update(status=status,ready=status=='ready',reason=reason)
        return result
    try:params=normalize_parameters(process,parameters)
    except (TypeError,ValueError):
        return finish('invalid_parameters','Choose a supported PixInsight process and valid native parameters.')
    if not PI.is_file() or not os.access(PI,os.X_OK):
        return finish('blocked_dependency','The installed PixInsight executable is unavailable.')
    if process not in _RC:
        return finish('ready','This stock process uses a fresh PixInsight instance; existing user windows are preserved.')
    try:active=_existing_pixinsight()
    except (OSError,ValueError,subprocess.SubprocessError,PixInsightError):
        return finish('inspection_required','Existing PixInsight processes could not be inspected. No configured-profile launch is considered ready.')
    if active:
        result['preserved_existing_hosts']=active
        return finish('busy','An existing PixInsight instance is open and configured profile001 cannot be proved free. Existing user windows are preserved.')
    try:profile=profile_readiness(process)
    except (OSError,ValueError,ET.ParseError):
        return finish('inspection_required','Existing PixInsight profile001 configuration could not be inspected. No activation or configuration change was attempted.')
    configured=profile.get('processes',{}).get(process,{}).get('existing_configuration_present',False)
    result['runtime_profile']={'instance':1,'path':str(RC_PROFILE),'exists':profile.get('exists',False),
                               'existing_configuration_present':configured,'credential_values_exported':False}
    if not configured:
        return finish('blocked_dependency','Existing profile001 has no complete recorded configuration for '+process+'. No activation or credential copying was attempted.')
    model=RC_LIBRARY/params['ai_file']
    result['model']={'path':str(model),'exists':model.is_file()}
    if not result['model']['exists']:
        return finish('blocked_dependency','The selected '+process+' model is not installed. No automatic download was requested.')
    return finish('ready','Configured profile001 is currently unoccupied with existing configuration and the selected model. Ownership is checked again before execution.')

def _safe_output(path):
    p=Path(path).resolve()
    if p==ARCHIVE or ARCHIVE in p.parents:raise ValueError('Output cannot be in the original astronomy archive')
    if p.exists():raise FileExistsError('Refusing to overwrite '+str(p))
    if p.suffix.lower() not in ('.fit','.fits'):raise ValueError('Native output must be a FITS file')
    return p

def _default_command(argv,cwd,logpath,timeout=3600):
    with heavy_stage(label='PixInsight native process'):
        with Path(logpath).open('xb') as log:
            p=subprocess.Popen([str(v) for v in argv],cwd=cwd,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
            try: rc=p.wait(timeout=timeout)
            except BaseException:
                if p.poll() is None:
                    os.killpg(p.pid,signal.SIGTERM)
                    try:p.wait(timeout=10)
                    except subprocess.TimeoutExpired:os.killpg(p.pid,signal.SIGKILL);p.wait()
                raise
    if rc:raise PixInsightError('Native PixInsight exited '+str(rc))
    return {'returncode':rc,'owned_pid':p.pid}

def _properties_js(process,p,state,luminance_id=None):
    native=copy.deepcopy(p)
    if process=='SCNR':
        lines=[]
        for k in ['colorToRemove','protectionMethod']:
            n=native.pop(k)
            lines.append('if(typeof SCNR.prototype['+json.dumps(n)+']!=="number")throw new Error("Missing enum '+n+'");')
            lines.append('P.'+k+'=SCNR.prototype['+json.dumps(n)+'];')
    elif process=='LRGBCombination':
        weight=native.pop('luminance_weight')
        lines=['P.channels=[[false,"",1],[false,"",1],[false,"",1],[true,'+json.dumps(luminance_id)+','+json.dumps(weight)+']];','P.inheritAstrometricSolution=true;']
    elif process=='MultiscaleLinearTransform':
        n=native.pop('noise_layers');threshold=native.pop('threshold');amount=native.pop('amount');iterations=native.pop('iterations')
        layers=[[True,False,0.,True,threshold,amount,iterations] for _ in range(n)]
        layers.append([True,False,0.,False,3.,1.,1])
        native={'layers':layers,'linear':state=='linear'};lines=[]
    elif process=='StarXTerminator':
        native['stars']=False;native['unscreen']=False;lines=[]
    else:lines=[]
    for k,v in native.items():lines.append('P.'+k+'='+json.dumps(v,allow_nan=False)+';')
    return '\n'.join(lines)

_LRGB_RGBWS = {
    'context_id':'assumed-srgb-d50-owned-view-v1',
    'channels':[[.222491,.648431,.330856],[.716888,.321152,.597871],[.060621,.155886,.066044]],
    'gamma':2.2,'sRGBGamma':True,'applyGlobalRGBWS':False,
}

def _lrgb_context_js(work):
    """Verified RGBWS process fields; never assign global preferences."""
    return [
        'result.workingSpaceBefore='+json.dumps(str(work/'rgbws-before.fit'))+';writeFITS(w,result.workingSpaceBefore);',
        'var W=new RGBWorkingSpace;W.channels='+json.dumps(_LRGB_RGBWS['channels'])+';W.gamma=2.2;W.sRGBGamma=true;W.applyGlobalRGBWS=false;',
        'result.workingSpaceContext='+json.dumps(_LRGB_RGBWS['context_id'])+';result.workingSpaceAssumed=true;',
        'result.workingSpaceSource=W.toSource();result.actualWorkingSpace={channels:W.channels,gamma:W.gamma,sRGBGamma:W.sRGBGamma,applyGlobalRGBWS:W.applyGlobalRGBWS};',
        'result.workingSpaceExecuteOn=W.executeOn(w.mainView);if(result.workingSpaceExecuteOn!==true)throw new Error("Target RGBWorkingSpace failed");',
        'result.workingSpaceAfter='+json.dumps(str(work/'rgbws-after.fit'))+';writeFITS(w,result.workingSpaceAfter);',
    ]

def _validate_lrgb_context(native,parameters,work):
    if (native.get('workingSpaceContext')!=_LRGB_RGBWS['context_id'] or native.get('workingSpaceAssumed') is not True
            or native.get('workingSpaceExecuteOn') is not True or not isinstance(native.get('workingSpaceSource'),str)
            or not native['workingSpaceSource'].strip()):
        raise PixInsightError('LRGB target-only working-space evidence is missing')
    actual=native.get('actualWorkingSpace',{})
    wanted=np.asarray(_LRGB_RGBWS['channels'],dtype=np.float32).astype(np.float64).tolist()
    if (actual.get('channels')!=wanted or actual.get('gamma')!=float(np.float32(2.2))
            or actual.get('sRGBGamma') is not True or actual.get('applyGlobalRGBWS') is not False):
        raise PixInsightError('LRGB working-space readback differs from exact installed F32 parameter storage')
    if native.get('workingSpaceBefore')!=str(work/'rgbws-before.fit') or native.get('workingSpaceAfter')!=str(work/'rgbws-after.fit'):
        raise PixInsightError('LRGB working-space diagnostics are not the owned files')
    p=native.get('actualLRGB',{});channels=[[False,'',1],[False,'',1],[False,'',1],[True,'AF_luminance',parameters['luminance_weight']]]
    rows=p.get('channels')
    if (not isinstance(rows,list) or len(rows)!=4 or any(not isinstance(r,list) or len(r)!=3 or type(r[0]) is not bool or not isinstance(r[1],str) or type(r[2]) not in (int,float) or not math.isfinite(r[2]) for r in rows)):
        raise PixInsightError('LRGB native channel table has invalid typed fields')
    if p.get('channels')!=channels or p.get('mL')!=float(np.float32(parameters['mL'])) or p.get('mc')!=float(np.float32(parameters['mc'])):
        raise PixInsightError('LRGB native channel/weight/midtones readbacks differ')
    if any(p.get(k)!=parameters[k] for k in ('clipHighlights','noiseReduction','layersRemoved','layersProtected')) or p.get('inheritAstrometricSolution') is not True:
        raise PixInsightError('LRGB native effective controls differ')
    return dict(context_id=_LRGB_RGBWS['context_id'],assumed=True,native_readback=actual,executeOn=True,
                scope='Owned target-view interpretation, not physical calibration; no global RGBWS assignment',
                before_path=str(work/'rgbws-before.fit'),after_path=str(work/'rgbws-after.fit'))

def _lrgb_input_headers(source,luminance):
    for path in (source,luminance):
        with fits.open(path,memmap=False,do_not_scale_image_data=True) as f:
            h=f[0].header
            for key,default in [('BSCALE',1),('BZERO',0)]:
                value=h.get(key,default)
                if type(value) not in (int,float) or not math.isfinite(value) or value!=default:
                    raise PixInsightError('LRGB requires unscaled F32 inputs; no implicit conversion')
            if (h.get('LINEAR') is True or h.get('AF_LIN') is True
                    or str(h.get('AF_LIN','')).strip().lower()=='linear'):
                raise PixInsightError('LRGB input FITS header contradicts the nonlinear state')
            if str(h.get('AF_FAM','')).strip().lower()=='rendered_rgb':
                raise PixInsightError('Rendered-code input FITS is not scientific nonlinear LRGB data')

def _lrgb_bit_identity(first,second,cancel_event=None):
    def identity(path):
        s=Path(path).stat();return (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
    stamps=[identity(p) for p in (first,second)];seals=[sha256_file(p) for p in (first,second)]
    if [identity(p) for p in (first,second)]!=stamps:raise PixInsightError('Working-space identity inputs changed before validation')
    count=mismatches=0
    with fits.open(first,memmap=False,do_not_scale_image_data=True) as a,fits.open(second,memmap=False,do_not_scale_image_data=True) as b:
        shape=tuple(a[0].shape)
        if len(shape)!=3 or shape[0]!=3 or tuple(b[0].shape)!=shape:raise PixInsightError('LRGB working-space diagnostic geometry differs')
        for h in (a[0].header,b[0].header):
            if h.get('BITPIX')!=-32 or h.get('BSCALE',1)!=1 or h.get('BZERO',0)!=0:
                raise PixInsightError('LRGB working-space identity requires unscaled RGB F32')
        for y in range(0,shape[-2],128):
            if cancel_event is not None and cancel_event.is_set():raise ResourceCancelled('LRGB working-space identity check cancelled')
            x=np.asarray(a[0].section[:,y:y+128,:],dtype=np.float32);z=np.asarray(b[0].section[:,y:y+128,:],dtype=np.float32)
            if not np.isfinite(x).all() or not np.isfinite(z).all():raise PixInsightError('LRGB working-space diagnostic has nonfinite values')
            count+=x.size;mismatches+=int(np.count_nonzero(x.view('u4')!=z.view('u4')))
    if mismatches:raise PixInsightError('Working-space assignment/open/write changed RGB sample bits')
    if [sha256_file(p) for p in (first,second)]!=seals or [identity(p) for p in (first,second)]!=stamps:
        raise PixInsightError('Working-space identity inputs changed during validation')
    return dict(sample_count=count,bit_mismatches=0,scope='full RGB F32 primary, 128-row exact bits',
                first_sha256=seals[0],second_sha256=seals[1])

def _script(source,output,work,process,parameters,state,luminance):
    try:from .native_fits_metadata import JS_LIBRARY as METADATA_JS
    except ImportError:from native_fits_metadata import JS_LIBRARY as METADATA_JS
    preserve_coordinates=process in ('SCNR','LRGBCombination')
    # Every interpolated string is JSON-encoded. Native constructor is allowlisted.
    lines=['#include <pjsr/ColorSpace.jsh>','console.beginLog('+json.dumps(str(work/'console.log'))+');',
      'var result={ok:false,process:'+json.dumps(process)+'};var w=null,lw=null;',
      'function writeFITS(win,path){if(File.exists(path))throw new Error("Output already exists");var F=new FileFormat(".fit",false,true);var f=new FileFormatInstance(F);if(!f.create(path,""))throw new Error("FITS create failed");var d=new ImageDescription;d.bitsPerSample=32;d.ieeefpSampleFormat=true;if(!f.setOptions(d))throw new Error("FITS options failed");f.keywords=win.keywords;if(!f.writeImage(win.mainView.image))throw new Error("FITS write failed");f.close();}',
      'try{var wins=ImageWindow.open('+json.dumps(str(source))+');if(wins.length!==1)throw new Error("Expected one image");w=wins[0];w.mainView.id="AF_target";w.setSampleFormat(32,true);']
    if preserve_coordinates:
        lines.insert(1,METADATA_JS)
        lines.insert(2,'var afSourceKeywords=afCaptureFileKeywords('+json.dumps(str(source))+');')
        lines=[line.replace('f.keywords=win.keywords;', 'f.keywords=afOutputKeywords(win.keywords,afSourceKeywords,true);')for line in lines]
    if luminance:
        lines+=['var ls=ImageWindow.open('+json.dumps(str(luminance))+');if(ls.length!==1)throw new Error("Expected one L image");lw=ls[0];lw.mainView.id="AF_luminance";']
    if process=='LRGBCombination':
        lines+=_lrgb_context_js(work)
    lines+=['var P=new '+process+';'+('P.launchInterface();' if process in _RC else ''),_properties_js(process,parameters,state,'AF_luminance')]
    if process=='LRGBCombination':
        lines+=['result.actualLRGB={channels:P.channels,mL:P.mL,mc:P.mc,clipHighlights:P.clipHighlights,noiseReduction:P.noiseReduction,layersRemoved:P.layersRemoved,layersProtected:P.layersProtected,inheritAstrometricSolution:P.inheritAstrometricSolution};']
    lines+=['result.effectiveSource=P.toSource();result.executeOn=P.executeOn(w.mainView);if(!result.executeOn)throw new Error("Native executeOn returned false");',
      'writeFITS(w,'+json.dumps(str(output))+');result.ok=true;',
      '}catch(e){result.error=String(e);console.criticalln(result.error);}',
      'File.writeTextFile('+json.dumps(str(work/'native-receipt.json'))+',JSON.stringify(result,null,2));',
      'if(lw)lw.forceClose();if(w)w.forceClose();console.endLog();']
    return '\n'.join(lines)+'\n'

def run_pixinsight(input_path,output_path,work_dir,*,process,parameters=None,input_state,
                   luminance_path=None,luminance_state=None,alignment_verified=False,
                   run_command=None,timeout=3600,cancel_event=None,on_wait=None):
    """Run a supported real native process and return output/artifacts/receipt.

    `input_state` is a record with signal_linearity linear/nonlinear, never a
    guess from filename. LRGB requires nonlinear mono L + nonlinear RGB with
    independently verified alignment. A new work_dir and new output are required.
    No source rescaling/stretch/normalization is performed here.
    """
    params=normalize_parameters(process,parameters)
    if process=='LRGBCombination':
        if not callable(run_command):raise ValueError('LRGB paired finishing requires a registered Job.command callback')
        for label,record in [('RGB',input_state),('L',luminance_state)]:
            if isinstance(record,dict) and record.get('processing_family')=='rendered_rgb':
                raise ValueError('Rendered-code '+label+' state is not scientific nonlinear LRGB data')
    if process=='AutoSTFHistogramTransformation':
        if luminance_path is not None:raise ValueError('Automatic STF does not accept a separate luminance input')
        try:from .auto_stf import run_auto_stf
        except ImportError:from auto_stf import run_auto_stf
        return run_auto_stf(input_path,output_path,work_dir,input_state=input_state,parameters=params,run_command=run_command,
                            timeout=timeout,cancel_event=cancel_event,on_wait=on_wait)
    state=input_state.get('signal_linearity') if isinstance(input_state,dict) else None
    if state not in _BY_ID[process]['input_states']:raise ValueError(process+' requires declared '+ '/'.join(_BY_ID[process]['input_states'])+' input')
    source=Path(input_path).resolve(strict=True);output=_safe_output(output_path);work=Path(work_dir).resolve()
    if work==ARCHIVE or ARCHIVE in work.parents:raise ValueError('Work directory cannot be in original archive')
    if work.exists():raise FileExistsError('A fresh native work directory is required')
    if source==output:raise ValueError('Source and output must differ')
    lum=Path(luminance_path).resolve(strict=True) if luminance_path else None
    if process=='LRGBCombination':
        if lum is None or not alignment_verified:raise ValueError('LRGB requires independently verified aligned luminance')
        if not isinstance(luminance_state,dict) or luminance_state.get('signal_linearity')!='nonlinear':raise ValueError('Luminance must be explicitly nonlinear')
    elif lum:raise ValueError('Luminance source applies only to LRGBCombination')
    work.mkdir(parents=True);output.parent.mkdir(parents=True,exist_ok=True)
    receipt={'schema_version':2,'process':process,'parameters':params,'input':str(source),'input_state':input_state,
             'output':str(output),'start':utc_now(),'status':'running','source_hashes':{},'native_log':str(work/'console.log'),
             'scope':'native finishing; caller retains independent linear baseline','alignment_verified':bool(alignment_verified)}
    runner_exception=False
    try:
        with heavy_stage(cancel_event=cancel_event,on_wait=on_wait,label='PixInsight '+process):
            if process in _RC:
                active=_existing_pixinsight()
                if active:
                    receipt['preserved_existing_hosts']=active
                    raise PixInsightBusyError('Configured PixInsight profile001 is busy or cannot be proved free. Existing user windows were preserved. Retry when PixInsight is closed.')
                profile=profile_readiness(process)
                if not profile.get('processes',{}).get(process,{}).get('existing_configuration_present'):
                    raise PixInsightError('Existing profile001 has no configured '+process+' license; no activation or credential copying attempted')
                receipt['native_profile']=dict(profile,sha256_before=sha256_file(RC_PROFILE),policy='existing authorized configuration, no credential copied or activated')
                model_path=RC_LIBRARY/params['ai_file']
                if not model_path.is_file():raise PixInsightError('Selected native AI model is not installed; no automatic download requested')
                receipt['native_model']={'path':str(model_path),'sha256':sha256_file(model_path)}
            require_disk(source.stat().st_size*3,path=work,reserve_bytes=6*1024**3)
            receipt['source_hashes'][str(source)]=sha256_file(source)
            before=image_statistics(source)
            is_rgb=len(before['shape'])==3 and before['shape'][0]==3
            declared_layout=input_state.get('channel_layout')
            actual_layout='RGB' if is_rgb else 'mono'
            if declared_layout not in (None,'unknown','RGB','mono') or (declared_layout in ('RGB','mono') and declared_layout!=actual_layout):
                raise ValueError('Declared channel layout conflicts with native image shape')
            if process in ('SCNR','LRGBCombination') and not is_rgb:raise ValueError(process+' requires a three-channel RGB image')
            if process=='NoiseXTerminator' and params['enable_color_separation'] and not is_rgb:
                raise ValueError('Intensity/color noise separation requires RGB data')
            if process=='LRGBCombination':
                receipt['source_hashes'][str(lum)]=sha256_file(lum);ls=image_statistics(lum)
                if len(ls['shape'])!=2 or ls['shape'][-2:]!=before['shape'][-2:]:raise ValueError('Luminance must be mono and match the registered RGB grid')
                if before['bitpix']!=-32 or ls['bitpix']!=-32:raise ValueError('The LRGB paired route requires F32 RGB and mono luminance')
                _lrgb_input_headers(source,lum)
            if before['minimum']<0 or before['maximum']>1:
                raise ValueError('Supported PI finishing requires normalized [0,1] pixels; no implicit clipping/rescaling')
            if lum and (ls['minimum']<0 or ls['maximum']>1):raise ValueError('Luminance must use normalized [0,1] pixels')
            script=work/'native-process.js';script.write_text(_script(source,output,work,process,params,state,lum))
            args=[PI,'--new=1' if process in _RC else '--new','--automation-mode','--no-startup-scripts','--no-startup-check-updates','--no-startup-gui-messages','--no-splash','--run='+str(script),'--force-exit']
            receipt['argv']=[str(a) for a in args];receipt['script_sha256']=sha256_file(script)
            if process in _RC and _existing_pixinsight():
                raise PixInsightBusyError('PixInsight started during preparation; existing host preserved. Retry when profile001 is free.')
            try:
                runner_result=(run_command or _default_command)(args,work,work/'stdout.log',timeout=timeout)
            except BaseException:
                runner_exception=True
                raise
            if isinstance(runner_result,dict):receipt['runner']=runner_result
            native_path=work/'native-receipt.json'
            if not native_path.is_file():raise PixInsightError('Native completion receipt is missing')
            native=json.loads(native_path.read_text());receipt['native']=native
            if not native.get('ok') or native.get('executeOn') is not True:
                log=(work/'console.log').read_text(errors='replace') if (work/'console.log').exists() else ''
                if 'license' in log.lower():raise PixInsightError(process+': native license is required; original and logs retained')
                raise PixInsightError(process+': '+native.get('error','native execution failed'))
            if not output.is_file():raise PixInsightError('Native execution produced no output')
            if process=='LRGBCombination':
                receipt['working_space']=_validate_lrgb_context(native,params,work)
                receipt['working_space_identity']={'source_to_before':_lrgb_bit_identity(source,work/'rgbws-before.fit',cancel_event),
                    'before_to_after':_lrgb_bit_identity(work/'rgbws-before.fit',work/'rgbws-after.fit',cancel_event)}
                receipt['independent_luminance_contribution']=params['luminance_weight']>0
                receipt['warnings']=['LRGB uses an explicit target-only sRGB-D50 working-space assumption; physical response/color and gamut preservation are not certified.']
                if params['luminance_weight']==0:receipt['warnings'].append('Independent L contribution is zero; this is an RGB-only comparison, not verified luminance fusion.')
            after=image_statistics(output);diff=difference_statistics(source,output)
            if after['bitpix']!=-32:raise PixInsightError('Expected 32-bit floating FITS output')
            if before['shape']!=after['shape']:raise PixInsightError('Native process changed image shape')
            if diff['changed_samples']==0:
                if process in ('SCNR','MultiscaleLinearTransform'):
                    receipt['effect']='identity: native true, no measurable selected suppression/noise effect';receipt['warnings']=['Native execution succeeded but no pixel effect was measured.']
                elif process=='LRGBCombination' and params['luminance_weight']==0:
                    receipt['effect']='identity: independent luminance contribution is zero'
                else:raise PixInsightError('Requested native effect is pixel-identical; retained as failed verification')
            else:receipt['effect']='pixel effect verified; image quality remains separately reviewable'
            if process in ('SCNR','LRGBCombination'):
                try:from .native_fits_metadata import validate_metadata
                except ImportError:from native_fits_metadata import validate_metadata
                receipt['metadata_continuity']=validate_metadata(source,output,nonlinear=True,cancel_event=cancel_event)
            receipt.update(before=before,after=after,difference=diff,output_sha256=sha256_file(output))
            for p,h in receipt['source_hashes'].items():
                if sha256_file(p)!=h:raise PixInsightError('Source content changed during native execution')
            artifacts=[{'path':str(output),'role':'starless' if process=='StarXTerminator' else 'postprocessed','state':dict(input_state,processing_stage='postprocessed',channel_layout=actual_layout)}]
            if process=='LRGBCombination':
                for role,name in [('working_space_before','rgbws-before.fit'),('working_space_after','rgbws-after.fit')]:
                    artifacts.append({'path':str(work/name),'role':role,'state':dict(input_state,channel_layout='RGB'),'scope':'Owned-view metadata assignment identity diagnostic; nonlinear input state retained'})
            if process=='StarXTerminator':
                stars_path,reconstruction=_star_layer(source,output,work,cancel_event=cancel_event)
                receipt['star_layer']=str(stars_path);receipt['reconstruction']=reconstruction
                artifacts.append({'path':str(stars_path),'role':'additive_stars','state':dict(input_state,processing_stage='star_layer',channel_layout=actual_layout)})
            for p,h in receipt['source_hashes'].items():
                if sha256_file(p)!=h:raise PixInsightError('Source content changed during derived-layer validation')
            if process in _RC:receipt['native_profile']['sha256_after']=sha256_file(RC_PROFILE)
            receipt.update(status='validated',end=utc_now(),output_state=dict(input_state,processing_stage='postprocessed',channel_layout=actual_layout),artifacts=artifacts)
            atomic_json(work/'receipt.json',receipt,immutable=True)
        return {'output':output,'artifacts':artifacts,'receipt':receipt}
    except BaseException as exc:
        receipt.update(status='failed',end=utc_now(),error=str(exc),exception_type=type(exc).__name__)
        for p,h in receipt.get('source_hashes',{}).items():
            try:receipt.setdefault('source_preservation',{})[p]=sha256_file(p)==h
            except OSError:receipt.setdefault('source_preservation',{})[p]=False
        atomic_json(work/'failure-receipt.json',receipt,immutable=True)
        if runner_exception or isinstance(exc,(PixInsightBusyError,ResourceCancelled,KeyboardInterrupt,SystemExit)):
            if isinstance(exc,PixInsightError):exc.receipt=receipt
            raise
        raise PixInsightError(str(exc),receipt) from exc


def _star_layer(source,starless,work,*,cancel_event=None):
    """Additive separation in source units, including signed residual pixels."""
    shape=tuple(image_statistics(source)['shape']);require_disk(math.prod(shape)*8,path=work,reserve_bytes=6*1024**3)
    scratch=work/'additive_stars_scratch.npy'
    stars=np.lib.format.open_memmap(scratch,mode='w+',dtype=np.float32,shape=shape)
    maximum=0.;sq=0.;count=0
    with fits.open(source,memmap=False) as a,fits.open(starless,memmap=False) as b:
        for y in range(0,shape[-2],128):
            if cancel_event is not None and cancel_event.is_set():raise ResourceCancelled('Star-layer verification cancelled')
            sl=((slice(None),) if len(shape)==3 else ())+(slice(y,y+128),slice(None))
            original=np.asarray(a[0].section[sl],dtype=np.float64);no_stars=np.asarray(b[0].section[sl],dtype=np.float64)
            layer=(original-no_stars).astype(np.float32)
            if not np.isfinite(layer).all():raise PixInsightError('Star layer contains nonfinite samples')
            stars[sl]=layer
            residual=no_stars+layer.astype(np.float64)-original
            maximum=max(maximum,float(np.max(np.abs(residual))));sq+=float(np.sum(residual**2));count+=residual.size
        header=a[0].header.copy()
    stars.flush();path=work/'additive_stars.fit'
    header.add_history('AstroFlow additive star layer = preserved source - native StarXTerminator starless')
    fits.writeto(path,stars,header,overwrite=False,checksum=True,output_verify='fix')
    stats=image_statistics(path,allow_constant=True)
    if maximum>1e-6:raise PixInsightError('Additive star reconstruction exceeds1e-6 normalized units')
    return path,{'equation':'source = starless + additive_stars','max_abs_residual':maximum,'rms_residual':math.sqrt(sq/count),
                 'sample_count':count,'full_image_verified':True,'negative_star_pixels_retained':stats['negative_count'],
                 'star_layer_statistics':stats,'star_layer_sha256':sha256_file(path),'unscreen':False}

# Separate rendered-code family. The scientific HDR input_states above remain
# nonlinear only: unknown scientific state must never enter run_pixinsight.
_RENDERED_RGBWS = {
    'channels':[[.222491,.648431,.330856],[.716888,.321152,.597871],[.060621,.155886,.066044]],
    'gamma':2.2,'sRGBGamma':True,'applyGlobalRGBWS':False,
    'description':'PixInsight standard sRGB D50-adapted working space; owned view only',
}


def _rendered_script(source,output,work,parameters):
    """Exact proposed native body; generated but not yet native-verified."""
    # Reuse only the native writer/body, never manufacture nonlinear state for a
    # call to the public scientific entry. HDR properties do not depend on state.
    script=_script(source,output,work,'HDRMultiscaleTransform',parameters,'unknown',None)
    context=[
        'result.processing_family="rendered_rgb";result.scientific_signal_linearity="unknown";',
        'result.applied_operation_class="nonlinear_tone_mapping";',
        'var W=new RGBWorkingSpace;',
        'if(typeof W.channels==="undefined"||typeof W.gamma==="undefined"||typeof W.sRGBGamma==="undefined"||typeof W.applyGlobalRGBWS==="undefined")throw new Error("Installed RGBWorkingSpace properties are unavailable");',
        'W.channels='+json.dumps(_RENDERED_RGBWS['channels'])+';',
        'W.gamma=2.2;W.sRGBGamma=true;W.applyGlobalRGBWS=false;',
        'result.rgbWorkingSpaceSource=W.toSource();',
        'result.rgbWorkingSpace={channels:W.channels,gamma:W.gamma,sRGBGamma:W.sRGBGamma,applyGlobalRGBWS:W.applyGlobalRGBWS};',
        'result.rgbWorkingSpaceExecuteOn=W.executeOn(w.mainView);if(result.rgbWorkingSpaceExecuteOn!==true)throw new Error("Per-view RGBWorkingSpace failed");',
    ]
    needle='var P=new HDRMultiscaleTransform;'
    if script.count(needle)!=1:raise PixInsightError('Rendered native script body has an unexpected constructor layout')
    return script.replace(needle,'\n'.join(context)+'\n'+needle)


def _validate_rendered_context(native):
    if (native.get('processing_family')!='rendered_rgb' or native.get('scientific_signal_linearity')!='unknown'
            or native.get('applied_operation_class')!='nonlinear_tone_mapping'
            or native.get('rgbWorkingSpaceExecuteOn') is not True):
        raise PixInsightError('Rendered native receipt does not prove its separate family/per-view working space')
    ws=native.get('rgbWorkingSpace',{})
    if (ws.get('applyGlobalRGBWS') is not False or ws.get('sRGBGamma') is not True
            or type(ws.get('gamma')) not in (int,float) or abs(ws['gamma']-2.2)>1e-5):
        raise PixInsightError('Rendered native working-space parameters differ from the declared encoding context')
    try:channels=np.asarray(ws['channels'],dtype=np.float64)
    except (KeyError,TypeError,ValueError) as exc:raise PixInsightError('Native RGB working-space channel table is unavailable') from exc
    if channels.shape!=(3,3) or not np.isfinite(channels).all() or not np.allclose(channels,_RENDERED_RGBWS['channels'],rtol=0,atol=1e-6):
        raise PixInsightError('Native RGB working-space channel table differs from the explicit sRGB context')
    if not isinstance(native.get('rgbWorkingSpaceSource'),str) or not native['rgbWorkingSpaceSource'].strip():
        raise PixInsightError('Native RGB working-space toSource evidence is missing')


def run_rendered_hdr(input_path,output_path,work_dir,*,input_state,import_receipt_path,
                     import_receipt_sha256,parameters=None,run_command=None,timeout=3600,
                     cancel_event=None,on_wait=None):
    """HDR experiment on verified rendered RGB codes, never scientific nonlinear.

    The trusted caller binds import_receipt_sha256 to its canonical run. This
    entry does not promote arbitrary JSON to scientific processing state. The
    original TIFF, encoded baseline and separate profile/XMP are preserved.
    Availability stays feature-gated by the root until actual native verification.
    """
    try:
        from .rendered_inputs import validate_import_receipt, STATE, QUALIFICATIONS, CODE_SCALE
    except ImportError:
        from rendered_inputs import validate_import_receipt, STATE, QUALIFICATIONS, CODE_SCALE
    if not isinstance(input_state,dict) or any(input_state.get(k)!=v for k,v in STATE.items()) or input_state.get('processing_family')!='rendered_rgb':
        raise ValueError('Rendered HDR requires rendered_rgb / rendered / unknown scientific linearity / RGB input')
    params=normalize_parameters('HDRMultiscaleTransform',parameters)
    source=Path(input_path).resolve(strict=True);output=_safe_output(output_path);work=Path(work_dir).resolve()
    if work==ARCHIVE or ARCHIVE in work.parents:raise ValueError('Work directory cannot be in original archive')
    if work.exists():raise FileExistsError('A fresh native work directory is required')
    if source==output:raise ValueError('Source and output must differ')
    work.mkdir(parents=True);output.parent.mkdir(parents=True,exist_ok=True)
    receipt=dict(schema_version=2,policy='rendered-rgb-hdr-v1',process='HDRMultiscaleTransform',parameters=params,
                 input=str(source),input_state=dict(input_state),output=str(output),start=utc_now(),status='running',
                 processing_family='rendered_rgb',scientific_signal_linearity='unknown',
                 applied_operation_class='nonlinear_tone_mapping',qualifications=list(QUALIFICATIONS),
                 import_receipt_path=str(Path(import_receipt_path).resolve()),import_receipt_sha256=import_receipt_sha256,
                 scope='Encoded rendered RGB tone-compression experiment; no scientific linearity/color-calibration claim')
    runner_exception=False
    try:
        with heavy_stage(cancel_event=cancel_event,on_wait=on_wait,label='PixInsight rendered RGB HDR experiment'):
            imported=validate_import_receipt(source,import_receipt_path,import_receipt_sha256)
            require_disk(source.stat().st_size*3,path=work,reserve_bytes=6*1024**3)
            source_sha=sha256_file(source);before=image_statistics(source)
            if before['bitpix']!=-32 or len(before['shape'])!=3 or before['shape'][0]!=3:
                raise PixInsightError('Rendered baseline must be three-channel F32 FITS')
            with fits.open(source,memmap=False) as f:
                h=f[0].header
                if h.get('BSCALE',1)!=1 or h.get('BZERO',0)!=0 or h.get('AF_FAM')!='rendered_rgb' or h.get('AF_LIN')!='unknown':
                    raise PixInsightError('Rendered baseline FITS state/scaling is incompatible with its import receipt')
            if before['minimum']<0 or before['maximum']>1:raise PixInsightError('Encoded rendered codes must remain normalized [0,1]; no implicit rescale')
            receipt.update(source_sha256=source_sha,before=before,profile=imported['profile'],xmp=imported.get('xmp'),code_scale=dict(CODE_SCALE))
            script=work/'rendered-hdr.js';script.write_text(_rendered_script(source,output,work,params))
            args=[PI,'--new','--automation-mode','--no-startup-scripts','--no-startup-check-updates','--no-startup-gui-messages','--no-splash','--run='+str(script),'--force-exit']
            receipt.update(argv=[str(a) for a in args],script_sha256=sha256_file(script),native_log=str(work/'console.log'))
            try:runner_result=(run_command or _default_command)(args,work,work/'stdout.log',timeout=timeout)
            except BaseException:
                runner_exception=True;raise
            if isinstance(runner_result,dict):receipt['runner']=runner_result
            native_path=work/'native-receipt.json'
            if not native_path.is_file():raise PixInsightError('Rendered HDR native completion receipt is missing')
            native=json.loads(native_path.read_text());receipt['native']=native
            if native.get('ok') is not True or native.get('executeOn') is not True:
                raise PixInsightError('Rendered HDR: '+str(native.get('error','native executeOn failed')))
            _validate_rendered_context(native)
            if not output.is_file():raise PixInsightError('Rendered HDR produced no output')
            after=image_statistics(output);diff=difference_statistics(source,output)
            if after['bitpix']!=-32 or after['shape']!=before['shape']:raise PixInsightError('Rendered HDR must retain RGB F32 geometry')
            if after['minimum']<0 or after['maximum']>1:raise PixInsightError('Native rendered HDR output leaves the supported encoded [0,1] range')
            if not diff['changed_samples']:raise PixInsightError('Rendered HDR was pixel-identical; actual tone-compression effect is unverified')
            if sha256_file(source)!=source_sha:raise PixInsightError('Rendered baseline changed during native processing')
            validate_import_receipt(source,import_receipt_path,import_receipt_sha256)
            state=dict(STATE,processing_family='rendered_rgb')
            artifact=dict(path=str(output),role='rendered_hdr',state=state,processing_family='rendered_rgb',
                          applied_operation_class='nonlinear_tone_mapping',profile=imported['profile'],xmp=imported.get('xmp'),
                          code_scale=dict(CODE_SCALE),qualifications=list(QUALIFICATIONS))
            receipt.update(status='validated',end=utc_now(),after=after,difference=diff,output_sha256=sha256_file(output),
                           output_state=state,artifacts=[artifact],effect='Native tone-compression pixel effect verified; quality and original history remain separately unverified')
            atomic_json(work/'receipt.json',receipt,immutable=True)
            return dict(output=output,artifacts=[artifact],receipt=receipt)
    except BaseException as exc:
        receipt.update(status='failed',end=utc_now(),error=str(exc),exception_type=type(exc).__name__)
        atomic_json(work/'failure-receipt.json',receipt,immutable=True)
        if runner_exception or isinstance(exc,(ResourceCancelled,KeyboardInterrupt,SystemExit)):raise
        raise PixInsightError(str(exc),receipt) from exc
