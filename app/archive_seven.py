"""Narrow 7z/XISF inspection and exact streaming copies, system libarchive only.

Caller owns operation persistence/permit/publication. No science array decoding,
subprocess, extraction API, import-time IO or catalog changes. Partials retained.
"""
from pathlib import Path
import base64
import ctypes as C
import hashlib
import json
import math
import os
import re
import shutil
import stat
import struct
import time
import uuid
import archive_headers as H
import archive_preparation as P

LIBRARY = '/usr/lib/libarchive.dylib'
CAPS = {**P.CAPS, 'max_entries': 10000, 'max_walk_bytes': 64*1024**3,
        'max_archive_bytes': 2*1024**3}
INSPECTION_SECONDS = 120.0


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def _limits(value):
    out = dict(CAPS)
    if value is not None:
        if not isinstance(value, dict) or set(value)-set(out):
            raise P.PreparationError('Unsupported 7z limit fields')
        for key, v in value.items():
            if ((type(v) not in (int, float) if key == 'max_elapsed_seconds' else type(v) is not int)
                    or not math.isfinite(v) or not 0 < v <= out[key]):
                raise P.PreparationError('Invalid or increased 7z limit: '+key)
            out[key] = v
    return out


class _Seven:
    def __init__(self, stream, check, chunk):
        self.lib = C.CDLL(LIBRARY); self.check = check; self.handle = None
        def bind(name, args, ret):
            fn = getattr(self.lib, name); fn.argtypes = args; fn.restype = ret; return fn
        ptr=C.c_void_p
        self.new=bind('archive_read_new', [], ptr)
        self.support=bind('archive_read_support_format_7zip', [ptr], C.c_int)
        self.filters=bind('archive_read_support_filter_none', [ptr], C.c_int)
        self.open=bind('archive_read_open_fd', [ptr,C.c_int,C.c_size_t], C.c_int)
        self.next_header=bind('archive_read_next_header', [ptr,C.POINTER(ptr)], C.c_int)
        self.path=bind('archive_entry_pathname_utf8', [ptr], C.c_char_p)
        self.size=bind('archive_entry_size', [ptr], C.c_int64)
        self.has_size=bind('archive_entry_size_is_set', [ptr], C.c_int)
        self.kind=bind('archive_entry_filetype', [ptr], C.c_uint)
        self.symlink=bind('archive_entry_symlink', [ptr], C.c_char_p)
        self.hardlink=bind('archive_entry_hardlink', [ptr], C.c_char_p)
        self.encrypted=bind('archive_entry_is_encrypted', [ptr], C.c_int)
        self.read=bind('archive_read_data', [ptr,ptr,C.c_size_t], C.c_ssize_t)
        self.skip=bind('archive_read_data_skip', [ptr], C.c_int)
        self.close=bind('archive_read_close', [ptr], C.c_int)
        self.free=bind('archive_read_free', [ptr], C.c_int)
        self.error=bind('archive_error_string', [ptr], C.c_char_p)
        version=bind('archive_version_string', [], C.c_char_p)
        self.version=version().decode('utf-8','strict')
        self.buffer=C.create_string_buffer(chunk)
        self.handle=self.new()
        if not self.handle: raise P.PreparationError('Cannot allocate libarchive reader')
        try:
            self.ok(self.filters(self.handle)); self.ok(self.support(self.handle))
            self.ok(self.open(self.handle,stream.fileno(),chunk))
        except BaseException:
            try: self.finish()
            except Exception: pass
            raise
    def message(self):
        return (self.error(self.handle) or b'libarchive failure').decode('utf-8','replace')
    def ok(self, code):
        self.check()
        if code != 0: raise P.PreparationError('7z libarchive status '+str(code)+': '+self.message())
    def next(self, index):
        self.check(); entry=C.c_void_p(); code=self.next_header(self.handle,C.byref(entry)); self.check()
        if code == 1: return None
        self.ok(code)
        raw=self.path(entry)
        if raw is None or not 0 < len(raw) <= 4096: raise P.PreparationError('Unsupported 7z pathname encoding/length')
        name=raw.decode('utf-8','strict')
        if not self.has_size(entry): raise P.PreparationError('7z member has no declared length')
        return {'format':'7z','name':name,'bytes':int(self.size(entry)), 'index':index,
                'filetype':int(self.kind(entry)), 'encrypted':int(self.encrypted(entry)),
                'symlink':self.symlink(entry) is not None,'hardlink':self.hardlink(entry) is not None}
    def data(self, maximum=None):
        self.check(); size=len(self.buffer) if maximum is None else min(len(self.buffer),maximum)
        n=self.read(self.handle,self.buffer,size); self.check()
        if n < 0: raise P.PreparationError('7z payload error: '+self.message())
        return self.buffer.raw[:n]
    def skip_data(self): self.ok(self.skip(self.handle))
    def finish(self):
        if self.handle:
            a=self.handle; self.handle=None
            code=self.close(a); message=(self.error(a) or b'libarchive close failure').decode('utf-8','replace')
            free=self.free(a)
            if code != 0 or free != 0: raise P.PreparationError('7z reader close/free failed: '+message)


