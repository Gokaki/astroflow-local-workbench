"""New compact-GX mean storage boundary; legacy adapter remains untouched.

Caller waits for native exit, budgets F32 HWC RAM and supplies Job.command.
No import-time file I/O, standalone process launch, FITS parser or NPY output.
"""
from pathlib import Path
import hashlib
import json
import math
import re
import numpy as np
from astropy.io import fits
from provenance import atomic_json
from graxpert_adapter import (numeric_backend_readiness, MEAN_PYTHON,
                              NUMERIC_POLICY, GraXpertError)

POLICY = 'gx302-numpy1243-direct-primary-fits-to-ram-hwc-mean-v1'
MEAN_CODE = r'''import sys,json,hashlib,platform,os
import numpy as np
import numpy.core._multiarray_umath as core
if np.__version__!="1.24.3": raise RuntimeError("Expected pinned NumPy1.24.3")
with open(sys.argv[1],"r") as f: q=json.load(f)
def identity():
 s=os.stat(q["path"])
 return dict(device=s.st_dev,inode=s.st_ino,bytes=s.st_size,mtime_ns=s.st_mtime_ns)
if identity()!=q["identity"]: raise RuntimeError("FITS identity changed before mmap")
core_sha=hashlib.sha256(open(core.__file__,"rb").read()).hexdigest()
if core_sha!=q["numpy_core_sha256"]: raise RuntimeError("Pinned NumPy core changed")
shape=tuple(q["source_shape"]); H,W=shape[-2:]; C=1 if len(shape)==2 else shape[0]
m=np.memmap(q["path"],mode="r",dtype=">f4",offset=q["data_offset"],shape=shape,order="C")
a=np.empty((H,W,C),dtype=np.float32,order="C")
for y in range(0,H,128):
 if len(shape)==2:
  block=np.asarray(m[y:y+128,:],dtype=np.float32)
  if not np.isfinite(block).all(): raise RuntimeError("Nonfinite native background")
  a[y:y+128,:,0]=block
 else:
  block=np.asarray(m[:,y:y+128,:],dtype=np.float32)
  if not np.isfinite(block).all(): raise RuntimeError("Nonfinite native background")
  a[y:y+128]=np.moveaxis(block,0,-1)
if a.dtype!=np.float32 or not a.flags.c_contiguous: raise RuntimeError("Expected F32 C-HWC")
v=np.mean(a,dtype=np.float32)
if not np.isfinite(v): raise RuntimeError("Nonfinite native background mean")
if identity()!=q["identity"]: raise RuntimeError("FITS identity changed during mean")
r=dict(mean=float(v),mean_f32_bits=int(np.asarray([v],dtype=np.float32).view(np.uint32)[0]),
 dtype="float32",order="C-HWC",shape=list(a.shape),source_shape=list(shape),
 source_endian="big",data_offset=q["data_offset"],source_path=q["path"],
 source_sha256=q["expected_sha256"],source_sha_scope="Parent full content checks before and after command; child validates structural identity", 
 source_identity=q["identity"],numpy_version=np.__version__,numpy_core_sha256=core_sha,
 python_version=sys.version,machine=platform.machine(),
 storage="FITS readonly mmap to F32 C-HWC RAM; no HWC NPY",row_block=128)
with open(sys.argv[2],"x") as f: json.dump(r,f,indent=2,allow_nan=False)
print("Validated pinned NumPy1.24.3 F32 HWC global mean from normal primary FITS")
'''


def _seal(path, check):
    before=path.stat();h=hashlib.sha256()
    with path.open('rb') as stream:
        while True:
            check();b=stream.read(4*1024**2)
            if not b:break
            h.update(b)
    after=path.stat()
    def state(s):return dict(device=s.st_dev,inode=s.st_ino,bytes=s.st_size,mtime_ns=s.st_mtime_ns)
    if state(before)!=state(after):raise GraXpertError('File changed during mean content audit')
    return dict(path=str(path),sha256=h.hexdigest(),identity=state(after))


