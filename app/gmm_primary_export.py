"""Explicit-primary native GMM export; old Siril exporter untouched.

Root integrates/runs under the ordinary Job. No import-time IO or native work.
Input metadata is server-built, never browser source paths or claimed masks.
"""
from contextlib import contextmanager, ExitStack
from pathlib import Path
from copy import deepcopy
import math
import re
import time
import numpy as np
from astropy.io import fits
from provenance import atomic_json, utc_now
from resources import require_disk
from siril_overlap import _seal, _same
from siril_compressed_overlap import _encoding
from masked_siril_overlap import _sources, _mask
from compressed_merge_export import _request, _rectangle

POLICY = 'native-gmm-primary-f32-independent-union-no-hole-fill-export-v1'
BANDS = ('L', 'R', 'G', 'B')
QUALIFICATIONS = [
    'QUALITY REVIEW COPY: NOT_ACCEPTED; inherited geometry/calibration/filter-response limits remain.',
    'Native GMM instrumental gauge is unverified, including different per-band input range exponents; no guessed output inverse is applied.',
    'Crop intersects the per-band unions of the two independent panel domains and conservatively excludes every native zero; no holes are filled.',
    'Independent masks describe the supplied-master available-array/projection domain, not raw exposure or exact native blend/interpolation-kernel support.',
    'A real native zero is excluded conservatively, not diagnosed as missing exposure. Native composition masks are not independent scientific support.',
    'Integer crop/copy only; no new interpolation, clamp, scaling, DBE, SPCC, stretch, luminance fusion or physical color acceptance.',
    'No celestial WCS, effective exposure, sensor, absolute sky or physical passband claim is synthesized.',
]


def _inputs(bands, canvas, domain_rows, grid_sha256, margin, fraction):
    if type(bands) is not dict or set(bands) != set(BANDS):
        raise ValueError('Exactly four canonical native GMM band outputs required')
    if type(grid_sha256) is not str or not re.fullmatch('[0-9a-f]{64}', grid_sha256):
        raise ValueError('Exact common-grid identity required')
    plain = {}
    for band, row in bands.items():
        if type(row) is not dict or set(row) != {'path','sha256','mapping','image_hdu_index'}:
            raise ValueError('Explicit native path/seal/mapping/HDU required')
        if type(row['image_hdu_index']) is not int or row['image_hdu_index'] != 0:
            raise ValueError('This entry accepts explicit primary HDU0 only')
        plain[band] = {key:deepcopy(row[key]) for key in ('path','sha256','mapping')}
    clean = _request(plain, canvas, margin, fraction)
    # The current pair renderer produces one complete canonical canvas. Do not
    # invent support for truncated native outputs or new placement conventions.
    if any(row['mapping']['shape'] != list(canvas) or
           row['mapping']['array_origin_xy'] != [0,0] for row in clean.values()):
        raise ValueError('Native GMM profile requires full common canvas at exact origin0,0')
    keys = {p+'_'+b for p in ('panel1','panel2') for b in BANDS}
    if type(domain_rows) is not dict or set(domain_rows) != keys:
        raise ValueError('Current eight canonical SCI/domain rows required')
    pairs = {b:_sources([domain_rows[p+'_'+b] for p in ('panel1','panel2')]) for b in BANDS}
    if any(pair[0]['mask_path'] == pair[1]['mask_path'] for pair in pairs.values()):
        raise ValueError('Two independent panel-domain paths required per band')
    return clean, pairs


@contextmanager
def _readonly():
    stack = ExitStack(); first = None
    try:
        yield stack
    except BaseException as exc:
        first = exc
        raise
    finally:
        try: stack.close()
        except BaseException as exc:
            if first is None: raise
            first.add_note('Readonly export source close also failed: '+str(exc))


def _source_crop(hdu, crop, y0, y1):
    x,y,w,h = crop
    a = np.asarray(hdu.section[y+y0:y+y1,x:x+w],dtype=np.float32)
    if a.shape != (y1-y0,w) or not np.isfinite(a).all():
        raise ValueError('GMM crop source shape/finite state changed')
    return a