def _source(path, roots, expected, cap):
    requested=Path(path).absolute(); canonical=requested.resolve(strict=True)
    if not isinstance(roots,(list,tuple)) or not roots or not any(canonical.is_relative_to(Path(r).resolve(strict=True)) for r in roots):
        raise P.PreparationError('7z source escapes canonical allowed roots')
    if any(p.suffix.lower() != '.7z' for p in (requested,canonical)) or any(
            re.search(r'\.(?:downloading|part|crdownload|download)(?:\.|$)',part,re.I)
            for p in (requested,canonical) for part in p.parts):
        raise P.PreparationError('Only complete nominal .7z sources are admitted')
    s=canonical.stat(); before=H._identity(s)
    if not stat.S_ISREG(s.st_mode) or not 0 < before['bytes'] <= cap:
        raise P.PreparationError('7z source must be regular and within compressed-size cap')
    expected=H._expected_identity(expected)
    if expected is not None and any(before[k] != v for k,v in expected.items()):
        raise P.SourceChanged('7z source differs from reviewed identity')
    stream=os.fdopen(os.open(canonical,os.O_RDONLY|os.O_NOFOLLOW),'rb',buffering=0)
    try:
        P._check_source(requested,canonical,before,stream)
        if stream.read(6) != b"7z\xbc\xaf\x27\x1c": raise P.PreparationError('Source is not a 7z signature')
        stream.seek(0)
    except BaseException: stream.close(); raise
    return requested,canonical,before,stream


def _names(names,maximum):
    if (not isinstance(names,(list,tuple)) or not names or len(names)>maximum
            or any(not H._safe_member(n) or Path(n).suffix.lower() != '.xisf' for n in names)
            or len(set(names)) != len(names)):
        raise P.PreparationError('Choose bounded unique safe exact XISF members')
    return list(names)


def _entry(record, bounds, selected):
    if type(record['bytes']) is not int or record['bytes']<0 or record['bytes']>bounds['max_member_bytes']:
        raise P.PreparationError('7z member exceeds declared-size cap')
    if selected and (record['filetype'] != stat.S_IFREG or record['encrypted'] != 0
                     or record['symlink'] or record['hardlink'] or record['bytes'] <= 16):
        raise P.PreparationError('Selected 7z member must be a nonencrypted regular file, not a link')


def _directory(records):
    return {'format':'7z','entries':len(records),
            'sha256':hashlib.sha256(_json(records).encode()).hexdigest(),
            'identity_scope':'ordered names, lengths and member kinds reported by libarchive; no ZIP CRC'}


def _prefix(reader, total):
    def exact(n):
        out=bytearray()
        while len(out)<n:
            block=reader.data(n-len(out))
            if not block: raise P.PreparationError('Truncated XISF primary header')
            out.extend(block)
        return bytes(out)
    prefix=exact(16)
    if prefix[:8] != b'XISF0100': raise P.PreparationError('Unsupported XISF0100 signature')
    n,reserved=struct.unpack('<II',prefix[8:])
    if reserved or not 0<n<=H.CAPS['max_xml_bytes'] or total+n>H.CAPS['max_total_xml_bytes']:
        raise P.PreparationError('XISF XML length/reserved/aggregate limit invalid')
    return exact(n)