def direct_fits_hwc_mean(path, work, shape, run_command, *, expected_sha256, check_cancel=None):
    """Return (np.float32, receipt); command must be the caller's owned Job.command.

    Only normal, unscaled primary F32 FITS, mono or CHW RGB. ``work`` must be
    an existing owned compact-job folder; four new metadata/log names are exclusive.
    Caller owns heavy/all7, source binding, RAM budget, cancellation/drain and
    authoritative before/after audits. No native inference or resume is performed.
    """
    check=check_cancel if check_cancel is not None else (lambda:None)
    if not callable(check) or not callable(run_command):raise ValueError('Owned command and cancel callback required')
    if type(expected_sha256) is not str or not re.fullmatch('[0-9a-f]{64}',expected_sha256):raise ValueError('Expected whole-file SHA256 required')
    if type(shape) not in (list,tuple) or len(shape) not in (2,3) or any(type(n) is not int or n<1 for n in shape):raise ValueError('Exact mono/CHW shape required')
    if min(shape[-2:])<32 or (len(shape)==3 and shape[0]!=3) or math.prod(shape)>750_000_000:raise ValueError('Unsupported bounded mean geometry')
    path=Path(path).resolve(strict=True);work=Path(work).resolve(strict=True)
    if not path.is_file() or not work.is_dir():raise ValueError('Read-only native background and owned output folder required')
    request=work/'direct-fits-mean-request.json';result_path=work/'native_mean_direct_fits.json'
    log=work/'native_mean_direct_fits.log';validation=work/'direct-fits-mean-validation.json'
    if any(p.exists() for p in (request,result_path,log,validation)):raise FileExistsError('Direct mean already requested; no overwrite or implicit rerun')
    ready=numeric_backend_readiness()
    if not ready['ready']:raise GraXpertError(ready['reason'])
    check();before=_seal(path,check)
    if before['sha256']!=expected_sha256:raise GraXpertError('Native background differs from caller expected SHA')
    with fits.open(path,mode='readonly',memmap=False,lazy_load_hdus=True,do_not_scale_image_data=True) as hdus:
        if len(hdus)!=1 or type(hdus[0]) is not fits.PrimaryHDU:raise GraXpertError('Normal single primary FITS required, not tile-compressed/extension data')
        hdu=hdus[0];header=hdu.header;info=hdu.fileinfo()
        if header.get('SIMPLE') is not True or type(header.get('BITPIX')) is not int or header['BITPIX']!=-32:raise GraXpertError('Primary F32 FITS required')
        if header.get('NAXIS')!=len(shape) or tuple(hdu.shape)!=tuple(shape):raise GraXpertError('Native background shape differs')
        for key,value in (('BSCALE',1),('BZERO',0)):
            actual=header.get(key,value)
            if type(actual) not in (int,float) or not math.isfinite(actual) or actual!=value:raise GraXpertError('Scaled native background refused')
        offset=info['datLoc'];span=info['datSpan'];payload=math.prod(shape)*4;padded=((payload+2879)//2880)*2880
        if type(offset) is not int or offset<2880 or offset%2880 or span!=padded or before['identity']['bytes']!=offset+padded:raise GraXpertError('Unexpected native FITS byte offset/length/padding')
    core_before=_seal(Path(ready['numpy_core']),check);python_before=_seal(MEAN_PYTHON,check)
    code_sha=hashlib.sha256(MEAN_CODE.encode()).hexdigest()
    q=dict(path=str(path),identity=before['identity'],expected_sha256=expected_sha256,
           source_shape=list(shape),data_offset=offset,numpy_core_sha256=core_before['sha256'])
    atomic_json(request,q,immutable=True)
    receipt=dict(ok=False,policy=POLICY,numeric_policy=NUMERIC_POLICY,helper_code_sha256=code_sha,
                 source_before=before,request_path=str(request),helper_python_sha256=python_before['sha256'],
                 numpy_core_sha256=core_before['sha256'])
    failure=None;result=None
    try:
        check();run_command([str(MEAN_PYTHON),'-I','-c',MEAN_CODE,str(request),str(result_path)],work,log,timeout=120)
        result=json.loads(result_path.read_text())
        hwc=[shape[-2],shape[-1],1 if len(shape)==2 else shape[0]]
        expected=dict(numpy_version='1.24.3',dtype='float32',order='C-HWC',shape=hwc,
                      source_shape=list(shape),source_path=str(path),source_sha256=expected_sha256,
                      source_identity=before['identity'],source_endian='big',data_offset=offset,
                      numpy_core_sha256=core_before['sha256'])
        if any(result.get(k)!=v for k,v in expected.items()):raise GraXpertError('Direct mean receipt backend/layout/source differs')
        value=result.get('mean')
        if type(value) not in (int,float) or not math.isfinite(value) or not np.isfinite(np.float32(value)):raise GraXpertError('Direct mean is not finite F32')
        bits=int(np.asarray([value],dtype=np.float32).view(np.uint32)[0])
        if type(result.get('mean_f32_bits')) is not int or result['mean_f32_bits']!=bits:raise GraXpertError('Direct mean bit receipt differs')
        receipt.update(result=result,ok=True)
    except BaseException as exc:
        failure=exc;receipt.update(ok=False,error=str(exc),error_type=type(exc).__name__)
    finally:
        try:
            after=_seal(path,lambda:None);receipt['source_after']=after
            if after!=before:raise GraXpertError('Native background changed during direct mean')
            if _seal(Path(ready['numpy_core']),lambda:None)!=core_before or _seal(MEAN_PYTHON,lambda:None)!=python_before:raise GraXpertError('Pinned numeric runtime changed')
            if failure is None:check()
        except BaseException as exc:
            receipt.setdefault('after_errors',[]).append(str(exc))
            if failure is None:failure=exc;receipt.update(ok=False,error=str(exc),error_type=type(exc).__name__)
        try:atomic_json(validation,receipt,immutable=True)
        except BaseException as exc:
            if failure is None:failure=exc
            else:failure.add_note('Direct mean validation receipt failure: '+str(exc))
    if failure is not None:raise failure
    result.update(policy=POLICY,numeric_policy=NUMERIC_POLICY,helper_code_sha256=code_sha,
                  helper_python_sha256=python_before['sha256'],helper_python_bytes=python_before['identity']['bytes'],
                  numpy_core_bytes=core_before['identity']['bytes'],source_before=before,source_after=receipt['source_after'],
                  validation_path=str(validation),request_path=str(request),result_path=str(result_path),log_path=str(log))
    return np.float32(result['mean']),result
