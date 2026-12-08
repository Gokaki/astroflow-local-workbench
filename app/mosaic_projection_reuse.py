"""Narrow source-bound reuse of complete L-anchor projection components.

Review reads JSON only. Execution owns heavy/all7, cancellable full hashes, header
checks and a new immutable receipt. It does not reuse geometry acceptance or
alter old jobs/arrays. No native, resampling or blend code is called here.
"""
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import re
import time
from astropy.io import fits
from astropy.wcs import WCS
from provenance import atomic_json, utc_now
from resources import heavy_stage, retained_native_admission

POLICY='projection-component-reuse-v1'
PROJECTION_POLICY='l-anchor-full-sip-chain-v1'
SAMPLER_POLICY='analytic-lanczos4-f64-v1'
KEYS=tuple(f'panel{i}_{b}' for i in (1,2) for b in 'LRGB')
TERMINAL={'completed','completed_with_warnings','failed','cancelled','interrupted'}
_RUN=re.compile(r'\d{8}-\d{6}-[0-9a-f]{6}')
_SHA=re.compile(r'[0-9a-f]{64}')


def _canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)


def _same(a,b):
    return _canonical(a)==_canonical(b)


def _digest(value):
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def _sha(value):
    if not isinstance(value,str) or not _SHA.fullmatch(value):raise ValueError('Missing exact SHA256')
    return value


def _pairs(items):
    out={}
    for key,value in items:
        if key in out:raise ValueError('Duplicate metadata key')
        out[key]=value
    return out


def _json(path):
    path=Path(path)
    with path.open('rb') as f:raw=f.read(16*1024*1024+1)
    if len(raw)>16*1024*1024:raise ValueError('Projection evidence exceeds capacity')
    value=json.loads(raw,object_pairs_hook=_pairs,parse_constant=lambda x:(_ for _ in ()).throw(ValueError('Nonfinite JSON')))
    if not isinstance(value,dict):raise ValueError('Projection evidence must be a JSON object')
    _canonical(value)
    return value,hashlib.sha256(raw).hexdigest()


def _owned(run,relative):
    p=Path(relative)
    if p.is_absolute() or '..' in p.parts:raise ValueError('Owned relative artifact required')
    resolved=(run/p).resolve()
    if not resolved.is_relative_to(run.resolve()) or resolved==run.resolve():raise ValueError('Artifact escapes its owner run')
    return resolved


def _domain_bindings(config):
    parents=config['mosaic_parents']
    if not isinstance(parents,list) or len(parents)!=2:raise ValueError('Two canonical parents required')
    out={}
    for i,p in enumerate(parents,1):
        if set(p['sources'])!=set('LRGB'):raise ValueError('Complete LRGB parents required')
        for band,s in p['sources'].items():
            key=f'panel{i}_{band}'
            if s['key']!=key:raise ValueError('Canonical source key differs')
            out[key]=s['domain_binding']
    return out


def _semantic(config,basis,relative,grid,sampler_build):
    if set(config['source_bindings'])!=set(KEYS) or set(relative)!=set(KEYS):raise ValueError('Exact eight source bindings required')
    for value in config['source_bindings'].values():_sha(value['expected_sha256'])
    if sampler_build.get('policy')!=SAMPLER_POLICY:raise ValueError('Unreviewed sampler policy')
    for k in ('library_sha256','source_sha256','bridge_sha256'):_sha(sampler_build[k])
    shape=grid['shape']
    if not isinstance(shape,list) or len(shape)!=2 or any(type(v)!=int or v<=0 for v in shape):raise ValueError('Invalid union shape')
    _sha(grid['grid_sha256'])
    return {'projection_policy':PROJECTION_POLICY,'sampler_policy':SAMPLER_POLICY,
            'source_bindings':config['source_bindings'],
            'parent_ids':[p['job_id'] for p in config['mosaic_parents']],
            'domain_bindings':_domain_bindings(config),'basis':basis,'relative':relative,
            'grid':grid,'sampler_build':sampler_build}


def _proof_semantic(proof):
    # Only namespace paths differ between two deterministic domain generations.
    return {k:v for k,v in proof.items() if k not in {'domain_path','sequence_path','crop_receipt_path'}}


