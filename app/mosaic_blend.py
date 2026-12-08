"""Isolated two-panel candidate. Caller owns heavy/all7/source admission.

No import actions or native calls. Array offsets are in the already proved
common-grid NumPy row convention. This helper does no scientific resampling.
"""
from copy import deepcopy
from pathlib import Path
from contextlib import ExitStack
import hashlib,json,math,os,re,time
import numpy as np

POLICY='two-panel-mask-blend-v1'
class BlendError(ValueError):pass
class BlendReviewRequired(BlendError):pass

def _cancel(event):
    if event is not None and event.is_set():raise InterruptedError('Mosaic cancelled; retained partial files')

def _finite(v,name):
    if type(v) not in (int,float) or not math.isfinite(v):raise BlendError(name+' must be a finite scalar')
    return float(v)

def _integer(v,name,lo,hi):
    if type(v) is not int or not lo<=v<=hi:raise BlendError(name+' is outside its integer range')
    return v

def normalize_blend_request(request=None):
    r={} if request is None else deepcopy(request)
    if not isinstance(r,dict) or set(r)-{'feather_width','matching'}:raise BlendError('Unknown blend settings')
    f=_integer(r.get('feather_width',64),'feather_width',0,4096)
    m=r.get('matching',{})
    if not isinstance(m,dict) or set(m)-{'mode','gain','review','grid_size','patch_size','excluded_ids','excluded_rectangles'}:raise BlendError('Unknown matching settings')
    mode=m.get('mode','none')
    if not isinstance(mode,str) or mode not in {'none','overlap_offset','overlap_plane'}:raise BlendError('Unknown matching mode')
    gain=_finite(m.get('gain',1.),'manual gain')
    if gain<=0:raise BlendError('Manual gain must be positive')
    review=m.get('review',{})
    if not isinstance(review,dict) or set(review)-{'accepted','note'} or type(review.get('accepted',False)) is not bool or not isinstance(review.get('note',''),str) or len(review.get('note',''))>2000:raise BlendError('Typed explicit model review required')
    ids=m.get('excluded_ids',[]);rects=m.get('excluded_rectangles',[])
    if not isinstance(ids,list) or len(ids)>81 or any(not isinstance(i,str) or not re.fullmatch(r'r[0-8]c[0-8]',i) for i in ids) or len(set(ids))!=len(ids):raise BlendError('Invalid excluded sample IDs')
    if not isinstance(rects,list) or len(rects)>128:raise BlendError('Bounded excluded rectangles required')
    for rect in rects:
        if not isinstance(rect,dict) or set(rect)!={'x','y','width','height'}:raise BlendError('Exact rectangle fields required')
        for key in rect:_integer(rect[key],key,1 if key in {'width','height'} else 0,2**31-1)
    return {'feather_width':f,'matching':{'mode':mode,'gain':gain,'review':{'accepted':review.get('accepted',False),'note':review.get('note','')},'grid_size':_integer(m.get('grid_size',7),'grid_size',3,9),'patch_size':_integer(m.get('patch_size',32),'patch_size',8,128),'excluded_ids':ids,'excluded_rectangles':rects}}

def _q(a,q):return float(np.quantile(a,q))

