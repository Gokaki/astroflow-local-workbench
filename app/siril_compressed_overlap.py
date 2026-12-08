"""Owned XISF/FITS -> q0 GZIP2 bbox donors -> native Siril overlap stack.

Preparation only until caller executes. No standalone launcher or import IO.
Caller owns heavy/all7/native ownership, canonical inputs and disk admission.
"""
from contextlib import contextmanager
from pathlib import Path
import math
import re
import time
import json
import numpy as np
from astropy.io import fits
from provenance import atomic_json, utc_now
from siril_overlap import (QUALIFICATIONS, maximize_mapping, sequence_text,
                           _geometry_records, _quote, _seal, _same)

POLICY = 'siril144-compressed-bbox-overlap-addscale-feather-v1'


def _normalize_sources(value):
    if type(value) not in (list, tuple) or len(value) != 2:
        raise ValueError('Exactly two canonical source records required')
    rows = []
    for row in value:
        if type(row) is not dict or set(row) != {'path', 'sha256', 'kind'}:
            raise ValueError('Exact source path/sha256/kind required')
        if type(row['path']) is not str or not row['path'] or '\0' in row['path'] or not Path(row['path']).is_absolute():
            raise ValueError('Canonical absolute source path required')
        if type(row['kind']) is not str or row['kind'] not in {'fits', 'xisf'}:
            raise ValueError('Source kind must be fits or xisf')
        lower = row['path'].lower()
        if row['kind'] == 'xisf' and not lower.endswith('.xisf'):
            raise ValueError('XISF kind/path mismatch')
        if row['kind'] == 'fits' and not lower.endswith(('.fit', '.fits', '.fts', '.fit.fz', '.fits.fz', '.fts.fz')):
            raise ValueError('FITS kind/path mismatch')
        if type(row['sha256']) is not str or not re.fullmatch('[0-9a-f]{64}', row['sha256']):
            raise ValueError('Expected full source SHA256 required')
        rows.append(dict(row))
    return rows


def _header(hdu):
    h = hdu.header
    if (h.get('NAXIS') != 2 or h.get('BITPIX') != -32
            or type(h.get('BSCALE', 1)) is bool or type(h.get('BZERO', 0)) is bool
            or h.get('BSCALE', 1) != 1 or h.get('BZERO', 0) != 0):
        raise ValueError('Only unscaled mono F32 actual image HDU supported')
    shape = list(hdu.shape)
    if len(shape) != 2 or any(type(n) is not int or n < 32 for n in shape) or math.prod(shape) > 250_000_000:
        raise ValueError('Unsupported image dimensions')
    return shape


def _image_hdu(hdus):
    rows = [(index, hdu) for index, hdu in enumerate(hdus)
            if isinstance(hdu, (fits.PrimaryHDU, fits.ImageHDU, fits.CompImageHDU))
            and hdu.header.get('NAXIS', 0) > 0]
    if len(rows) != 1:
        raise ValueError('Exactly one nonempty actual image HDU required')
    index, hdu = rows[0]
    _header(hdu)
    return index, hdu


def _xisf_keyword(metadata, key):
    values = []
    for row in metadata['fits_keywords']:
        if row['name'] != key:
            continue
        text = str(row['value'] or '').strip()
        if text.startswith("'") and text.endswith("'"):
            text = text[1:-1].replace("''", "'").strip()
        if text:
            values.append(text)
    if len(set(values)) > 1:
        raise ValueError('Conflicting documentary XISF '+key)
    return values[0] if values else None


@contextmanager
def _reader(path, kind, job):
    if kind == 'xisf':
        from native_xisf import open_xisf_image
        with open_xisf_image(path, cancel_event=job.cancel_event) as image:
            if image.metadata['channels'] != 1 or image.array.ndim != 2:
                raise ValueError('Mono XISF source required')
            metadata = dict(shape=list(image.metadata['spatial_shape']), kind='xisf',
                            unit=_xisf_keyword(image.metadata, 'BUNIT'),
                            filter=_xisf_keyword(image.metadata, 'FILTER'),
                            header_identity_sha256=image.metadata['header_identity_sha256'],
                            orientation='stored XISF rows; caller binds successful e2a39e TOP-DOWN format profile',
                            source_profile=image.metadata)
            yield lambda y0,y1,x0,x1: image.read_region(y0,y1,x0,x1), metadata
    else:
        with fits.open(path, mode='readonly', memmap=False, lazy_load_hdus=True) as hdus:
            index, hdu = _image_hdu(hdus)
            metadata = dict(shape=_header(hdu), kind='fits', image_hdu_index=index,
                            unit=str(hdu.header.get('BUNIT') or '').strip() or None,
                            filter=str(hdu.header.get('FILTER') or '').strip() or None,
                            orientation='unchanged Astropy stored rows of caller-bound TOP-DOWN native family')
            yield lambda y0,y1,x0,x1: hdu.section[y0:y1,x0:x1], metadata


