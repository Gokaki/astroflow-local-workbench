#!/usr/bin/env python3
"""Loopback-only AstroFlow server; no shell-command endpoint or original-file writes."""
from workbench_config import REPOSITORY, configured_path
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from copy import deepcopy
from contextlib import contextmanager
from urllib.parse import urlparse, unquote, parse_qs
import argparse
import collections
import hmac
import hashlib
import re
import json
import mimetypes
import os
import secrets
import shutil
import subprocess
import threading
import time
import traceback
import uuid
import webbrowser

from catalog import PROJECT, ARCHIVE, DISCOVERY_ROOT, scan, describe
from engine import RUNS, JOBS, SIRIL, PI, MODES, validate, start_job
from planner import recommend,recommend_v2
from doctor import PROBE_STATUS,probe_tools
from schema import ui_schema,normalize_recipe,recipe_hash,RecipeError
from preflight import check_recipe,PREFLIGHTS,APPROXIMATE_CALIBRATION_READY,LRGB2_READY
from calibration_candidates import CALIBRATION_CANDIDATES_READY
from calibration_metadata_jobs import CalibrationMetadataUpgrades,MetadataUpgradeBusy,CALIBRATION_METADATA_READY
from catalog_upgrade import metadata_generation
from archive_operations import ArchiveOperations,ArchiveBusy,ARCHIVE_PREPARATION_READY
from archive_sources import publish_prepared_archive
from source_inspection import SOURCE_INSPECTION_READY,prepare_source_inspection
from poststack_jobs import POSTSTACK_QUALITY_READY,prepare_poststack_quality,review_digest,load_poststack_report,comparison_candidates
from mosaic_jobs import MOSAIC_READY,SHARED_MOSAIC_READY,prepare_mosaic,review_digest as mosaic_review_digest,request_digest as mosaic_request_digest
from retained_shared_result import RETAINED_SHARED_RESULT_READY, list_retained_shared_results
from photometric_mosaic import PHOTOMETRIC_GMM_READY
from pixinsight_adapter import capability_list,pipeline_capability_list
from provenance import atomic_json,sha256_file
from linear_postprocess_jobs import LINEAR_POSTPROCESS_READY,LINEAR_MONO_POSTPROCESS_READY,prepare_linear_postprocess,review_digest as linear_review_digest,request_digest as linear_request_digest
from scientific_primary_copy import SCIENTIFIC_PRIMARY_COPY_READY,prepare_scientific_primary_copy,review_digest as primary_copy_review_digest,request_digest as primary_copy_request_digest
from job_lifecycle import effective_saved_state

TOKEN=secrets.token_urlsafe(32)
INSTANCE_ID=uuid.uuid4().hex


def service_identity():
    canonical_project=str(PROJECT.resolve())
    return {'application_id':'astroflow.local','protocol_schema':2,
            'project_path':canonical_project,
            'project_id':hashlib.sha256(canonical_project.encode('utf-8')).hexdigest(),
            'instance_id':INSTANCE_ID,'pid':os.getpid(),'ready':True}

ROOTS_FILE=PROJECT/'diagnostics/imported-roots.json'
ALLOWED=[ARCHIVE,PROJECT]
if ROOTS_FILE.exists():
    try:
        for root in json.loads(ROOTS_FILE.read_text()):
            p=Path(root).resolve()
            if p.is_dir() and p not in ALLOWED:ALLOWED.append(p)
    except (ValueError,OSError):pass
REQUEST_LOCK=threading.RLock()
REQUEST_FILE=PROJECT/'diagnostics/request-identities.json'
REQUESTS={}
if REQUEST_FILE.exists():
    try:REQUESTS=json.loads(REQUEST_FILE.read_text())
    except (ValueError,OSError):pass
CATALOG=json.loads((PROJECT/'docs/catalog.json').read_text()) if (PROJECT/'docs/catalog.json').exists() else {'files':[],'errors':[]}
CAT_LOCK=threading.Lock()
SCAN_STATUS={'running':False}
ANALYSES={}


def preflight_qualifications_match(saved,fresh):
    """Compare canonical execution qualifications, not browser-rounded records.

    Their order is immaterial. A fresh source identity alone cannot establish
    that a previously reviewed ticket still carries all current limitations.
    """
    def canonical(entry):
        config=entry['execution']
        if not isinstance(config,dict):raise ValueError('Invalid execution record')
        values=config.get('scientific_qualifications',[])
        if not isinstance(values,list) or any(not isinstance(v,dict) for v in values):
            raise ValueError('Invalid scientific qualifications')
        return {json.dumps(v,sort_keys=True,ensure_ascii=False,allow_nan=False) for v in values}
    try:return canonical(saved)==canonical(fresh)
    except (KeyError,TypeError,ValueError):return False


def capabilities():
    p=PROJECT/'docs/plugin-verification.json'
    # Current verified native adapter is authoritative; preserve old probes as
    # historical files, never let a prior empty-profile test override it.
    plugins={row['id']:{'verified':row['status']=='verified_execution','reason':row['reason'],
                       'capability_revision':row.get('capability_revision')} for row in capability_list() if row['id'] in {'BlurXTerminator','NoiseXTerminator','StarXTerminator'}}
    return {'siril':{'installed':SIRIL.exists(),'version':'1.4.4'},
            'pixinsight':{'installed':PI.exists(),'version':'1.9.3'},
            'plugins':plugins,'free_bytes':shutil.disk_usage(PROJECT).free,
            'catalog_files':len(CATALOG['files']),'catalog_errors':len(CATALOG.get('errors',[])),
            'finishing':capability_list(),'pipeline':pipeline_capability_list(),
            'resource_policy':'One shared heavy stage; original files retained'}


def jobs():
    states={};owner_cache={}
    for path in RUNS.glob('*/status.json'):
        try:
            state=json.loads(path.read_text())
            if not isinstance(state,dict) or not isinstance(state.get('id'),str) or not isinstance(state.get('status'),str):continue
            if state['id'] not in JOBS:
                state=effective_saved_state(state,path.parent,owner_cache=owner_cache)
            states[state['id']]=state
        except (OSError,ValueError,KeyError,TypeError): pass
    for key,job in list(JOBS.items()): states[key]=job.state()
    return sorted(states.values(),key=lambda s:s['id'],reverse=True)


def job_state(ident):
    """Read one exact current job; never cache ownership or saved lifecycle."""
    if (not isinstance(ident,str) or not ident or ident in {'.','..'}
            or '/' in ident or '\\' in ident or '\x00' in ident):
        return None
    live=JOBS.get(ident)
    if live is not None:
        state=live.state()
        return state if isinstance(state,dict) and state.get('id')==ident and isinstance(state.get('status'),str) else None
    try:
        root=RUNS.resolve()
        run=(root/ident).resolve()
        path=(run/'status.json').resolve()
        if run.parent!=root or run.name!=ident or path.parent!=run:
            return None
    except (OSError,ValueError,RuntimeError):
        return None
    try:
        state=json.loads(path.read_text())
        if not isinstance(state,dict) or state.get('id')!=ident or not isinstance(state.get('status'),str):
            return None
        return effective_saved_state(state,run,owner_cache={})
    except (OSError,ValueError,KeyError,TypeError):
        return None


def _set_catalog(value):
    global CATALOG
    CATALOG=value


METADATA_UPGRADES=None  # Initialized explicitly in the historical service, never on import.


def archive_analysis(ident):
    if not isinstance(ident,str) or not re.fullmatch('[0-9a-f]{32}',ident):
        raise ValueError('Choose a saved material analysis')
    if ident in ANALYSES:return deepcopy(ANALYSES[ident])
    folder=PROJECT/'diagnostics/folder-analyses'
    path=folder/(ident+'.json')
    if path.resolve().parent!=folder.resolve():raise ValueError('Invalid saved analysis path')
    with path.open('rb') as stream:raw=stream.read(64*1024*1024+1)
    if len(raw)>64*1024*1024:raise ValueError('Saved analysis exceeds the bounded archive reader; analyze a smaller imported folder')
    report=json.loads(raw)
    if not isinstance(report,dict) or report.get('analysis_id')!=ident or not isinstance(report.get('archives'),list):
        raise ValueError('Saved material analysis is malformed or has another identity')
    return report