def inspect_seven_xisf_headers(archive_path, member_names, allowed_roots, *, expected_identity=None):
    started=time.monotonic(); stream=reader=None; requested=canonical=before=None
    result={'status':'failed','archive':{'requested_path':str(archive_path),'format':'7z'},'members':[],
            'errors':[],'payload_integrity_verified':False,'scientific_arrays_read':False,'extracted':False,
            'elapsed_cap':'cooperative C-call checks; not a hard timeout or native-memory sandbox',
            'limits':{**{k:H.CAPS[k] for k in ('max_entries','max_selected','max_xml_bytes','max_total_xml_bytes','max_xml_nodes','max_xml_depth')},
                      'max_elapsed_seconds':INSPECTION_SECONDS,'chunk_bytes':CAPS['chunk_bytes'],
                      'max_archive_bytes':CAPS['max_archive_bytes'],'max_walk_bytes':CAPS['max_walk_bytes']}}
    try:
        names=_names(member_names,H.CAPS['max_selected']); found={}; records=[]; xml_total=walk=0
        def check():
            if time.monotonic()-started>INSPECTION_SECONDS: raise P.PreparationError('7z cooperative inspection deadline exceeded')
        requested,canonical,before,stream=_source(archive_path,allowed_roots,expected_identity,CAPS['max_archive_bytes'])
        result['archive'].update(canonical_path=str(canonical),before=before)
        reader=_Seven(stream,check,CAPS['chunk_bytes']); result['libarchive_version']=reader.version
        while True:
            record=reader.next(len(records))
            if record is None: break
            if len(records)>=H.CAPS['max_entries']: raise P.PreparationError('7z entry-count cap exceeded')
            records.append(record); _entry(record,CAPS,record['name'] in names)
            walk+=record['bytes']
            if walk>CAPS['max_walk_bytes']: raise P.PreparationError('7z declared traversal-byte cap exceeded')
            name=record['name']
            if name in names:
                if name in found: raise P.PreparationError('Duplicate selected 7z member')
                raw=_prefix(reader,xml_total); xml_total+=len(raw)
                if 16+len(raw)>record['bytes']: raise P.PreparationError('XISF prefix exceeds member')
                facts=H._primary_xml(raw,H.CAPS,reader)
                found[name]={'member':name,'status':'inspected','archive_member':record,
                             'payload_integrity_verified':False,'xml_bytes':len(raw),
                             'xml_sha256':hashlib.sha256(raw).hexdigest(),'xml_base64':base64.b64encode(raw).decode(),
                             'requested_member_prefix_bytes':16+len(raw),'facts':facts}
            # May decode solid-block payload internally; not a complete selected payload check.
            reader.skip_data()
        if set(found)!=set(names): raise P.PreparationError('Missing exact selected 7z member')
        result['members']=[found[n] for n in names]
        result['archive']['member_directory']=_directory(records)
        result.update(status='inspected',xml_bytes_returned=xml_total,declared_traversal_bytes=walk)
    except P.SourceChanged as exc: result.update(status='source_changed'); result['errors'].append(str(exc))
    except Exception as exc: result['errors'].append(str(exc))
    finally:
        if reader:
            try: reader.finish()
            except Exception as exc: result['status']='failed'; result['errors'].append(str(exc))
        if stream:
            try:
                P._check_source(requested,canonical,before,stream)
                result['archive']['after']=H._identity(os.fstat(stream.fileno()))
            except Exception as exc: result['status']='source_changed'; result['errors'].append(str(exc))
            stream.close()
        if result['status'] != 'inspected': result['members']=[]
        result['elapsed_seconds']=time.monotonic()-started
    return result


def _observation(observation,names,bounds):
    if not isinstance(observation,dict) or observation.get('status')!='inspected': raise P.PreparationError('Successful 7z inspection required')
    archive=observation['archive']; before=H._expected_identity(archive.get('before'))
    if (archive.get('format')!='7z' or before is None or set(before)!=set(H.IDENTITY_FIELDS)
            or _json(before)!=_json(archive.get('after')) or not isinstance(archive.get('member_directory'),dict)):
        raise P.PreparationError('Stable full typed 7z source identity and directory seal required')
    selected=[]
    for name in names:
        matches=[x for x in observation.get('members',[]) if x.get('member')==name]
        if len(matches)!=1 or matches[0].get('status')!='inspected': raise P.PreparationError('Selected member was not uniquely inspected')
        item=matches[0]; record=item['archive_member']; _entry(record,bounds,True)
        if record.get('format')!='7z' or record.get('name')!=name: raise P.PreparationError('7z member identity mismatch')
        raw=base64.b64decode(item['xml_base64'],validate=True)
        if (type(item.get('xml_bytes')) is not int or not 0<len(raw)<=H.CAPS['max_xml_bytes']
                or len(raw)!=item['xml_bytes'] or item['requested_member_prefix_bytes']!=16+len(raw)
                or 16+len(raw)>record['bytes'] or hashlib.sha256(raw).hexdigest()!=item['xml_sha256']):
            raise P.PreparationError('Inspected XISF prefix identity is invalid')
        selected.append(item)
    if sum(x['archive_member']['bytes'] for x in selected)>bounds['max_total_bytes']:
        raise P.PreparationError('Selected 7z bytes exceed aggregate cap')
    return archive,before,selected


