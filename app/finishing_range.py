"""Explicit, reversible F32 power-of-two working copies for finishing.

The caller owns the heavy-stage permit, source provenance and disk budget.
This helper neither launches native tools nor publishes a product. No clipping,
pedestal, detector-gain rewrite or state inference is performed.
"""
from workbench_config import configured_path
from pathlib import Path
import copy
import math
import os
import hashlib
import re
import numpy as np
from astropy.io import fits
try:
    from .provenance import atomic_json,sha256_file,utc_now
    from .resources import ResourceCancelled
except ImportError:
    from provenance import atomic_json,sha256_file,utc_now
    from resources import ResourceCancelled

ARCHIVE=configured_path('ARCHIVE', 'inputs')
ROWS=128
IDENTITY_SEAL_POLICY='full-content-bound-ctime-v1'
_STRUCTURAL=('device','inode','bytes','mtime_ns')

class FinishingRangeError(ValueError):
    def __init__(self,message,receipt=None):
        super().__init__(message);self.receipt=receipt or {}

def _cancel(event):
    if event is not None and event.is_set():raise ResourceCancelled('Reversible range preparation cancelled')

def _identity(path):
    s=Path(path).stat()
    return dict(device=s.st_dev,inode=s.st_ino,bytes=s.st_size,mtime_ns=s.st_mtime_ns,ctime_ns=s.st_ctime_ns)

def _structural(identity):return tuple(identity[key] for key in _STRUCTURAL)

def _full_hash(path,event=None):
    digest=hashlib.sha256()
    with Path(path).open('rb') as stream:
        while True:
            _cancel(event);block=stream.read(4*1024**2)
            if not block:break
            digest.update(block)
    _cancel(event)
    return digest.hexdigest()

def _checkpoint(path,anchor,expected_sha,phase,receipt,event=None,*,force_hash=False,initial=False):
    """Content-bound identity check, never an immutable filesystem snapshot.

    Structure is never rebound. Ctime stays in every observation; a transition
    requires an already known full content seal. Initial unbound hashes cannot
    authorize ctime drift, and final checks hash even when identities match.
    """
    check=dict(phase=phase,path=str(path),expected_identity=copy.deepcopy(anchor),
        expected_sha256=expected_sha,observed_before=None,observed_after=None,
        actual_sha256=None,status='checking')
    receipt['identity_checks'].append(check)
    try:
        _cancel(event);before=_identity(path);check['observed_before']=before
        if _structural(before)!=_structural(anchor):
            check['status']='structural_identity_changed'
            raise FinishingRangeError('Structural identity changed during '+phase)
        changed=before!=anchor
        if changed and expected_sha is None:
            check['status']='expected_content_seal_missing'
            raise FinishingRangeError('Ctime change has no prior content seal during '+phase)
        if not force_hash and not changed:
            check.update(status='identity_unchanged',observed_after=before)
            return expected_sha
        actual=_full_hash(path,event);check['actual_sha256']=actual
        after=_identity(path);check['observed_after']=after
        if _structural(after)!=_structural(before):
            check['status']='identity_changed_while_hashing'
            raise FinishingRangeError('Structural identity changed while hashing during '+phase)
        if expected_sha is None and (not initial or after!=before):
            check['status']='expected_content_seal_missing'
            raise FinishingRangeError('Initial content seal cannot authorize ctime change during '+phase)
        if expected_sha is not None and actual!=expected_sha:
            check['status']='content_seal_mismatch'
            raise FinishingRangeError('Content seal mismatch during '+phase)
        transition=before!=anchor or after!=before
        check.update(status='verified_content_equal_with_ctime_change' if transition else 'verified_content_equal',
            ctime_transition=transition,guarantee='Checkpoint content equality; not snapshot isolation')
        _cancel(event)
        return actual
    except BaseException as exc:
        if check['status']=='checking':check['status']='cancelled' if isinstance(exc,ResourceCancelled) else 'inspection_error'
        check['error']=str(exc)
        raise

def power2_exponent(maximum):
    """Minimum n >= 0 with maximum*2**-n <= 1, exact power boundaries."""
    if type(maximum) not in (int,float) or not math.isfinite(maximum) or maximum<0:
        raise ValueError('Maximum must be finite and nonnegative')
    if maximum<=1:return 0
    fraction,exponent=math.frexp(maximum)
    return exponent-1 if fraction==.5 else exponent

