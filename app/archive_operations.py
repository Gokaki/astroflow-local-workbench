"""Durable archive inspection/preparation operations, separate from image jobs.

The server resolves saved analyses and owns catalog publication. This worker
never accepts browser paths, launches native hosts or changes a scientific draft.
"""
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import math
import os
import re
import threading
import time
import uuid

from archive_headers import inspect_zip_xisf_headers, _identity
from archive_evidence import summarize_observation
from native_ownership import process_identity, probe_process, _valid_identity
from provenance import atomic_json


ARCHIVE_PREPARATION_READY = True
ACTIVE = {'queued', 'inspecting', 'waiting_resources', 'preparing', 'publishing'}
TERMINAL = {'completed', 'failed', 'cancelled', 'interrupted'}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _fingerprint(kind, request):
    action = {key: value for key, value in request.items() if key != 'archive'}
    return _digest({'kind': kind, 'request': action})


def _id(value):
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{32}', value):
        raise ValueError('Choose a saved archive operation')
    return value


class ArchiveBusy(RuntimeError):
    def __init__(self, operation):
        self.operation = operation
        super().__init__('An archive operation is still active or its owner is uncertain; follow that operation.')


class ArchiveOperations:
    def __init__(self, project, allowed, get_analysis, publish, *,
                 inspector=None, preparer=None,
                 prepare_context=None, thread_factory=threading.Thread):
        self.project = Path(project)
        self.allowed = list(allowed)
        self.get_analysis = get_analysis
        self.publish = publish
        self.inspector = inspector
        self.preparer = preparer
        self.prepare_context = prepare_context
        self.thread_factory = thread_factory
        self.folder = self.project/'diagnostics/archive-operations'
        self.cache = self.project/'imports/archive-cache'
        self.lock = threading.RLock()
        self.records = {}
        self.threads = {}
        self.cancels = {}
        self.progress_written = {}
        if self.folder.exists():
            for path in self.folder.glob('*/status.json'):
                if not re.fullmatch('[0-9a-f]{32}', path.parent.name):
                    continue
                try:
                    value = json.loads(path.read_bytes())
                    if (not isinstance(value, dict) or value.get('operation_id') != path.parent.name
                            or value.get('kind') not in {'archive_inspection', 'archive_preparation'}
                            or value.get('status') not in ACTIVE | TERMINAL
                            or not isinstance(value.get('request_id'), str)
                            or not isinstance(value.get('request_fingerprint'), str)
                            or any(type(value.get(key)) not in (int, float)
                                   or not math.isfinite(value[key]) or value[key] < 0
                                   for key in ('created_at', 'updated_at'))):
                        raise ValueError('Malformed saved operation')
                    _json(value)
                    self.records[path.parent.name] = value
                except (OSError, ValueError, TypeError):
                    self.records[path.parent.name] = {
                        'operation_id': path.parent.name, 'kind': 'archive_unknown',
                        'request_id': '', 'created_at': 0, 'updated_at': 0,
                        'status': 'ownership_unknown',
                        'running': False, 'owner_status': 'unknown',
                        'message': 'A saved archive record is unreadable; no replacement or deletion was performed.',
                        'errors': [], 'qualifications': [], 'progress': {}}

    def get(self, ident):
        _id(ident)
        with self.lock:
            if ident not in self.records:
                raise FileNotFoundError('Archive operation was not found')
            value = deepcopy(self.records[ident])
            thread = self.threads.get(ident)
        value.pop('request_fingerprint', None)
        value.pop('owner', None)
        value['owner_status'] = 'absent' if value['status'] in TERMINAL else 'unknown'
        if value['status'] not in ACTIVE:
            return value
        owner = self.records[ident].get('owner')
        if not _valid_identity(owner):
            value.update(raw_status=value['status'], status='ownership_unknown', running=False,
                         message='The saved archive owner identity is incomplete; no retry was started.')
        elif thread is not None:
            if thread.is_alive():
                value['owner_status'] = 'owned'
            else:
                value.update(raw_status=value['status'], status='interrupted', running=False,
                             owner_status='absent',
                             message='The worker ended without a terminal receipt. Retained files and any publication must be reviewed; no retry was started.')
        else:
            observed = probe_process(owner['pid'])
            identity = observed.get('identity')
            present = observed.get('status') == 'present' and _valid_identity(identity)
            if observed.get('status') == 'absent' or (present and any(
                    identity[key] != owner[key] for key in ('pid', 'started', 'executable'))):
                value.update(raw_status=value['status'], status='interrupted', running=False,
                             owner_status='absent',
                             message='The previous owner ended. Retained files and publication evidence remain; no automatic retry was started.')
            elif present:
                value.update(raw_status=value['status'], status='foreign_running', running=True,
                             owner_status='foreign_live',
                             message='The recorded owner is still present in another worker session; follow its existing operation.')
            else:
                value.update(raw_status=value['status'], status='ownership_unknown', running=False,
                             message='The recorded owner cannot be inspected; retry and cancel are unavailable.')
        return value

    def list(self):
        with self.lock:
            ids = sorted(self.records, key=lambda i: self.records[i].get('created_at', 0), reverse=True)
        return [self.get(ident) for ident in ids[:100]]

    def _save(self, ident, **changes):
        with self.lock:
            value = {**self.records[ident], **changes, 'updated_at': time.time()}
            atomic_json(self.folder/ident/'status.json', value)
            self.records[ident] = value
        return value

    def _progress(self, ident, **progress):
        with self.lock:
            value = {**self.records[ident].get('progress', {}), **progress}
        now = time.monotonic()
        if now-self.progress_written.get(ident, 0) >= .25:
            self._save(ident, progress=value)
            self.progress_written[ident] = now
        else:
            with self.lock:
                self.records[ident] = {**self.records[ident], 'progress': value, 'updated_at': time.time()}

    def _previous(self, request_id, fingerprint):
        if type(request_id) is not str or not 8 <= len(request_id) <= 128:
            raise ValueError('A persistent archive request identity of8 to128 characters is required')
        for ident, value in self.records.items():
            if value.get('request_id') == request_id:
                if value.get('request_fingerprint') != fingerprint:
                    raise ValueError('Request identity belongs to a different archive action or selection')
                return self.get(ident)
        return None

    def _create(self, kind, request_id, request):
        fingerprint = _fingerprint(kind, request)
        previous = self._previous(request_id, fingerprint)
        if previous is not None:
            return previous, False
        for ident in self.records:
            current = self.get(ident)
            if current['status'] not in TERMINAL:
                raise ArchiveBusy(current)
        owner = process_identity(os.getpid())
        if not _valid_identity(owner):
            raise RuntimeError('The current archive worker owner could not be verified')
        ident = uuid.uuid4().hex
        now = time.time()
        value = {'operation_id': ident, 'kind': kind, 'request_id': request_id,
                 'request_fingerprint': fingerprint, 'status': 'queued', 'running': True,
                 'owner': owner, 'owner_status': 'owned', 'created_at': now, 'updated_at': now,
                 'message': 'Archive action queued; no scientific processing was started.',
                 'progress': {'selected_members': None, 'completed_members': 0,
                              'selected_bytes': None, 'completed_bytes': 0},
                 'errors': [], 'qualifications': []}
        atomic_json(self.folder/ident/'request.json', request, immutable=True)
        atomic_json(self.folder/ident/'status.json', value, immutable=True)
        self.records[ident] = value
        self.cancels[ident] = threading.Event()
        try:
            thread = self.thread_factory(target=self._run, args=(ident, request), daemon=True)
            self.threads[ident] = thread
            thread.start()
        except Exception as exc:
            self._save(ident, status='failed', running=False, message='Archive worker could not start: '+str(exc))
            raise
        return self.get(ident), True

    def start_inspection(self, request_id, analysis_id, archive_index):
        _id(analysis_id)
        if type(archive_index) is not int or archive_index < 0:
            raise ValueError('Choose an exact archive in the saved material analysis')
        # Fingerprint uses the stable browser action, not a fresh path/stat.
        # Lost replies can therefore recover the same saved operation even if
        # a later analysis or source state has changed.
        request = {'analysis_id': analysis_id, 'archive_index': archive_index}
        with self.lock:
            fingerprint = _fingerprint('archive_inspection', request)
            previous = self._previous(request_id, fingerprint)
            if previous is not None:
                return previous, False
            analysis = self.get_analysis(analysis_id)
            archives = analysis.get('archives', [])
            if archive_index >= len(archives):
                raise ValueError('The archive is no longer present in that material analysis')
            archive = deepcopy(archives[archive_index])
            if not isinstance(archive.get('path'), str) or Path(archive['path']).suffix.lower() not in {'.zip', '.7z'}:
                raise ValueError('Choose a complete ZIP or 7z archive containing XISF images.')
            # Keep the capture outside the idempotency fingerprint, immutable.
            return self._create('archive_inspection', request_id, request | {'archive': archive})

    def start_preparation(self, request_id, inspection_id, member_ids):
        _id(inspection_id)
        if (not isinstance(member_ids, list) or not 1 <= len(member_ids) <= 64
                or any(not isinstance(x, str) or not re.fullmatch('[0-9a-f]{64}', x) for x in member_ids)
                or len(set(member_ids)) != len(member_ids)):
            raise ValueError('Choose unique exact inspected image members')
        request = {'inspection_id': inspection_id, 'member_ids': list(member_ids)}
        with self.lock:
            previous = self._previous(request_id, _fingerprint('archive_preparation', request))
            if previous is not None:
                return previous, False
            inspected = self.get(inspection_id)
            if inspected.get('kind') != 'archive_inspection' or inspected['status'] != 'completed':
                raise ValueError('Finish a successful archive inspection before preparing images')
            members = {m['member_id']: m for m in inspected['inspection']['members']}
            if any(mid not in members or members[mid]['status'] != 'inspected' for mid in member_ids):
                raise ValueError('Selection includes unavailable or unsupported member observations')
            return self._create('archive_preparation', request_id, request)

    def cancel(self, ident):
        with self.lock:
            current = self.get(ident)
            if current['owner_status'] != 'owned' or current['status'] not in ACTIVE-{'publishing'}:
                raise ValueError('Only this worker’s active archive operation can be cancelled; publication is atomic')
            self.cancels[ident].set()
            self._save(ident, cancel_requested=True,
                       message='Cancellation requested; retained partial files will not be deleted.')
            return self.get(ident)

    def audit_path(self, ident):
        self.get(ident)
        path = self.folder/ident/'audit.json'
        return path if path.exists() else self.folder/ident/'status.json'

    def _run(self, ident, request):
        event = self.cancels[ident]
        try:
            if event.is_set():
                self._save(ident, status='cancelled', running=False, message='Cancelled before source inspection.')
            elif self.records[ident]['kind'] == 'archive_inspection':
                self._inspect(ident, request, event)
            else:
                self._prepare(ident, request, event)
        except Exception as exc:
            try:
                published_path = self.folder/ident/'catalog-publication.json'
                if event.is_set() and self.records[ident]['status'] != 'publishing':
                    self._save(ident, status='cancelled', running=False,
                               message='Archive operation cancelled; all partial files were retained.')
                elif self.records[ident]['status'] == 'publishing' and published_path.exists():
                    published = json.loads(published_path.read_bytes())
                    self._save(ident, status='completed', running=False,
                               prepared_files=published['prepared_files'], catalog_generation=published['catalog_generation'],
                               retained_partial_files=[], errors=[{'error': 'A terminal status save failed: '+str(exc)}],
                               message='Catalog publication completed; its saved receipt recovered the terminal status without copying files again.')
                else:
                    uncertain = self.records[ident]['status'] == 'publishing'
                    self._save(ident, status='failed', running=False, errors=[{'error': str(exc)}],
                               publication_status='unconfirmed' if uncertain else 'not_published',
                               message=('Catalog update outcome is unconfirmed; refresh the material library and review retained evidence. '
                                        if uncertain else 'Archive action failed: ')+str(exc)
                                       +'. All existing and partial files were retained.')
            except Exception:
                with self.lock:
                    self.records[ident].update(status='failed', running=False,
                        message='Archive status persistence failed; retained evidence requires review: '+str(exc))
        finally:
            try:
                folder = self.folder/ident
                audit = {'status': deepcopy(self.records[ident]), 'request': request}
                for name in ['inspection.json', 'preparation.json', 'catalog-publication.json']:
                    path = folder/name
                    if path.exists():
                        raw = path.read_bytes()
                        audit[name] = {'sha256': hashlib.sha256(raw).hexdigest(), 'record': json.loads(raw)}
                atomic_json(folder/'audit.json', audit, immutable=True)
            except Exception:
                # Do not reclassify a valid catalog publication as absent just
                # because a separate aggregate download could not be saved.
                pass

    def _inspect(self, ident, request, event):
        self._save(ident, status='inspecting', message='Reading bounded primary image headers; no pixels are processed.')
        archive = request['archive']
        path = Path(archive['path'])
        canonical = path.resolve(strict=True)
        roots = [Path(root).resolve(strict=True) for root in self.allowed]
        if not any(canonical.is_relative_to(root) for root in roots):
            raise ValueError('Archive resolves outside the allowed material roots')
        names = []
        for entry in archive.get('members', []):
            name = entry if isinstance(entry, str) else entry.get('name', entry.get('path')) if isinstance(entry, dict) else None
            if isinstance(name, str) and name.lower().endswith('.xisf') and name not in names:
                names.append(name)
        if not 1 <= len(names) <= 64:
            raise ValueError('Choose an archive listing with1 to64 exact XISF image members')
        current = path.stat()
        for field, observed in [('bytes', current.st_size), ('mtime_ns', current.st_mtime_ns)]:
            if field in archive and (type(archive[field]) is not int or archive[field] != observed):
                raise ValueError('Archive changed since material analysis; analyze its current contents again')
        inspector = self.inspector
        if inspector is None:
            if path.suffix.lower() == '.7z':
                from archive_seven import inspect_seven_xisf_headers
                inspector = inspect_seven_xisf_headers
            else:
                inspector = inspect_zip_xisf_headers
        report = inspector(str(path), names, list(self.allowed), expected_identity=_identity(current))
        atomic_json(self.folder/ident/'inspection.json', report, immutable=True)
        summary = summarize_observation(report, ident)
        summary['archive'] = {'name': path.name, 'path': str(path), 'bytes': current.st_size, 'format': path.suffix.lower()[1:]}
        usable = sum(m['status'] == 'inspected' for m in summary['members'])
        errors = [{'error': x} for x in report.get('errors', [])]
        errors += [{'member': m['name'], 'error': m.get('error')} for m in summary['members'] if m['status'] != 'inspected']
        status = 'cancelled' if event.is_set() else 'completed' if usable else 'failed'
        self._save(ident, status=status, running=False, inspection=summary,
                   observation_sha256=_digest(report), errors=errors,
                   progress={'selected_members': len(names), 'completed_members': len(summary['members']),
                             'selected_bytes': None, 'completed_bytes': None},
                   message='Primary headers inspected. Review exact images and state limitations before preparation.' if usable
                           else 'No usable primary-header observation is available; originals were preserved.')

    def _prepare(self, ident, request, event):
        source_id = request['inspection_id']
        prior = self.get(source_id)
        raw = (self.folder/source_id/'inspection.json').read_bytes()
        observation = json.loads(raw)
        if _digest(observation) != self.records[source_id].get('observation_sha256'):
            raise ValueError('Saved canonical inspection changed; no source preparation started')
        canonical = summarize_observation(observation, source_id)
        mapping = {m['member_id']: m for m in canonical['members']}
        if any(mid not in mapping or mapping[mid]['status'] != 'inspected' for mid in request['member_ids']):
            raise ValueError('Canonical inspected members no longer match the exact selected identities')
        names = [mapping[mid]['name'] for mid in request['member_ids']]
        selected_bytes = sum(mapping[mid]['bytes'] for mid in request['member_ids'])
        self._save(ident, inspection_id=source_id, selected_member_ids=request['member_ids'],
                   progress={'selected_members': len(names), 'completed_members': 0,
                             'selected_bytes': selected_bytes, 'completed_bytes': 0})
        def waiting(label):
            self._save(ident, status='waiting_resources', message='Waiting for the shared processing resource: '+label)
        if self.prepare_context is None:
            raise RuntimeError('Shared resource admission is not configured; no payload copy started')
        with self.prepare_context(ident, event, waiting):
            if event.is_set():
                self._save(ident, status='cancelled', running=False, message='Cancelled before archive preparation.')
                return
            if (self.cache.is_symlink() or not self.cache.resolve().is_relative_to(self.project.resolve(strict=True))):
                raise ValueError('Import cache resolves outside the owned project; no payload copy started')
            self._save(ident, status='preparing', message='Copying exact selected image members into a fresh import cache.')
            preparer = self.preparer
            if preparer is None:
                if Path(observation['archive']['canonical_path']).suffix.lower() == '.7z':
                    from archive_seven import prepare_seven_xisf_members
                    preparer = prepare_seven_xisf_members
                else:
                    from archive_preparation import prepare_zip_xisf_members
                    preparer = prepare_zip_xisf_members
            report = preparer(observation, names, list(self.allowed), self.cache,
                              cancel_event=event,
                              on_progress=lambda progress: self._progress(ident, **progress))
            atomic_json(self.folder/ident/'preparation.json', report, immutable=True)
            retained = report.get('files', []) if report['status'] == 'completed' else report.get('retained_partial_files', [])
            self._save(ident, output_dir=report.get('output_dir'), retained_partial_files=retained,
                       errors=report.get('errors', []), qualifications=report.get('qualifications', []))
            if report['status'] != 'completed' or event.is_set():
                self._save(ident, status='cancelled' if event.is_set() or report['status'] == 'cancelled' else 'failed',
                           running=False, message='Archive preparation did not publish sources. All partial files were retained.')
                return
            # Cancel admission and the transition into atomic publication use
            # the same lock. A cancellation cannot be acknowledged in between
            # the final event check and catalog publication.
            with self.lock:
                if event.is_set():
                    self._save(ident, status='cancelled', running=False,
                               message='Cancelled before catalog publication; verified copies were retained.')
                    return
                self._save(ident, status='publishing', message='Verified selected members; updating the imported material library.')
            published = self.publish(ident, report, observation, request['member_ids'], mapping)
            atomic_json(self.folder/ident/'catalog-publication.json', published, immutable=True)
            self._save(ident, status='completed', running=False,
                       prepared_files=published['prepared_files'], catalog_generation=published['catalog_generation'],
                       retained_partial_files=[],
                       progress={'selected_members': len(names), 'completed_members': len(names),
                                 'selected_bytes': selected_bytes, 'completed_bytes': selected_bytes},
                       message='Selected images imported. Review their source state and analyze the prepared material before processing.')