@contextmanager
def archive_resource_context(ident,event,on_wait):
    from resources import heavy_stage, RETAINED_NATIVE_REGISTRIES
    from native_ownership import unresolved_native_records
    with heavy_stage(cancel_event=event,on_wait=on_wait,label='Archive image preparation'):
        if not RETAINED_NATIVE_REGISTRIES:
            raise RuntimeError('Explicit retained native registry configuration is required before archive preparation')
        for root in [RUNS, *RETAINED_NATIVE_REGISTRIES]:
            if not root.is_dir():raise RuntimeError('Required retained native registry is unavailable; archive payload copying did not start: '+str(root))
            blockers=unresolved_native_records(root,permit_held=True)
            if blockers:raise RuntimeError('A recorded native group remains live or unknown; archive preparation is waiting for verified ownership: '+str(blockers[0].get('job_id')))
        yield


def publish_archive(ident,report,observation,member_ids,mapping):
    return publish_prepared_archive(PROJECT,lambda:CATALOG,_set_catalog,CAT_LOCK,
                                    ident,report,observation,member_ids,mapping)


ARCHIVE_OPERATIONS=None


def initialize_historical_operations():
    """Retained service setup, separated from import for source review."""
    global METADATA_UPGRADES, ARCHIVE_OPERATIONS
    METADATA_UPGRADES=CalibrationMetadataUpgrades(PROJECT,ALLOWED,lambda:CATALOG,_set_catalog,CAT_LOCK,SCAN_STATUS)
    ARCHIVE_OPERATIONS=ArchiveOperations(PROJECT,ALLOWED,archive_analysis,publish_archive,
                                        prepare_context=archive_resource_context)
    ARCHIVE_OPERATIONS.allowed=ALLOWED


def claim_scan(kind):
    with CAT_LOCK:
        preserved=METADATA_UPGRADES.blocking_operation()
        if SCAN_STATUS.get('running') or preserved:raise MetadataUpgradeBusy(preserved or dict(SCAN_STATUS))
        ident=uuid.uuid4().hex
        SCAN_STATUS.clear();SCAN_STATUS.update(running=True,kind=kind,operation_id=ident)
        return ident


def release_scan(ident,**values):
    with CAT_LOCK:
        if SCAN_STATUS.get('operation_id')==ident:SCAN_STATUS.update(running=False,**values)


def rescan(roots,operation_id):
    global CATALOG
    try:
        result=scan(roots)
        with CAT_LOCK:
            previous={r['id']:r for r in CATALOG['files']}
            for row in result['files']:previous[row['id']]=row
            updated={**CATALOG,'files':list(previous.values()),
                     'errors':CATALOG.get('errors',[])+result['errors'],'roots':list(map(str,ALLOWED))}
            atomic_json(PROJECT/'docs/catalog.json',updated)
            CATALOG=updated
        release_scan(operation_id,files=len(result['files']),errors=len(result['errors']))
    except Exception as e:release_scan(operation_id,error=str(e))


REVEAL_ARTIFACT_READY=True # Offline candidate: root enables only after review/integration.


def published_image_target(body):
    """Resolve one exact published image; never accept a client absolute path."""
    jobid=body.get('id');relative=body.get('relative')
    if (not isinstance(jobid,str) or not jobid or Path(jobid).name!=jobid
            or jobid in {'.','..'} or not isinstance(relative,str) or not relative
            or '\x00' in jobid or '\x00' in relative):
        raise ValueError('Choose a saved published image')
    member=Path(relative)
    if member.is_absolute() or '..' in member.parts:
        raise PermissionError('Choose a run-relative published image')
    root=RUNS.resolve();run=(root/jobid).resolve();target=(run/member).resolve()
    if run.parent!=root or not target.is_relative_to(run) or not target.is_file():
        raise PermissionError('The published image is unavailable or outside this run')
    saved=job_state(jobid)
    if not saved or not any(isinstance(p,dict) and p.get('relative')==relative for p in saved.get('products',[])):
        raise ValueError('Choose a published scientific image')
    if target.name.lower().endswith(('.fit.fz','.fits.fz','.fts.fz')):
        from image_representation import image_representation
        product=next(p for p in saved['products'] if p.get('relative')==relative)
        image_representation(target,product.get('image_hdu_index',0))
        if product.get('validation_status')!='technical_valid' or sha256_file(target)!=product.get('sha256'):
            raise ValueError('Published compressed image identity or technical validation changed')
    elif target.suffix.lower() not in {'.fit','.fits','.fts','.xisf'}:
        raise ValueError('This is not a scientific image')
    return target


