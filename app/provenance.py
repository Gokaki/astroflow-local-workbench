"""Streaming full-image integrity and content identities; sampled previews separate."""
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import os
import uuid
import numpy as np
from astropy.io import fits


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path):
    p=Path(path)
    before=p.stat()
    digest=hashlib.sha256()
    with p.open('rb') as stream:
        for block in iter(lambda:stream.read(4*1024*1024),b''):
            digest.update(block)
    after=p.stat()
    if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):
        raise RuntimeError('File changed while hashing: '+str(p))
    return digest.hexdigest()


def atomic_json(path,value,*,immutable=False):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    if immutable and path.exists():raise FileExistsError('Receipt already exists: '+str(path))
    encoded=json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False).encode('utf-8')
    temp=path.with_name('.'+path.name+'.'+uuid.uuid4().hex+'.pending')
    with temp.open('xb') as stream:
        stream.write(encoded);stream.flush();os.fsync(stream.fileno())
    # A failed replace leaves the pending evidence, never invokes deletion.
    os.replace(temp,path)


def _shape(header):
    ndim=int(header.get('NAXIS',0))
    if ndim not in (2,3):raise ValueError('Expected a two-dimensional or RGB scientific image')
    shape=tuple(int(header['NAXIS'+str(i)]) for i in range(ndim,0,-1))
    if min(shape)<=0 or (ndim==3 and shape[0] not in (1,3)):
        raise ValueError('Unsupported image geometry')
    return shape


def select_image_hdu(hdus,index=0):
    """Explicit image index; never interpret a binary table as scientific pixels."""
    if type(index) is not int or index<0 or index>=len(hdus):
        raise ValueError('An in-bounds integer image HDU index is required')
    hdu=hdus[index]
    if not isinstance(hdu,(fits.PrimaryHDU,fits.ImageHDU,fits.CompImageHDU)) or hdu.header.get('NAXIS',0)==0:
        raise ValueError('The selected HDU is not a nonempty scientific image')
    _shape(hdu.header)
    return hdu


def preview_source_stamp(path):
    s=Path(path).stat()
    # A delayed clone-related ctime update is not a content mutation.
    return (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns)