def _layout(header):
    if header.get('SIMPLE') is not True or header.get('BITPIX')!=-32:
        raise FinishingRangeError('Range preparation requires an ordinary primary F32 FITS image')
    for key,default in [('BSCALE',1),('BZERO',0)]:
        value=header.get(key,default)
        if type(value) not in (int,float) or not math.isfinite(value) or value!=default:
            raise FinishingRangeError('Range preparation requires unscaled F32; no implicit FITS scaling')
    n=header.get('NAXIS')
    if type(n) is not int or n not in (2,3):raise FinishingRangeError('Expected mono2D or RGB3xHxW')
    shape=tuple(header.get('NAXIS'+str(i)) for i in range(n,0,-1))
    if any(type(v) is not int or v<=0 for v in shape) or (n==3 and shape[0]!=3):
        raise FinishingRangeError('Expected positive mono2D or RGB3xHxW geometry')
    return shape,'RGB' if n==3 else 'mono'

def _state(header,state,layout):
    if (not isinstance(state,dict) or state.get('processing_family','scientific')!='scientific'
            or state.get('signal_linearity') not in ('linear','nonlinear') or state.get('channel_layout')!=layout):
        raise FinishingRangeError('Declare a known scientific mono/RGB state; unknown/rendered/CFA is unsupported')
    known=[]
    if type(header.get('LINEAR')) is bool:known.append('linear' if header['LINEAR'] else 'nonlinear')
    af=header.get('AF_LIN')
    if type(af) is bool:known.append('linear' if af else 'nonlinear')
    else:
        af=str(af or '').strip().lower()
        if af in ('linear','nonlinear'):known.append(af)
    if any(v!=state['signal_linearity'] for v in known):raise FinishingRangeError('Current primary header contradicts the declared state')
    if header.get('AF_FAM')=='rendered_rgb':raise FinishingRangeError('Rendered-code inputs are not scientific range-preparation sources')
    if any(str(header.get(k,'')).strip() for k in ('BAYERPAT','BAYPAT','CFA')):
        raise FinishingRangeError('CFA declarations require a different input family')

def _empty_stats(shape):
    return dict(shape=list(shape),bitpix=-32,dtype='float32',minimum=None,maximum=None,finite_count=0,
        nonfinite_count=0,negative_count=0,zero_count=0,one_count=0,over_one_count=0,
        finite_validation='full primary image, bounded row stream',_mean=0.,_m2=0.)

def _accumulate(stats,block):
    finite=np.isfinite(block);values=block[finite];n=int(values.size);old=stats['finite_count']
    stats['finite_count']+=n;stats['nonfinite_count']+=int(block.size-n)
    for key,test in [('negative_count',block<0),('zero_count',block==0),('one_count',block==1),('over_one_count',block>1)]:stats[key]+=int(np.count_nonzero(test))
    if n:
        low,high=float(values.min()),float(values.max());stats['minimum']=low if stats['minimum'] is None else min(stats['minimum'],low);stats['maximum']=high if stats['maximum'] is None else max(stats['maximum'],high)
        d=values.astype(np.float64);mean=float(np.mean(d));m2=float(np.sum((d-mean)**2));delta=mean-stats['_mean']
        stats['_mean']+=delta*n/(old+n);stats['_m2']+=m2+delta*delta*old*n/(old+n)

def _finish_stats(stats):
    stats['mean']=stats.pop('_mean');m2=stats.pop('_m2');stats['sigma']=math.sqrt(max(0.,m2/stats['finite_count'])) if stats['finite_count'] else None
    return stats

def _copy_bytes(source,destination,event):
    while True:
        _cancel(event);block=source.read(4*1024**2)
        if not block:return
        destination.write(block)

def _slices(shape):
    # FITS payload is channel-major; no full-image buffer is allocated.
    for c in range(shape[0] if len(shape)==3 else 1):
        for y in range(0,shape[-2],ROWS):
            yield ((c,slice(y,y+ROWS),slice(None)) if len(shape)==3 else (slice(y,y+ROWS),slice(None)))

def _block(hdu,sl):return np.asarray(hdu.section[sl],dtype=np.float32)