def fit_relative_model(samples,overlap_bounds,request=None,cancel_event=None):
    """Pure internal samples, not a browser-supplied measurement authentication."""
    r=normalize_blend_request(request);mode=r['matching']['mode'];gain=r['matching']['gain']
    base={'mode':mode,'gain':gain,'reference_unchanged':True,'absolute_background_established':False,'standard_error':None,'p_value':None,'qualifications':['Relative panel matching is not absolute sky removal, photometric calibration or a physical gradient diagnosis.']}
    if mode=='none':return {**base,'status':'identity','coefficients':[0.,0.,0.],'coordinate_frame':None,'diagnostic':{}}
    def decline(reason):return {**base,'status':'declined','reason':reason,'coefficients':None,'coordinate_frame':None,'diagnostic':{}}
    if not isinstance(samples,list):raise BlendError('Actual sample list required')
    if any(not isinstance(s,dict) for s in samples):raise BlendError('Typed actual sample objects required')
    accepted=[s for s in samples if s.get('accepted') is True]
    n=len(accepted);required=12 if mode=='overlap_plane' else 4
    if n<required:return decline('Insufficient accepted overlap patches')
    if len({s['id'] for s in accepted})!=n:raise BlendError('Duplicate overlap patch IDs')
    x0,y0,w,h=overlap_bounds
    if w<2 or h<2:return decline('Two-dimensional overlap support required')
    xy=np.array([[_finite(s['x'],'sample x'),_finite(s['y'],'sample y')] for s in accepted],dtype=np.float64)
    d=np.array([_finite(s['difference'],'sample difference') for s in accepted],dtype=np.float64)
    uv=(xy-[x0,y0])/[w-1,h-1]
    if np.any(uv<0) or np.any(uv>1):raise BlendError('Sample outside declared overlap bounds')
    span=np.ptp(uv,axis=0);quadrants=(uv[:,0]>=.5).astype(int)+2*(uv[:,1]>=.5).astype(int)
    cells=np.minimum((uv*3).astype(int),2);occupied=len({tuple(c) for c in cells})
    if np.any(span < (.5 if mode=='overlap_plane' else .25)) or len(set(quadrants))<(4 if mode=='overlap_plane' else 3) or mode=='overlap_plane' and occupied<6:return decline('Overlap patch distribution is insufficient')
    X=np.column_stack([np.ones(n),uv-.5]);scale=float(np.max(np.abs(d)))
    if scale==0:return {**base,'status':'identity','coefficients':[0.,0.,0.],'coordinate_frame':{'overlap_bounds':list(overlap_bounds)},'diagnostic':{'exact_zero_difference':True,'sample_count':n}}
    z=d/scale
    def solve(keep):
        if mode=='overlap_offset':return np.array([float(np.median(z[keep])),0.,0.]),1.
        a=X[keep];rank=int(np.linalg.matrix_rank(a));condition=float(np.linalg.cond(a))
        if rank!=3 or not math.isfinite(condition) or condition>1e6:raise BlendError('Relative plane is rank deficient or ill conditioned')
        coeff,_,rank,_=np.linalg.lstsq(a,z[keep],rcond=1e-12)
        if rank!=3 or not np.isfinite(coeff).all():raise BlendError('Relative plane fit is nonfinite')
        return coeff,condition
    try:
        _cancel(cancel_event);allrows=np.ones(n,dtype=bool);coeff,condition=solve(allrows);pred=X@coeff
        residual=_q(np.abs(z-pred),.9);D=0.
        for i in range(n+4):
            _cancel(cancel_event);keep=np.ones(n,dtype=bool)
            if i<n:keep[i]=False
            else:keep=quadrants!=i-n
            if not keep.any():raise BlendError('Deletion leaves no fit support')
            alt,_=solve(keep);D=max(D,float(np.max(np.abs(X@alt-pred))))
        guard=64*n*np.finfo(float).eps*condition
        S=max(_q(np.abs(pred),.9),_q(pred,.95)-_q(pred,.05),guard)
        if residual>S/3 or D>S/4:return decline('Relative model residual/deletion instability exceeds the frozen engineering limits')
        real=coeff*scale;values=[residual*scale,D*scale,S*scale,guard*scale,*real]
        if not np.isfinite(values).all():return decline('Derived relative-model values are not representable')
        return {**base,'status':'candidate','coefficients':[float(v) for v in real],
            'coordinate_frame':{'overlap_bounds':list(overlap_bounds),'equation':'C=c+a*((x-x0)/(width-1)-0.5)+b*((y-y0)/(height-1)-0.5)'},
            'diagnostic':{'sample_count':n,'condition':condition,'residual_q90':float(values[0]),'deletion_max_change':float(values[1]),'model_scale':float(values[2]),'engineering_resolution_guard':float(values[3]),'no_statistical_significance_claim':True,'support_span':span.tolist(),'occupied_cells':occupied,'extrapolation':'Application outside the reviewed overlap samples is a model assumption, not measured absolute sky.'}}
    except BlendError as exc:return decline(str(exc))