def _descriptor(project,run,config,basis,relative,grid,sampler_build):
    semantic=_semantic(config,basis,relative,grid,sampler_build)
    status,status_sha=_json(run/'status.json')
    if status.get('status') not in TERMINAL:raise ValueError('Projection owner is not terminal')
    execution,execution_sha=_json(run/'execution.json')
    if execution.get('job_kind')!='mosaic':raise ValueError('Origin is not a typed mosaic')
    oldsemantic=_semantic(execution,execution['mosaic_anchor_basis'],execution['mosaic_relative_bindings'],grid,sampler_build)
    if not _same(oldsemantic,semantic):raise ValueError('Source or geometry semantic key changed')
    stage=run/'mosaic_anchor_projection'
    receipt,receipt_sha=_json(stage/'receipt.json')
    if (receipt.get('status')!='projected_pending_independent_geometry' or receipt.get('error')
            or receipt.get('policy')!=PROJECTION_POLICY or receipt.get('sampler')!=SAMPLER_POLICY
            or type(receipt.get('scientific_interpolation_passes')) is not int
            or receipt['scientific_interpolation_passes']!=1
            or set(receipt.get('sources',{}))!=set(KEYS) or set(receipt.get('panels',{}))!=set(KEYS)):
        raise ValueError('Origin projection component is incomplete or unsupported')
    for actual,expected in ((receipt['anchors'],basis),(receipt['relative_geometry'],relative),
                            (receipt['grid'],grid),(receipt['sampler_build'],sampler_build)):
        if not _same(actual,expected):raise ValueError('Projection mapping/version differs')
    admission,admission_sha=_json(stage/'admission.json')
    entries=admission.get('registries',[])
    if (admission.get('status')!='passed' or admission.get('permit_held') is not True
            or admission.get('signals_sent') is not False or len(entries)!=7
            or any(e.get('status')!='clear' or not isinstance(e.get('path'),str) for e in entries)
            or len({e['path'] for e in entries})!=7):raise ValueError('Origin lacks verified all7 admission')
    domains={};panels={}
    for key in KEYS:
        source=receipt['sources'][key];binding=config['source_bindings'][key]
        if (source.get('unchanged') is not True or source.get('domain_unchanged') is not True
                or not _same(source['before'],source['after'])
                or not _same(source['domain_before'],source['domain_after'])
                or source['before']['sha256']!=binding['expected_sha256']
                or Path(source['before']['path']).resolve()!=Path(binding['path']).resolve()):
            raise ValueError('Origin source/domain audit did not finish unchanged')
        proofpath=_owned(run,f'mosaic_domains/{key}.json')
        proof,proof_sha=_json(proofpath)
        domainpath=_owned(run,f'mosaic_domains/{key}.fit')
        db=semantic['domain_bindings'][key]
        if (proof.get('domain_sha256')!=source['domain_before']['sha256']
                or Path(proof.get('domain_path','')).resolve()!=domainpath
                or Path(source['domain_before']['path']).resolve()!=domainpath
                or proof.get('image_sha256',proof.get('cropped_image_sha256'))!=binding['expected_sha256']
                or proof.get('sequence_sha256')!=db.get('sequence_sha256')
                or proof.get('crop_receipt_sha256')!=db.get('crop_receipt_sha256')
                or not _same(proof.get('reference_shape'),db['reference_shape'])):
            raise ValueError('Origin domain proof is not bound to canonical selected exposures')
        domains[key]={'receipt_relative':str(proofpath.relative_to(run)), 'receipt_sha256':proof_sha,
                      'semantic':_proof_semantic(proof)}
        item=receipt['panels'][key]
        for field,name in (('image',key+'.fit'),('valid_mask',key+'_domain.fit')):
            if Path(item[field]).resolve()!=_owned(run,'mosaic_anchor_projection/'+name):raise ValueError('Unexpected origin output path')
        if item['source_sha256']!=binding['expected_sha256']:raise ValueError('Output source differs')
        _sha(item['image_sha256']);_sha(item['mask_sha256'])
        panels[key]=deepcopy(item)
    return {'policy':POLICY,'origin_run_id':run.name,
            'origin_receipt_relative':'mosaic_anchor_projection/receipt.json','origin_receipt_sha256':receipt_sha,
            'origin_execution_sha256':execution_sha,'origin_status_sha256':status_sha,
            'origin_admission_sha256':admission_sha,'semantic':deepcopy(semantic),
            'semantic_sha256':_digest(semantic),'domains':domains,'panels':panels,
            'qualifications':deepcopy(receipt.get('qualifications',[])),
            'scope':'Reuse complete computed projection only; prior failed/cancelled job and all prior QA remain unchanged.'}


