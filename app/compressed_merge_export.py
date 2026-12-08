"""Pure preparation of owned compressed merge export; caller runs explicitly.

No import IO/native launch. Four caller-sealed GZIP2 q0 mono merges are placed
on the original array canvas, cropped by the existing inferred-support rule,
then exported directly to compressed F32 RGB/L without channel disk twins.
"""
from contextlib import ExitStack
from pathlib import Path
import math
import time
import numpy as np
from scipy.ndimage import binary_fill_holes
from astropy.io import fits
from provenance import atomic_json, utc_now
from siril_overlap import _seal, _same
from siril_compressed_overlap import _encoding, _image_hdu

POLICY = 'compressed-native-merges-inferred-common-crop-export-v1'
BANDS = ('L', 'R', 'G', 'B')
QUALIFICATIONS = [
    'QUALITY REVIEW COPY: NOT_ACCEPTED; previous registration/outer-field failures remain, not a final accepted mosaic.',
    'Common support is finite AND hole-filled nonzero native padding; true zeros and holes are not an independent exposure/kernel mask.',
    'Integer placement and crop/copy only; no additional SCI interpolation, DBE, photometric calibration or luminance fusion.',
    'Inputs inherit native Siril overlap addscale normalization and Float32 [0,1] output clamping; compression does not recover clipped values.',
    'No celestial WCS, effective exposure, source-count, sensor or response claim is synthesized for these exports.',
    'Upstream external-master calibration, filter-response assumptions and registration qualifications remain; no recalibration or physical color certification is performed.',
]


def _request(bands, canvas_shape, margin, fraction):
    if type(bands) is not dict or set(bands) != set(BANDS):
        raise ValueError('Exactly L/R/G/B source records required')
    if type(canvas_shape) not in (list, tuple) or len(canvas_shape) != 2 or any(type(n) is not int or n < 32 for n in canvas_shape) or math.prod(canvas_shape) > 250_000_000:
        raise ValueError('Bounded original [height,width] canvas required')
    if type(margin) is not int or not 0 <= margin <= 4096:
        raise ValueError('Margin integer0..4096 required')
    if type(fraction) not in (int, float) or not math.isfinite(fraction) or not 0 < fraction <= 1:
        raise ValueError('Retained fraction must be finite and in (0,1]')
    rows = {}
    import re
    for band in BANDS:
        row=bands[band]
        if type(row) is not dict or set(row) != {'path','sha256','mapping'}:
            raise ValueError('Exact band path/sha256/mapping required')
        if type(row['path']) is not str or not Path(row['path']).is_absolute() or '\0' in row['path']:
            raise ValueError('Absolute compressed band path required')
        if type(row['sha256']) is not str or not re.fullmatch('[0-9a-f]{64}',row['sha256']):
            raise ValueError('Exact expected whole-file SHA256 required')
        m=row['mapping']
        if type(m) is not dict or not {'shape','array_origin_xy','canvas_shape'} <= set(m):
            raise ValueError('Native actual shape/origin/canvas mapping required')
        if list(m['canvas_shape']) != list(canvas_shape):
            raise ValueError('Merge mapping belongs to another original canvas')
        if type(m['shape']) not in (list,tuple) or len(m['shape'])!=2 or any(type(n) is not int or n<32 for n in m['shape']) or math.prod(m['shape'])>250_000_000:
            raise ValueError('Bounded native merge shape required')
        if type(m['array_origin_xy']) not in (list,tuple) or len(m['array_origin_xy'])!=2 or any(type(n) is not int for n in m['array_origin_xy']):
            raise ValueError('Exact native integer array placement required')
        rows[band]={'path':row['path'],'sha256':row['sha256'],
                    'mapping':{'shape':list(m['shape']),'array_origin_xy':list(m['array_origin_xy']),'canvas_shape':list(canvas_shape)}}
    if len({r['path'] for r in rows.values()})!=4:
        raise ValueError('Four distinct band files required')
    return rows