def _identity(path):
    p=Path(path);s=p.stat()
    return {'resolved':str(p.resolve()),'device':s.st_dev,'inode':s.st_ino,'bytes':s.st_size,'mtime_ns':s.st_mtime_ns}

def _seal(path,expected,event):
    if not isinstance(expected,str) or not re.fullmatch('[a-f0-9]{64}',expected):raise BlendError('Exact expected SHA256 required')
    before=_identity(path);digest=hashlib.sha256()
    with open(path,'rb') as f:
        while block:=f.read(4*1024**2):_cancel(event);digest.update(block)
    if before!=_identity(path) or digest.hexdigest()!=expected:raise BlendError('Blend input changed or seal mismatched')
    return before

def _json_new(path,value):
    with open(path,'x') as f:json.dump(value,f,sort_keys=True,allow_nan=False,indent=2);f.write('\n')

def _global(hdu,panel,y,n,width,mask=False):
    out=np.zeros((n,width),dtype=bool if mask else np.float32)
    x0,y0=panel['array_offset'];h,w=panel['_shape'];lo=max(y,y0);hi=min(y+n,y0+h)
    if lo<hi:
        a=np.asarray(hdu.section[lo-y0:hi-y0,:])
        if not mask and not np.isfinite(a).all():raise BlendError('Projected science contains nonfinite samples')
        out[lo-y:hi-y,x0:x0+w]=a!=0 if mask else a
    return out

def feather_weights(mask,width):
    """One whole local mask at a time; false border defines all four edges."""
    from scipy.ndimage import distance_transform_edt
    _integer(width,'feather_width',0,4096)
    a=np.asarray(mask)
    if a.ndim!=2 or np.any((a!=0)&(a!=1)):raise BlendError('Independent binary support mask required')
    if width==0:return a.astype(np.float32)
    distance=distance_transform_edt(np.pad(a.astype(bool),1,constant_values=False))[1:-1,1:-1]
    np.minimum(distance,width,out=distance);distance/=width
    return distance.astype(np.float32)

def _patch(hdu,panel,x,y,size,mask=False):
    out=np.zeros((size,size),dtype=bool if mask else np.float32)
    px,py=panel['array_offset'];h,w=panel['_shape']
    lx,rx=max(x,px),min(x+size,px+w);ly,ry=max(y,py),min(y+size,py+h)
    if lx<rx and ly<ry:
        data=np.asarray(hdu.section[ly-py:ry-py,lx-px:rx-px])
        if not mask and not np.isfinite(data).all():raise BlendError('Nonfinite projected patch')
        out[ly-y:ry-y,lx-x:rx-x]=data!=0 if mask else data
    return out

def _sample_pair(images,masks,panels,bounds,request,event):
    x,y,w,h=bounds;m=request['matching'];size=m['patch_size'];samples=[]
    if w<size or h<size:return samples
    for row in range(m['grid_size']):
        for col in range(m['grid_size']):
            _cancel(event);px=x+round(col*(w-size)/(m['grid_size']-1));py=y+round(row*(h-size)/(m['grid_size']-1));ident=f'r{row}c{col}'
            entry={'id':ident,'x':px+(size-1)/2,'y':py+(size-1)/2,'bounds':[px,py,size,size],'accepted':False}
            if ident in m['excluded_ids']:entry['reason']='User excluded sample'
            elif any(px<q['x']+q['width'] and px+size>q['x'] and py<q['y']+q['height'] and py+size>q['y'] for q in m['excluded_rectangles']):entry['reason']='Intersects user protected/excluded rectangle'
            else:
                domain=[_patch(h,p,px,py,size,True) for h,p in zip(masks,panels)]
                if not (domain[0]&domain[1]).all():entry['reason']='Patch is not fully covered by both independent support masks'
                else:
                    a,b=[_patch(h,p,px,py,size).astype(np.float64) for h,p in zip(images,panels)]
                    with np.errstate(over='ignore',invalid='ignore'):diff=a-m['gain']*b
                    if not np.isfinite(diff).all():raise BlendError('Nonfinite overlap difference')
                    entry.update(accepted=True,difference=float(np.median(diff)),reason='Actual aligned pointwise difference median; not sky classification')
            samples.append(entry)
    return samples