def bind_reusable_projection(project,config,basis,relative,grid,sampler_build):
    """Metadata-only deterministic newest eligible component; malformed ones skipped."""
    project=Path(project).resolve()
    _semantic(config,basis,relative,grid,sampler_build)  # Invalid current request is not a cache miss.
    for run in sorted((project/'runs').iterdir(),reverse=True):
        if not _RUN.fullmatch(run.name) or not run.is_dir() or run.is_symlink():continue
        try:return _descriptor(project,run,config,basis,relative,grid,sampler_build)
        except (OSError,ValueError,KeyError,TypeError,IndexError):continue
    return None


def _identity(path,check):
    path=Path(path);before=path.stat()
    s=(before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns)
    digest=hashlib.sha256()
    with path.open('rb') as f:
        while True:
            check();block=f.read(1024*1024)
            if not block:break
            digest.update(block)
    after=path.stat()
    if s!=(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns):raise ValueError('Content changed while verifying reuse')
    return {'path':str(path.resolve()),'device':s[0],'inode':s[1],'bytes':s[2],'mtime_ns':s[3],'sha256':digest.hexdigest()}


def _header(path,shape,grid,mask):
    hdr=fits.getheader(path,0)
    if (hdr.get('NAXIS')!=2 or [hdr.get('NAXIS2'),hdr.get('NAXIS1')]!=shape
            or hdr.get('BITPIX')!=(8 if mask else -32)
            or hdr.get('BSCALE',1)!=1 or hdr.get('BZERO',0)!=0):raise ValueError('Reused artifact encoding/grid shape changed')
    expected_wcs=WCS(fits.Header(grid['wcs_header']),naxis=2)
    current_wcs=WCS(hdr,naxis=2)
    if (list(expected_wcs.wcs.ctype)!=['RA---TAN','DEC--TAN']
            or list(current_wcs.wcs.ctype)!=['RA---TAN','DEC--TAN']
            or expected_wcs.has_distortion or current_wcs.has_distortion):
        raise ValueError('Reused output requires the reviewed static celestial TAN grid')
    expected=dict(expected_wcs.to_header(relax=True))
    current=dict(current_wcs.to_header(relax=True))
    # WCSLIB also serializes observation dates. They do not define this static
    # two-axis RA/Dec TAN mapping. Do not use the broad ANCILLARY comparison flag:
    # it would also ignore frame metadata such as EQUINOX that we retain here.
    for field in ('DATE-OBS','MJD-OBS','DATE-AVG','MJD-AVG'):
        expected.pop(field,None);current.pop(field,None)
    if not _same(expected,current):raise ValueError('Reused artifact WCS changed')