def _placed_support(hdu, mapping, canvas, cancel):
    """Same common_crop finite/filled outline rule after exact integer placement."""
    H,W=canvas;h,w=mapping['shape'];ox,oy=mapping['array_origin_xy']
    finite=np.zeros((H,W),dtype=bool);nonzero=np.zeros((H,W),dtype=bool)
    x0=max(0,-ox);x1=min(w,W-ox)
    if x0>=x1 or max(0,-oy)>=min(h,H-oy):raise ValueError('Band has no original-canvas intersection')
    outside_count=0;source_nonfinite=0;minimum=math.inf;maximum=-math.inf
    for y in range(0,h,128):
        cancel();a=np.asarray(hdu.section[y:min(y+128,h),:]);n=a.shape[0]
        if a.dtype.kind!='f' or a.dtype.itemsize!=4:raise ValueError('Source samples are not F32')
        good=np.isfinite(a);source_nonfinite+=int(np.count_nonzero(~good))
        if good.any():
            minimum=min(minimum,float(a[good].min()));maximum=max(maximum,float(a[good].max()))
        lo=max(0,-oy-y);hi=min(n,H-oy-y)
        # Native maximize may add one exterior row/column: discard ONLY zero padding.
        outside=[a] if lo>=hi else [a[:lo,:],a[hi:,:],a[lo:hi,:x0],a[lo:hi,x1:]]
        for part in outside:
            if part.size and (not np.isfinite(part).all() or np.any(part!=0)):
                raise ValueError('Nonzero/nonfinite SCI outside original canvas; cannot discard it')
            outside_count+=part.size
        if lo<hi:
            cut=a[lo:hi,x0:x1];fy=oy+y+lo;fx=ox+x0
            finite[fy:fy+cut.shape[0],fx:fx+cut.shape[1]]=np.isfinite(cut)
            nonzero[fy:fy+cut.shape[0],fx:fx+cut.shape[1]]=cut!=0
    if minimum<0 or maximum>1:raise ValueError('Merge outside inherited native [0,1] family; no rescale')
    valid=finite & binary_fill_holes(nonzero)
    return valid,dict(finite_count=h*w-source_nonfinite,nonfinite_count=source_nonfinite,
                       minimum=minimum if math.isfinite(minimum) else None,maximum=maximum if math.isfinite(maximum) else None,discarded_outside_canvas_zero_padding=outside_count,
                       inferred_valid_canvas_pixels=int(np.count_nonzero(valid)))


def _rectangle(mask, margin, fraction, cancel):
    """Existing engine.common_crop histogram rectangle math, array return."""
    h,w=mask.shape
    if mask.all() and margin==0:return [0,0,w,h]
    step=8 if min(mask.shape)>1024 else 2
    hh,ww=h//step,w//step
    if not hh or not ww:raise ValueError('Image too small for valid common crop')
    grid=mask[:hh*step,:ww*step].reshape(hh,step,ww,step).all(axis=(1,3))
    heights=np.zeros(ww,dtype=int);best=(0,0,0,0,0)
    for y,row in enumerate(grid):
        cancel();heights=np.where(row,heights+1,0);stack=[]
        for x in range(ww+1):
            value=int(heights[x]) if x<ww else 0;start=x
            while stack and stack[-1][1]>value:
                sx,sh=stack.pop();area=sh*(x-sx)
                if area>best[0]:best=(area,sx,y-sh+1,x-sx,sh)
                start=sx
            if not stack or stack[-1][1]<value:stack.append((start,value))
    _,x,y,cw,ch=best
    ax,ay,cw,ch=x*step+margin,y*step+margin,cw*step-2*margin,ch*step-2*margin
    if min(cw,ch)<16 or cw*ch<fraction*h*w:
        raise ValueError('Common field fails minimum retained area or crop dimensions')
    if not mask[ay:ay+ch,ax:ax+cw].all():raise ValueError('Full-resolution crop contains invalid common coverage')
    return [int(ax),int(ay),int(cw),int(ch)]


def _source_crop(hdu, mapping, crop, y0, y1):
    x,y,w,h=crop;ox,oy=mapping['array_origin_xy'];sh,sw=mapping['shape']
    sx,sy=x-ox,y-oy
    if sx<0 or sy<0 or sx+w>sw or sy+h>sh:raise ValueError('Canonical crop lies outside source array bounds')
    a=np.asarray(hdu.section[sy+y0:sy+y1,sx:sx+w],dtype=np.float32)
    if a.shape!=(y1-y0,w) or not np.isfinite(a).all():raise ValueError('Crop source changed geometry/finite state')
    if np.any(a<0) or np.any(a>1):raise ValueError('Crop outside inherited native range')
    return a