def prepare_range_copy(source,output,work_dir,*,input_state,cancel_event=None,expected_source_sha256=None,identity_copy=None):
    """Produce an exclusive copied primary with full F32 inverse-bit proof.

    Nonlinear input is permitted unchanged only when already in [0,1]. Any
    n>0 scaling requires linear input. Existing nonprimary HDUs are copied as
    opaque bytes, not interpreted/scaled or certified scientifically. An optional
    server-owned identity_copy(source, output, sealed_sha) may replace only the
    zero-exponent whole-file transfer; all existing content/inverse checks remain.
    """
    if expected_source_sha256 is not None and (not isinstance(expected_source_sha256,str) or re.fullmatch('[0-9a-f]{64}',expected_source_sha256) is None):
        raise ValueError('Expected source SHA256 must be 64 lowercase hexadecimal characters')
    if identity_copy is not None and not callable(identity_copy):
        raise ValueError('Identity copy must be a server-owned callable')
    source=Path(source).resolve(strict=True);output=Path(output).resolve();work=Path(work_dir).resolve()
    if any(p==ARCHIVE or ARCHIVE in p.parents for p in (output,work)):raise ValueError('Generated range artifacts cannot be in the original archive')
    if source==output or output.suffix.lower() not in ('.fit','.fits'):raise ValueError('Choose a distinct new FITS output')
    if output.exists() or work.exists():raise FileExistsError('Range preparation requires fresh output/work paths')
    work.mkdir(parents=True);output.parent.mkdir(parents=True,exist_ok=True)
    receipt=dict(schema_version=1,policy='reversible-power2-f32-v1',identity_seal_policy=IDENTITY_SEAL_POLICY,
        identity_guarantee='Checkpoint content equality; not snapshot isolation',identity_checks=[],status='running',
        start=utc_now(),source=str(source),output=str(output),input_state=copy.deepcopy(input_state),rows_per_block=ROWS,
        expected_source_sha256=expected_source_sha256,source_seal_basis='caller_expected_content_seal' if expected_source_sha256 else 'local_initial_observation_only',
        caller_owns_heavy_permit_and_disk_budget=True)
    try:
        _cancel(cancel_event);identity=_identity(source);receipt['source_identity_before']=identity
        source_sha=_checkpoint(source,identity,expected_source_sha256,'source_initial',receipt,cancel_event,force_hash=True,initial=True)
        receipt['source_sha256']=source_sha
        with source.open('rb') as f:
            if f.read(8)!=b'SIMPLE  ':raise FinishingRangeError('Only ordinary uncompressed primary FITS files are supported')
        with fits.open(source,mode='readonly',memmap=False,do_not_scale_image_data=True) as hdus:
            hdu=hdus[0];header=hdu.header.copy();shape,layout=_layout(header);_state(header,input_state,layout)
            stats=_empty_stats(shape)
            for sl in _slices(shape):_cancel(cancel_event);_accumulate(stats,_block(hdu,sl))
            before=_finish_stats(stats);receipt['before']=before
            if before['nonfinite_count'] or before['negative_count']:raise FinishingRangeError('Nonfinite/negative pixels cannot enter reversible range preparation')
            exponent=power2_exponent(before['maximum'])
            if exponent and input_state['signal_linearity']!='linear':raise FinishingRangeError('Nonlinear inputs cannot be range-scaled; choose an already normalized input')
            receipt.update(exponent=exponent,gain=math.ldexp(1.,-exponent),equation='working = ldexp(source, -exponent); source = ldexp(working, exponent)',units={'source_bunit':header.get('BUNIT'),'working_bunit':header.get('BUNIT') if exponent==0 else 'scaled relative','source_unit_multiplier_per_working_sample':math.ldexp(1.,exponent)},output_state=copy.deepcopy(input_state),source_hdu_count=len(hdus))
            if exponent==0:
                if identity_copy is None:
                    with source.open('rb') as src,output.open('xb') as dst:_copy_bytes(src,dst,cancel_event)
                    receipt['identity_copy']={'method':'exclusive_stream_copy','scope':'Whole serialized file; existing range checkpoints remain authoritative'}
                else:
                    copied=identity_copy(source,output,source_sha)
                    if (not isinstance(copied,dict) or copied.get('path')!=str(output)
                            or copied.get('sha256')!=source_sha):
                        raise FinishingRangeError('Identity-copy handoff differs from the sealed source/output')
                    receipt['identity_copy']=copied
            else:
                if 'BUNIT' in header:header['AF_ORGUN']=(str(header['BUNIT']),'Original documentary BUNIT before range copy')
                header['BUNIT']=('scaled relative','Explicit reversible working-copy numeric scale')
                header['AF_RNGE']=(exponent,'working samples = source samples * 2**(-n)')
                header['AF_RNGF']=(math.ldexp(1.,-exponent),'Working-copy processing gain, not detector gain')
                header.add_history('AstroFlow reversible F32 range copy; working=ldexp(source,-'+str(exponent)+'); original science baseline preserved. Numeric source units per working sample=2**'+str(exponent)+'.')
                for key in ('CHECKSUM','DATASUM'):
                    if key in header:del header[key]
                # StreamingHDU only owns this fresh exclusive file; no overwrite.
                with open(output,'ab+',opener=lambda path,flags:os.open(path,flags|os.O_CREAT|os.O_EXCL,0o600)) as dst:
                    stream=fits.StreamingHDU(dst,header)
                    try:
                        for sl in _slices(shape):
                            _cancel(cancel_event);a=_block(hdu,sl)
                            with np.errstate(under='ignore',over='ignore',invalid='ignore'):scaled=np.ldexp(a,-exponent);inverse=np.ldexp(scaled,exponent)
                            bad=int(np.count_nonzero(inverse.view('u4')!=a.view('u4')))
                            if not np.isfinite(scaled).all() or bad:
                                receipt['inverse_prewrite_failure']={'bit_mismatches_in_block':bad,'block_samples':int(a.size),'source_slice':str(sl)}
                                raise FinishingRangeError('Power-of-two scaling loses F32 sample bits; no approximate copy is accepted')
                            stream.write(scaled)
                        if not stream.writecomplete:raise FinishingRangeError('Incomplete streamed FITS primary')
                    finally:stream.close()
                if len(hdus)>1:
                    tail=hdus[1].fileinfo()['hdrLoc']
                    with source.open('rb') as src,output.open('ab') as dst:src.seek(tail);_copy_bytes(src,dst,cancel_event)
            _checkpoint(source,identity,source_sha,'source_after_write',receipt,cancel_event)
            output_identity=_identity(output);receipt['output_identity_initial']=output_identity
            # n==0 copies the entire file verbatim: its expected output digest
            # is already known, rather than adopted from this first readback.
            # A transformed file has no such prior output seal and stays strict.
            output_expected=source_sha if exponent==0 else None
            receipt.update(output_initial_expected_sha256=output_expected,
                output_initial_seal_basis='exact_byte_copy_of_sealed_source' if exponent==0 else 'unbound_transformed_output_initial_observation')
            output_sha=_checkpoint(output,output_identity,output_expected,'output_initial',receipt,cancel_event,force_hash=True,initial=True)
            receipt['output_sha256_initial']=output_sha
            _checkpoint(output,output_identity,output_sha,'output_before_inverse',receipt,cancel_event)
            after=_empty_stats(shape);mismatches=count=0
            with fits.open(output,mode='readonly',memmap=False,do_not_scale_image_data=True) as result:
                if _layout(result[0].header)!=(shape,layout) or len(result)!=len(hdus):raise FinishingRangeError('Serialized range copy changed geometry/encoding/HDU count')
                for sl in _slices(shape):
                    _cancel(cancel_event);a=_block(hdu,sl);b=_block(result[0],sl)
                    with np.errstate(under='ignore',over='ignore',invalid='ignore'):inverse=np.ldexp(b,exponent)
                    mismatches+=int(np.count_nonzero(inverse.view('u4')!=a.view('u4')));count+=a.size;_accumulate(after,b)
            receipt.update(after=_finish_stats(after),inverse=dict(sample_count=count,bit_mismatches=mismatches,scope='all serialized primary F32 samples; exact inverse uint32-bit equality including signed zero'))
            if mismatches:raise FinishingRangeError('Serialized copy fails the complete F32 inverse-bit proof')
        _cancel(cancel_event)
        _checkpoint(source,identity,source_sha,'source_final',receipt,cancel_event,force_hash=True)
        _checkpoint(output,output_identity,output_sha,'output_final',receipt,cancel_event,force_hash=True)
        if exponent==0 and output_sha!=source_sha:raise FinishingRangeError('The zero-exponent byte copy differs from its source')
        _checkpoint(source,identity,source_sha,'source_before_receipt',receipt,cancel_event)
        _checkpoint(output,output_identity,output_sha,'output_before_receipt',receipt,cancel_event)
        transitions=[c['phase'] for c in receipt['identity_checks'] if c.get('ctime_transition')]
        qualifications=[] if exponent==0 else ['Explicit reversible numeric range preparation; processing gain is not detector calibration. AutoSTF rendition is not scale-invariant.']
        if transitions:qualifications.append('File status time changed with verified identical full content and stable structure; checkpoint equality is not snapshot isolation.')
        last_source=next(c for c in reversed(receipt['identity_checks']) if c['path']==str(source))
        last_output=next(c for c in reversed(receipt['identity_checks']) if c['path']==str(output))
        receipt.update(status='validated',end=utc_now(),source_identity_after=last_source['observed_after'],output_identity_after=last_output['observed_after'],
            output_sha256=output_sha,source_unchanged=True,content_seal_verified=True,identity_transition_phases=transitions,
            applied=exponent>0,ancillary_scope='Nonprimary HDUs copied unchanged as opaque bytes; no semantic/ICC/scientific certification',qualifications=qualifications)
        _cancel(cancel_event);atomic_json(work/'receipt.json',receipt,immutable=True)
        return dict(output=output,receipt=receipt)
    except BaseException as exc:
        receipt.update(status='failed',end=utc_now(),error=str(exc),exception_type=type(exc).__name__)
        atomic_json(work/'failure-receipt.json',receipt,immutable=True)
        if isinstance(exc,(ResourceCancelled,KeyboardInterrupt,SystemExit)):raise
        raise FinishingRangeError(str(exc),receipt) from exc
