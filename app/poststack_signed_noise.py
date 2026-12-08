"""OFFLINE candidate: signed F32 noise only. No PI range-rule change.

Caller owns canonical family/source binding, shared heavy/all-seven admission,
Job lifecycle/source-after audit and final report publication. No import acts.
Native execution requires reviewed Job.command env_overrides support; no wrapper,
existing-host IPC, hidden clipping/offset or automatic retries.
"""
from workbench_config import configured_path
from contextlib import ExitStack
from copy import deepcopy
from decimal import Decimal, localcontext
from pathlib import Path
import hashlib
import inspect
import json
import math
import os
import re
import time

from poststack_quality import build_metric
from poststack_native import (NativeEvidenceError, NativeOwnershipError, component_plan,
                              _audit, _hash, _runner, _bounded_bytes, _cfa_metadata, OUTPUT_COMPONENT_QUALIFICATION)
from provenance import atomic_json

POLICY='poststack-signed-siril-bgnoise-output-components-v2'
ESTIMATOR='siril.bgnoise.fnnoise1.float.1.4.4'
SIRIL=str(configured_path('SIRIL', 'unconfigured/siril-cli'))
LOCALE={'LC_ALL':'C','LANG':'C'}
QUALIFICATION=('Siril row-difference background-noise estimate in current stored intensity units, '
               'not electrons, SNR, calibrated sky variance or proof of no gradient. '
               'Zero/NaN exclusion, horizontal correlations and processing history affect interpretation.')
ROW=re.compile(r'Background noise value \(channel: #(?P<channel>\d+)\): '
               r'(?P<display>[+-]?(?:\d+\.\d{3}|inf|nan)) '
               r'\((?P<token>[+-]?(?:\d\.\d{3}e[+-]\d{2,3}|inf|nan))\)\s*$')
ANSI=re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')


class SignedNoiseError(NativeEvidenceError):
    pass


class SignedEncodingUnsupported(SignedNoiseError):
    """Known encoding limitation, detected before a measurement copy exists."""
    pass


def parse_bgnoise(text, channels):
    """One fresh image/bgnoise command only; exact indexed channel membership.

    Four-significant-digit token is the measurement wire, not hidden full native
    precision. Structural ambiguity rejects the wire; zero/nonfinite/negative
    values are explicitly unavailable per channel. No JSON-repair path.
    """
    if not isinstance(text,str) or len(text.encode('utf-8'))>64*1024**2:
        raise SignedNoiseError('Bounded native console text required')
    if channels not in (['Mono'],['R','G','B']):
        raise SignedNoiseError('Exact mono or canonical RGB channel mapping required')
    rows=[]
    for original in text.splitlines():
        line=ANSI.sub('',original)
        if 'Error: statistics computation failed.' in line:
            raise SignedNoiseError('Native statistics computation failed')
        if 'Background noise value' not in line:continue
        match=ROW.search(line)
        if not match:raise SignedNoiseError('Native bgnoise line format changed')
        rows.append(match.groupdict())
    if [int(r['channel']) for r in rows]!=list(range(len(channels))):
        raise SignedNoiseError('Missing, duplicate, reordered or unexpected native noise channels')
    results=[]
    for name,row in zip(channels,rows):
        token=row['token'];value=None;resolution=None;reason='Native noise token is zero, negative or nonfinite; no applicable positive noise estimate.'
        if token.lower().lstrip('+-') not in ('nan','inf'):
            exponent=int(token.split('e')[1]);decimal=Decimal(token)
            if -324<=exponent<=308:
                value=float(decimal)
                with localcontext() as context:
                    context.prec=32;resolution=format(Decimal(1).scaleb(exponent-3),'f')
                if not math.isfinite(value) or value<=0:value=None
            if value is not None:reason='Native F32 row-difference background-noise estimate; rounded console value, not SNR.'
        results.append({'id':name,'native_channel':int(row['channel']),'raw_token':token,
            'display_16bit_style_token':row['display'],'value':value,
            'status':'qualified' if value is not None else 'unavailable','reason':reason,
            'rounding_resolution':resolution,'significant_digits':4,
            'precision_scope':'C printf %.3e token only; no full binary noise value or statistical uncertainty is exported.'})
    return results


def _locale_contract(job):
    try:parameter=inspect.signature(job.command).parameters.get('env_overrides')
    except (TypeError,ValueError):parameter=None
    if parameter is None or parameter.kind not in (inspect.Parameter.POSITIONAL_OR_KEYWORD,inspect.Parameter.KEYWORD_ONLY):
        raise SignedNoiseError('Owned Job.command needs reviewed env_overrides support before native launch; no locale wrapper/fallback was used.')