def _bbox(read, meta, cancel):
    height, width = meta['shape'];x0,y0,x1,y1 = width,height,-1,-1
    count=zeros=0;lo=math.inf;hi=-math.inf
    for y in range(0,height,128):
        cancel();a=np.asarray(read(y,min(y+128,height),0,width))
        if a.dtype.kind != 'f' or a.dtype.itemsize != 4 or not np.isfinite(a).all():
            raise ValueError('Nonfinite or non-F32 source')
        lo=min(lo,float(a.min()));hi=max(hi,float(a.max()));nz=a!=0
        yy=np.flatnonzero(nz.any(axis=1));xx=np.flatnonzero(nz.any(axis=0));n=int(np.count_nonzero(nz));count+=n;zeros+=a.size-n
        if len(yy):
            x0=min(x0,int(xx[0]));x1=max(x1,int(xx[-1]));y0=min(y0,y+int(yy[0]));y1=max(y1,y+int(yy[-1]))
    if not count:raise ValueError('Empty inferred nonzero support')
    if lo<0 or hi>1:raise ValueError('Native normalized merge only admits finite [0,1]; no source scaling/clipping')
    return dict(meta,array_rectangle=[x0,y0,x1-x0+1,y1-y0+1],nonzero_count=count,zero_count=zeros,minimum=lo,maximum=hi)


def _encoding(path):
    # Actual table header/column schema, not filename or requested-codec evidence.
    with fits.open(path,mode='readonly',disable_image_compression=True,lazy_load_hdus=True) as hdus:
        if len(hdus)!=2 or not isinstance(hdus[1],fits.BinTableHDU):
            raise ValueError('Exactly primary + tiled compressed image extension required')
        raw=hdus[1];h=raw.header
        if h.get('ZIMAGE') is not True or h.get('ZBITPIX')!=-32 or h.get('ZCMPTYPE')!='GZIP_2':
            raise ValueError('Actual native GZIP2 F32 compressed image required')
        if any(name in raw.columns.names for name in ('ZSCALE','ZZERO')):
            raise ValueError('Quantized floating table refused; q0 required')
        return dict(image_hdu_index=1,compression='GZIP_2',zbitpix=-32,
                    quantization='no ZSCALE/ZZERO columns; q0 requested',columns=list(raw.columns.names))


def _write_donor(read, meta, destination, cancel):
    x,y,w,h=meta['array_rectangle']
    # Full bbox allocation is explicit; never a full F64 image or disk twin.
    data=np.empty((h,w),dtype=np.float32)
    for row in range(0,h,128):
        cancel();a=np.asarray(read(y+row,y+min(row+128,h),x,x+w))
        if not np.isfinite(a).all():raise ValueError('Source changed to nonfinite while copying bbox')
        data[row:row+a.shape[0]]=a
    header=fits.Header({'AF_LIN':True,'ROWORDER':'TOP-DOWN'})
    if meta['unit'] is not None:header['BUNIT']=meta['unit']
    if meta['filter'] is not None:header['FILTER']=meta['filter']
    header['HISTORY']='Unchanged native registered F32 bbox, inferred nonzero support; no interpolation or WCS assertion.'
    cancel()
    hdu=fits.CompImageHDU(data=data,header=header,compression_type='GZIP_2',quantize_level=0,
                          quantize_method=-1,tile_shape=(1,w))
    fits.HDUList([fits.PrimaryHDU(),hdu]).writeto(destination,overwrite=False,checksum=True)
    cancel();encoding=_encoding(destination);count=0
    with fits.open(destination,mode='readonly',memmap=False,lazy_load_hdus=True) as hdus:
        index,restored=_image_hdu(hdus)
        if index!=1 or _header(restored)!=[h,w]:raise ValueError('Compressed donor image geometry changed')
        for row in range(0,h,128):
            cancel();a=np.asarray(restored.section[row:min(row+128,h),:],dtype=np.float32)
            b=data[row:row+a.shape[0]]
            if not np.array_equal(a.view(np.uint32),b.view(np.uint32)):
                raise RuntimeError('Compressed donor F32 bits changed')
            count+=a.size
    return dict(encoding=encoding,sample_count=count,bit_mismatches=0,
                copy_method='native F32 row copy -> GZIP2 q0; full decoded donor compared to copied source bits')