def image_statistics(path,*,allow_constant=False,rows=128,image_hdu=0,preview_capture=None):
    """Exact full finite/range/mean/variance; bounded sampling only for median."""
    if preview_capture is not None and (type(preview_capture) is not dict or preview_capture):
        raise ValueError('Preview capture must be a fresh empty private dictionary')
    count=0;mean=0.;m2=0.;minimum=float('inf');maximum=-float('inf');negative=zero=nonfinite=0
    samples=[]
    preview=None;preview_rows=0
    stamp=preview_source_stamp(path) if preview_capture is not None else None
    with fits.open(path,mode='readonly',memmap=False,lazy_load_hdus=True) as hdus:
        hdu=select_image_hdu(hdus,image_hdu);hdr=hdu.header;shape=_shape(hdr)
        height,width=shape[-2:]
        stride=max(1,int(np.ceil(np.sqrt(np.prod(shape)/250000))))
        # This is independent of the coarser F32 median grid below.
        if preview_capture is not None and hdr.get('BITPIX')==-32 and hdr.get('BSCALE',1)==1 and hdr.get('BZERO',0)==0:
            preview_stride=max(1,int(np.ceil(max(height,width)/1400)))
            preview_shape=shape[:-2]+((height+preview_stride-1)//preview_stride,(width+preview_stride-1)//preview_stride)
            try:preview=np.empty(preview_shape,dtype=np.float64)
            except MemoryError:preview=None  # Optional allocation only; full scientific checks still run.
        for y in range(0,height,rows):
            key=(slice(y,min(y+rows,height)),slice(None)) if len(shape)==2 else (slice(None),slice(y,min(y+rows,height)),slice(None))
            block=np.asarray(hdu.section[key])
            finite=np.isfinite(block)
            nonfinite+=int(block.size-np.count_nonzero(finite))
            vals=block[finite].astype(np.float64,copy=False)
            if vals.size:
                n=vals.size;bm=float(np.mean(vals));b2=float(np.sum((vals-bm)**2,dtype=np.float64))
                delta=bm-mean;total=count+n
                m2+=b2+delta*delta*count*n/total;mean+=delta*n/total;count=total
                minimum=min(minimum,float(vals.min()));maximum=max(maximum,float(vals.max()))
                negative+=int(np.count_nonzero(vals<0));zero+=int(np.count_nonzero(vals==0))
                # y-aware sampling is explicit; it never replaces finite checks.
                offset=(-y)%stride
                part=block[offset::stride,::stride] if block.ndim==2 else block[:,offset::stride,::stride]
                samples.append(np.asarray(part[np.isfinite(part)],dtype=np.float32).ravel())
            if preview is not None:
                first=(-y)%preview_stride
                if first<block.shape[-2]:
                    selected=block[...,first::preview_stride,::preview_stride]
                    nrows=selected.shape[-2]
                    preview[...,preview_rows:preview_rows+nrows,:]=selected
                    preview_rows+=nrows
        if nonfinite:raise ValueError('Scientific image contains '+str(nonfinite)+' nonfinite samples: '+str(path))
        if not count or (minimum==maximum and not allow_constant):raise ValueError('Scientific image is empty or constant: '+str(path))
        sample=np.concatenate(samples) if samples else np.array([],dtype=np.float32)
        result={'shape':list(shape),'bitpix':int(hdr.get('BITPIX',0)),
                'dtype':'float32' if hdr.get('BITPIX')==-32 else 'FITS BITPIX '+str(hdr.get('BITPIX')),
                'minimum':minimum,'maximum':maximum,'mean':mean,'sigma':float(np.sqrt(m2/count)),
                'finite_count':count,'nonfinite_count':nonfinite,'negative_count':negative,'zero_count':zero,
                'finite_validation':'full image, row streamed','median':float(np.median(sample)) if sample.size else None,
                'median_method':'regular grid sample','sample_count':int(sample.size),'sample_stride':stride}
        if preview is not None:
            if preview_rows!=preview.shape[-2]:raise RuntimeError('Fresh preview sample row coverage differs')
            if preview_source_stamp(path)!=stamp:raise RuntimeError('Image changed during fresh statistics preview capture')
            preview_capture.update(policy='fresh-full-statistics-preview-grid-v1',path=str(Path(path).resolve()),
                image_hdu=image_hdu,shape=list(shape),sample_stride=preview_stride,header=hdr.copy(),
                sample=preview,source_stamp=stamp)
        return result


def difference_statistics(before,after,rows=128,*,image_hdus=(0,0)):
    count=0;maximum=0.;sum_abs=0.;sum_sq=0.;changed=0
    if type(image_hdus) not in (tuple,list) or len(image_hdus)!=2:
        raise ValueError('Explicit before/after image HDU indices required')
    with fits.open(before,memmap=False) as aa,fits.open(after,memmap=False) as bb:
        ah,bh=select_image_hdu(aa,image_hdus[0]),select_image_hdu(bb,image_hdus[1])
        shape=_shape(ah.header)
        if shape!=_shape(bh.header):raise ValueError('Output geometry differs from input')
        for y in range(0,shape[-2],rows):
            key=(slice(y,y+rows),slice(None)) if len(shape)==2 else (slice(None),slice(y,y+rows),slice(None))
            a=np.asarray(ah.section[key],dtype=np.float64)
            b=np.asarray(bh.section[key],dtype=np.float64)
            if not np.isfinite(a).all() or not np.isfinite(b).all():raise ValueError('Difference input has nonfinite samples')
            d=b-a;ad=np.abs(d);count+=d.size;changed+=int(np.count_nonzero(d))
            maximum=max(maximum,float(ad.max()));sum_abs+=float(ad.sum());sum_sq+=float(np.sum(d*d))
    return {'sample_count':count,'max_abs_difference':maximum,'mean_abs_difference':sum_abs/count,
            'rms_difference':float(np.sqrt(sum_sq/count)),'changed_samples':changed,'coverage':'full image, row streamed'}