def _source_preserved(job, artifact):
    if _hash(artifact['path'],job)!=artifact['sha256']:
        raise SignedNoiseError('Source content changed during signed-noise analysis')


def _copy_preserved(job, copy):
    if _hash(copy['path'],job)!=copy['sha256']:
        raise SignedNoiseError('Signed measurement copy changed after exact readback/native measurement')


def measurement_copy(job, artifact, work, *, rows=128):
    """Minimal mono/RGB F32 primary, serialized channel-major and all-bit readback.

    Only generated controls have exercised this candidate. Signed values and
    negative zero are copied exactly; no PCL/NOISE/DATAMAX/CFA/ICC source cards
    propagate. Original header is not rewritten. BUNIT retained as declared only.
    """
    import numpy as np
    from astropy.io import fits
    from resources import require_disk
    if type(rows) is not int or not 1<=rows<=128:raise SignedNoiseError('Bounded row count required')
    h,w=artifact['spatial_shape'];names=['R','G','B'] if artifact['layout']=='RGB' else ['Mono']
    if w*16>64*1024**2:raise SignedNoiseError('Source row exceeds bounded Python copy budget')
    rows=min(rows,max(1,(64*1024**2)//(w*16)))
    target=work/'measurement.fit';source=Path(artifact['path']);statistics=[]
    with fits.open(source,mode='readonly',memmap=False,do_not_scale_image_data=True,lazy_load_hdus=True) as hdus:
        image=hdus[0];header=image.header
        shape=[header.get('NAXIS'+str(i)) for i in range(header.get('NAXIS',0),0,-1)]
        allowed=[[3,h,w]] if len(names)==3 else [[h,w],[1,h,w]]
        if shape not in allowed:raise SignedNoiseError('Current source geometry differs from canonical mono/RGB primary')
        if header.get('BITPIX')!=-32 or type(header.get('BSCALE',1)) is bool or type(header.get('BZERO',0)) is bool or header.get('BSCALE',1)!=1 or header.get('BZERO',0)!=0:
            raise SignedEncodingUnsupported('This noise route supports unscaled primary F32 only; original encoding is retained. Sampling and exposure analysis can continue; no automatic precision conversion.')
        acquisition_metadata,why=_cfa_metadata(header,artifact,shape)
        if why:raise SignedNoiseError(why)
        require_disk(h*w*len(names)*4+128*1024**2,path=work)
        minimal=fits.Header({'SIMPLE':True,'BITPIX':-32,'NAXIS':3 if len(names)==3 else 2,'NAXIS1':w,'NAXIS2':h})
        if len(names)==3:minimal['NAXIS3']=3
        if isinstance(header.get('BUNIT'),str):minimal['BUNIT']=header['BUNIT']
        minimal['HISTORY']='Exact stored component samples for noise measurement; no scaling or inherited noise estimates.'
        omitted=[k for k in header if k not in {'SIMPLE','BITPIX','NAXIS','NAXIS1','NAXIS2','NAXIS3','BUNIT'}]
        with open(target,'ab+',opener=lambda path,flags:os.open(path,flags|os.O_CREAT|os.O_EXCL,0o600)) as stream:
            writer=fits.StreamingHDU(stream,minimal)
            try:
                # Outer channel loop is essential: FITS payload is channel-major.
                for i,name in enumerate(names):
                    stats={'id':name,'sample_count':str(h*w),'zero_count':0,'negative_count':0,'over_one_count':0,'minimum':None,'maximum':None}
                    for y in range(0,h,rows):
                        job.check_cancel();sl=(slice(y,min(y+rows,h)),slice(None))
                        block=np.asarray(image.section[(i,*sl)] if len(shape)==3 else image.section[sl],dtype=np.float32)
                        if not np.isfinite(block).all():raise SignedNoiseError('Nonfinite source samples; no signed-noise measurement launched')
                        stats['zero_count']+=int(np.count_nonzero(block==0));stats['negative_count']+=int(np.count_nonzero(block<0));stats['over_one_count']+=int(np.count_nonzero(block>1))
                        lo,hi=float(block.min()),float(block.max());stats['minimum']=lo if stats['minimum'] is None else min(stats['minimum'],lo);stats['maximum']=hi if stats['maximum'] is None else max(stats['maximum'],hi)
                        writer.write(block)
                    statistics.append({k:str(v) if k.endswith('_count') else v for k,v in stats.items()})
                if not writer.writecomplete:raise SignedNoiseError('Incomplete serialized signed measurement primary')
            finally:writer.close()
    mismatches={n:0 for n in names}
    with fits.open(source,memmap=False,do_not_scale_image_data=True,lazy_load_hdus=True) as original, fits.open(target,memmap=False,do_not_scale_image_data=True,lazy_load_hdus=True) as copied:
        for i,name in enumerate(names):
            for y in range(0,h,rows):
                job.check_cancel();sl=(slice(y,min(y+rows,h)),slice(None))
                a=np.asarray(original[0].section[(i,*sl)] if len(shape)==3 else original[0].section[sl],dtype=np.float32)
                b=np.asarray(copied[0].section[(i,*sl)] if len(names)==3 else copied[0].section[sl],dtype=np.float32)
                mismatches[name]+=int(np.count_nonzero(a.view('u4')!=b.view('u4')))
        final_keys=set(copied[0].header)
        if final_keys-{'SIMPLE','BITPIX','NAXIS','NAXIS1','NAXIS2','NAXIS3','BUNIT','HISTORY'}:
            raise SignedNoiseError('Unexpected inherited measurement header')
    if any(mismatches.values()):raise SignedNoiseError('Serialized signed measurement samples differ from source bits')
    _source_preserved(job,artifact)
    return {'path':str(target),'sha256':_hash(target,job),'shape':[3,h,w] if len(names)==3 else [h,w],
            'components':statistics,'bit_mismatches':{k:str(v) for k,v in mismatches.items()},'rows_per_block':rows,
            'source_sha256':artifact['sha256'],'source_acquisition_metadata':deepcopy(acquisition_metadata),
            'omitted_source_header_keywords':omitted,
            'header_policy':'Only structural cards, declared BUNIT and generated HISTORY; no DATAMAX/scaling/CFA/ICC/inherited-noise cards.',
            'numeric_operation':'none; exact signed F32 samples, including negative zero, read back bit for bit'}


def _metrics(artifact, names, parsed, evidence, reason=None):
    values={p['id']:p for p in parsed};result=[]
    for name in names:
        entry=values.get(name,{});value=entry.get('value');status=entry.get('status','unavailable')
        result.append(build_metric(metric_id=name+'.siril_bgnoise',kind='noise',estimator_id=ESTIMATOR,
            value=value,status=status,unit='native_intensity',scope={'domain':'full_image','channel':name,'evidence':evidence},
            sample_count=str(artifact['spatial_shape'][0]*artifact['spatial_shape'][1]),
            sample_count_basis='Input component canvas; native accepted row/difference count is not exported.',
            native_noise_sample_count=None,reason=reason or entry['reason'],assumptions=[OUTPUT_COMPONENT_QUALIFICATION,QUALIFICATION],source_evidence=evidence,
            noise_details={'raw_token':entry.get('raw_token'),'rounding_resolution':entry.get('rounding_resolution'),
                'significant_digits':entry.get('significant_digits'),'precision_scope':entry.get('precision_scope'),
                'direction':'horizontal row first differences','physical_whole_image_snr':False}))
    return result


def analyze_signed_noise(job,artifact,*,work_name='signed-noise',rows=128):
    """Detached supplemental noise metrics; no PI, image publication or retry.

    job.command must explicitly support env_overrides. Caller publishes only after
    its final source audit. Source/copy mutation and ownership uncertainty are
    fatal; ordinary native/wire failures remain unavailable noise only.
    """
    if not isinstance(work_name,str) or not re.fullmatch('[a-z0-9][a-z0-9-]{0,63}',work_name):raise SignedNoiseError('Owned work leaf required')
    plan=component_plan(artifact);job.check_cancel();names=plan['components'];work=Path(job.dir)/work_name
    work.mkdir(exist_ok=False);start=time.perf_counter_ns()
    result={'policy':POLICY,'estimator_id':ESTIMATOR,'artifact':deepcopy(artifact),
        'qualifications':list(dict.fromkeys(artifact.get('qualifications',[])+[plan['measurement_qualification'],QUALIFICATION])),
        'measurement_scope':deepcopy(plan['measurement_scope']),
        'locale_overrides':dict(LOCALE),'metrics':[],'status':'unavailable','timings':[]}
    if artifact['signal_linearity']!='linear':
        result['qualifications'].append('Scientific signal linearity is '+artifact['signal_linearity']+'; processed intensity/noise does not certify linear photometry.')
    try:
        if not plan['supported']:
            result['metrics']=_metrics(artifact,names,[],[],plan['reason'])
        else:
            _locale_contract(job);_audit(job,artifact)
            copy_start=time.perf_counter_ns();copy=measurement_copy(job,artifact,work,rows=rows)
            result['measurement_copy']=copy
            result['qualifications']=list(dict.fromkeys(result['qualifications']+copy.get('source_acquisition_metadata',{}).get('qualifications',[])))
            result['timings'].append({'stage':'exact_measurement_copy_and_readback','wall_seconds':(time.perf_counter_ns()-copy_start)/1e9})
            _copy_preserved(job,copy);job.check_cancel()
            path=str(Path(copy['path']))
            if any(ord(c)<32 for c in path):raise SignedNoiseError('Control characters in owned script path are unsupported')
            script=work/'noise.ssf';ini=work/'siril.ini';log=work/'siril.log'
            with script.open('x') as f:f.write('requires 1.4.4\nset32bits\nsetext fit\nload '+json.dumps(path,ensure_ascii=False)+'\nbgnoise\nclose\n')
            with ini.open('x') as f:f.write('[core]\n')
            argv=[SIRIL,'-d',str(work),'-s',str(script),'-i',str(ini)]
            result['native_request']={'argv':argv,'script_sha256':_hash(script,job),'ini_sha256':_hash(ini,job),'env_overrides':dict(LOCALE),'timeout_seconds':900}
            parsed=[];native_start=time.perf_counter_ns()
            try:
                job.command(argv,work,log,timeout=900,env_overrides=dict(LOCALE))
                runner=_runner(job,log);raw=_bounded_bytes(log,64*1024**2);digest=hashlib.sha256(raw).hexdigest()
                if _hash(log,job)!=digest:raise SignedNoiseError('Noise console changed between parse bytes and seal')
                text=raw.decode('utf-8')
                if not re.search(r'\bsiril\s+1\.4\.4(?:\s|$)',text,re.I):raise SignedNoiseError('Native banner is not verified Siril 1.4.4')
                if 'Script execution failed' in text or 'Exiting batch processing' in text:raise SignedNoiseError('Siril script did not complete successfully')
                if runner['record'].get('env_overrides')!=LOCALE:raise SignedNoiseError('Registered runner does not attest the requested private locale overrides')
                parsed=parse_bgnoise(text,names)
                result.update(native_receipt=runner,console={'relative':log.relative_to(Path(job.dir)).as_posix(),'sha256':digest},parsed=parsed)
                evidence=[result['console']['relative']+'#sha256='+digest]
                result['metrics']=_metrics(artifact,names,parsed,evidence)
                result['status']='qualified' if any(x['value'] is not None for x in parsed) else 'unavailable'
            except Exception as exc:
                job.check_cancel()
                if isinstance(exc,NativeOwnershipError) or (getattr(job,'native_process',None) and job.native_process.get('status') in ('running_descendants','inspection_failed')):raise
                result['native_error']={'type':type(exc).__name__,'message':str(exc),'raw_files_retained':True}
                result['metrics']=_metrics(artifact,names,[],[], 'Signed native noise unavailable: '+str(exc))
            finally:result['timings'].append({'stage':'native_command_and_wire','wall_seconds':(time.perf_counter_ns()-native_start)/1e9})
            # No copy/source failure is downgraded to an unavailable measurement.
            _copy_preserved(job,copy);_source_preserved(job,artifact)
        job.check_cancel();result['total_wall_seconds']=(time.perf_counter_ns()-start)/1e9
        path=work/'receipt.json';atomic_json(path,result,immutable=True)
        return {**result,'receipt_path':str(path),'receipt_sha256':_hash(path,job)}
    except SignedEncodingUnsupported as exc:
        # Only this pre-copy encoding boundary is an ordinary unavailable metric.
        # Geometry, source/copy integrity, cancellation and ownership remain fatal.
        job.check_cancel();_source_preserved(job,artifact)
        result.update(status='unavailable',reason=str(exc),total_wall_seconds=(time.perf_counter_ns()-start)/1e9)
        result['metrics']=_metrics(artifact,names,[],[],str(exc))
        path=work/'receipt.json';atomic_json(path,result,immutable=True)
        return {**result,'receipt_path':str(path),'receipt_sha256':_hash(path,job)}
    except BaseException as exc:
        result.update(status='failed' ,error={'type':type(exc).__name__,'message':str(exc)})
        atomic_json(work/'failure-receipt.json',result,immutable=True);raise