class Handler(BaseHTTPRequestHandler):
    server_version='AstroFlow/1.0'

    def log_message(self,*args): pass

    def guard(self,post=False):
        host=self.headers.get('Host','')
        if host not in {f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}'}:
            raise PermissionError('Only the local AstroFlow origin is allowed')
        origin=self.headers.get('Origin')
        if origin and origin not in {f'http://127.0.0.1:{self.server.server_port}',f'http://localhost:{self.server.server_port}'}:
            raise PermissionError('Cross-origin requests are disabled')
        if self.headers.get('Sec-Fetch-Site')=='cross-site':
            raise PermissionError('Cross-site requests are disabled')
        if post and not hmac.compare_digest(self.headers.get('X-AstroFlow-Token',''),TOKEN):
            raise PermissionError('This request is missing the local session token')

    def respond(self,value,status=200):
        data=json.dumps(value,ensure_ascii=False,allow_nan=False).encode()
        self.send_response(status);self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)

    def file(self,path,download=False):
        path=Path(path)
        if not path.is_file(): self.respond({'error':'File not found'},404);return
        # An active status.json can be atomically replaced while downloading.
        # Bind length and bytes to the same open file, rather than stat(path)
        # followed by a later open of a potentially different saved snapshot.
        with path.open('rb') as f:
            self.send_response(200)
            content_type=mimetypes.guess_type(str(path))[0] or 'application/octet-stream'
            self.send_header('Content-Type',content_type+'; charset=utf-8' if content_type.startswith('text/') else content_type)
            self.send_header('Content-Length',str(os.fstat(f.fileno()).st_size));self.send_header('X-Content-Type-Options','nosniff')
            if download: self.send_header('Content-Disposition','attachment; filename="'+path.name.replace('"','')+'"')
            self.end_headers()
            shutil.copyfileobj(f,self.wfile,1024*1024)

    def do_GET(self):
        try:
            self.guard();url=urlparse(self.path);path=unquote(url.path)
            if path=='/api/bootstrap':
                from engine import GROUPED_INTEGRATION_READY
                from quality_jobs import FRAME_QUALITY_READY
                from rendered_jobs import RENDERED_HDR_READY
                self.respond({'token':TOKEN,'service_identity':service_identity(),'capabilities':capabilities(),'modes':MODES,'scan':SCAN_STATUS,'probe':PROBE_STATUS,'schema':ui_schema(capability_list()),'catalog_revision':len(CATALOG['files']),'features':{'retry':True,'qa_tiles':True,'open_pixinsight':True,'reveal_artifact':REVEAL_ARTIFACT_READY,'folder_analysis':True,'mixing_preview':True,'display_preview':True,'mixing_save':True,'display_independent':True,'product_workflow':True,'grouped_integration':GROUPED_INTEGRATION_READY,'frame_quality':FRAME_QUALITY_READY,'poststack_quality':POSTSTACK_QUALITY_READY,'mosaic':MOSAIC_READY,'shared_mosaic':SHARED_MOSAIC_READY,'photometric_gmm':PHOTOMETRIC_GMM_READY,'retained_shared_result':RETAINED_SHARED_RESULT_READY,'linear_postprocess':LINEAR_POSTPROCESS_READY,'linear_mono_postprocess':LINEAR_MONO_POSTPROCESS_READY,'scientific_primary_copy':SCIENTIFIC_PRIMARY_COPY_READY,'rendered_rgb_hdr_v1':RENDERED_HDR_READY,'approximate_calibration':APPROXIMATE_CALIBRATION_READY,'calibration_candidates':CALIBRATION_CANDIDATES_READY,'calibration_metadata_upgrade':CALIBRATION_METADATA_READY,'archive_preparation':ARCHIVE_PREPARATION_READY,'source_inspection':SOURCE_INSPECTION_READY,'finishing_lrgb_v2':LRGB2_READY}})
            elif path=='/api/retained-shared-results':
                if not RETAINED_SHARED_RESULT_READY:
                    self.respond({'error':'Saved-result publication is not enabled yet','not_started':True},503);return
                self.respond({'results':list_retained_shared_results(PROJECT,[j['id'] for j in jobs()][:512])})
            elif path.startswith('/api/poststack-quality/'):
                ident=path.removeprefix('/api/poststack-quality/')
                report,digest=load_poststack_report(RUNS,ident)
                self.respond({'report':report,'sha256':digest})
            elif path=='/api/archive-operations':
                self.respond({'operations':ARCHIVE_OPERATIONS.list()})
            elif path.startswith('/api/archive-operations/'):
                suffix=path.removeprefix('/api/archive-operations/')
                ident=suffix.removesuffix('/audit')
                if not re.fullmatch('[0-9a-f]{32}',ident):raise ValueError('Choose a saved archive operation')
                if suffix.endswith('/audit'):self.file(ARCHIVE_OPERATIONS.audit_path(ident),download=True)
                elif suffix==ident:self.respond(ARCHIVE_OPERATIONS.get(ident))
                else:raise ValueError('Unsupported archive operation route')
            elif path.startswith('/api/calibration-metadata-upgrade/'):
                ident=path.removeprefix('/api/calibration-metadata-upgrade/')
                try:self.respond(METADATA_UPGRADES.get(ident))
                except FileNotFoundError as exc:self.respond({'error':str(exc)},404)
            elif path=='/api/display-preview':
                from recovery import parent_run
                from display_preview import build_display_preview
                query=parse_qs(url.query);ident=query.get('job_id',[''])[0]
                run=parent_run(RUNS,ident)
                state=job_state(ident)
                if state is None:raise ValueError('Choose a saved run')
                self.respond(build_display_preview(run,state,query.get('relative',[''])[0],
                    background=float(query.get('background',['.2'])[0]),
                    reference_relative=query.get('reference_relative',[None])[0],
                    linking=query.get('linking',['linked'])[0]))
            elif path=='/api/schema': self.respond(ui_schema(capability_list()))
            elif path.startswith('/api/preflight-record/'):
                # Download persisted bytes directly: a JavaScript parse/stringify
                # round trip loses precision in nanosecond filesystem identities.
                ident=path.removeprefix('/api/preflight-record/')
                if not re.fullmatch(r'[0-9a-f]{32}',ident):raise ValueError('Choose a saved validation record')
                folder=(PROJECT/'diagnostics/preflights').resolve()
                target=(folder/(ident+'.json')).resolve()
                if target.parent!=folder:raise PermissionError('Invalid validation record path')
                self.file(target,download=True)
            elif path=='/api/catalog':
                with CAT_LOCK:snapshot=deepcopy(CATALOG)
                self.respond({**snapshot,'catalog_generation':metadata_generation(snapshot)})
            elif path=='/api/responses': self.file(PROJECT/'docs/spcc-responses.json')
            elif path=='/api/jobs': self.respond({'jobs':jobs(),'scan':SCAN_STATUS})
            elif path=='/api/mixing-preview':
                from recovery import parent_run
                from mixing_preview import build_mixing_preview
                ident=parse_qs(url.query).get('job_id',[''])[0]
                run=parent_run(RUNS,ident)
                state=job_state(ident)
                if state is None:raise ValueError('Choose a saved run')
                self.respond(build_mixing_preview(run,state))
            elif path.startswith('/api/job/'):
                jobid=path.rsplit('/',1)[-1]
                state=job_state(jobid)
                self.respond(state or {'error':'Job not found'},200 if state else 404)
            elif path.startswith('/runs/'):
                target=(PROJECT/path.lstrip('/')).resolve()
                if not target.is_relative_to(RUNS): raise PermissionError('Invalid run path')
                self.file(target,download=parse_qs(url.query).get('download')==['1'] or target.suffix.lower() not in {'.jpg','.png','.txt','.log','.json'})
            elif path.startswith('/docs/'):
                target=(PROJECT/path.lstrip('/')).resolve()
                if not target.is_relative_to(PROJECT/'docs'): raise PermissionError('Invalid document path')
                self.file(target)
            elif path in {'/','/index.html','/app.js','/poststack.js','/mosaic.js','/linear-postprocess.js','/primary-copy.js','/offline.js','/style.css'}:
                self.file(REPOSITORY/'historical_ui'/('index.html' if path=='/' else path[1:]))
            else: self.respond({'error':'Not found'},404)
        except PermissionError as e:self.respond({'error':str(e)},403)
        except (BrokenPipeError,ConnectionResetError):pass
        except (ValueError,FileNotFoundError) as e:self.respond({'error':str(e)},422)
        except Exception as e:self.respond({'error':str(e)},500)

    def do_POST(self):
        try:
            self.guard(post=True)
            if self.headers.get('Content-Type','').split(';')[0]!='application/json': raise ValueError('JSON request required')
            length=int(self.headers.get('Content-Length','0'))
            if not 0<length<=8*1024*1024: raise ValueError('Request size is invalid')
            body=json.loads(self.rfile.read(length))
            if not isinstance(body,dict):raise ValueError('Request body must be a JSON object')
            path=urlparse(self.path).path
            if path in {'/api/scientific-primary-copy-review','/api/scientific-primary-copy'}:
                if path=='/api/scientific-primary-copy-review':
                    if not SCIENTIFIC_PRIMARY_COPY_READY:
                        self.respond({'error':'Finishing-copy preparation is not enabled yet','not_started':True},503);return
                    if set(body)!={'copy'}:raise ValueError('Review one exact finishing copy')
                    config,evidence=prepare_scientific_primary_copy(body['copy'],PROJECT)
                    self.respond({'review_token':primary_copy_review_digest(config),'copy_request':config['scientific_primary_copy_request'],
                        'source_evidence':evidence['source_evidence'],'steps':evidence['steps'],
                        'qualifications':evidence['warnings'],'capacity':evidence['capacity']});return
                if set(body)!={'request_id','copy','review_token'}:raise ValueError('Start the exact reviewed finishing copy')
                request_id=body['request_id']
                if not isinstance(request_id,str) or not re.fullmatch('[A-Za-z0-9_-]{8,128}',request_id):raise ValueError('A persistent request identity is required')
                digest=primary_copy_request_digest(body['copy'])
                with REQUEST_LOCK:
                    if not isinstance(REQUESTS,dict):raise ValueError('Saved request ledger is unreadable; no task started')
                    if request_id in REQUESTS:
                        previous=REQUESTS[request_id]
                        if not isinstance(previous,dict) or previous.get('kind')!='scientific_primary_copy' or previous.get('copy_hash')!=digest:
                            self.respond({'error':'Request identity belongs to another task'},409);return
                        saved=job_state(previous.get('job_id'))
                        self.respond(saved or {'error':'Saved task is unavailable; no replacement started'},200 if saved else 404);return
                    if not SCIENTIFIC_PRIMARY_COPY_READY:
                        self.respond({'error':'Finishing-copy preparation is not enabled yet','not_started':True,'code':'review_required'},503);return
                    if sum(j.status in {'queued','running','waiting_resources','waiting_catalog','cancel_requested'} for j in JOBS.values())>=4:
                        self.respond({'error':'Four tasks are already queued or running','not_started':True,'code':'review_required'},409);return
                    try:config,evidence=prepare_scientific_primary_copy(body['copy'],PROJECT)
                    except (ValueError,OSError) as exc:
                        self.respond({'error':str(exc),'not_started':True,'code':'review_required'},422);return
                    if not isinstance(body['review_token'],str) or not hmac.compare_digest(body['review_token'],primary_copy_review_digest(config)):
                        self.respond({'error':'Source or settings changed; review this task again','not_started':True,'code':'review_required'},409);return
                    if not evidence['capacity']['ok']:
                        self.respond({'error':'Not enough free space for the finishing copy and 6 GiB reserve. Original files are preserved.', 'capacity':evidence['capacity'],'not_started':True,'code':'review_required'},422);return
                    config['scientific_primary_copy_request_id']=request_id
                    def remember_primary_copy(job):
                        updated=dict(REQUESTS);updated[request_id]={'kind':'scientific_primary_copy','copy_hash':digest,'job_id':job.id}
                        atomic_json(REQUEST_FILE,updated);REQUESTS.clear();REQUESTS.update(updated)
                    job=start_job(config,evidence,before_start=remember_primary_copy)
                    self.respond(job.state(),201);return
            if path in {'/api/linear-postprocess-review','/api/linear-postprocess'}:
                if path=='/api/linear-postprocess-review':
                    if not LINEAR_POSTPROCESS_READY:
                        self.respond({'error':'Linear image processing is not enabled yet','not_started':True},503);return
                    if set(body)!={'postprocess'}:raise ValueError('Review one exact linear image task')
                    config,evidence=prepare_linear_postprocess(body['postprocess'],PROJECT)
                    self.respond({'review_token':linear_review_digest(config),'normalized_postprocess':config['linear_postprocess_request'],
                        'source_evidence':evidence['source_evidence'],'steps':evidence['steps'],
                        'qualifications':evidence['warnings'],'output_intent':evidence['output_intent'],
                        'solve_hints':evidence['solve_hints']});return
                if set(body)!={'request_id','postprocess','review_token'}:raise ValueError('Start the exact reviewed linear image task')
                request_id=body['request_id']
                if not isinstance(request_id,str) or not re.fullmatch('[A-Za-z0-9_-]{8,128}',request_id):raise ValueError('A persistent request identity is required')
                digest=linear_request_digest(body['postprocess'])
                with REQUEST_LOCK:
                    if not isinstance(REQUESTS,dict):raise ValueError('Saved request ledger is unreadable; no task started')
                    if request_id in REQUESTS:
                        previous=REQUESTS[request_id]
                        if not isinstance(previous,dict) or previous.get('kind')!='linear_postprocess' or previous.get('postprocess_hash')!=digest:
                            self.respond({'error':'Request identity belongs to another task'},409);return
                        saved=job_state(previous.get('job_id'))
                        self.respond(saved or {'error':'Saved task is unavailable; no replacement started'},200 if saved else 404);return
                    if not LINEAR_POSTPROCESS_READY:
                        self.respond({'error':'Linear image processing is not enabled yet','not_started':True,'code':'review_required'},503);return
                    if sum(j.status in {'queued','running','waiting_resources','waiting_catalog','cancel_requested'} for j in JOBS.values())>=4:
                        self.respond({'error':'Four tasks are already queued or running','not_started':True,'code':'review_required'},409);return
                    try:config,evidence=prepare_linear_postprocess(body['postprocess'],PROJECT)
                    except (ValueError,OSError) as exc:
                        self.respond({'error':str(exc),'not_started':True,'code':'review_required'},422);return
                    if not isinstance(body['review_token'],str) or not hmac.compare_digest(body['review_token'],linear_review_digest(config)):
                        self.respond({'error':'Source or settings changed; review this task again','not_started':True,'code':'review_required'},409);return
                    config['linear_postprocess_request_id']=request_id
                    def remember_linear(job):
                        updated=dict(REQUESTS);updated[request_id]={'kind':'linear_postprocess','postprocess_hash':digest,'job_id':job.id}
                        atomic_json(REQUEST_FILE,updated);REQUESTS.clear();REQUESTS.update(updated)
                    job=start_job(config,evidence,before_start=remember_linear)
                    self.respond(job.state(),201);return
            if path in {'/api/mosaic-review','/api/mosaics'}:
                if path=='/api/mosaic-review':
                    if not MOSAIC_READY:
                        self.respond({'error':'Mosaic projection is being verified; no processing started','not_started':True},503);return
                    if set(body)!={'mosaic'}:raise ValueError('Review one exact mosaic')
                    config,evidence=prepare_mosaic(body['mosaic'],PROJECT)
                    self.respond({'review_token':mosaic_review_digest(config),
                        'panels':[{'job_id':p['job_id'],'name':p['name'],'target':p['target'],
                                   'exposure':{b:s['exposure'] for b,s in p['sources'].items()},
                                   'supplied_integrated':p.get('source_kind')=='supplied_original_xisf' or any(s.get('domain_binding',{}).get('policy')=='supplied-integrated-array-rectangle-v1' for s in p['sources'].values()),
                                   'calibration_applied':any(any(s.get('domain_binding',{}).get('calibration_applied',{}).values()) for s in p['sources'].values())}
                                  for p in config['mosaic_parents']],
                        'qualifications':[q['message'] for q in config['scientific_qualifications']],
                        'steps':evidence['steps'],
                        'shared_geometry_resume':evidence.get('geometry_resume'),
                        'photometric_gmm':(dict(version=config['mosaic_request']['version'],
                            photometry=config['photometric_gmm_settings']['photometry'],
                            relative_offset=config['photometric_gmm_settings']['relative_offset'],
                            gmm=config['photometric_gmm_settings']['gmm'],measurement_status='will_measure')
                            if config.get('photometric_gmm_policy') else None),
                        'retained_shared_result':bool(config.get('retained_shared_policy')),
                        'native_pixinsight':bool(config.get('native_mosaic_policy')),
                        'shared_panel_astrometry':bool(config.get('shared_mosaic_policy')),
                        'native_star_alignment':bool(config.get('native_star_policy')),
                        'stellar_refinement':config.get('mosaic_alignment_spec') is not None,
                        'inspection_copy':bool(config.get('retained_shared_policy')) or config.get('mosaic_inspection_projection') is not None or config.get('native_star_settings',{}).get('purpose')=='inspection' or config.get('shared_mosaic_settings',{}).get('purpose')=='inspection',
                        'projection_reuse':({'origin_run_id':config['mosaic_projection_component']['origin_run_id']}
                                            if config.get('mosaic_projection_component') else None)});return
                if set(body)!={'request_id','mosaic','review_token'}:raise ValueError('Start the exact reviewed mosaic')
                request_id=body['request_id']
                if not isinstance(request_id,str) or not re.fullmatch('[A-Za-z0-9_-]{8,128}',request_id):raise ValueError('A persistent request identity is required')
                digest=mosaic_request_digest(body['mosaic'])
                with REQUEST_LOCK:
                    if not isinstance(REQUESTS,dict):raise ValueError('Saved request ledger is unreadable; no new mosaic started')
                    if request_id in REQUESTS:
                        previous=REQUESTS[request_id]
                        if not isinstance(previous,dict) or previous.get('kind')!='mosaic' or previous.get('mosaic_hash')!=digest:
                            self.respond({'error':'Request identity belongs to another mosaic'},409);return
                        saved=job_state(previous.get('job_id'))
                        self.respond(saved or {'error':'Saved mosaic is unavailable; no replacement started'},200 if saved else 404);return
                    if not MOSAIC_READY:
                        self.respond({'error':'Mosaic projection is being verified; no new mosaic started','not_started':True,'code':'review_required'},503);return
                    if sum(j.status in {'queued','running','waiting_resources','waiting_catalog','cancel_requested'} for j in JOBS.values())>=4:
                        self.respond({'error':'Four tasks are already queued or running','not_started':True,'code':'review_required'},409);return
                    try:config,evidence=prepare_mosaic(body['mosaic'],PROJECT)
                    except (ValueError,OSError) as exc:
                        self.respond({'error':str(exc),'not_started':True,'code':'review_required'},422);return
                    if not isinstance(body['review_token'],str) or not hmac.compare_digest(body['review_token'],mosaic_review_digest(config)):
                        self.respond({'error':'Panels or settings changed; review this mosaic again','not_started':True,'code':'review_required'},409);return
                    config['mosaic_request_id']=request_id
                    def remember_mosaic(job):
                        updated=dict(REQUESTS);updated[request_id]={'kind':'mosaic','mosaic_hash':digest,'job_id':job.id}
                        atomic_json(REQUEST_FILE,updated);REQUESTS.clear();REQUESTS.update(updated)
                    job=start_job(config,evidence,before_start=remember_mosaic)
                    self.respond(job.state(),201)
            elif path in {'/api/poststack-review','/api/poststack-quality'}:
                if path=='/api/poststack-review' and not POSTSTACK_QUALITY_READY:
                    self.respond({'error':'Stack quality is not enabled; no analysis started','not_started':True,'code':'review_required'},503);return
                if path=='/api/poststack-review':
                    if set(body)!={'analysis'}:raise ValueError('Review one exact stack-quality analysis')
                    config,evidence=prepare_poststack_quality(body['analysis'],CATALOG,ALLOWED,PROJECT)
                    self.respond({'review_token':review_digest(config),'artifact':config['poststack_artifact'],
                        'qualifications':[w['message'] for w in config['scientific_qualifications']],
                        'comparison_candidates':comparison_candidates(config,PROJECT),
                        'steps':evidence['steps']})
                    return
                if set(body)!={'request_id','analysis','review_token'}:raise ValueError('Start the exact reviewed stack-quality request')
                request_id=body['request_id']
                if not isinstance(request_id,str) or not re.fullmatch('[A-Za-z0-9_-]{8,128}',request_id):raise ValueError('A persistent request identity is required')
                digest=hashlib.sha256(json.dumps(body['analysis'],sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()).hexdigest()
                with REQUEST_LOCK:
                    if not isinstance(REQUESTS,dict):raise ValueError('Saved request ledger is unreadable; no new analysis started')
                    if request_id in REQUESTS:
                        previous=REQUESTS[request_id]
                        if not isinstance(previous,dict) or previous.get('kind')!='poststack_quality' or previous.get('analysis_hash')!=digest:
                            self.respond({'error':'Request identity belongs to another analysis'},409);return
                        saved=job_state(previous.get('job_id'))
                        self.respond(saved or {'error':'Saved analysis is unavailable; no replacement started'},200 if saved else 404);return
                    if not POSTSTACK_QUALITY_READY:
                        self.respond({'error':'Stack quality is not enabled; no new analysis started','not_started':True,'code':'review_required'},503);return
                    if sum(j.status in {'queued','running','waiting_resources','waiting_catalog','cancel_requested'} for j in JOBS.values())>=4:
                        self.respond({'error':'Four tasks are already queued or running','not_started':True,'code':'review_required'},409);return
                    try:config,evidence=prepare_poststack_quality(body['analysis'],CATALOG,ALLOWED,PROJECT)
                    except (ValueError,OSError) as exc:
                        self.respond({'error':str(exc),'not_started':True,'code':'review_required'},422);return
                    if not isinstance(body['review_token'],str) or not hmac.compare_digest(body['review_token'],review_digest(config)):
                        self.respond({'error':'Source or settings changed; review this analysis again','not_started':True,'code':'review_required'},409);return
                    config['poststack_request_id']=request_id
                    def remember_stack_quality(job):
                        updated=dict(REQUESTS);updated[request_id]={'kind':'poststack_quality','analysis_hash':digest,'job_id':job.id}
                        atomic_json(REQUEST_FILE,updated);REQUESTS.clear();REQUESTS.update(updated)
                    job=start_job(config,evidence,before_start=remember_stack_quality)
                    self.respond(job.state(),201)
            elif path=='/api/source-inspections':
                if not SOURCE_INSPECTION_READY:
                    self.respond({'error':'Prepared-source inspection is being verified; no source task started.'},503);return
                if set(body)!={'request_id','frame_id'}:raise ValueError('Source inspection accepts only request_id and frame_id')
                request_id=body['request_id'];frame_id=body['frame_id']
                if not isinstance(request_id,str) or not 8<=len(request_id)<=128:raise ValueError('A persistent source-inspection request identity is required')
                if not isinstance(frame_id,str) or not re.fullmatch('[0-9a-f]{20}',frame_id):raise ValueError('Choose an exact prepared source in the current library')
                with REQUEST_LOCK:
                    if not isinstance(REQUESTS,dict):
                        self.respond({'error':'The saved request ledger is unreadable; no new source task was started'},409);return
                    if request_id in REQUESTS:
                        previous=REQUESTS[request_id]
                        if (not isinstance(previous,dict) or not isinstance(previous.get('job_id'),str)
                                or not re.fullmatch('[0-9]{8}-[0-9]{6}-[0-9a-f]{6}',previous['job_id'])):
                            self.respond({'error':'The existing source request record is malformed; its identity was preserved and no replacement was started'},409);return
                        if previous.get('kind')!='source_inspection' or previous.get('frame_id')!=frame_id:
                            self.respond({'error':'Request identity belongs to another source or action'},409);return
                        # Recover its first binding, even if today's source or
                        # catalog changed. Never prepare/copy it a second time.
                        saved=job_state(previous['job_id'])
                        self.respond(saved or {'error':'The saved source inspection is unavailable; no replacement was started'},200 if saved else 404);return
                    if len([j for j in JOBS.values() if j.status in {'queued','running','waiting_resources','waiting_catalog','cancel_requested'}])>=4:
                        self.respond({'error':'Four tasks are already queued or running'},409);return
                    config,evidence=prepare_source_inspection(frame_id,CATALOG,ALLOWED,PROJECT)
                    config['source_inspection_request']={'request_id':request_id,'frame_id':frame_id}
                    config['recipe_hash']=hashlib.sha256(json.dumps({'kind':'source_inspection','request':config['source_inspection_request'],'bindings':config['source_bindings']},sort_keys=True,ensure_ascii=False,allow_nan=False).encode()).hexdigest()
                    def remember_source(job):
                        updated=dict(REQUESTS);updated[request_id]={'kind':'source_inspection','frame_id':frame_id,'job_id':job.id,'source_bindings':config['source_bindings'],'recipe_hash':config['recipe_hash']}
                        atomic_json(REQUEST_FILE,updated);REQUESTS.clear();REQUESTS.update(updated)
                    job=start_job(config,evidence,before_start=remember_source)
                    self.respond(job.state(),201)
            elif path in {'/api/archive-inspections','/api/archive-preparations'} or path.startswith('/api/archive-operations/'):
                if not ARCHIVE_PREPARATION_READY:
                    self.respond({'error':'Archive inspection/preparation is being verified; no source action started.'},503);return
                try:
                    if path=='/api/archive-inspections':
                        if set(body)!={'request_id','analysis_id','archive_index'}:raise ValueError('Archive inspection accepts only request_id, analysis_id and archive_index')
                        operation,created=ARCHIVE_OPERATIONS.start_inspection(body['request_id'],body['analysis_id'],body['archive_index'])
                        self.respond(operation,202 if created else 200)
                    elif path=='/api/archive-preparations':
                        if set(body)!={'request_id','inspection_id','member_ids'}:raise ValueError('Archive preparation accepts only request_id, inspection_id and member_ids')
                        operation,created=ARCHIVE_OPERATIONS.start_preparation(body['request_id'],body['inspection_id'],body['member_ids'])
                        self.respond(operation,202 if created else 200)
                    else:
                        match=re.fullmatch('/api/archive-operations/([0-9a-f]{32})/cancel',path)
                        if not match or body:raise ValueError('Archive cancellation requires an exact saved operation and empty request')
                        self.respond(ARCHIVE_OPERATIONS.cancel(match[1]))
                except ArchiveBusy as exc:self.respond({'error':str(exc),'operation':exc.operation},409)
            elif path=='/api/normalize-recipe':
                recipe=normalize_recipe(body.get('recipe',body))
                self.respond({'normalized_recipe':recipe,'recipe_hash':recipe_hash(recipe)})
            elif path=='/api/preflight':
                result=check_recipe(body.get('recipe',body),CATALOG,ALLOWED)
                self.respond(result)
            elif path in {'/api/calibration-review','/api/calibration-proposal'}:
                if not APPROXIMATE_CALIBRATION_READY:
                    self.respond({'error':'Approximate calibration is being verified; no diagnostic permissions are enabled.'},503);return
                from calibration_review import review_calibration,propose_calibration
                if path=='/api/calibration-review':
                    self.respond(review_calibration(body.get('recipe',{}),CATALOG,ALLOWED))
                else:self.respond(propose_calibration(body,CATALOG,ALLOWED))
            elif path in {'/api/calibration-candidates','/api/calibration-candidate-proposal'}:
                if not APPROXIMATE_CALIBRATION_READY or not CALIBRATION_CANDIDATES_READY:
                    self.respond({'error':'Calibration candidate comparison is being verified; no selection was applied.'},503);return
                from calibration_candidates import discover_candidates,propose_candidate
                if path=='/api/calibration-candidates':
                    result=discover_candidates(body,CATALOG)
                    result['metadata_upgrade']=METADATA_UPGRADES.info(CATALOG)
                    self.respond(result)
                else:self.respond(propose_candidate(body,CATALOG,ALLOWED))
            elif path=='/api/calibration-metadata-upgrade':
                if not CALIBRATION_METADATA_READY or not APPROXIMATE_CALIBRATION_READY or not CALIBRATION_CANDIDATES_READY:
                    self.respond({'error':'Imported metadata upgrading is being verified; no source inspection started.'},503);return
                if set(body)!={'request_id'}:raise ValueError('Metadata upgrade accepts only a request_id; paths and recipes are not accepted')
                operation,created=METADATA_UPGRADES.start(body['request_id'])
                self.respond(operation,202 if created else 200)
            elif path=='/api/frame-quality':
                from quality_jobs import FRAME_QUALITY_READY,prepare_quality_recipe
                if not FRAME_QUALITY_READY:self.respond({'error':'Frame-quality analysis is being verified; it has not been enabled.'},503);return
                if body.get('measurement_stage','current')!='current':raise ValueError('This analysis measures the current raw/calibrated input stage; it does not silently recalibrate sources')
                request_id=body.get('request_id')
                if not isinstance(request_id,str) or not 8<=len(request_id)<=128:raise ValueError('A persistent quality-analysis request identity is required')
                recipe=normalize_recipe(body.get('recipe',{}));digest=recipe_hash(recipe)
                with REQUEST_LOCK:
                    previous=REQUESTS.get(request_id)
                    if previous:
                        if previous.get('kind')!='frame_quality' or previous.get('recipe_hash')!=digest:
                            self.respond({'error':'Request identity belongs to another action or recipe'},409);return
                        saved=job_state(previous['job_id'])
                        self.respond(saved or {'error':'Saved quality task is unavailable'},200 if saved else 404);return
                    if len([x for x in JOBS.values() if x.status in {'queued','running','waiting_resources','waiting_catalog','cancel_requested'}])>=4:
                        self.respond({'error':'Four tasks are already queued or running'},409);return
                    config,evidence=prepare_quality_recipe(recipe,CATALOG,ALLOWED)
                    def remember_quality(job):
                        updated=dict(REQUESTS);updated[request_id]={'kind':'frame_quality','job_id':job.id,'recipe_hash':digest}
                        atomic_json(REQUEST_FILE,updated);REQUESTS.clear();REQUESTS.update(updated)
                    job=start_job(config,evidence,before_start=remember_quality)
                    self.respond(job.state(),201)
            elif path=='/api/quality-selection':
                from quality_jobs import FRAME_QUALITY_READY,propose_quality_selection
                if not FRAME_QUALITY_READY:self.respond({'error':'Frame-quality selection is being verified; it has not been enabled.'},503);return
                self.respond(propose_quality_selection(body,CATALOG,RUNS))
            elif path=='/api/analyze-folder':
                target=body.get('target')
                if target is not None and (not isinstance(target,str) or len(target)>200):raise ValueError('Target must be a short text name')
                if body.get('catalog_scope','current')!='current':raise ValueError('Use the currently imported local library')
                from rendered_jobs import rendered_candidates
                family=body.get('processing_family','scientific')
                if family not in {'scientific','rendered_rgb'}:raise ValueError('Choose a supported material-analysis family')
                if family=='rendered_rgb':
                    candidates=rendered_candidates(CATALOG,ALLOWED)
                    report={'groups':[],'archives':[],'rendered_candidates':candidates,
                        'summary':{'target_filter':None,'targets':[],'group_count':0,'science_frame_count':0,
                            'calibration_frame_count':0,'archive_count':0,'archive_master_member_count':0,
                            'stage_counts':{},'ready_for_preflight_count':0,'recommended_group_id':None,
                            'rendered_candidate_count':len(candidates),'processing_family':'rendered_rgb',
                            'read_only':True,'pixel_data_read':False,'archives_extracted':False,'scientific_acceptance':False},
                        'warnings':['Bounded structure/profile inspection of imported rendered candidates only; no science/calibration rescan, target inference or image processing.']}
                else:
                    from folder_inspector import analyze_folder
                    report=analyze_folder(CATALOG,target=target)
                    report['rendered_candidates']=rendered_candidates(CATALOG,ALLOWED)
                ident=uuid.uuid4().hex;report['analysis_id']=ident
                atomic_json(PROJECT/'diagnostics/folder-analyses'/(ident+'.json'),report,immutable=True)
                ANALYSES[ident]=report
                self.respond(report)
            elif path=='/api/rendered-workflow':
                from rendered_jobs import RENDERED_HDR_READY,propose_rendered_workflow
                if not RENDERED_HDR_READY:
                    self.respond({'error':'Rendered RGB HDR integration is not enabled yet; no source or draft was changed.'},503);return
                self.respond(propose_rendered_workflow(body,CATALOG,ALLOWED))
            elif path=='/api/product-pair-workflow':
                if not LRGB2_READY:
                    self.respond({'error':'Paired LRGB preparation is undergoing native verification; no source or catalog was changed.'},503);return
                from product_pairs import build_pair_workflow,merge_pair_rows
                result=build_pair_workflow(RUNS,body)
                with CAT_LOCK:
                    updated=merge_pair_rows(CATALOG,result['catalog_rows'])
                    snapshot=deepcopy(updated)
                    generation=metadata_generation(snapshot)  # Complete typed validation precedes any commit.
                    atomic_json(PROJECT/'docs/catalog.json',updated)
                    _set_catalog(updated)
                    result['catalog']={**snapshot,'catalog_generation':generation}
                self.respond(result)
            elif path=='/api/product-workflow':
                from product_library import build_product_workflow
                result=build_product_workflow(RUNS,body.get('id'),body.get('relative'))
                row=result['catalog_row']
                with CAT_LOCK:
                    updated={**CATALOG,'files':[r for r in CATALOG['files'] if r.get('id')!=row['id']]+[row]}
                    atomic_json(PROJECT/'docs/catalog.json',updated)
                    _set_catalog(updated)
                self.respond(result)
            elif path=='/api/remix':
                from recovery import parent_run,check_remix_basis
                parent=parent_run(RUNS,body.get('id'))
                request_id=body.get('request_id')
                if not isinstance(request_id,str) or not 8<=len(request_id)<=128:
                    raise ValueError('A persistent mixing request identity is required')
                recipe=normalize_recipe(body.get('recipe',{}));digest=recipe_hash(recipe)
                if digest!=body.get('recipe_hash'):
                    self.respond({'error':'Recipe differs from the validated snapshot'},409);return
                with REQUEST_LOCK:
                    previous=REQUESTS.get(request_id)
                    if previous:
                        if previous.get('kind')!='remix' or previous.get('parent_id')!=parent.name or previous.get('recipe_hash')!=digest:
                            self.respond({'error':'Request identity belongs to another mixing action'},409);return
                        saved=job_state(previous['job_id'])
                        self.respond(saved or {'error':'Saved mix is unavailable'},200 if saved else 404);return
                    try:check_remix_basis(parent,recipe)
                    except ValueError as exc:self.respond({'error':str(exc)},409);return
                    ident=body.get('preflight_id','')
                    if not isinstance(ident,str) or not re.fullmatch('[a-f0-9]{32}',ident):
                        self.respond({'error':'Validate this exact mix before saving'},409);return
                    entry=PREFLIGHTS.get(ident)
                    if entry is None:
                        file=PROJECT/'diagnostics/preflights'/(ident+'.json')
                        if file.is_file():entry=json.loads(file.read_text())
                    if not entry or entry['recipe_hash']!=digest:
                        self.respond({'error':'Preflight is missing or stale'},409);return
                    fresh=check_recipe(recipe,CATALOG,ALLOWED)
                    if not fresh['ok']:self.respond(fresh,422);return
                    if fresh['source_identity']!=entry['public']['source_identity']:
                        self.respond({'error':'Source identities changed after validation; validate again'},409);return
                    if not preflight_qualifications_match(entry,PREFLIGHTS.get(fresh.get('preflight_id'))):
                        self.respond({'error':'Scientific qualifications changed after validation; validate again to review the current limitations'},409);return
                    if len([x for x in JOBS.values() if x.status in {'queued','running','waiting_resources','waiting_catalog','cancel_requested'}])>=4:
                        self.respond({'error':'Four jobs are already queued or running'},409);return
                    config=json.loads(json.dumps(entry['execution']))
                    config['recipe_hash']=digest;config['recompose_from']=parent.name
                    def remember_mix(job):
                        updated=dict(REQUESTS);updated[request_id]={'kind':'remix','parent_id':parent.name,'job_id':job.id,'recipe_hash':digest}
                        atomic_json(REQUEST_FILE,updated);REQUESTS.clear();REQUESTS.update(updated)
                    job=start_job(config,entry['evidence'],before_start=remember_mix)
                    self.respond(job.state(),201)
            elif path=='/api/retry':
                from recovery import parent_run
                parent=parent_run(RUNS,body.get('id'))
                request_id=body.get('request_id')
                if not isinstance(request_id,str) or not 8<=len(request_id)<=128:raise ValueError('A persistent retry request identity is required')
                with REQUEST_LOCK:
                    previous=REQUESTS.get(request_id)
                    if previous:
                        if previous.get('kind')!='retry' or previous.get('parent_id')!=parent.name:
                            self.respond({'error':'Request identity belongs to another action'},409);return
                        saved=job_state(previous['job_id'])
                        self.respond(saved or {'error':'Saved retry is unavailable'},200 if saved else 404);return
                    raw_prior=json.loads((parent/'status.json').read_text())
                    live=JOBS.get(parent.name)
                    prior=live.state() if live else effective_saved_state(raw_prior,parent)
                    if prior.get('job_kind')=='scientific_primary_copy':
                        self.respond({'error':'Review a new finishing copy from the saved source; stack checkpoint retry does not apply.'},409);return
                    if prior.get('job_kind')=='linear_postprocess':
                        self.respond({'error':'Review a new linear RGB task from a saved product; stack checkpoint retry does not apply.'},409);return
                    if prior.get('job_kind')=='mosaic':
                        self.respond({'error':'Review the mosaic panels and settings to start a new source-bound mosaic; ordinary stack checkpoint retry does not apply.'},409);return
                    if prior.get('job_kind')=='poststack_quality':
                        self.respond({'error':'Review a new analysis from this quality task. A stack-quality job is not a processing recipe.'},409);return
                    if prior.get('job_kind')=='source_inspection':
                        self.respond({'error':'Source viewing does not retry a processing recipe. Recover its original source-view request, or explicitly inspect the prepared source again as a new audited task.'},409);return
                    if not prior.get('retry_available',prior.get('status') in {'failed','cancelled','interrupted'}):
                        self.respond({'error':prior.get('recovery_reason') or 'Only a failed, cancelled or interrupted run can be retried'},409);return
                    from native_ownership import unresolved_native_records
                    try:
                        if unresolved_native_records(RUNS):
                            self.respond({'error':'Preserved native processing is still running; retry is blocked until its private process group stops'},409);return
                    except RuntimeError:
                        self.respond({'error':'Previous native processing could not be inspected; no retry was started'},409);return
                    if len([x for x in JOBS.values() if x.status in {'queued','running','waiting_resources','waiting_catalog','cancel_requested'}])>=4:
                        self.respond({'error':'Four jobs are already queued or running'},409);return
                    recipe=normalize_recipe(json.loads((parent/'recipe.json').read_text()))
                    if recipe.get('processing_family')=='rendered_rgb':
                        from rendered_jobs import RENDERED_HDR_READY,RENDERED_FEATURE
                        if not isinstance(body.get('supported_features'),list) or RENDERED_FEATURE not in body['supported_features']:
                            self.respond({'error':'Retrying rendered HDR requires a compatible rendered client.'},422);return
                        if not RENDERED_HDR_READY:self.respond({'error':'Rendered RGB HDR is not enabled'},503);return
                    if prior.get('job_kind')=='frame_quality':
                        from quality_jobs import FRAME_QUALITY_READY,prepare_quality_recipe
                        if not FRAME_QUALITY_READY:self.respond({'error':'Frame-quality analysis is not enabled'},503);return
                        config,evidence=prepare_quality_recipe(recipe,CATALOG,ALLOWED)
                    else:
                        fresh=check_recipe(recipe,CATALOG,ALLOWED)
                        if not fresh['ok']:self.respond(fresh,422);return
                        entry=PREFLIGHTS[fresh['preflight_id']]
                        config=json.loads(json.dumps(entry['execution']));config['recipe_hash']=entry['recipe_hash'];evidence=entry['evidence']
                        if recipe.get('processing_family')=='rendered_rgb':
                            from rendered_jobs import bind_rendered_retry
                            bind_rendered_retry(parent,config)
                        from resources import finishing_lrgb_capacity
                        try:capacity=finishing_lrgb_capacity(config,path=PROJECT)
                        except (ValueError,OSError,TypeError) as exc:
                            self.respond({'error':'Cannot inspect finishing capacity: '+str(exc),'not_started':True,'code':'finishing_capacity_unavailable'},422);return
                        if capacity is not None and not capacity['ok']:
                            self.respond({'error':'Not enough free space for reviewed finishing and the 6 GiB reserve. All files are preserved.',
                                          'code':'finishing_capacity','not_started':True,'capacity':capacity},422);return
                    if prior.get('job_kind')=='frame_quality' or prior.get('retry_policy')=='fresh_run':config['restart_from']=parent.name
                    else:config['resume_from']=parent.name
                    def remember_retry(job):
                        updated=dict(REQUESTS);updated[request_id]={'kind':'retry','parent_id':parent.name,'job_id':job.id,'recipe_hash':config['recipe_hash']}
                        atomic_json(REQUEST_FILE,updated);REQUESTS.clear();REQUESTS.update(updated)
                    job=start_job(config,evidence,before_start=remember_retry)
                    self.respond(job.state(),201)
            elif path=='/api/run':
                request_id=body.get('request_id')
                if not isinstance(request_id,str) or not 8<=len(request_id)<=128:
                    raise ValueError('A persistent run request identity is required')
                recipe=normalize_recipe(body.get('recipe',{}));digest=recipe_hash(recipe)
                rendered_enabled=True
                if recipe.get('processing_family')=='rendered_rgb':
                    from rendered_jobs import RENDERED_HDR_READY,RENDERED_FEATURE
                    if not isinstance(body.get('supported_features'),list) or RENDERED_FEATURE not in body['supported_features']:
                        self.respond({'error':'This rendered recipe requires an explicitly supported rendered_rgb_hdr_v1 client.'},422);return
                    rendered_enabled=RENDERED_HDR_READY
                if digest!=body.get('recipe_hash'):
                    self.respond({'error':'Recipe differs from the validated snapshot'},409);return
                with REQUEST_LOCK:
                    previous=REQUESTS.get(request_id)
                    if previous:
                        if previous.get('kind','run')!='run':self.respond({'error':'Request identity belongs to another action'},409);return
                        if previous['recipe_hash']!=digest:self.respond({'error':'Request identity belongs to another recipe'},409);return
                        state=job_state(previous['job_id'])
                        self.respond(state or {'error':'Saved job is unavailable'},200 if state else 404);return
                    if not rendered_enabled:
                        self.respond({'error':'Rendered RGB HDR is still being verified; no processing started.'},503);return
                    ident=body.get('preflight_id','')
                    if not isinstance(ident,str) or not re.fullmatch('[a-f0-9]{32}',ident):
                        self.respond({'error':'Validate this exact recipe before running'},409);return
                    entry=PREFLIGHTS.get(ident)
                    if entry is None:
                        file=PROJECT/'diagnostics/preflights'/(ident+'.json')
                        if file.is_file():entry=json.loads(file.read_text())
                    if not entry or entry['recipe_hash']!=digest:
                        self.respond({'error':'Preflight is missing or stale'},409);return
                    fresh=check_recipe(recipe,CATALOG,ALLOWED)
                    if not fresh['ok']:self.respond(fresh,422);return
                    if fresh['source_identity']!=entry['public']['source_identity']:
                        self.respond({'error':'Source identities changed after validation; validate again'},409);return
                    if not preflight_qualifications_match(entry,PREFLIGHTS.get(fresh.get('preflight_id'))):
                        self.respond({'error':'Scientific qualifications changed after validation; validate again to review the current limitations'},409);return
                    from resources import finishing_lrgb_capacity
                    try:capacity=finishing_lrgb_capacity(entry['execution'],path=PROJECT)
                    except (ValueError,OSError,TypeError) as exc:
                        self.respond({'error':'Cannot inspect finishing capacity: '+str(exc),'not_started':True,'code':'finishing_capacity_unavailable'},422);return
                    if capacity is not None and not capacity['ok']:
                        self.respond({'error':'Not enough free space for reviewed finishing and the 6 GiB reserve. All files are preserved.',
                                      'code':'finishing_capacity','not_started':True,'capacity':capacity},422);return
                    if len([x for x in JOBS.values() if x.status in {'queued','running','waiting_resources','waiting_catalog','cancel_requested'}])>=4:
                        self.respond({'error':'Four jobs are already queued or running'},409);return
                    config=entry['execution'];config['recipe_hash']=digest
                    evidence=entry['evidence']
                    def remember(job):
                        updated=dict(REQUESTS);updated[request_id]={'job_id':job.id,'recipe_hash':digest}
                        atomic_json(REQUEST_FILE,updated)
                        REQUESTS.clear();REQUESTS.update(updated)
                    job=start_job(config,evidence,before_start=remember)
                    self.respond(job.state(),201)
            elif path=='/api/propose-groups':
                from planner import propose_grouping
                self.respond(propose_grouping(body,CATALOG,ALLOWED))
            elif path=='/api/recommend':self.respond(recommend_v2(body,CATALOG))
            elif path=='/api/probe-tools':
                if PROBE_STATUS.get('running'):self.respond({'error':'A native tool check is already running'},409);return
                PROBE_STATUS.update(running=True)
                threading.Thread(target=probe_tools,daemon=True).start();self.respond({'ok':True})
            elif path=='/api/cancel':
                job=JOBS.get(body.get('id'))
                if not job: raise ValueError('Live job not found')
                self.respond(job.request_cancel())
            elif path=='/api/open-stack-source':
                if set(body)!={'job_id','action'} or body.get('action') not in {'reveal','pixinsight'}:raise ValueError('Choose one saved report source action')
                report,_=load_poststack_report(RUNS,body['job_id'])
                # Resolve the image only; opening an old report is not a new reuse of its measurement policy.
                source_request={k:v for k,v in report['source_request'].items() if k!='reuse_report'}
                config,_=prepare_poststack_quality(source_request,CATALOG,ALLOWED,PROJECT)
                artifact=report['artifact'];target=Path(config['poststack_artifact']['path'])
                from provenance import sha256_file
                if str(target)!=artifact['path'] or sha256_file(target)!=artifact['sha256']:raise ValueError('The measured image changed; analyze its current version before opening it from this report')
                if body['action']=='reveal':
                    result=subprocess.run(['/usr/bin/open','-R',str(target)],capture_output=True,text=True,timeout=10,check=False)
                    if result.returncode:raise ValueError('Finder could not show the measured image')
                else:subprocess.Popen(['/usr/bin/open','-a',str(configured_path('PI_APPLICATION', 'unconfigured/PixInsight.app')),str(target)])
                self.respond({'ok':True,'action':body['action'],'job_id':body['job_id']})
            elif path=='/api/open-artifact':
                target=published_image_target(body)
                subprocess.Popen(['/usr/bin/open','-a',str(configured_path('PI_APPLICATION', 'unconfigured/PixInsight.app')),str(target)])
                self.respond({'ok':True,'action':'opened_in_pixinsight'})
            elif path=='/api/reveal-artifact':
                if not REVEAL_ARTIFACT_READY:
                    self.respond({'error':'Showing individual products in Finder is not enabled in this service.'},503);return
                if set(body)!={'id','relative'}:raise ValueError('Choose the exact saved image; paths and other options are not accepted')
                target=published_image_target(body)
                try:
                    result=subprocess.run(['/usr/bin/open','-R',str(target)],capture_output=True,text=True,timeout=10,check=False)
                except (OSError,subprocess.TimeoutExpired) as exc:
                    raise ValueError('The Finder request could not be confirmed: '+type(exc).__name__) from exc
                if result.returncode:
                    raise ValueError('The Finder request failed'+(': '+result.stderr.strip()[:300] if result.stderr else '.'))
                self.respond({'ok':True,'action':'reveal_request_sent','id':body['id'],'relative':body['relative']})
            elif path=='/api/open-run':
                directory=RUNS/body.get('id','')
                if not directory.is_dir() or directory.resolve().parent!=RUNS: raise ValueError('Unknown run')
                subprocess.Popen(['/usr/bin/open',str(directory)]);self.respond({'ok':True})
            elif path=='/api/import':
                operation=claim_scan('folder_import');dispatched=False
                # Folder is selected by the user with the native picker, not by untrusted page content.
                script='POSIX path of (choose folder with prompt "Import an astronomy image folder into AstroFlow")'
                try:
                    result=subprocess.run(['/usr/bin/osascript','-e',script],capture_output=True,text=True,timeout=180)
                    if result.returncode:release_scan(operation);self.respond({'cancelled':True});return
                    folder=Path(result.stdout.strip()).resolve(strict=True)
                    with CAT_LOCK:
                        roots=list(ALLOWED)
                        if folder not in roots:roots.append(folder)
                        atomic_json(ROOTS_FILE,[str(p) for p in roots if p not in [ARCHIVE,PROJECT]])
                        ALLOWED[:]=roots
                    threading.Thread(target=rescan,args=([folder],operation),daemon=True).start();dispatched=True
                    self.respond({'ok':True,'folder':str(folder)})
                finally:
                    if not dispatched:release_scan(operation)
            elif path=='/api/rescan':
                operation=claim_scan('folder_rescan')
                try:threading.Thread(target=rescan,args=([DISCOVERY_ROOT]+[p for p in ALLOWED if p not in [ARCHIVE,PROJECT]],operation),daemon=True).start()
                except Exception:release_scan(operation);raise
                self.respond({'ok':True})
            else:self.respond({'error':'Not found'},404)
        except MetadataUpgradeBusy as e:
            state=e.state
            self.respond({'error':str(e),'operation_id':state.get('operation_id') if state.get('kind')=='calibration_metadata' or state.get('status') else None},409)
        except PermissionError as e:self.respond({'error':str(e)},403)
        except RecipeError as e:self.respond({'error':str(e),'errors':e.errors},422)
        except (ValueError,KeyError,TypeError) as e:self.respond({'error':str(e)},400)
        except Exception as e:self.respond({'error':str(e)},500)


def main():
    raise RuntimeError("Historical service entry point is disabled in this source-review edition. Open historical_ui/index.html instead.")
    parser=argparse.ArgumentParser();parser.add_argument('--port',type=int,default=8765);parser.add_argument('--open',action='store_true')
    parser.add_argument('--instance-id',default=None)
    args=parser.parse_args()
    global INSTANCE_ID
    if args.instance_id is not None:
        if re.fullmatch('[0-9a-f]{32}',args.instance_id) is None:
            parser.error('--instance-id must be 32 lowercase hexadecimal characters')
        INSTANCE_ID=args.instance_id
    server=ThreadingHTTPServer(('127.0.0.1',args.port),Handler)
    print(f'AstroFlow ready: http://127.0.0.1:{server.server_port}',flush=True)
    if args.open:webbrowser.open(f'http://127.0.0.1:{server.server_port}')
    try:server.serve_forever()
    except KeyboardInterrupt:pass


if __name__=='__main__':main()