def reuse_projection(job,desc,images,source_domains,basis,relative,grid,sampler_build):
    """Validate exactly the reviewed component and return old readonly pixels + NEW receipt.

    No candidate substitution/digest refresh. Caller still runs fresh all-band QA.
    The finally closeout is uncancellable integrity IO, preserving the first error.
    """
    project=job.dir.parent.parent.resolve();stage=job.dir/'mosaic_projection_reuse';stage.mkdir(exist_ok=False)
    started=time.perf_counter();failure=None;tracked={}
    record={'policy':POLICY,'started':utc_now(),'status':'verifying','origin_run_id':desc.get('origin_run_id'),
            'origin_receipt_relative':desc.get('origin_receipt_relative'),
            'origin_receipt_sha256':desc.get('origin_receipt_sha256'),'audits':{},
            'scientific_interpolation_passes':1,'new_interpolation_passes':0,
            'qualifications':deepcopy(desc.get('qualifications',[]))}
    entered=False
    try:
        with heavy_stage(cancel_event=job.cancel_event,label='Verify saved mosaic projection'):
            entered=True
            try:
                retained_native_admission(stage/'admission.json',project=project)
                job.check_cancel()
                if not isinstance(desc.get('origin_run_id'),str) or not _RUN.fullmatch(desc['origin_run_id']):raise ValueError('Invalid reviewed projection owner')
                origin=_owned(project/'runs',desc['origin_run_id'])
                fresh=_descriptor(project,origin,job.config,basis,relative,grid,sampler_build)
                if not _same(fresh,desc):raise ValueError('Saved projection evidence changed; review again')
                if set(images)!=set(KEYS) or set(source_domains)!=set(KEYS):raise ValueError('Exact current eight SCI/domain sources required')
                for key in KEYS:
                    job.check_cancel();binding=job.config['source_bindings'][key];spec=source_domains[key]
                    if Path(images[key]).resolve()!=Path(binding['path']).resolve():raise ValueError('Current SCI path differs')
                    if spec.get('kind')!='binary_mask':raise ValueError('Independent current binary source domain required')
                    proof,proofsha=_json(spec['receipt_path'])
                    if (proofsha!=spec['receipt_sha256'] or proof.get('domain_sha256')!=spec['sha256']
                            or Path(proof.get('domain_path','')).resolve()!=Path(spec['path']).resolve()
                            or not _same(_proof_semantic(proof),desc['domains'][key]['semantic'])):
                        raise ValueError('Current domain generation differs from the saved projection')
                    for role,path,expected in (('source',images[key],binding['expected_sha256']),('domain',spec['path'],spec['sha256'])):
                        ident=_identity(path,job.check_cancel)
                        if ident['sha256']!=expected:raise ValueError('Current source/domain content changed')
                        token=key+':'+role;tracked[token]=ident;record['audits'][token]={'before':ident}
                    panel=desc['panels'][key]
                    for role,path,expected in (('image',panel['image'],panel['image_sha256']),('mask',panel['valid_mask'],panel['mask_sha256'])):
                        ident=_identity(path,job.check_cancel)
                        if ident['sha256']!=expected:raise ValueError('Saved projected image or mask changed')
                        token=key+':'+role;tracked[token]=ident;record['audits'][token]={'before':ident}
                        _header(path,grid['shape'],grid,role=='mask')
                job.check_cancel()
                record.update(status='reused_pending_independent_geometry',semantic_sha256=desc['semantic_sha256'],
                              grid=deepcopy(grid),panels=deepcopy(desc['panels']))
            except BaseException as exc:
                failure=exc;record.update(status='failed',error=str(exc),error_type=type(exc).__name__)
            finally:
                for token,before in tracked.items():
                    try:
                        after=_identity(before['path'],lambda:None)
                        record['audits'][token].update(after=after,unchanged=_same(before,after))
                        if not _same(before,after):raise ValueError('Reused source/artifact changed during verification')
                    except BaseException as exc:
                        record.setdefault('after_audit_errors',[]).append({'artifact':token,'error':str(exc),'error_type':type(exc).__name__})
                        record['status']='failed'
                        if failure is None:failure=exc;record.update(error=str(exc),error_type=type(exc).__name__)
                if failure is None:
                    try:job.check_cancel()
                    except BaseException as exc:
                        failure=exc;record.update(status='failed',error=str(exc),error_type=type(exc).__name__)
                record.update(finished=utc_now(),wall_seconds=time.perf_counter()-started)
                atomic_json(stage/'receipt.json',record,immutable=True)
    except BaseException as exc:
        if not entered:
            record.update(status='failed',error=str(exc),error_type=type(exc).__name__,finished=utc_now(),wall_seconds=time.perf_counter()-started)
            atomic_json(stage/'receipt.json',record,immutable=True)
        raise
    if failure:raise failure
    return {'grid':deepcopy(grid),'panels':deepcopy(desc['panels']),'receipt':str(stage/'receipt.json')}