def blend_projected_pair(panels,grid,destination,work_dir,*,request=None,cancel_event=None,rows=128):
    from astropy.io import fits
    start=time.perf_counter();cpu=time.process_time();r=normalize_blend_request(request)
    _integer(rows,'rows',1,128)
    if not isinstance(panels,list) or len(panels)!=2:raise BlendError('Exactly reference and target required')
    H,W=grid['shape'];_integer(H,'grid height',1,2**31-1);_integer(W,'grid width',1,2**31-1)
    if grid.get('signal_linearity')!='linear':raise BlendError('This first mosaic route requires explicit linear panel state')
    if not isinstance(grid.get('sha256'),str) or not re.fullmatch('[a-f0-9]{64}',grid['sha256']):raise BlendError('Canonical common-grid identity required')
    if panels[0]['channel']!=panels[1]['channel']:raise BlendError('Two inputs must be the same physical channel')
    work=Path(work_dir);dest=Path(destination)
    if dest.exists() or work.exists():raise BlendError('Fresh work/output paths required; no overwrite')
    if dest.resolve().parent!=work.resolve():raise BlendError('Destination must be inside the fresh owned work directory')
    paths=[p[k] for p in panels for k in ['image_path','mask_path']]
    if dest.resolve() in [Path(p).resolve() for p in paths]:raise BlendError('Output aliases an input')
    work.mkdir(parents=True,exist_ok=False);result={'policy':POLICY,'request':r,'grid':deepcopy(grid),'panels':deepcopy(panels),'status':'running','qualifications':['Equal panel weights modified only by support-distance feathering; not inverse variance or exposure/SNR optimization.'],'source_preservation_scope':'Expected full input SHA before/after; structural identity stable around each hash, not snapshot isolation.'}
    try:
        seals={str(p[k]):_seal(p[k],p[k.replace('_path','_sha256')],cancel_event) for p in panels for k in ['image_path','mask_path']}
        with ExitStack() as stack:
            images=[];masks=[];weights=[];local=[]
            for index,p0 in enumerate(panels):
                p=deepcopy(p0);image=stack.enter_context(fits.open(p['image_path'],memmap=True,do_not_scale_image_data=True));mask=stack.enter_context(fits.open(p['mask_path'],memmap=True,do_not_scale_image_data=True));ih,mh=image[0].header,mask[0].header
                if ih.get('NAXIS')!=2 or ih.get('BITPIX')!=-32 or type(ih.get('BSCALE',1)) is bool or type(ih.get('BZERO',0)) is bool or ih.get('BSCALE',1)!=1 or ih.get('BZERO',0)!=0:raise BlendError('Unscaled mono F32 projected image required')
                shape=(ih['NAXIS2'],ih['NAXIS1']);x0,y0=p['array_offset']
                if any(type(z) is not int for z in [x0,y0]) or x0<0 or y0<0 or x0+shape[1]>W or y0+shape[0]>H:raise BlendError('Exact in-canvas integer array placement required')
                if mh.get('NAXIS')!=2 or mh.get('BITPIX')!=8 or type(mh.get('BSCALE',1)) is bool or type(mh.get('BZERO',0)) is bool or mh.get('BSCALE',1)!=1 or mh.get('BZERO',0)!=0 or (mh['NAXIS2'],mh['NAXIS1'])!=shape:raise BlendError('Independent same-shape unscaled UInt8 mask required')
                if p.get('grid_sha256')!=grid['sha256']:raise BlendError('Panel belongs to another common grid')
                if not p.get('source_crop_receipt') or not p.get('projection_receipt'):raise BlendError('Per-panel valid crop and projection evidence required')
                support_pixels=int(np.count_nonzero(mask[0].data))
                if support_pixels==0:raise BlendError('Each panel must have nonempty independent valid support')
                result.setdefault('panel_support_pixels',[]).append({'id':p['id'],'count':str(support_pixels)})
                _cancel(cancel_event);weight=feather_weights(mask[0].data,r['feather_width']);wp=work/f'weight_{index}.fit';fits.PrimaryHDU(weight).writeto(wp,overwrite=False);del weight
                wh=stack.enter_context(fits.open(wp,memmap=True));p['_shape']=shape
                images.append(image[0]);masks.append(mask[0]);weights.append(wh[0]);local.append(p)
            rows=min(rows,max(1,(64*1024**2)//max(1,W*80)))
            bounds=None;overlap_count=0
            for y in range(0,H,rows):
                _cancel(cancel_event);n=min(rows,H-y);a,b=[_global(h,p,y,n,W,True) for h,p in zip(masks,local)];yy,xx=np.nonzero(a&b)
                overlap_count+=len(xx)
                if len(xx):
                    v=[int(xx.min()),int(yy.min()+y),int(xx.max()),int(yy.max()+y)]
                    bounds=v if bounds is None else [min(bounds[0],v[0]),min(bounds[1],v[1]),max(bounds[2],v[2]),max(bounds[3],v[3])]
            overlap=[bounds[0],bounds[1],bounds[2]-bounds[0]+1,bounds[3]-bounds[1]+1] if bounds else [0,0,0,0]
            if overlap_count==0:
                result['qualifications'].append('No overlap: separate supported regions are retained without data-constrained relative scale/background matching; uncovered gaps remain invalid.')
            samples=_sample_pair(images,masks,local,overlap,r,cancel_event) if r['matching']['mode']!='none' and bounds else []
            model=fit_relative_model(samples,overlap,r,cancel_event);result.update(overlap_bounds=overlap,overlap_pixels=str(overlap_count),samples=samples,model=model)
            _json_new(work/'relative-model.json',model)
            if model['status']=='declined':raise BlendReviewRequired(model['reason'])
            if (r['matching']['mode']!='none' or r['matching']['gain']!=1) and not r['matching']['review']['accepted']:raise BlendReviewRequired('Review the source-bound relative model/gain before applying')
            if r['matching']['mode']!='none' or r['matching']['gain']!=1:result['qualifications'].append('Reference anchored; target relative correction/gain is explicitly reviewed, including extrapolation outside overlap. Absolute sky, physical color and PSF equality remain unproved.')
            header=fits.Header({'SIMPLE':True,'BITPIX':-32,'NAXIS':2,'NAXIS1':W,'NAXIS2':H})
            for key,value in grid.get('wcs_header',{}).items():
                if key in {'SIMPLE','BITPIX','NAXIS','NAXIS1','NAXIS2','BSCALE','BZERO'}:raise BlendError('Grid WCS payload must not override structural encoding')
                header[key]=value
            for k in ('BSCALE','BZERO'):header.remove(k,ignore_missing=True)
            header['AF_LIN']=True;header['HISTORY']='Mask-aware two-panel linear-stage blend; no permanent stretch, clipping or range normalization.'
            if grid.get('geometry_acceptance')=='not_accepted':
                header['AFQUAL']='NOT_ACCEPTED';header['HISTORY']='Inspection copy only: overlap geometry was not accepted.'
            if grid.get('unit'):header['BUNIT']=grid['unit']
            auxiliary_header=fits.Header({'SIMPLE':True,'BITPIX':8,'NAXIS':2,'NAXIS1':W,'NAXIS2':H})
            for key,value in grid.get('wcs_header',{}).items():auxiliary_header[key]=value
            science=fits.StreamingHDU(str(dest),header);coverage_path=work/'coverage.fit';coverage=fits.StreamingHDU(str(coverage_path),auxiliary_header.copy());union_path=work/'union.fit';union=fits.StreamingHDU(str(union_path),auxiliary_header.copy());counts={'union':0,'overlap':0,'uncovered':0,'negative':0,'zero':0,'over_one':0};minimum=maximum=None
            try:
                c,a,b=model['coefficients'];gain=r['matching']['gain'];identity=(gain==1 and c==0 and a==0 and b==0)
                for y in range(0,H,rows):
                    _cancel(cancel_event);n=min(rows,H-y);R,T=[_global(h,p,y,n,W) for h,p in zip(images,local)];vr,vt=[_global(h,p,y,n,W,True) for h,p in zip(masks,local)];wr,wt=[_global(h,p,y,n,W).astype(np.float64) for h,p in zip(weights,local)];cov=vr.astype(np.uint8)+vt.astype(np.uint8);both=vr&vt;valid=vr|vt;out=np.zeros((n,W),np.float32);out[vr&~vt]=R[vr&~vt]
                    if identity:target=T
                    else:
                        correction=c
                        if a!=0 or b!=0:
                            x0,y0,w,h=overlap;correction=c+a*((np.arange(W)[None,:]-x0)/(w-1)-.5)+b*((np.arange(y,y+n)[:,None]-y0)/(h-1)-.5)
                        with np.errstate(over='ignore',invalid='ignore'):target=gain*T.astype(np.float64)+correction
                    with np.errstate(over='ignore',invalid='ignore',divide='ignore'):
                        out[vt&~vr]=target[vt&~vr];den=wr[both]+wt[both]
                        if np.any(den<=0):raise BlendError('Valid overlap lacks positive feather weights')
                        out[both]=(wr[both]*R[both].astype(np.float64)+wt[both]*target[both].astype(np.float64))/den
                    if not np.isfinite(out[valid]).all():raise BlendError('Nonfinite/overflow result; no clipping or scaling fallback')
                    vals=out[valid]
                    if vals.size:
                        lo,hi=float(vals.min()),float(vals.max());minimum=lo if minimum is None else min(minimum,lo);maximum=hi if maximum is None else max(maximum,hi)
                    for key,value in [('union',valid),('overlap',both),('uncovered',~valid),('negative',valid&(out<0)),('zero',valid&(out==0)),('over_one',valid&(out>1))]:counts[key]+=int(np.count_nonzero(value))
                    science.write(out);coverage.write(cov);union.write(valid.astype(np.uint8))
                if counts['union']==0:raise BlendError('Final union must have nonempty valid support')
                if not all(hdu.writecomplete for hdu in (science,coverage,union)):raise BlendError('Incomplete streamed mosaic')
            finally:
                for hdu in (science,coverage,union):hdu.close()
        for p in panels:
            for k in ['image_path','mask_path']:
                now=_seal(p[k],p[k.replace('_path','_sha256')],cancel_event)
                if now!=seals[str(p[k])]:raise BlendError('Input identity changed across blending')
        _cancel(cancel_event);result.update(status='completed',counts={k:str(v) for k,v in counts.items()},minimum=minimum,maximum=maximum,rows_per_block=rows,wall_seconds=time.perf_counter()-start,python_cpu_seconds=time.process_time()-cpu)
        result['artifacts']={}
        for path in [dest,coverage_path,union_path,work/'weight_0.fit',work/'weight_1.fit']:
            digest=hashlib.sha256()
            with path.open('rb') as stream:
                while chunk:=stream.read(4*1024**2):_cancel(cancel_event);digest.update(chunk)
            result['artifacts'][path.name]={'path':str(path),'sha256':digest.hexdigest()}
        _json_new(work/'receipt.json',result);return result
    except BaseException as exc:
        result.update(status='failed',error={'type':type(exc).__name__,'message':str(exc)})
        _json_new(work/'failure-receipt.json',result);raise