def _write_export(path, channels, hdus, crop, check):
    # Same row/channel order and q0 encode/readback algebra as old exporter.
    # Only source profile, history, units and range policy differ explicitly.
    x,y,w,h = crop
    data = np.empty((h,w) if len(channels)==1 else (len(channels),h,w),dtype=np.float32)
    for c,band in enumerate(channels):
        out = data if len(channels)==1 else data[c]
        for row in range(0,h,128):
            check();end=min(row+128,h)
            out[row:end] = _source_crop(hdus[band],crop,row,end)
    header = fits.Header({'ROWORDER':'TOP-DOWN','AF_LIN':True,'AFQUAL':'NOT_ACCEPTED',
                          'AFGAUGE':'UNVERIFIED','BUNIT':'GMM native units'})
    header.add_history('Exact integer common crop of native GMM outputs; native instrumental gauge unverified.')
    header.add_history('Independent band-domain union intersection plus conservative native nonzero crop; no hole fill.')
    header.add_history('No source WCS/exposure/response claims copied; no scale inverse, clamp or interpolation.')
    shape = list(data.shape);check()
    comp = fits.CompImageHDU(data=data,header=header,compression_type='GZIP_2',quantize_level=0,
        quantize_method=-1,tile_shape=(1,w) if len(channels)==1 else (1,1,w))
    fits.HDUList([fits.PrimaryHDU(),comp]).writeto(path,overwrite=False,checksum=True)
    del comp,data,out
    check();profile = _encoding(path);stats=[]
    with _readonly() as stack:
        output=stack.enter_context(fits.open(path,mode='readonly',memmap=False,lazy_load_hdus=True))
        if len(output)!=2 or not isinstance(output[1],fits.CompImageHDU) or list(output[1].shape)!=shape:
            raise ValueError('Serialized q0 GMM export shape/profile differs')
        for c,band in enumerate(channels):
            s=dict(channel=band,sample_count=0,bit_mismatches=0,nonfinite_count=0,
                   zero_count=0,one_count=0,negative_count=0,over_one_count=0,minimum=math.inf,maximum=-math.inf)
            for row in range(0,h,128):
                check();end=min(row+128,h)
                key=(slice(row,end),slice(None)) if len(channels)==1 else (c,slice(row,end),slice(None))
                a=np.asarray(output[1].section[key],dtype=np.float32)
                b=_source_crop(hdus[band],crop,row,end)
                if a.shape!=b.shape or not np.isfinite(a).all() or not np.array_equal(a.view(np.uint32),b.view(np.uint32)):
                    raise RuntimeError('Serialized GMM export differs from actual source F32 crop: '+band)
                s['sample_count']+=a.size
                for key,test in [('zero_count',a==0),('one_count',a==1),('negative_count',a<0),('over_one_count',a>1)]:
                    s[key]+=int(np.count_nonzero(test))
                s['minimum']=min(s['minimum'],float(a.min()));s['maximum']=max(s['maximum'],float(a.max()))
            stats.append(s)
    return dict(path=str(path),image_hdu_index=1,shape=shape,channels=list(channels),encoding=profile,
        unit='GMM native units',photometric_gauge='unverified',statistics=stats,processing_stage='composed',
        signal_linearity='linear',geometry_accepted=False,accepted_mosaic=False,AFQUAL='NOT_ACCEPTED',
        scientific_scope='Exact crop/copy/serialization; native gauge and inherited quality limits remain')


