"""Explicit compact-storage GraXpert3.0.2 path; legacy adapter is unchanged.

Caller owns Job/heavy/all7 and authoritative source/crop seals. No resume or
standalone launch. Numeric operations and pinned HWC mean reuse the old policy.
"""
from pathlib import Path
from contextlib import ExitStack
import io,json,math,re,shutil,time,resource
import numpy as np
from astropy.io import fits
from provenance import atomic_json,sha256_file,image_statistics,difference_statistics,select_image_hdu,utc_now
from resources import require_disk
from graxpert_adapter import (GRAXPERT,ARCHIVE,NUMERIC_POLICY,TIMEOUT,GraXpertError,
    numeric_backend_readiness,_model_path,_preferences_path,_clean_header,
    _discover,_tiles)
from direct_fits_hwc_mean import direct_fits_hwc_mean
from siril_compressed_overlap import _encoding

POLICY='gx302-compact-primary-input-q0-finals-direct-fits-hwc-ram-mean-v2'
RESERVE=6*1024**3
SLACK=128*1024**2


def _mapped_input(source,index,dest,header,low,scale,shape,check):
    """CHW plane then row, identical per-sample F64 arithmetic/F32 cast."""
    h,w=shape[-2:];channels=1 if len(shape)==2 else shape[0]
    structural=fits.Header({'SIMPLE':True,'BITPIX':-32,'NAXIS':len(shape),'NAXIS1':w,'NAXIS2':h})
    if len(shape)==3:structural['NAXIS3']=channels
    structural.extend(header)
    structural.add_history('Same GraXpert affine input mapping into[0.1,0.9]; no permanent stretch')
    writer=fits.StreamingHDU(str(dest),structural)
    try:
        with fits.open(source,mode='readonly',memmap=False,lazy_load_hdus=True) as hdus:
            image=select_image_hdu(hdus,index)
            for channel in range(channels):
                for y in range(0,h,128):
                    check();key=(slice(y,min(y+128,h)),slice(None))
                    if len(shape)==3:key=(channel,)+key
                    a=((np.asarray(image.section[key],dtype=np.float64)-low)/scale+.1).astype(np.float32)
                    if not np.isfinite(a).all() or a.min()<0 or a.max()>1:raise GraXpertError('Mapped native input invalid')
                    writer.write(a)
        if not writer.writecomplete:raise GraXpertError('Incomplete native primary FITS input')
    finally:writer.close()
    # New storage boundary only: exact entire serialized input vs same source formula.
    with fits.open(source,memmap=False) as aa,fits.open(dest,memmap=True) as bb:
        image=select_image_hdu(aa,index)
        if tuple(bb[0].shape)!=tuple(shape):raise GraXpertError('Native input shape differs')
        for sl in _tiles(shape):
            check();want=((np.asarray(image.section[sl],dtype=np.float64)-low)/scale+.1).astype(np.float32)
            got=np.asarray(bb[0].section[sl],dtype=np.float32)
            if not np.array_equal(got.view(np.uint32),want.view(np.uint32)):raise GraXpertError('Serialized mapped input changed bits')
    return {'path':str(dest),'sha256':sha256_file(dest),'bit_mismatches':0,'shape':list(shape),'order':'C-CHW plane then row'}


def _write_exact_encoded(array,path,header,check):
    """Encode before disk admission; use measured bytes, never an assumed ratio."""
    check();shape=array.shape;tiles=(1,shape[-1]) if array.ndim==2 else (1,1,shape[-1])
    stream=io.BytesIO()
    try:
        comp=fits.CompImageHDU(data=array,header=header,compression_type='GZIP_2',quantize_level=0,
                              quantize_method=-1,tile_shape=tiles)
        packet=fits.HDUList([fits.PrimaryHDU(),comp]);packet.writeto(stream,checksum=True)
        del packet,comp
        size=stream.getbuffer().nbytes
        if size>array.nbytes+256*1024**2:raise GraXpertError('Encoded output exceeds bounded codec allowance')
        capacity=require_disk(size+SLACK,path=path.parent,reserve_bytes=RESERVE)
        check();stream.seek(0)
        with path.open('xb') as out:
            while block:=stream.read(4*1024**2):check();out.write(block)
        if path.stat().st_size!=size:raise GraXpertError('Encoded output write length differs')
    finally:stream.close()
    profile=_encoding(path)
    with fits.open(path,mode='readonly',memmap=False,lazy_load_hdus=True) as hdus:
        image=select_image_hdu(hdus,1)
        if tuple(image.shape)!=tuple(shape):raise GraXpertError('Compact output shape differs')
        for sl in _tiles(shape):
            check();a=np.asarray(image.section[sl],dtype=np.float32)
            if not np.array_equal(a.view(np.uint32),array[sl].view(np.uint32)):raise GraXpertError('Compact output serialization changed F32 bits')
    return dict(path=str(path),image_hdu_index=1,bytes=size,sha256=sha256_file(path),encoding=profile,
                serialized_bit_mismatches=0,capacity_before_write=capacity)


