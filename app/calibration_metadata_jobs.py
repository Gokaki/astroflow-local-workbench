"""Bounded metadata-only upgrades of an exact imported calibration snapshot.

No directory discovery, science pixels, full image hashes or native execution.
Catalog publication is injected so the server owns its one shared write lock.
"""
from copy import deepcopy
from pathlib import Path
import json
import os
import re
import stat
import threading
import time
import uuid

from catalog import describe,image_header,processing_state_evidence,bounded_header_identity
from catalog_upgrade import metadata_upgrade_members,metadata_generation,merge_metadata_upgrade
from provenance import atomic_json
from native_ownership import process_identity,probe_process,_valid_identity

CALIBRATION_METADATA_READY=True
TERMINAL={'completed','completed_with_errors','failed','interrupted'}
SUPPORTED={'.fit','.fits','.fts','.xisf'}


def _typed_json(value):
    # Full documentary identity, including bool/int/float distinctions and
    # top-level errors/roots; files-only generation has a different purpose.
    return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False)


def _format_family(path):
    return 'xisf' if path.suffix.lower()=='.xisf' else 'fits'


def _source(path,allowed):
    requested=Path(path)
    if not requested.is_absolute():raise ValueError('Imported source path is not absolute')
    canonical=requested.resolve(strict=True)
    if not any(canonical.is_relative_to(root) for root in allowed):
        raise ValueError('Imported source resolves outside the allowed astronomy roots')
    observed=canonical.stat()
    if not stat.S_ISREG(observed.st_mode):raise ValueError('Imported source is not a regular file')
    if canonical.suffix.lower() not in SUPPORTED:raise ValueError('This metadata upgrade supports primary FITS/XISF headers only')
    same_format=(requested.suffix.lower()==canonical.suffix.lower() or
                 {requested.suffix.lower(),canonical.suffix.lower()}<={'.fit','.fits','.fts'})
    if not same_format:raise ValueError('Source alias and canonical file have different image formats')
    identity=(observed.st_dev,observed.st_ino,observed.st_size,observed.st_mtime_ns)
    return canonical,observed,identity


def inspect_imported_calibrations(captured,allowed,on_progress=lambda **kw:None):
    """Inspect each unique file identity; render alias-specific discovery facts."""
    allowed=[Path(p).resolve(strict=True) for p in allowed]
    groups={};updates={};errors=[];processed=inspected=0
    def failure(row,exc,phase):
        errors.append({'id':row['id'],'path':row['path'],'error':str(exc),'phase':phase})
    for row in captured:
        try:
            canonical,st,identity=_source(row['path'],allowed)
            groups.setdefault(identity[:2],[]).append((row,canonical,st,identity))
        except (OSError,ValueError,RuntimeError) as exc:
            failure(row,exc,'source_confinement');processed+=1
    on_progress(processed_rows=processed,inspected_sources=0,failed_rows=len(errors))
    for entries in groups.values():
        first,canonical,st,identity=entries[0]
        inspected+=1
        compatible=entries
        try:
            # Hardlinks can have incompatible extensions. Identify the shared
            # bytes once, then use a compatible path regardless of input order.
            with canonical.open('rb') as stream:magic=stream.read(16)
            actual='xisf' if magic[:8]==b'XISF0100' else 'fits' if magic[:8]==b'SIMPLE  ' else None
            compatible=[]
            for entry in entries:
                if actual is not None and _format_family(entry[1])==actual:compatible.append(entry)
                else:failure(entry[0],ValueError('Source alias image format does not match its actual primary header'),'source_format')
            if not compatible:
                processed+=len(entries)
                on_progress(processed_rows=processed,inspected_sources=inspected,
                            succeeded_rows=len(updates),failed_rows=len(errors))
                continue
            first,canonical,st,identity=compatible[0]
            before=bounded_header_identity(canonical)
            header=image_header(canonical)
            if any(type(header.get(k)) is not int or header[k]<=0 for k in ('NAXIS1','NAXIS2')):
                raise ValueError('Primary calibration image geometry is missing or invalid')
            evidence=processing_state_evidence(canonical,header)
            after=bounded_header_identity(canonical)
            if before!=after or evidence.get('header_sha256')!=after['sha256']:
                raise ValueError('Primary header changed during metadata inspection')
            if _source(canonical,allowed)[2]!=identity:
                raise ValueError('Source file identity changed during metadata inspection')
            for row,target,old_stat,expected in compatible:
                try:
                    current,now,observed=_source(row['path'],allowed)
                    if current!=target or observed!=expected:
                        raise ValueError('Imported alias changed during metadata inspection')
                    fresh=describe(Path(row['path']),primary_header=header,
                                   state_evidence=evidence,source_stat=now)
                    # Imported aliases are identities, never renamed/re-keyed.
                    for key in ('id','path','name','folder'):
                        if key in row:fresh[key]=deepcopy(row[key])
                    for key,value in row.items():
                        if 'alias' in key.casefold() or key=='canonical_source_id':fresh[key]=deepcopy(value)
                    fresh['metadata_schema_version']=1
                    fresh['metadata_inspection']={'scope':'Stable bounded primary header; no pixels or full content SHA',
                        'canonical_path':str(current),'header_identity':after,
                        'device':now.st_dev,'inode':now.st_ino,'bytes':now.st_size,'mtime_ns':now.st_mtime_ns}
                    # Fail the specific source rather than letting a parsed
                    # infinity poison the later finite-JSON catalog merge.
                    _typed_json(fresh)
                    updates[row['id']]=fresh
                except Exception as exc:failure(row,exc,'alias_stability')
        except Exception as exc:
            for row,*_ in compatible:failure(row,exc,'bounded_header')
        processed+=len(entries)
        on_progress(processed_rows=processed,inspected_sources=inspected,
                    succeeded_rows=len(updates),failed_rows=len(errors))
    return updates,errors,inspected