def _write_export(path, channels, hdus, bands, crop, unit, cancel):
    x,y,w,h=crop
    data=np.empty((h,w) if len(channels)==1 else (len(channels),h,w),dtype=np.float32)
    for c,band in enumerate(channels):
        out=data if len(channels)==1 else data[c]
        for row in range(0,h,128):
            cancel();end=min(row+128,h);out[row:end]=_source_crop(hdus[band],bands[band]['mapping'],crop,row,end)
    header=fits.Header({'ROWORDER':'TOP-DOWN','AF_LIN':True,'AFQUAL':'NOT_ACCEPTED'})
    if unit is not None:header['BUNIT']=unit
    header['HISTORY']='Quality review copy; exact integer common crop of native Siril overlap merges.'
    header['HISTORY']='No WCS/exposure/response claims copied; inferred nonzero support, not independent kernel coverage.'
    shape=list(data.shape);cancel()
    comp=fits.CompImageHDU(data=data,header=header,compression_type='GZIP_2',quantize_level=0,
                           quantize_method=-1,tile_shape=(1,w) if len(channels)==1 else (1,1,w))
    fits.HDUList([fits.PrimaryHDU(),comp]).writeto(path,overwrite=False,checksum=True)
    del comp,data,out
    cancel();profile=_encoding(path);stats=[]
    with fits.open(path,mode='readonly',memmap=False,lazy_load_hdus=True) as output:
        if len(output)!=2 or not isinstance(output[1],fits.CompImageHDU) or list(output[1].shape)!=shape:
            raise ValueError('Serialized export shape/profile differs')
        actual=output[1]
        for c,band in enumerate(channels):
            s=dict(channel=band,sample_count=0,bit_mismatches=0,nonfinite_count=0,zero_count=0,one_count=0,minimum=math.inf,maximum=-math.inf)
            for row in range(0,h,128):
                cancel();end=min(row+128,h)
                key=(slice(row,end),slice(None)) if len(channels)==1 else (c,slice(row,end),slice(None))
                a=np.asarray(actual.section[key],dtype=np.float32)
                b=_source_crop(hdus[band],bands[band]['mapping'],crop,row,end)
                if a.shape!=b.shape or not np.isfinite(a).all():raise RuntimeError('Serialized export invalid samples/shape')
                mismatches=int(np.count_nonzero(a.view(np.uint32)!=b.view(np.uint32)))
                if mismatches:raise RuntimeError('Export serialization differs from actual source crop bits: '+band)
                s['sample_count']+=a.size;s['zero_count']+=int(np.count_nonzero(a==0));s['one_count']+=int(np.count_nonzero(a==1))
                s['minimum']=min(s['minimum'],float(a.min()));s['maximum']=max(s['maximum'],float(a.max()))
            stats.append(s)
    return dict(path=str(path),image_hdu_index=1,shape=shape,channels=list(channels),encoding=profile,
                unit=unit,statistics=stats,processing_stage='composed',signal_linearity='linear',
                geometry_accepted=False,accepted_mosaic=False,AFQUAL='NOT_ACCEPTED',
                scientific_scope='Exact crop/copy and serialization only; inherited native normalization/clamp/geometry limitations')