def _output_stats(path,shape,cancel):
    result=dict(shape=shape,finite_count=0,zero_count=0,one_count=0,minimum=math.inf,maximum=-math.inf,
                encoding=_encoding(path),image_hdu_index=1)
    with fits.open(path,mode='readonly',memmap=False,lazy_load_hdus=True) as hdus:
        index,hdu=_image_hdu(hdus)
        if index!=1 or _header(hdu)!=shape:raise RuntimeError('Native compressed maximize dimensions differ')
        for y in range(0,shape[0],128):
            cancel();a=np.asarray(hdu.section[y:min(y+128,shape[0]),:])
            if not np.isfinite(a).all():raise RuntimeError('Nonfinite native output')
            result['finite_count']+=a.size;result['zero_count']+=int(np.count_nonzero(a==0));result['one_count']+=int(np.count_nonzero(a==1))
            result['minimum']=min(result['minimum'],float(a.min()));result['maximum']=max(result['maximum'],float(a.max()))
    if result['minimum']==result['maximum'] or result['minimum']<0 or result['maximum']>1:
        raise RuntimeError('Constant or outside native clamped [0,1] output')
    return result


def prepare_compressed_overlap_pair(job,sources,workdir,feather=64):
    """Caller-held permit/all7; exactly one native stack, never standalone."""
    rows=_normalize_sources(sources)
    if type(feather) is not int or not 0<=feather<=2000:raise ValueError('Feather integer0..2000 required')
    paths=[Path(row['path']).resolve(strict=True) for row in rows]
    if paths[0]==paths[1]:raise ValueError('Distinct sources required')
    work=Path(workdir).resolve();owned=Path(job.dir).resolve(strict=True)
    if work==owned or not work.is_relative_to(owned):raise ValueError('Fresh child of owned job required')
    if any(work==p or work in p.parents for p in paths):raise ValueError('Sources outside new work required')
    work.mkdir(parents=True,exist_ok=False);receipt=work/'overlap-receipt.json';start=time.monotonic();failure=None;tracked={}
    record=dict(policy=POLICY,status='preparing',started=utc_now(),sources=[],feather=feather,
                qualifications=list(QUALIFICATIONS),no_new_geometric_interpolation=True,
                storage='bbox GZIP2 q0 donors and native compressed output, no raw twins',
                source_identity_scope='expected whole SHA before/after + stable dev/inode/size/mtime around hashes, not snapshot isolation')
    try:
        for index,(path,row) in enumerate(zip(paths,rows),1):
            before=_seal(path,job.check_cancel);tracked['source'+str(index)]=before
            if before['sha256']!=row['sha256']:raise RuntimeError('Expected source SHA mismatch')
            entry=dict(before=before,kind=row['kind']);record['sources'].append(entry)
            with _reader(path,row['kind'],job) as (read,meta):
                measured=_bbox(read,meta,job.check_cancel);entry['measurement']=measured
                dest=work/f'tiles_{index:05d}.fit.fz';entry['planned_donor']=str(dest)
                entry['donor_bit_identity']=_write_donor(read,measured,dest,job.check_cancel)
            seal=_seal(dest,job.check_cancel);tracked['donor'+str(index)]=seal;entry['cropped_donor']=seal
        measurements=[r['measurement'] for r in record['sources']]
        if measurements[0]['shape']!=measurements[1]['shape']:raise ValueError('Sources must share existing canvas')
        if measurements[0]['unit']!=measurements[1]['unit']:raise ValueError('Tile documentary units differ')
        filters=[m['filter'] for m in measurements]
        if all(filters) and filters[0].casefold()!=filters[1].casefold():raise ValueError('Known FILTER declarations differ')
        rectangles=[m['array_rectangle'] for m in measurements];mapping=maximize_mapping(measurements[0]['shape'],rectangles);record['mapping']=mapping
        expected=sequence_text(rectangles,mapping).replace("S 'tiles_' 1 2 2 5 0 6 1 0 0", "S 'tiles_' 1 2 2 5 0 6 1 1 0",1)
        seq=work/'tiles_.seq';seq.write_text(expected);record['sequence_before']=_seal(seq,job.check_cancel)
        output=work/'overlap_linear.fit.fz';record['planned_output']=str(output)
        command='stack tiles_ rej none -norm=addscale -overlap_norm -feather='+str(feather)+' -maximize -32b '+_quote('-out='+str(work/'overlap_linear'))
        record['command']=command;record['native_compression_command']='setcompress 1 -type=gzip2 0'
        for before in tracked.values():
            if not _same(before,_seal(before['path'],job.check_cancel)):raise RuntimeError('Source/donor changed before native')
        job.siril('compressed_overlap_stack',['cd '+_quote(work),'setext fit','setcompress 1 -type=gzip2 0',command,'close'],cwd=work)
        log=work/'siril.log';text=log.read_text(errors='replace')
        if any(s in text for s in ('Cannot compute overlap statistics','Maximize framing will be ignored','Forcing to maximize')):
            raise RuntimeError('Native disabled/changed framing or overlap policy')
        patterns={'normalization':r'Input normalization \.+\s+additive \+ scaling \(overlaps\)',
                  'overlap_computation':r'Computing normalization on overlaps','rejection':r'Pixel rejection \.+\s+none',
                  'weighting':r'Image weighting \.+\s+disabled','output_normalization':r'Output normalization \.+\s+disabled'}
        if feather:patterns['feather']=r'Feathering \.+\s+over\s+'+str(feather)+r' pixels'
        record['native_option_evidence']={key:bool(re.search(pattern,text)) for key,pattern in patterns.items()}
        if not all(record['native_option_evidence'].values()):raise RuntimeError('Native option evidence missing')
        record['native_log']=_seal(log,job.check_cancel);runner=work/'siril.log.runner.json';record['native_runner']=_seal(runner,job.check_cancel)
        runtime=json.loads(runner.read_text());drain=runtime.get('descendant_drain',{})
        if runtime.get('returncode')!=0 or drain.get('inspection_status')!='verified' or drain.get('remaining_members')!=[]:
            raise RuntimeError('Native return/drain unverified')
        if _geometry_records(seq.read_text())!=_geometry_records(expected):raise RuntimeError('Native changed exact membership/placement')
        record['sequence_after']=_seal(seq,job.check_cancel)
        record['normalization_evidence']='Owned raw log and post-stack sequence O/M cache retained; no fabricated precision coefficients'
        record['output_stats']=_output_stats(output,mapping['shape'],job.check_cancel);record['output']=_seal(output,job.check_cancel)
        record.update(status='completed_with_qualifications',native_normalization='additive_with_scaling_on_nonzero_overlap',
                      output_clamping='native Float32 [0,1] clamp; pre-clamp counts not exported')
    except BaseException as exc:
        failure=exc;record.update(status='failed',error=str(exc),error_type=type(exc).__name__)
    finally:
        record['after_audits']=[]
        for label,before in tracked.items():
            try:
                after=_seal(before['path'],lambda:None);unchanged=_same(before,after)
                record['after_audits'].append(dict(label=label,after=after,unchanged=unchanged))
                if not unchanged:raise RuntimeError('Source/donor changed: '+label)
            except BaseException as exc:
                record.setdefault('after_audit_errors',[]).append(dict(label=label,error=str(exc)))
                if failure is None:failure=exc;record.update(status='failed',error=str(exc),error_type=type(exc).__name__)
        record.update(finished=utc_now(),elapsed_seconds=time.monotonic()-start)
        try:atomic_json(receipt,record,immutable=True)
        except BaseException as exc:
            if failure is None:failure=exc
    if failure is not None:raise failure
    return dict(output=record['output']['path'],output_hdu_index=1,receipt=str(receipt),
                receipt_sha256=_seal(receipt,job.check_cancel)['sha256'],mapping=mapping,qualifications=list(QUALIFICATIONS))