class MetadataUpgradeBusy(RuntimeError):
    def __init__(self,state):
        self.state=state
        super().__init__('Imported metadata or folder discovery is already active; follow the existing operation.')


class CalibrationMetadataUpgrades:
    def __init__(self,project,allowed,get_catalog,set_catalog,lock,scan_status,*,
                 inspector=inspect_imported_calibrations,thread_factory=threading.Thread):
        self.project=Path(project);self.allowed=allowed;self.get_catalog=get_catalog;self.set_catalog=set_catalog
        self.lock=lock;self.scan_status=scan_status;self.inspector=inspector;self.thread_factory=thread_factory
        self.folder=self.project/'diagnostics/calibration-metadata-upgrades'
        self.owner=process_identity(os.getpid());self.records={};self.threads={};self.record_lock=threading.RLock()
        self.progress_written={}
        if self.folder.exists():
            for path in self.folder.glob('*/status.json'):
                if not re.fullmatch('[0-9a-f]{32}',path.parent.name):continue
                try:
                    data=json.loads(path.read_text())
                    if re.fullmatch('[0-9a-f]{32}',path.parent.name) and data['operation_id']==path.parent.name:
                        self.records[data['operation_id']]=data
                except (OSError,ValueError,KeyError,TypeError):
                    self.records[path.parent.name]={'operation_id':path.parent.name,'status':'ownership_unknown',
                        'running':False,'message':'A preserved metadata operation could not be read; its state is unknown.'}

    def get(self,ident):
        if not isinstance(ident,str) or not re.fullmatch('[0-9a-f]{32}',ident):
            raise ValueError('Choose a saved metadata operation')
        with self.record_lock:
            if ident not in self.records:raise FileNotFoundError('Metadata operation was not found')
            result=deepcopy(self.records[ident])
        active=result.get('status') in {'queued','running'}
        owner=result.get('owner')
        if active and not _valid_identity(owner):
            result.update(raw_status=result['status'],status='ownership_unknown',running=False,
                          message='The preserved metadata owner identity is incomplete. No replacement was started.')
        elif active and ident in self.threads and not self.threads[ident].is_alive():
            result.update(raw_status=result['status'],status='interrupted',running=False,
                          message='The local metadata worker ended without a terminal receipt. No successful refresh is assumed.')
        elif active and ident not in self.threads:
            observed=probe_process(owner['pid'])
            present=observed.get('status')=='present' and _valid_identity(observed.get('identity'))
            if observed.get('status')=='absent' or (present and any(observed['identity'][k]!=owner[k] for k in ('pid','started','executable'))):
                result.update(raw_status=result['status'],status='interrupted',running=False,
                              message='The recorded metadata owner ended. No successful refresh is assumed; explicit retry is available.')
            else:result.update(status='ownership_unknown',running=False,
                               message='A preserved metadata owner is still present or cannot be inspected. No replacement was started.')
        return result

    def info(self,catalog):
        members=metadata_upgrade_members(catalog);generation=metadata_generation(catalog)
        with self.record_lock:
            same=[v for v in self.records.values() if generation in {v.get('source_generation'),v.get('catalog_generation'),v.get('target_catalog_generation')}]
        latest=max(same,key=lambda r:r.get('created',0),default=None)
        status=self.get(latest['operation_id']) if latest else None
        return {'needed_rows':len(members),'unique_cached_paths':len({r['path'] for r in members}),
            'source_generation':generation,'operation_id':status['operation_id'] if status else None,
            'status':status['status'] if status else None}

    def _save(self,ident,**changes):
        with self.record_lock:
            value={**self.records[ident],**changes,'updated':time.time()}
            atomic_json(self.folder/ident/'status.json',value)
            self.records[ident]=value
        return value

    def _progress(self,ident,**changes):
        # Keep visible counts current without fsync/replace for every source.
        # Terminal states are always persisted; this is not a completion cache.
        now=time.monotonic()
        if now-self.progress_written.get(ident,0)>=.25:
            self._save(ident,**changes);self.progress_written[ident]=now
        else:
            with self.record_lock:self.records[ident]={**self.records[ident],**changes,'updated':time.time()}

    def blocking_operation(self):
        for ident in list(self.records):
            current=self.get(ident)
            if current.get('status') not in TERMINAL:return current
        return None

    def start(self,request_id):
        if type(request_id) is not str or not 8<=len(request_id)<=128:
            raise ValueError('A persistent metadata request identity of8 to128 characters is required')
        with self.lock:
            with self.record_lock:
                previous=next((r for r in self.records.values() if r.get('request_id')==request_id),None)
            if previous:return self.get(previous['operation_id']),False
            unresolved=self.blocking_operation()
            if self.scan_status.get('running') or unresolved:
                raise MetadataUpgradeBusy(unresolved or deepcopy(self.scan_status))
            owner=process_identity(os.getpid())
            if not _valid_identity(owner):
                raise RuntimeError('Cannot verify the current metadata worker owner; no operation was started')
            current=deepcopy(self.get_catalog());captured=metadata_upgrade_members(current)
            ident=uuid.uuid4().hex;now=time.time()
            value={'operation_id':ident,'request_id':request_id,'status':'queued','running':True,
                'source_generation':metadata_generation(current),'catalog_generation':metadata_generation(current),
                'total_rows':len(captured),'total_cached_paths':len({r['path'] for r in captured}),
                'processed_rows':0,'inspected_sources':0,'succeeded_rows':0,'failed_rows':0,'skipped_rows':0,
                'errors':[],'message':'Updating only the already imported calibration headers. Original files and science settings are preserved.',
                'owner':owner,'created':now,'updated':now}
            atomic_json(self.folder/ident/'members.json',captured,immutable=True)
            atomic_json(self.folder/ident/'status.json',value,immutable=True)
            with self.record_lock:self.records[ident]=value
            self.scan_status.update(running=True,kind='calibration_metadata',operation_id=ident)
            thread=self.thread_factory(target=self._run,args=(ident,captured),daemon=True)
            self.threads[ident]=thread
            try:thread.start()
            except Exception as exc:
                self.scan_status.update(running=False)
                self._save(ident,status='failed',running=False,message='Metadata worker could not start: '+str(exc))
                raise
            return deepcopy(value),True

    def _run(self,ident,captured):
        try:
            self._save(ident,status='running')
            updates,errors,inspected=self.inspector(captured,list(self.allowed),
                lambda **progress:self._progress(ident,**progress))
            with self.lock:
                current=self.get_catalog()
                merged=merge_metadata_upgrade(current,captured,updates,errors,ident)
                catalog_path=self.project/'docs/catalog.json'
                original=catalog_path.read_bytes()
                if _typed_json(json.loads(original))!=_typed_json(current):raise RuntimeError('Stored catalog changed outside this metadata operation; no catalog was replaced')
                snapshot=self.folder/ident/'catalog-before.json'
                with snapshot.open('xb') as stream:
                    stream.write(original);stream.flush();os.fsync(stream.fileno())
                # Persist intent before publication. A terminal-save failure
                # may then be associated with the actual matching generation,
                # without claiming that this planned generation was published.
                self._save(ident,target_catalog_generation=metadata_generation(merged['catalog']),
                    errors=[{**e,'operation_id':ident} for e in errors])
                atomic_json(catalog_path,merged['catalog'])
                self.set_catalog(merged['catalog'])
            applied=merged['applied_ids'];skipped=[fid for fid in merged['skipped_ids'] if fid in updates]
            final='completed_with_errors' if errors or skipped else 'completed'
            self._save(ident,status=final,running=False,processed_rows=len(captured),
                inspected_sources=inspected,succeeded_rows=len(applied),failed_rows=len({e['id'] for e in errors}),
                skipped_rows=len(skipped),errors=[{**e,'operation_id':ident} for e in errors],
                catalog_generation=metadata_generation(merged['catalog']),
                message='Imported calibration metadata updated. Review the fresh selected plan; metadata alone does not prove physical calibration suitability.')
        except Exception as exc:
            try:self._save(ident,status='failed',running=False,message='Metadata upgrade failed: '+str(exc))
            except Exception:
                with self.record_lock:self.records[ident].update(status='failed',running=False,message='Metadata status could not be saved: '+str(exc))
        finally:
            with self.lock:
                if self.scan_status.get('operation_id')==ident:self.scan_status.update(running=False)