def export_compressed_merges(job,bands,canvas_shape,output_dir,margin=16,minimum_retained_fraction=.5):
    bands=_request(bands,canvas_shape,margin,minimum_retained_fraction)
    work=Path(output_dir).resolve();owned=Path(job.dir).resolve(strict=True)
    if work==owned or not work.is_relative_to(owned):raise ValueError('Fresh output child of this job required')
    paths={band:Path(row['path']).resolve(strict=True) for band,row in bands.items()}
    if len(set(paths.values()))!=4 or any(work==p or work in p.parents for p in paths.values()):
        raise ValueError('Distinct immutable sources must be outside output namespace')
    work.mkdir(parents=True,exist_ok=False);receipt=work/'own-crop-receipt.json';failure=None;tracked={};started=time.monotonic()
    inherited=[str(q) for q in getattr(job,'quality_warnings',[]) if str(q).strip()]
    record=dict(policy=POLICY,status='preparing',started=utc_now(),canvas_shape=list(canvas_shape),sources=bands,
                margin=margin,minimum_retained_fraction=float(minimum_retained_fraction),outputs={},
                accepted_mosaic=False,qualifications=list(dict.fromkeys(QUALIFICATIONS+inherited)),
                source_identity_scope='Expected whole-file SHA before/after with structural stability around hashes; not snapshot isolation')
    try:
        with ExitStack() as stack:
            hdus={};common=None;units={};record['input_encoding']={};record['support']={}
            for band in BANDS:
                seal=_seal(paths[band],job.check_cancel);tracked[band]=seal
                if seal['sha256']!=bands[band]['sha256']:raise RuntimeError('Expected merge source SHA mismatch: '+band)
                profile=_encoding(paths[band]);record['input_encoding'][band]=profile
                file=stack.enter_context(fits.open(paths[band],mode='readonly',memmap=False,lazy_load_hdus=True))
                index,hdu=_image_hdu(file)
                if index!=1 or list(hdu.shape)!=bands[band]['mapping']['shape']:
                    raise ValueError('Actual HDU1 shape differs from native mapping: '+band)
                hdus[band]=hdu;units[band]=str(hdu.header.get('BUNIT') or '').strip() or None
                declared=str(hdu.header.get('FILTER') or '').strip()
                if declared and declared.casefold()!=band.casefold():raise ValueError('Known FILTER conflicts with canonical band '+band)
                valid,stats=_placed_support(hdu,bands[band]['mapping'],canvas_shape,job.check_cancel);record['support'][band]=stats
                if not valid.any():raise ValueError('Empty finite inferred support: '+band)
                common=valid if common is None else common&valid
            if len({units[b] for b in ('R','G','B')})!=1:raise ValueError('RGB documentary units differ or known/unknown mix')
            crop=_rectangle(common,margin,float(minimum_retained_fraction),job.check_cancel);x,y,w,h=crop
            record.update(array_crop=crop,native_crop=[x,canvas_shape[0]-y-h,w,h],
                          retained_fraction=w*h/math.prod(canvas_shape),full_resolution_common_valid=True,
                          crop_policy='same engine.common_crop finite & binary_fill_holes(nonzero), conservative histogram rectangle+margin',
                          coordinate_semantics='array top-origin [x,y,width,height] on original canonical canvas; native_crop bottom-origin',
                          units=units)
            del common,valid
            for name,channels in [('RGB',('R','G','B')),('L',('L',))]:
                job.check_cancel();path=work/(name+'_linear_review.fit.fz');record.setdefault('planned_outputs',{})[name]=str(path)
                out=_write_export(path,channels,hdus,bands,crop,units['R'] if name=='RGB' else units['L'],job.check_cancel)
                out['qualifications']=list(record['qualifications'])
                out['source_sha256']={band:bands[band]['sha256'] for band in channels}
                out['source_array_crops']={band:[x-bands[band]['mapping']['array_origin_xy'][0],y-bands[band]['mapping']['array_origin_xy'][1],w,h] for band in channels}
                out['serialization_seal']=_seal(path,job.check_cancel);out['sha256']=out['serialization_seal']['sha256']
                out['own_crop']={'array_crop':crop,'canvas_shape':list(canvas_shape),'margin':margin,
                                 'output_sha256':out['sha256'],'domain':'inferred finite hole-filled nonzero padding, not independent exposure/kernel mask'}
                record['outputs'][name]=out
            record['status']='completed_with_qualifications'
    except BaseException as exc:
        failure=exc;record.update(status='failed',error=str(exc),error_type=type(exc).__name__)
    finally:
        record['source_after']=[]
        for band,before in tracked.items():
            try:
                after=_seal(before['path'],lambda:None);unchanged=_same(before,after)
                record['source_after'].append(dict(band=band,after=after,unchanged=unchanged))
                if not unchanged:raise RuntimeError('Merge source changed: '+band)
            except BaseException as exc:
                record.setdefault('source_after_errors',[]).append(dict(band=band,error=str(exc)))
                if failure is None:failure=exc;record.update(status='failed',error=str(exc),error_type=type(exc).__name__)
        if failure is None:
            try:job.check_cancel()
            except BaseException as exc:failure=exc;record.update(status='failed',error=str(exc),error_type=type(exc).__name__)
        record.update(finished=utc_now(),elapsed_seconds=time.monotonic()-started)
        try:atomic_json(receipt,record,immutable=True)
        except BaseException as exc:
            if failure is None:failure=exc
            else:failure.add_note('Own-crop receipt retention failed: '+str(exc))
    if failure is not None:raise failure
    return dict(RGB=record['outputs']['RGB'],L=record['outputs']['L'],array_crop=record['array_crop'],
                native_crop=record['native_crop'],source_sha256={b:bands[b]['sha256'] for b in BANDS},
                own_crop_receipt=str(receipt),own_crop_receipt_sha256=_seal(receipt,job.check_cancel)['sha256'],
                qualifications=record['qualifications'],accepted_mosaic=False)