def run_graxpert_compact(job,source,source_sha256,crop_receipt,crop_receipt_sha256,work_dir,*,
                         source_image_hdu=1,smoothing=.9,model='1.0.1'):
    """No resume; finite capacity errors preserve native outputs and false ok."""
    source=Path(source).resolve(strict=True);crop_receipt=Path(crop_receipt).resolve(strict=True)
    work=Path(work_dir).resolve();owned=Path(job.dir).resolve(strict=True)
    if work==owned or not work.is_relative_to(owned) or source.is_relative_to(work):raise ValueError('Fresh owned child work and outside source required')
    if work.is_relative_to(ARCHIVE.resolve()):raise ValueError('Original archive is read-only')
    if type(smoothing) not in (int,float) or not math.isfinite(smoothing) or not 0<=smoothing<=1:raise ValueError('Smoothing0..1 required')
    if type(model) is not str or not re.fullmatch(r'\d+\.\d+\.\d+',model):raise ValueError('Explicit installed model version required')
    ready=numeric_backend_readiness()
    if not ready['ready']:raise GraXpertError(ready['reason'])
    if not GRAXPERT.is_file():raise GraXpertError('Installed GraXpert unavailable')
    model_path=_model_path(model)
    if sha256_file(source)!=source_sha256 or sha256_file(crop_receipt)!=crop_receipt_sha256:raise GraXpertError('Authoritative source/crop seal differs')
    crop=json.loads(crop_receipt.read_text())
    matches=[r for r in crop.get('outputs',{}).values() if r.get('sha256')==source_sha256 and Path(r.get('path','')).resolve()==source]
    if crop.get('policy') in ('linear-rgb-available-array-crop-v1','linear-mono-available-array-crop-v1'):
        valid=(crop.get('status')=='completed_with_qualifications' and crop.get('ok') is True
               and crop.get('available_array_crop_verified') is True and crop.get('black_border_crop_verified') is True
               and crop.get('source_unchanged') is True and len(matches)==1
               and matches[0].get('image_hdu_index')==source_image_hdu
               and type(crop.get('array_crop')) is list and len(crop['array_crop'])==4
               and all(type(v) is int for v in crop['array_crop']))
        if not valid:raise GraXpertError('This source lacks its own verified available-array border crop')
    elif crop.get('status')!='completed_with_qualifications' or not crop.get('full_resolution_common_valid') or len(matches)!=1:
        raise GraXpertError('This source lacks its own verified common-crop receipt')
    work.mkdir(parents=True,exist_ok=False);failure=None;started=time.monotonic();tracked={}
    record=dict(policy=POLICY,numeric_policy=NUMERIC_POLICY,ok=False,started=utc_now(),source=str(source),source_sha256=source_sha256,
                source_image_hdu=source_image_hdu,own_crop_receipt=str(crop_receipt),own_crop_sha256=crop_receipt_sha256,
                model=model,smoothing=smoothing,correction='Subtraction',gpu=False,
                storage='one primary FITS native input + native corrected/background + exact HWC RAM + measured-byte q0 outputs; no three NPY twins or HWC NPY',
                capacity_scope='Two native outputs admitted before inference; HWC heap runs after inference exits, with no HWC disk file; encoded finals admitted by actual in-memory byte length. Whole finishing capacity not guaranteed.',
                scientific_qualifications=crop.get('qualifications',[]))
    try:
        job.check_cancel();tracked[str(model_path)]=sha256_file(model_path)
        record['model_sha256']=tracked[str(model_path)]
        prefs=_preferences_path()
        if prefs:
            shutil.copyfile(prefs,work/'preferences_before.json')
            record['preferences_snapshot']=str(work/'preferences_before.json')
            record['preferences_sha256_before']=sha256_file(prefs)
        stats=image_statistics(source,image_hdu=source_image_hdu);shape=tuple(stats['shape']);P=math.prod(shape)*4
        with fits.open(source,memmap=False) as hdus:
            original=select_image_hdu(hdus,source_image_hdu).header.copy()
        if original.get('AF_LIN') is not True:raise GraXpertError('Explicit linear input required')
        if len(shape)==2 and original.get('BAYERPAT'):raise GraXpertError('Extract/debayer CFA before DBE')
        (work/'input_header.txt').write_text(original.tostring(sep='\n'))
        header,removed=_clean_header(original);record['removed_header_cards']=removed
        low,high=stats['minimum'],stats['maximum'];scale=(high-low)/.8
        if not math.isfinite(scale) or scale<=0:raise GraXpertError('Invalid affine input range')
        record.update(shape=list(shape),source_statistics=stats,input_range=dict(minimum=low,maximum=high,inverse_scale=scale,native_offset=.1))
        record['input_capacity']=require_disk(P+SLACK,path=work,reserve_bytes=RESERVE)
        clean=work/'input_linear.fit';record['native_input']=_mapped_input(source,source_image_hdu,clean,header,low,scale,shape,job.check_cancel)
        tracked[str(clean)]=record['native_input']['sha256']
        record['native_output_capacity']=require_disk(P*2+SLACK,path=work,reserve_bytes=RESERVE)
        stem=work/'native_corrected'
        argv=[str(GRAXPERT),str(clean),'-cli','-cmd','background-extraction','-ai_version',model,
              '-correction','Subtraction','-smoothing',format(smoothing,'.8g'),'-gpu','false','-output',str(stem),'-bg']
        record['argv']=argv;atomic_json(work/'pre-native.json',record,immutable=True)
        job.log('GraXpert AI subtraction, CPU; same numeric checks with compact retained storage','GraXpert DBE')
        t=time.monotonic();job.command(argv,work,work/'native.log',timeout=TIMEOUT);record['native_seconds']=time.monotonic()-t
        log=(work/'native.log').read_text(errors='replace')
        if not re.search(r'Starting GraXpert CLI, Background-Extraction, version: 3\.0\.2\b',log):
            raise GraXpertError('Native log does not identify the supported GraXpert3.0.2')
        corrected=_discover(stem);background=_discover(stem,background=True)
        for p in (corrected,background):tracked[str(p)]=sha256_file(p)
        cstats=image_statistics(corrected,allow_constant=True);bstats=image_statistics(background,allow_constant=True)
        if tuple(cstats['shape'])!=shape or tuple(bstats['shape'])!=shape or cstats['bitpix']!=-32 or bstats['bitpix']!=-32:
            raise GraXpertError('Native output/model shape or Float32 type differs')
        record['mean_memory_policy']={'hwc_payload_bytes':P,'row_work_bound_bytes':3*128*shape[-1]*4,'scope':'One C-HWC F32 heap in owned pinned helper after native exit; no HWC file or restored-output heap coexistence'}
        bgmean,mean_receipt=direct_fits_hwc_mean(background,work,shape,job.command,expected_sha256=tracked[str(background)],check_cancel=job.check_cancel)
        mean_receipt.update(float64_reference_mean=bstats['mean'],native_minus_float64_mean=float(bgmean)-bstats['mean'],original_unit_uniform_rounding_offset=(float(bgmean)-bstats['mean'])*scale)
        record['native_mean_validation']=mean_receipt
        record['native_artifacts']={p:d for p,d in tracked.items()}
        clipped=changed=0;residual=0.;t=time.monotonic()
        final_header=header.copy();final_header.add_history('GraXpert AI '+model+'; Subtraction; smoothing='+str(smoothing))
        final_header.add_history('Same affine mapping inverted; original pixel units restored; q0 F32 storage')
        final_header['BG-EXTR']='GraXpert';final_header['GXMODEL']=model;final_header['GXSMOOTH']=smoothing
        with ExitStack() as stack:
            ih=stack.enter_context(fits.open(clean,memmap=True))[0]
            ch=stack.enter_context(fits.open(corrected,memmap=True))[0]
            bh=stack.enter_context(fits.open(background,memmap=True))[0]
            # One output F32 heap at a time, allocated only after both owned hosts exit.
            restored=np.empty(shape,dtype=np.float32)
            for sl in _tiles(shape):
                job.check_cancel();c=np.asarray(ch.section[sl],dtype=np.float32);b=np.asarray(bh.section[sl],dtype=np.float32)
                a=np.asarray(ih.section[sl],dtype=np.float32)
                clipped+=int(np.count_nonzero((c<=0)|(c>=1)));changed+=int(np.count_nonzero(c!=a))
                expected=a-b+bgmean;residual=max(residual,float(np.max(np.abs(expected.astype(np.float64)-c))))
                restored[sl]=((c.astype(np.float64)-.1)*scale+low).astype(np.float32)
                if not np.isfinite(restored[sl]).all():raise GraXpertError('Restored corrected output nonfinite')
            record.update(native_clipped_pixels=clipped,native_changed_samples=changed,subtraction_contract_max_abs_residual=residual)
            if clipped:raise GraXpertError('GraXpert clipped '+str(clipped)+' samples; no lossy output accepted')
            if residual>5e-6:raise GraXpertError('Native subtraction contract differs')
            record['output']=_write_exact_encoded(restored,work/'corrected_original_units.fit.fz',final_header,job.check_cancel);del restored
            restored=np.empty(shape,dtype=np.float32)
            for sl in _tiles(shape):
                job.check_cancel();b=np.asarray(bh.section[sl],dtype=np.float32)
                restored[sl]=((b.astype(np.float64)-.1)*scale+low).astype(np.float32)
                if not np.isfinite(restored[sl]).all():raise GraXpertError('Restored background nonfinite')
            record['background']=_write_exact_encoded(restored,work/'background_original_units.fit.fz',final_header,job.check_cancel);del restored
        record['restore_encode_seconds']=time.monotonic()-t
        record['output_statistics']=image_statistics(record['output']['path'],image_hdu=1,allow_constant=True)
        record['difference_statistics']=difference_statistics(source,record['output']['path'],image_hdus=(source_image_hdu,1))
        record['effect_status']='changed' if changed else 'qualified_identity'
        record['peak_self_rss_bytes']=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        record['peak_scope']='macOS self-process maximum; excludes native host/system/pressure'
        if prefs and prefs.exists():record['preferences_sha256_after']=sha256_file(prefs)
        record['ok']=True
    except BaseException as exc:
        failure=exc;record.update(error=str(exc),error_type=type(exc).__name__,ok=False)
    finally:
        try:
            if sha256_file(source)!=source_sha256 or sha256_file(crop_receipt)!=crop_receipt_sha256:raise GraXpertError('Source/crop changed')
            for p,digest in tracked.items():
                if sha256_file(p)!=digest:raise GraXpertError('Native model/input/output changed: '+p)
            record['source_and_native_artifacts_unchanged']=True
            if failure is None:job.check_cancel()
        except BaseException as exc:
            record.setdefault('after_audit_errors',[]).append(str(exc))
            if failure is None:failure=exc;record.update(error=str(exc),error_type=type(exc).__name__,ok=False)
        record.update(finished=utc_now(),elapsed_seconds=time.monotonic()-started)
        try:atomic_json(work/'diagnostics.json',record,immutable=True)
        except BaseException as exc:
            if failure is None:failure=exc
            else:failure.add_note('Compact GX receipt retention failed: '+str(exc))
    if failure is not None:raise failure
    return dict(output=record['output']['path'],background=record['background']['path'],image_hdu_index=1,
                diagnostics=record,diagnostics_path=str(work/'diagnostics.json'))