def prepare_seven_xisf_members(observation, member_names, allowed_roots, cache_root, *,
                              cancel_event=None, on_progress=None, limits=None):
    started=time.monotonic(); stream=reader=None; namespace_fd=None
    requested=canonical=before=None; created=[]; namespace_identity=None
    report={'status':'failed','archive':{},'selected_members':[],'files':[],'output_dir':None,
            'retained_partial_files':[],'errors':[],'stream_integrity_verified':False,'selected_bytes':0,'completed_bytes':0,'completed_members':0,
            'qualifications':['Selected bytes/SHA and applicable libarchive EOF/integrity checks do not establish scientific state or calibration.',
                              'No science arrays decoded; no whole-archive SHA or ZIP CRC claimed.',
                              'Cooperative cancellation/deadline; native codec memory and a blocked C call are not a hard sandbox.']}
    try:
        bounds=_limits(limits); names=_names(member_names,bounds['max_selected']); report['limits']=bounds
        archive,before,selected=_observation(observation,names,bounds); byname={i['member']:i for i in selected}
        report.update(selected_members=names,selected_bytes=sum(x['archive_member']['bytes'] for x in selected))
        report['archive']={k:archive[k] for k in ('requested_path','canonical_path','before','format','member_directory')}
        def check():
            if cancel_event is not None and cancel_event.is_set(): raise P.PreparationCancelled('7z preparation cancelled; partials retained')
            if time.monotonic()-started>bounds['max_elapsed_seconds']: raise P.PreparationError('7z cooperative preparation deadline exceeded')
        def progress():
            check()
            if on_progress is not None: on_progress({k:report[k] for k in ('selected_bytes','completed_bytes','completed_members')}|{'selected_members':len(names)})
            check()
        check()
        requested,canonical,current,stream=_source(archive['requested_path'],allowed_roots,before,bounds['max_archive_bytes'])
        if canonical!=Path(archive['canonical_path']) or current!=before: raise P.SourceChanged('Canonical inspected 7z changed')
        cache=Path(cache_root).absolute(); cache.mkdir(parents=True,exist_ok=True)
        if cache.is_symlink(): raise P.PreparationError('Cache root must not be a symlink')
        cache=cache.resolve(strict=True)
        if shutil.disk_usage(cache).free<report['selected_bytes']+P.DISK_RESERVE_BYTES: raise P.PreparationError('Insufficient selected-copy disk capacity plus2GiB reserve')
        archive_name=canonical.name
        if not H._safe_member(archive_name): raise P.PreparationError('Unsafe archive basename')
        root_fd=os.open(cache,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            name=uuid.uuid4().hex; os.mkdir(name,0o700,dir_fd=root_fd)
            namespace_fd=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=root_fd)
        finally: os.close(root_fd)
        namespace=cache/name; report['output_dir']=str(namespace); namespace_identity=os.fstat(namespace_fd)
        reader=_Seven(stream,check,bounds['chunk_bytes']); report['libarchive_version']=reader.version
        progress(); records=[]; seen=set(); walk=xml_total=0
        while True:
            record=reader.next(len(records))
            if record is None: break
            if len(records)>=bounds['max_entries']: raise P.PreparationError('7z entry cap exceeded')
            records.append(record); selected_here=record['name'] in byname; _entry(record,bounds,selected_here)
            walk+=record['bytes']
            if walk>bounds['max_walk_bytes']: raise P.PreparationError('7z declared traversal cap exceeded')
            item=byname.get(record['name']); output=None; kept=None; prefix=bytearray(); digest=hashlib.sha256(); count=0
            if item:
                if item['member'] in seen: raise P.PreparationError('Duplicate selected 7z member')
                seen.add(item['member'])
                if _json(record)!=_json(item['archive_member']): raise P.SourceChanged('Inspected member identity differs')
                destination=namespace/archive_name/Path(item['member'])
                kept={'member':item['member'],'path':str(destination),'bytes':0,'status':'partial','archive_member':record}
                output=P._destination(namespace_fd,archive_name,item['member']); created.append(kept)
            try:
                while True:
                    block=reader.data()
                    if not block: break  # Selected full EOF is required, not read-to-declared-size only.
                    count+=len(block)
                    if count>record['bytes']: raise P.PreparationError('7z actual member bytes exceed declared length')
                    if item:
                        if report['completed_bytes']+len(block)>bounds['max_total_bytes']: raise P.PreparationError('7z actual selected bytes exceed limit')
                        if output.write(block)!=len(block): raise P.PreparationError('Short copied-file write')
                        digest.update(block); need=item['requested_member_prefix_bytes']-len(prefix)
                        if need>0: prefix.extend(block[:need])
                        kept['bytes']+=len(block); report['completed_bytes']+=len(block); progress()
                if count!=record['bytes']: raise P.PreparationError('7z member EOF length differs')
                if item:
                    expected=b'XISF0100'+struct.pack('<II',item['xml_bytes'],0)
                    if prefix[:16]!=expected or bytes(prefix[16:])!=base64.b64decode(item['xml_base64'],validate=True): raise P.SourceChanged('Copied XISF header differs from inspected bytes')
                    facts=H._primary_xml(bytes(prefix[16:]),H.CAPS,reader)
                    if _json(facts)!=_json(item['facts']): raise P.SourceChanged('Copied primary facts differ')
                    xml_total+=item['xml_bytes']
                    if xml_total>H.CAPS['max_total_xml_bytes']: raise P.PreparationError('Copied aggregate XML cap exceeded')
                    output.flush(); os.fsync(output.fileno()); kept['output_identity']=H._identity(os.fstat(output.fileno()))
                    kept.update(status='verified_payload',sha256=digest.hexdigest(),header_sha256=item['xml_sha256'],
                                selected_eof_verified=True, stream_integrity_verified=False, integrity_method='libarchive-7z-stream',
                                integrity_scope='Full selected member length/SHA; libarchive selected EOF, archive EOF and strict return codes; no independent ZIP CRC')
                    report['completed_members']+=1; P._check_source(requested,canonical,before,stream); progress()
            finally:
                if output: output.close()
        report['declared_traversal_bytes']=walk
        if seen!=set(names) or _json(_directory(records))!=_json(archive['member_directory']): raise P.SourceChanged('Full 7z selected set/directory differs')
        progress()  # Last callback precedes all final output/source checks.
        for item in created:
            p=Path(item['path'])
            if p.is_symlink() or not p.resolve(strict=True).is_relative_to(namespace) or H._identity(p.stat())!=item['output_identity']: raise P.PreparationError('Prepared 7z output changed before completion')
        now=namespace.stat()
        if (now.st_dev,now.st_ino)!=(namespace_identity.st_dev,namespace_identity.st_ino): raise P.PreparationError('Prepared namespace changed')
        check(); P._check_source(requested,canonical,before,stream); report['status']='completed'
    except P.PreparationCancelled as exc: report['status']='cancelled'; report['errors'].append(str(exc))
    except P.SourceChanged as exc: report['status']='source_changed'; report['errors'].append(str(exc))
    except Exception as exc: report['errors'].append(str(exc))
    finally:
        if reader:
            try: reader.finish()
            except Exception as exc:
                if report['status']=='completed': report['status']='failed'
                report['errors'].append(str(exc))
        if stream:
            try:
                P._check_source(requested,canonical,before,stream); report['archive']['after']=H._identity(os.fstat(stream.fileno()))
            except Exception as exc: report['status']='source_changed'; report['errors'].append(str(exc))
            stream.close()
        if namespace_fd is not None: os.close(namespace_fd)
        if report['status']=='completed':
            report['stream_integrity_verified']=True
            for item in created: item['stream_integrity_verified']=True
            byname={x['member']:x for x in created}; report['files']=[byname[n] for n in report['selected_members']]
        else: report['retained_partial_files']=created
        report['elapsed_seconds']=time.monotonic()-started
    return report