def export_primary_gmm_merges(job,bands,canvas_shape,output_dir,*,domain_rows,grid_sha256,
                              margin=16,minimum_retained_fraction=.5):
    """Fresh private export only; caller owns Job admission/publication/lifecycle.

    bands exact per-band {path,sha256,mapping,image_hdu_index:0}; domain_rows is
    CURRENT eight five-field canonical rows, not a client mask declaration.
    Only the actual native outputs/masks are consumed and audited here. Original
    SCI identities in domain_rows remain the caller's already-audited lineage.
    """
    bands,pairs=_inputs(bands,canvas_shape,domain_rows,grid_sha256,margin,minimum_retained_fraction)
    owned=Path(job.dir).resolve(strict=True);work=Path(output_dir).resolve()
    if work==owned or not work.is_relative_to(owned):raise ValueError('Fresh owned export child required')
    expected={}
    def add(path,seal):
        p=str(Path(path).resolve(strict=True))
        if p in expected and expected[p]!=seal:raise ValueError('Conflicting export source seal')
        if work==Path(p) or work in Path(p).parents:raise ValueError('Export would contain immutable source')
        expected[p]=seal
        return p
    paths={b:add(row['path'],row['sha256']) for b,row in bands.items()}
    if len(set(paths.values()))!=4:raise ValueError('Four distinct native outputs required')
    masks={b:[add(r['mask_path'],r['mask_sha256']) for r in pairs[b]] for b in BANDS}
    if set(paths.values()) & {p for pair in masks.values() for p in pair}:
        raise ValueError('Native SCI cannot alias domain masks')
    work.mkdir(parents=True,exist_ok=False);receipt=work/'own-crop-receipt.json'
    inherited=[str(q) for q in getattr(job,'quality_warnings',[]) if str(q).strip()]
    record=dict(policy=POLICY,status='preparing',started=utc_now(),canvas_shape=list(canvas_shape),
        grid_sha256=grid_sha256,sources=bands,input_image_hdu_index=0,domain_rows=deepcopy(domain_rows),
        margin=margin,minimum_retained_fraction=float(minimum_retained_fraction),outputs={},support={},
        accepted_mosaic=False,photometric_gauge='unverified',qualifications=list(dict.fromkeys(QUALIFICATIONS+inherited)),
        source_identity_scope='Whole SHA and device/inode/size/mtime before/after; not snapshot isolation')
    first=None;tracked={};started=time.monotonic()
    try:
        require_disk(math.prod(canvas_shape)*4*4+256*1024**2,path=work,reserve_bytes=6*1024**3)
        for path,digest in expected.items():
            tracked[path]=_seal(path,job.check_cancel)
            if tracked[path]['sha256']!=digest:raise RuntimeError('GMM export source/domain seal changed: '+path)
        with _readonly() as stack:
            hdus={};common=np.ones(tuple(canvas_shape),dtype=bool)
            for band in BANDS:
                f=stack.enter_context(fits.open(paths[band],mode='readonly',memmap=False,lazy_load_hdus=True))
                hdu=f[0];header=hdu.header
                if (len(f)!=1 or not isinstance(hdu,fits.PrimaryHDU) or list(hdu.shape)!=list(canvas_shape)
                    or header.get('BITPIX')!=-32 or header.get('NAXIS')!=2
                    or type(header.get('BSCALE',1)) is bool or type(header.get('BZERO',0)) is bool
                    or header.get('BSCALE',1)!=1 or header.get('BZERO',0)!=0
                    or header.get('ROWORDER')!='TOP-DOWN'):
                    raise ValueError('Explicit unscaled primary mono F32 TOP-DOWN GMM profile required')
                if 'AF_LIN' in header and header['AF_LIN'] is not True:
                    raise ValueError('Known nonlinear source cannot be exported as linear')
                declared=str(header.get('FILTER') or '').strip().upper()
                aliases={'L':{'L','LUM','LUMINANCE'},'R':{'R','RED'},'G':{'G','GREEN'},'B':{'B','BLUE'}}
                if declared and declared not in aliases[band]:raise ValueError('Known GMM FILTER conflicts with canonical band')
                hdus[band]=hdu
                domain=[_mask(stack.enter_context(fits.open(p,mode='readonly',memmap=True)),list(canvas_shape)) for p in masks[band]]
                s=dict(sample_count=0,zero_count=0,negative_count=0,over_one_count=0,
                    independent_union_count=0,eligible_pixels=0,minimum=math.inf,maximum=-math.inf)
                for y in range(0,canvas_shape[0],128):
                    job.check_cancel();end=min(y+128,canvas_shape[0])
                    a=np.asarray(hdu.section[y:end,:])
                    if a.shape!=(end-y,canvas_shape[1]) or a.dtype.kind!='f' or a.dtype.itemsize!=4 or not np.isfinite(a).all():
                        raise ValueError('Whole native output must be finite F32 on the exact common canvas')
                    blocks=[np.asarray(m.section[y:end,:]) for m in domain]
                    if any(b.shape!=a.shape or not np.isin(b,[0,255]).all() for b in blocks):
                        raise ValueError('Independent source domains contain invalid values/shape')
                    union=(blocks[0]==255)|(blocks[1]==255)
                    valid=union&(a!=0)
                    common[y:end,:]&=valid
                    s['sample_count']+=a.size;s['independent_union_count']+=int(np.count_nonzero(union))
                    s['eligible_pixels']+=int(np.count_nonzero(valid))
                    for key,test in [('zero_count',a==0),('negative_count',a<0),('over_one_count',a>1)]:s[key]+=int(np.count_nonzero(test))
                    s['minimum']=min(s['minimum'],float(a.min()));s['maximum']=max(s['maximum'],float(a.max()))
                record['support'][band]=s
            crop=_rectangle(common,margin,float(minimum_retained_fraction),job.check_cancel);x,y,w,h=crop
            record.update(array_crop=crop,native_crop=[x,canvas_shape[0]-y-h,w,h],
                retained_fraction=w*h/math.prod(canvas_shape),full_resolution_common_valid=True,
                crop_policy='intersection over bands of (panel1_domain OR panel2_domain) AND native!=0; no fill_holes',
                coordinate_semantics='top-origin zero-based array rectangle; native_crop bottom-origin',
                own_crop_scope='Independent source-union bound plus conservative native-zero exclusion, not a native kernel certificate')
            del common
            for name,channels in [('RGB',('R','G','B')),('L',('L',))]:
                job.check_cancel();path=work/(name+'_gmm_linear_review.fit.fz')
                record.setdefault('planned_outputs',{})[name]=str(path)
                out=_write_export(path,channels,hdus,crop,job.check_cancel)
                out.update(qualifications=list(record['qualifications']),source_sha256={b:bands[b]['sha256'] for b in channels},
                    source_array_crops={b:list(crop) for b in channels})
                out['serialization_seal']=_seal(path,job.check_cancel);out['sha256']=out['serialization_seal']['sha256']
                out['own_crop']=dict(array_crop=crop,canvas_shape=list(canvas_shape),margin=margin,
                    output_sha256=out['sha256'],domain=record['own_crop_scope'])
                record['outputs'][name]=out
            record['status']='completed_with_qualifications'
    except BaseException as exc:
        first=exc;record.update(status='failed',error=str(exc),error_type=type(exc).__name__)
    finally:
        record['source_after']=[]
        for path,before in tracked.items():
            try:
                after=_seal(path,lambda:None);unchanged=_same(before,after)
                record['source_after'].append(dict(path=path,after=after,unchanged=unchanged))
                if not unchanged:raise RuntimeError('GMM export source/domain changed: '+path)
            except BaseException as exc:
                record.setdefault('source_after_errors',[]).append(dict(path=path,error=str(exc)))
                if first is None:first=exc
                else:first.add_note('Secondary export source-after error: '+str(exc))
        if first is None:
            try:job.check_cancel()
            except BaseException as exc:first=exc
        if first is not None:record.update(status='failed',error=str(first),error_type=type(first).__name__,error_notes=list(getattr(first,'__notes__',[])))
        record.update(finished=utc_now(),elapsed_seconds=time.monotonic()-started)
        try:atomic_json(receipt,record,immutable=True)
        except BaseException as exc:
            if first is None:first=exc
            else:first.add_note('Own-crop receipt retention also failed: '+str(exc))
    if first is not None:raise first
    return dict(RGB=record['outputs']['RGB'],L=record['outputs']['L'],array_crop=record['array_crop'],
        native_crop=record['native_crop'],source_sha256={b:bands[b]['sha256'] for b in BANDS},
        own_crop_receipt=str(receipt),own_crop_receipt_sha256=_seal(receipt,job.check_cancel)['sha256'],
        qualifications=record['qualifications'],accepted_mosaic=False)
