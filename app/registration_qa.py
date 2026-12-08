"""Independent full-resolution stellar screening of already registered FITS.

This does not register or modify images. It uses no Siril fit star list, and
does not subtract a fitted transform from the acceptance residuals. Candidate
search covers full fields in bounded tiles; all centroids use native pixels.
"""
from workbench_config import configured_path
from pathlib import Path
import math
import time
import numpy as np
from astropy.io import fits
from scipy.ndimage import gaussian_filter, maximum_filter
from scipy.optimize import least_squares
from scipy.spatial import cKDTree
try:
    from .resources import heavy_stage, ResourceCancelled
    from .provenance import sha256_file, atomic_json, utc_now
except ImportError:
    from resources import heavy_stage, ResourceCancelled
    from provenance import sha256_file, atomic_json, utc_now

ARCHIVE=configured_path('ARCHIVE', 'inputs').resolve()


def _cancel(event):
    if event is not None and event.is_set():
        raise ResourceCancelled('Registration quality check cancelled')


def _shape(hdr):
    ndim=int(hdr.get('NAXIS',0))
    if ndim not in (2,3):raise ValueError('Registration QA needs 2D mono or RGB FITS')
    if ndim==3 and int(hdr.get('NAXIS3',0))!=3:raise ValueError('Unsupported image planes')
    if ndim==2 and hdr.get('BAYERPAT'):raise ValueError('CFA requires registered extracted channels or debayered RGB')
    h,w=int(hdr.get('NAXIS2',0)),int(hdr.get('NAXIS1',0))
    if min(h,w)<32:raise ValueError('Registration QA image is too small')
    return h,w,ndim


def _mono_section(hdu, y0,y1,x0,x1, ndim):
    key=(slice(y0,y1),slice(x0,x1))
    a=np.asarray(hdu.section[key if ndim==2 else (slice(None),)+key],dtype=np.float32)
    if ndim==3:a=np.mean(a,axis=0,dtype=np.float32)
    return a


def _centroid(hdu, x,y, shape):
    """Robust native-pixel elliptical Gaussian plus local planar background."""
    h,w,ndim=shape;r=8
    if x<r or y<r or x>=w-r or y>=h-r:return None
    a=_mono_section(hdu,y-r,y+r+1,x-r,x+r+1,ndim).astype(np.float64)
    if not np.isfinite(a).all():return None
    yy,xx=np.mgrid[-r:r+1,-r:r+1]
    ring=(xx*xx+yy*yy)>=36
    sky=float(np.median(a[ring]))
    noise=max(float(np.median(np.abs(a[ring]-sky)))*1.4826,np.finfo(float).eps)
    amp=float(a.max()-sky)
    if amp/noise<10:return None
    # Reject obvious flat-topped plateaus, not arbitrary absolute FITS values.
    if np.count_nonzero(np.abs(a-a.max())<=max(abs(a.max())*1e-7,1e-14))>3:return None
    p0=[amp,0.,0.,1.8,1.8,sky,0.,0.]
    lo=[0.,-2.5,-2.5,.6,.6,-np.inf,-np.inf,-np.inf]
    hi=[amp*5,2.5,2.5,5.5,5.5,np.inf,np.inf,np.inf]
    def residual(p):
        aa,cx,cy,sx,sy,b,bx,by=p
        model=aa*np.exp(-.5*((xx-cx)**2/sx**2+(yy-cy)**2/sy**2))+b+bx*xx+by*yy
        return (model-a).ravel()/noise
    fit=least_squares(residual,p0,bounds=(lo,hi),loss='soft_l1',f_scale=2.,max_nfev=60)
    if not fit.success:return None
    aa,cx,cy,sx,sy,b,bx,by=fit.x
    snr=float(aa/noise);ellipticity=max(sx,sy)/min(sx,sy)
    rms=float(np.sqrt(np.mean(residual(fit.x)**2))*noise)
    if snr<10 or ellipticity>2.2 or rms/aa>.3:return None
    # Close pairs/cosmic rays generally fail width/residual/ellipticity screens.
    if min(sx,sy)<=.61 or max(sx,sy)>=5.4:return None
    fwhm=float(2.354820045*math.sqrt(sx*sy))
    return {'x':float(x+cx),'y':float(y+cy),'fwhm':fwhm,'snr':snr,
            'ellipticity':float(ellipticity),'relative_fit_rms':rms/float(aa),
            'centroid_precision_proxy_px':fwhm/(2.354820045*snr)}


