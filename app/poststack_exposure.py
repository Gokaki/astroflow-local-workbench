"""Bounded saved-member exposure provenance; no image/header/native IO.

Root authenticates the current artifact. This resolver reads producer metadata,
not original acquisition files. Capture IDs are documentary raw-event identities,
not hardware UUIDs or physical shutter certification. No content-only deduplication.
"""
from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
from pathlib import Path
import hashlib
import json
import re
import shlex
import time

MAX_FILE = 16 * 1024**2
MAX_BYTES = 64 * 1024**2
MAX_FILES = 32
MAX_MEMBERS = 10000
SHA = re.compile(r'[a-f0-9]{64}')
LEAF = re.compile(r'[A-Za-z0-9_-]{1,128}')

class ExposureEvidenceError(ValueError):
    pass

def _need(ok, message):
    if not ok: raise ExposureEvidenceError(message)

def _cancel(event):
    if event is not None and event.is_set():
        from resources import ResourceCancelled
        raise ResourceCancelled('Exposure provenance inspection cancelled')

def _seconds(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        return None
    text=str(value)
    if len(text)>256: return None
    try: d=Decimal(text)
    except InvalidOperation: return None
    if not d.is_finite() or d<=0 or abs(d.adjusted())>128: return None
    return format(d,'f')

def _pairs(items):
    result={}
    for key,value in items:
        if key in result: raise ExposureEvidenceError('Duplicate metadata key: '+key)
        result[key]=value
    return result

def _stamp(stat): return stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns

class _Reader:
    def __init__(self, project, event):
        self.project=Path(project).resolve();self.event=event;self.cache={};self.evidence=[];self.bytes=0
    def text(self, path):
        _cancel(self.event);path=Path(path).resolve()
        _need(path.is_relative_to(self.project/'runs'), 'Exposure evidence must stay in saved runs')
        _need(path.suffix in {'.json','.ssf'}, 'Only saved JSON/SSF evidence may be read')
        if path in self.cache:return self.cache[path][0]
        _need(len(self.cache)<MAX_FILES,'Exposure metadata file-count capacity exceeded')
        with path.open('rb') as stream:
            before=stream.fileno();import os
            a=os.fstat(before);_need(a.st_size<=MAX_FILE,'Exposure metadata file capacity exceeded')
            raw=stream.read(MAX_FILE+1);b=os.fstat(before)
        _need(len(raw)<=MAX_FILE and _stamp(a)==_stamp(b),'Exposure metadata changed or exceeded capacity during read')
        _need(self.bytes+len(raw)<=MAX_BYTES,'Exposure aggregate metadata capacity exceeded')
        self.bytes+=len(raw);text=raw.decode('utf-8');digest=hashlib.sha256(raw).hexdigest()
        self.cache[path]=(text,digest);self.evidence.append(str(path.relative_to(self.project))+'#sha256='+digest)
        _cancel(self.event);return text
    def json(self,path):
        return json.loads(self.text(path),parse_float=Decimal,object_pairs_hook=_pairs,
                          parse_constant=lambda v:(_ for _ in ()).throw(ExposureEvidenceError('Nonfinite metadata number: '+v)))

def _ref(project, run, leaf):return str((run/leaf).relative_to(project))

def _product(status, relative, sha=None):
    products=[p for p in status.get('products',[]) if isinstance(p,dict) and p.get('relative')==relative]
    _need(len(products)==1,'Exact published product membership is missing or ambiguous')
    p=products[0]
    _need(p.get('validation_status')=='technical_valid' and p.get('source_integrity')=='all selected original source hashes unchanged',
          'Published product lacks completed technical/source integrity evidence')
    _need(isinstance(p.get('sha256'),str) and SHA.fullmatch(p['sha256']), 'Published product content seal missing')
    if sha is not None:_need(p['sha256']==sha,'Artifact content seal differs from its saved product')
    return p

def _native_copy(reader, run, folder, source, output, crop=False):
    lines=[shlex.split(line,comments=True) for line in reader.text(run/folder/(folder+'.ssf')).splitlines() if line.strip()]
    allowed={'requires','set32bits','setext','setmem','load','save','close'}|({'crop'} if crop else set())
    _need(all(line and line[0] in allowed for line in lines),'Saved copy/crop script contains an unsupported transformation')
    _need([line[1:] for line in lines if line[0]=='load']==[[str(source)]],'Saved script load does not bind the expected input')
    saves=[line[1:] for line in lines if line[0]=='save']
    _need(len(saves)==1 and saves[0] in [[str(output)],[str(output),'-chksum']],'Saved script save does not bind the expected output')
    _need(sum(line[0]=='crop' for line in lines)==int(crop),'Saved crop lineage is not explicit')
    runner=reader.json(run/folder/'siril.log.runner.json')
    drain=runner.get('descendant_drain',{})
    _need(type(runner.get('returncode')) is int and runner['returncode']==0 and drain.get('inspection_status')=='verified' and drain.get('remaining_members')==[],
          'Saved copy/crop native execution was not successfully drained')

def _field(record, key):
    evidence=record.get('metadata_evidence',{}).get(key,{})
    return record.get(key) if evidence.get('origin')=='header' and evidence.get('value')==record.get(key) else None

def _date_value(value):
    if not isinstance(value,str):return None
    m=re.fullmatch(r'(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,12}))?(Z|[+-]\d{2}:\d{2})?',value)
    if not m:return None
    try:
        y,mo,d,h,mi,se=map(int,m.groups()[:6]);ordinal=date(y,mo,d).toordinal()
        if h>23 or mi>59 or se>59:return None
        fraction=Fraction('0.'+(m[7] or '0'));zone=m[8]
        offset=0
        if zone and zone!='Z':
            zh,zm=map(int,zone[1:].split(':'))
            if zh>23 or zm>59:return None
            offset=(zh*60+zm)*60*(1 if zone[0]=='+' else -1)
        return ('explicit_utc' if zone else 'recorded_naive_clock',Fraction(ordinal*86400+h*3600+mi*60+se-offset)+fraction)
    except (ValueError,OverflowError):return None

def _leaf(fid, record, before, after, binding, event_evidence):
    path=record.get('path');duration=_seconds(_field(record,'exposure'))
    header=before.get('header_identity',{})
    good=(before.get('path')==path and after.get('path')==path and after.get('unchanged') is True
        and isinstance(before.get('sha256'),str) and SHA.fullmatch(before['sha256']) and before['sha256']==after.get('sha256')
        and binding.get('path')==path and binding.get('expected_sha256')==before['sha256']
        and binding.get('bytes')==before.get('bytes') and binding.get('mtime_ns')==before.get('mtime_ns')
        and binding.get('header_identity')==header and isinstance(header.get('sha256'),str) and SHA.fullmatch(header['sha256']))
    _need(good,'Member source/header/content audit graph is incomplete or inconsistent: '+fid)
    camera=_field(record,'camera');stamp=_date_value(_field(record,'date'))
    raw=(record.get('stage')=='raw' and str(_field(record,'role') or '').lower()=='light'
         and type(before.get('device')) is int and type(before.get('inode')) is int and before['inode']>0
         and isinstance(camera,str) and bool(camera.strip()) and stamp is not None and duration is not None)
    leaf={'id':fid,'status':'used','evidence':event_evidence,
          'seconds':duration,'time_basis':'historical_receipt' if duration is not None else 'unknown',
          'acquisition':{'id':None,'basis':'unknown','evidence':[]},'sha256':before['sha256']}
    info=None
    if raw:
        basis={'source_object':[str(before['device']),str(before['inode'])], 'header_sha256':header['sha256'],
               'camera':camera,'date':str(record['date']),'exposure_seconds':duration,'role':'light'}
        token=hashlib.sha256(json.dumps(basis,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        info={'token':token,'clock':stamp[0],'start':stamp[1],'end':stamp[1]+Fraction(duration),'camera':camera,'leaf':leaf,
              'object':tuple(basis['source_object']),'evidence':event_evidence+['Audited raw LIGHT source object + header-origin exposure/date/camera; scoped documentary capture event, not hardware UUID.']}
    return leaf,info

def _claims(artifact, record=None):
    headers=deepcopy(artifact.get('header_declarations',[]));history=deepcopy(artifact.get('historical_claims',[]))
    if record:
        live=_seconds(_field(record,'live_time'));exposure=_seconds(_field(record,'exposure'));count=_field(record,'stack_count')
        if live is not None:
            claim={'id':str(record['id'])+':header-live','basis':'header_declared','seconds':live,'evidence':['Canonical supplied record: header LIVETIME; not actual retained member evidence.']}
            if type(count) is int and count>=0:claim['frame_count']=str(count)
            headers.append(claim)
        elif exposure is not None and type(count) is int and count>0:
            with localcontext() as context:
                context.prec=len(exposure)+len(str(count))+4
                total=Decimal(exposure)*count
            headers.append({'id':str(record['id'])+':header-count-exposure','basis':'header_declared','seconds':format(total,'f'),'frame_count':str(count),
                            'evidence':['Canonical supplied record: header stack count × per-frame exposure; not an authenticated member sum.']})
    return headers,history

def exposure_inputs(project, artifact, source_reference, cancel_event=None):
    """Return core leafschema inputs + independent evidence/qualifications/timing.

    References: {kind:product,job_id,relative} or {kind:catalog,frame_id,record?}.
    No catalog scan/read, original stat/header/pixels/hash or native action.
    """
    start=time.perf_counter_ns();reader=_Reader(project,cancel_event);project=reader.project
    _need(isinstance(artifact,dict) and isinstance(source_reference,dict),'Canonical artifact/reference objects required')
    mode=artifact.get('acquisition_mode','unknown');_need(mode in {'mono','osc','unknown'},'Explicit canonical acquisition mode required')
    acquisition={'kind':mode,'evidence':deepcopy(artifact.get('acquisition_evidence',[]))}
    if mode=='osc' and not acquisition['evidence']:acquisition={'kind':'unknown','evidence':[]}
    _need(isinstance(artifact.get('sha256'),str) and SHA.fullmatch(artifact['sha256']), 'Canonical artifact full content seal required')
    members=[];quals=[];record=source_reference.get('record')
    _need(record is None or isinstance(record,dict),'Canonical catalog record must be an object')
    if record is not None:
        _need(record.get('path')==artifact.get('path') and ('frame_id' not in source_reference or record.get('id')==source_reference['frame_id']), 'Canonical supplied record does not bind the selected artifact')
    headers,history=_claims(artifact,record)
    _need(isinstance(headers,list) and isinstance(history,list),'Exposure declarations must be lists')
    output={'members':members,'acquisition_mode':acquisition,'header_declarations':headers,'historical_claims':history,'qualifications':quals,'evidence':reader.evidence}
    try:
        _cancel(cancel_event)
        _need(source_reference.get('kind') in (None,'product','catalog'),'Unsupported source reference kind')
        if source_reference.get('kind')=='catalog' or ('frame_id' in source_reference and 'job_id' not in source_reference):
            if record is not None:
                _need(record.get('id')==source_reference.get('frame_id') and record.get('path')==artifact.get('path'),'Canonical catalog record does not match selected artifact')
            quals.append('Actual retained acquisition members are unavailable. Header/historical totals remain separate declarations; RGB components share one acquisition ledger, never triple exposure.')
            if record and record.get('name'):quals.append('Supplied filename is retained only as a label, not exposure evidence: '+str(record['name']))
            return output
        ident=source_reference.get('job_id');relative=source_reference.get('relative')
        _need(isinstance(ident,str) and LEAF.fullmatch(ident) and isinstance(relative,str),'Exact saved product reference required')
        root=(project/'runs').resolve();run=(root/ident).resolve();target=(run/relative).resolve()
        _need(run.parent==root and run.name==ident and not Path(relative).is_absolute() and target.is_relative_to(run),'Invalid saved product path')
        _need(str(target)==artifact.get('path'),'Artifact path differs from selected product')
        status=reader.json(run/'status.json');_need(status.get('id')==ident and status.get('status') in {'completed','completed_with_warnings'},'Producer run is not completed')
        product=_product(status,relative,artifact.get('sha256'))
        execution=reader.json(run/'execution.json')
        _need(status.get('recipe_hash')==execution.get('recipe_hash'),'Producer recipe identities differ')
        if execution.get('mode')!='Mono' or len(execution.get('channels',[]))!=1:
            quals.append('This retained-member resolver supports explicit single-mono grouped integration only; no total is inferred for composed palettes or unmatched history.')
            return output
        channel=execution['channels'][0];name=channel['name'];_need(isinstance(name,str) and LEAF.fullmatch(name),'Invalid producer channel')
        _need(artifact.get('layout')=='mono' and acquisition['kind']!='osc','Mono member graph does not establish this artifact acquisition family')
        if acquisition['kind']=='unknown' and channel.get('input_state',{}).get('channel_layout')=='mono':
            acquisition.update(kind='mono',evidence=[_ref(project,run,'execution.json')+'#channels.0.input_state.channel_layout'])
        group=reader.json(run/(name+'_group_execution.json'));merge=group['merge'];contract=group['contract']
        _need(merge.get('ok') is True and merge.get('policy')=='group-count-mean-v1','No successful count-weighted group merge')
        merged=Path(merge['output']);_need(merged.is_relative_to(run),'Group merge path is outside producer')
        _product(status,str(merged.relative_to(run)),merge.get('sha256'))
        historical_total=_seconds(merge.get('total_exposure_seconds'))
        if historical_total:
            history.append({'id':ident+':'+name+':native-merge','basis':'historical_receipt_verified','seconds':historical_total,'frame_count':str(merge['total_count']),
                            'evidence':[_ref(project,run,name+'_group_execution.json')+'#merge; aggregate kept separate from reconstructed raw leaves.']})
        aligned=run/'channels'/(name+'_aligned.fit')
        if target!=merged:
            _product(status,str(aligned.relative_to(run)))
            _native_copy(reader,run,'crop_all_channels',merged,aligned,crop=True)
            if target!=aligned:
                _need(target==run/'products/Mono_linear.fit','Product lacks a supported exact saved membership lineage')
                _native_copy(reader,run,'single_channel_output',aligned,target)
        coverage=status.get('integration_coverage',{}).get(name,{})
        _need(coverage.get('ok') is True and coverage.get('estimator')=='group-count-mean-v1' and coverage.get('integrated_input')==str(merged)
              and coverage.get('integrated_sha256')==merge['sha256'],'Published channel coverage does not bind this merge')
        mapping=coverage['registered_source_mapping'];groups=group['groups'];ids=contract['frame_ids']
        _need(type(merge.get('total_count')) is int and type(contract.get('total_count')) is int and type(coverage.get('frame_count')) is int,'Exposure membership counts must be integers, not Boolean flags')
        _need(isinstance(ids,list) and 0<len(ids)<=MAX_MEMBERS and all(isinstance(fid,str) and LEAF.fullmatch(fid) for fid in ids) and len(ids)==len(set(ids)),'Invalid bounded selected group member IDs')
        _need(set(mapping)==set(ids) and coverage.get('frame_count')==len(ids)==merge.get('total_count')==contract.get('total_count'),'Coverage/group native membership counts differ')
        _need(contract==execution.get('group_contract') and group.get('no_second_resampling') is True,'Executed group contract differs from saved recipe')
        _need(len(groups)==len(merge['groups']),'Merge group correspondence missing')
        registered={row['path']:row for row in coverage['sources']};nested=[];flat=[]
        for row,weighted in zip(groups,merge['groups']):
            gids=row['frame_ids'];native=row['native_members'];qa=row.get('full_native_mean_qa',{})
            _need(type(row['count']) is int and type(weighted['count']) is int and row['count']>0 and row['count']==len(gids)==len(native)==weighted['count'] and row['sha256']==weighted['sha256'] and row['final_group_mean']==weighted['path']
                  and qa.get('native_mean_pixels_verified') is True,'Native group execution/readback is incomplete')
            _need([item['frame_id'] for item in native]==gids,'Native group order differs from source members')
            for item in native:
                fid=item['frame_id'];binding=mapping[fid];observed=registered.get(binding['registered'],{})
                _need(item.get('after_identity_and_sha_verified') is True and item['resolved_path']==binding['registered'] and item['sha256']==binding['registered_sha256']
                      and observed.get('sha256')==observed.get('sha256_after')==item['sha256'],'Native member is not the fully checked registered source')
            flat.extend(gids);nested.append((row['id'],gids))
        _need(len(flat)==len(set(flat)) and set(flat)==set(ids),'Group membership overlaps or differs from the active set')
        pref=reader.json(run/'preflight.json');_need(pref.get('recipe_hash')==status['recipe_hash'],'Saved member headers have another producer identity')
        before={x['path']:x for x in reader.json(run/'source-content-before.json')};after={x['path']:x for x in reader.json(run/'source-content-after.json')}
        duplicate=reader.json(run/'acquisition-duplicate-audit.json');_need(duplicate.get('byte_identical_groups')==[],'Selected acquisition duplicate audit is missing or nonempty')
        records=pref['records'];records=list(records.values()) if isinstance(records,dict) else records
        _need(isinstance(records,list) and len(records)<=MAX_MEMBERS and all(isinstance(r,dict) for r in records),'Invalid bounded member metadata records')
        rows={r['id']:r for r in records};_need(len(rows)==len(records),'Duplicate member metadata identities')
        bindings=execution['source_bindings'];leaves={};events=[]
        for fid in ids:
            _cancel(cancel_event);rec=rows[fid];path=mapping[fid]['source']
            _need(rec.get('id')==fid and rec.get('path')==path and path in channel['lights'],'Preflight/source/native mapping differs')
            refs=[_ref(project,run,name+'_group_execution.json')+'#native_members:'+fid,_ref(project,run,'preflight.json')+'#records:'+fid,
                  _ref(project,run,'source-content-before.json')+'#'+fid,_ref(project,run,'source-content-after.json')+'#'+fid]
            leaf,event=_leaf(fid,rec,before[path],after[path],bindings[fid],refs);leaves[fid]=leaf
            if event:events.append(event)
        # Confirm only distinct documentary raw events, not ambiguous same-time aliases.
        ambiguous=set();streams={}
        for event in events:streams.setdefault(event['camera'],[]).append(event)
        for stream in streams.values():
            if len({e['clock'] for e in stream})>1:
                ambiguous.update(e['token'] for e in stream);continue
            ordered=sorted(stream,key=lambda e:e['start']);cluster=[];end=None
            def close_cluster():
                if len({e['object'] for e in cluster})>1:ambiguous.update(e['token'] for e in cluster)
            for event in ordered:
                if end is not None and event['start']>=end:close_cluster();cluster=[];end=None
                cluster.append(event);end=max(end,event['end']) if end is not None else event['end']
            close_cluster()
        for event in events:
            if event['token'] not in ambiguous:
                event['leaf']['acquisition']={'id':'raw-event:'+event['token'],'basis':'confirmed','evidence':event['evidence']}
        if len({gid for gid,_ in nested})!=len(nested):raise ExposureEvidenceError('Duplicate executed group identities')
        for gid,gids in nested:
            members.append({'id':ident+':'+gid,'status':'used','evidence':[_ref(project,run,name+'_group_execution.json')+'#'+gid], 'members':[leaves[fid] for fid in gids]})
        quals.append('Retained-member time uses saved executed membership, header-origin duration and unchanged source audits. Capture IDs are scoped documentary raw events bound to audited source objects; not hardware UUIDs, physical shutter certification or per-pixel effective depth.')
        if len(events)!=len(ids) or ambiguous:quals.append('Some acquisition identities remain unknown or overlapping; no complete independent exposure total is inferred for those members.')
    except (ExposureEvidenceError,OSError,KeyError,TypeError,ValueError,AttributeError) as exc:
        members.clear();quals.append('Retained-member provenance unavailable: '+str(exc)+' No aggregate is promoted to actual members.')
    finally:
        output['timing']={'wall_seconds':(time.perf_counter_ns()-start)/1e9,'metadata_files_read':len(reader.cache),'metadata_bytes_read':reader.bytes}
    return output