def detect_stars(path, *, tile_size=512, per_cell=30, cancel_event=None):
    """Full-field tiled candidate search, at most480 distributed native fits."""
    candidates=[];nonfinite=0;scanned=0
    with fits.open(path,memmap=True,lazy_load_hdus=True) as hdus:
        hdu=hdus[0];shape=_shape(hdu.header);h,w,ndim=shape;halo=16
        for y0 in range(0,h,tile_size):
            for x0 in range(0,w,tile_size):
                _cancel(cancel_event)
                y1=min(h,y0+tile_size);x1=min(w,x0+tile_size)
                ay=max(0,y0-halo);ax=max(0,x0-halo)
                b=_mono_section(hdu,ay,min(h,y1+halo),ax,min(w,x1+halo),ndim)
                core=b[y0-ay:y1-ay,x0-ax:x1-ax]
                finite=np.isfinite(core);nonfinite+=int(core.size-np.count_nonzero(finite));scanned+=core.size
                finite_b=np.isfinite(b)
                if not finite_b.any():continue
                if not finite_b.all():b=np.where(finite_b,b,np.median(b[finite_b]))
                feature=gaussian_filter(b,1.)-gaussian_filter(b,4.)
                f=feature[y0-ay:y1-ay,x0-ax:x1-ax]
                center=float(np.median(f));sigma=float(np.median(np.abs(f-center)))*1.4826
                threshold=center+max(6*sigma,np.finfo(np.float32).eps*max(float(np.max(np.abs(b))),1e-15))
                peaks=(feature==maximum_filter(feature,size=7))&(feature>threshold)
                py,px=np.nonzero(peaks[y0-ay:y1-ay,x0-ax:x1-ax]&finite)
                if len(py):
                    order=np.argsort(f[py,px])[-max(60,per_cell*2):]
                    candidates.extend((float(f[py[k],px[k]]),int(px[k]+x0),int(py[k]+y0)) for k in order)
        # A global brightness ranking alone could concentrate in a cluster.
        # Select independently in4x4 spatial cells before centroid fitting.
        bins={};selected=[]
        for score,x,y in sorted(candidates,reverse=True):
            cell=(min(3,x*4//w),min(3,y*4//h))
            if bins.get(cell,0)>=per_cell:continue
            if any(abs(x-xx)<8 and abs(y-yy)<8 for _,xx,yy in selected):continue
            bins[cell]=bins.get(cell,0)+1;selected.append((score,x,y))
        stars=[]
        for _,x,y in selected:
            _cancel(cancel_event)
            s=_centroid(hdu,x,y,shape)
            if s is not None:stars.append(s)
    return {'stars':stars,'width':w,'height':h,'nonfinite_search_pixels':nonfinite,
            'full_field_search_pixels':scanned,'candidate_count':len(candidates),
            'selected_candidates':len(selected),'method':'native-resolution DoG candidates; robust local Gaussian+plane centers',
            'sampling':'full-field512px tiles with halo; at most30 candidates per4x4 cell'}


def _mutual_pairs(a,b,radius):
    if not len(a) or not len(b):return np.empty((0,2),dtype=int),np.empty(0)
    da,ia=cKDTree(b).query(a,k=1,distance_upper_bound=radius)
    db,ib=cKDTree(a).query(b,k=1,distance_upper_bound=radius)
    ii=np.flatnonzero(np.isfinite(da));jj=ia[ii]
    keep=ib[jj]==ii
    return np.column_stack([ii[keep],jj[keep]]),da[ii[keep]]


def compare_star_lists(reference,target,width,height, *, min_stars=20,
                       median_limit=.5,p95_limit=1.,match_radius=3.):
    """Already-registered coordinates; no transform fitted away for the gate."""
    a=np.array([[s['x'],s['y']] for s in reference],dtype=float).reshape(-1,2)
    b=np.array([[s['x'],s['y']] for s in target],dtype=float).reshape(-1,2)
    pairs,dist=_mutual_pairs(a,b,match_radius)
    alternatives={}
    for name,transformed in [('mirror_x',b*np.array([-1,1])+np.array([width-1,0])),
                             ('mirror_y',b*np.array([1,-1])+np.array([0,height-1])),
                             ('rotate180',np.array([width-1,height-1])-b)]:
        pp,dd=_mutual_pairs(a,transformed,match_radius)
        alternatives[name]={'matched_stars':int(len(pp)),'median_px':float(np.median(dd)) if len(dd) else None}
    mismatch=[name for name,v in alternatives.items() if v['matched_stars']>=max(min_stars,len(pairs)*1.5+5)]
    report={'status':'qualified','acceptable':False,'matched_stars':int(len(pairs)),
            'reference_stars':len(a),'target_stars':len(b),'median_px':None,'p95_px':None,
            'limits':{'min_stars':min_stars,'median_px':median_limit,'p95_px':p95_limit,'match_radius_px':match_radius,
                      'minimum_occupied_4x4_cells':8,'minimum_quadrants':4,'minimum_xy_span_fraction':.6,
                      'minimum_mutual_match_fraction_of_smaller_list':.5},
            'parity_hypotheses':alternatives,'warnings':[],
            'science_scope':'Engineering screen of independently detected stars; not astrometric accuracy or target containment proof',
            'star_selection_independence':'Does not read native fit stars; some may overlap them, no held-out claim'}
    if mismatch:
        report.update(status='failed',reason='Reflection/180-degree mismatch has substantially more stellar matches',likely_mismatch=mismatch)
        return report
    if not len(pairs):
        report.update(reason='No mutual stars within the requested registered-grid search radius')
        return report
    coords=a[pairs[:,0]];delta=b[pairs[:,1]]-coords
    cells=set((min(3,int(x*4/width)),min(3,int(y*4/height))) for x,y in coords)
    quadrants=set((int(x>=width/2),int(y>=height/2)) for x,y in coords)
    span=(np.ptp(coords,axis=0)/np.array([width,height])).tolist()
    median=float(np.median(dist));p95=float(np.percentile(dist,95))
    report.update(median_px=median,p95_px=p95,max_px=float(dist.max()),
                  occupied_4x4_cells=len(cells),quadrants=len(quadrants),xy_span_fraction=span,
                  mutual_match_fraction=len(pairs)/max(1,min(len(a),len(b))),
                  median_dx_px=float(np.median(delta[:,0])),median_dy_px=float(np.median(delta[:,1])),
                  matches=[{'reference_index':int(i),'target_index':int(j),'dx':float(d[0]),'dy':float(d[1]),'distance':float(dd)} for (i,j),d,dd in zip(pairs,delta,dist)])
    if median>median_limit or p95>p95_limit:
        report.update(status='failed',reason='Native-resolution star offsets exceed the engineering screening limits')
    elif len(pairs)<min_stars or len(cells)<8 or len(quadrants)<4 or min(span)<.6 or report['mutual_match_fraction']<.5:
        report.update(reason='Too few independently detected matches or insufficient full-field distribution')
    else:
        report.update(status='passed',acceptable=True,reason='Distributed native-resolution stellar offsets satisfy the engineering screen')
    for label,stars,indices in [('reference',reference,pairs[:,0]),('target',target,pairs[:,1])]:
        fwhm=[stars[k].get('fwhm') for k in indices if stars[k].get('fwhm') is not None]
        snr=[stars[k].get('snr') for k in indices if stars[k].get('snr') is not None]
        report[label+'_median_fwhm_px']=float(np.median(fwhm)) if fwhm else None
        report[label+'_median_peak_snr']=float(np.median(snr)) if snr else None
        if fwhm and np.median(fwhm)<1.5:
            report['warnings'].append(label+' stars are undersampled; centroid interpretation requires review')
            if report['status']=='passed':report.update(status='qualified',acceptable=False,reason='Undersampled PSFs limit native-pixel centroid reliability')
    return report


def verify_registration(reference_path,target_path,work_dir, *, min_stars=20,
                        median_limit=.5,p95_limit=1.,match_radius=3.,cancel_event=None):
    """Return a persistent independent QA receipt; only passed is acceptable.

    Qualified/failed outputs are useful retained diagnostics, not exceptions.
    Invalid inputs, source mutations and cancellation raise after a failure
    receipt. Destination must be new; originals and registered pixels unchanged.
    """
    for x in [median_limit,p95_limit,match_radius]:
        if type(x) not in (int,float) or not math.isfinite(x) or x<=0:raise ValueError('QA limits must be positive finite numeric pixels')
    if type(min_stars) is not int or min_stars<3 or not median_limit<=p95_limit<=match_radius:raise ValueError('Invalid QA screening limits')
    ref=Path(reference_path).resolve(strict=True);target=Path(target_path).resolve(strict=True);work=Path(work_dir).resolve()
    if work==ARCHIVE or ARCHIVE in work.parents:raise ValueError('Registration QA cannot write into the original astronomy archive')
    work.mkdir(parents=True,exist_ok=False)
    receipt={'status':'running','reference':str(ref),'target':str(target),'start':utc_now()}
    started=time.monotonic()
    try:
        with heavy_stage(cancel_event=cancel_event,label='Independent distributed star registration QA'):
            receipt['source_sha256_before']={str(p):sha256_file(p) for p in [ref,target]}
            r=detect_stars(ref,cancel_event=cancel_event);t=detect_stars(target,cancel_event=cancel_event)
            if (r['width'],r['height'])!=(t['width'],t['height']):raise ValueError('Registered image geometries differ')
            report=compare_star_lists(r['stars'],t['stars'],r['width'],r['height'],min_stars=min_stars,
                                      median_limit=median_limit,p95_limit=p95_limit,match_radius=match_radius)
            if r['nonfinite_search_pixels'] or t['nonfinite_search_pixels']:
                report.update(status='failed',acceptable=False,reason='Image contains nonfinite coverage pixels')
            receipt.update(report,reference_detection=r,target_detection=t)
            receipt['source_sha256_after']={str(p):sha256_file(p) for p in [ref,target]}
            if receipt['source_sha256_after']!=receipt['source_sha256_before']:raise RuntimeError('Source image changed during registration QA')
        receipt.update(end=utc_now(),elapsed_seconds=time.monotonic()-started)
        atomic_json(work/'registration-qa.json',receipt,immutable=True)
        return receipt
    except BaseException as e:
        receipt.update(status='cancelled' if isinstance(e,ResourceCancelled) else 'error',acceptable=False,error=str(e),end=utc_now())
        atomic_json(work/'registration-qa-error.json',receipt,immutable=True)
        raise
