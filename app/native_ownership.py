"""Persisted owned-native identity checks across service interruption.

Only identifies processes; never kills a process discovered from disk. A stale
PID is not treated as ownership without matching launch time and executable.
"""
from workbench_config import configured_path
from pathlib import Path
import json,subprocess,time
PROJECT=configured_path('WORKSPACE', '.local')


def _positive_pid(value):
    return type(value) is int and value > 0


def _valid_start(value):
    if not isinstance(value,str):return False
    words=value.split()
    if len(words)!=5:return False
    # Do not depend on English weekday/month names or change locale settings.
    # The numeric lstart columns must still be usable, not arbitrary five words.
    clock=words[3].split(':')
    return (words[2].isdigit() and 1<=int(words[2])<=31
            and len(words[4])==4 and words[4].isdigit() and int(words[4])>=1900
            and len(clock)==3 and all(len(v)==2 and v.isdigit() for v in clock)
            and 0<=int(clock[0])<24 and 0<=int(clock[1])<60 and 0<=int(clock[2])<61)


def _valid_identity(identity):
    return (isinstance(identity,dict) and _positive_pid(identity.get('pid'))
            and _valid_start(identity.get('started'))
            and isinstance(identity.get('executable'),str) and bool(identity['executable'].strip()))


def probe_process(pid):
    """Strict tri-state observation; unavailable inspection is never absence.

    macOS ps returns 1 without stdout/stderr for a valid PID that is absent.
    A diagnostic such as 'process id too large' is not that absence result.
    No process discovered here is signalled or otherwise changed.
    """
    if not _positive_pid(pid):
        return {'status':'unknown','identity':None,'reason':'Invalid process ID'}
    try:
        value=subprocess.run(['/bin/ps','-p',str(pid),'-o','lstart=,comm='],capture_output=True,text=True,timeout=3)
        if not isinstance(value.stdout,str) or not isinstance(value.stderr,str):
            return {'status':'unknown','identity':None,'reason':'Unusable process inspection output'}
        line=value.stdout.strip()
        diagnostic=value.stderr.strip()
        if value.returncode==1 and not line and not diagnostic:
            return {'status':'absent','identity':None,'reason':'Valid PID is absent from ps'}
        if value.returncode or diagnostic or not line or len(line.splitlines())!=1:
            return {'status':'unknown','identity':None,'reason':'Process inspection failed or returned incomplete output'+(': '+diagnostic[:160] if diagnostic else '')}
        words=line.split(None,5)
        if len(words)!=6:
            return {'status':'unknown','identity':None,'reason':'Process inspection output has an unsupported format'}
        identity={'pid':pid,'started':' '.join(words[:5]),'executable':words[5]}
        if not _valid_identity(identity):
            return {'status':'unknown','identity':None,'reason':'Process identity is incomplete'}
        return {'status':'present','identity':identity,'reason':None}
    except (OSError,ValueError,subprocess.TimeoutExpired) as exc:
        return {'status':'unknown','identity':None,'reason':'Process inspection unavailable: '+type(exc).__name__}


def process_identity(pid):
    """Legacy nonthrowing helper for already-owned Popen callers.

    Critical recovery/ownership decisions use probe_process or matches instead;
    this compatibility return deliberately cannot prove absence.
    """
    probe=probe_process(pid)
    return probe['identity'] if probe['status']=='present' else None


def matches(identity):
    if not _valid_identity(identity):
        raise RuntimeError('Cannot verify an incomplete recorded process identity')
    probe=probe_process(identity['pid'])
    if probe['status']=='unknown':
        raise RuntimeError('Process identity inspection unavailable: '+str(probe['reason']))
    if probe['status']=='absent':
        return False
    return all(probe['identity'][k]==identity[k] for k in ['pid','started','executable'])


def process_group_identities(pgid):
    if not _positive_pid(pgid):
        raise RuntimeError('Invalid private process-group ID')
    try:
        result=subprocess.run(['/bin/ps','-axo','pid=,pgid=,stat=,lstart=,comm='],capture_output=True,text=True,timeout=3)
        if (result.returncode or not isinstance(result.stdout,str) or not isinstance(result.stderr,str)
                or result.stderr.strip() or not result.stdout.strip()):
            raise RuntimeError('Cannot inspect owned native process group')
        found=[]
        for line in result.stdout.splitlines():
            if not line.strip():continue
            fields=line.split(None,8)
            if len(fields)!=9:
                raise RuntimeError('Native process-group inspection has an unsupported format')
            pid,group=int(fields[0]),int(fields[1])
            if pid<0 or group<0 or not _valid_start(' '.join(fields[3:8])):
                raise RuntimeError('Native process-group inspection has invalid identities')
            # A zombie has exited and cannot execute or retain image memory.
            # macOS can briefly replace its comm with '(Python)' during reap.
            if group==pgid and not fields[2].startswith('Z'):
                identity={'pid':pid,'started':' '.join(fields[3:8]),'executable':fields[8]}
                if not _valid_identity(identity):
                    raise RuntimeError('Native process-group member identity is incomplete')
                found.append(identity)
        return sorted(found,key=lambda item:item['pid'])
    except (OSError,ValueError,subprocess.TimeoutExpired) as exc:raise RuntimeError('Owned native process-group inspection failed') from exc

def drain_owned_group(pgid, *, grace_seconds=10, cancel_event=None):
    """Wait for a private, freshly launched session to finish its helpers.

    This never signals a discovered process. Host exit is not proof that frozen
    Python resource trackers and workers have already completed teardown.
    """
    start=time.monotonic()
    initial=[];remaining=[];error=None
    try:
        initial=process_group_identities(pgid)
        remaining=initial
        while remaining and time.monotonic()-start<grace_seconds:
            if cancel_event is not None and cancel_event.wait(.1):break
            if cancel_event is None:time.sleep(.1)
            remaining=process_group_identities(pgid)
        # Always refresh after cancellation too: don't publish stale membership.
        remaining=process_group_identities(pgid) if remaining else []
    except RuntimeError as exc:error=str(exc)
    return {'initial_members':initial,'remaining_members':remaining,
            'inspection_status':'unknown' if error else 'verified','inspection_error':error,
            'wall_seconds':time.monotonic()-start,'grace_seconds':grace_seconds,
            'policy':'bounded private-session teardown wait; no discovered processes signalled'}

def unresolved_native_record(file, *, permit_held=False):
    """Inspect one preserved record; return a blocker or confirmed-clear None.

    A missing file is allowed here; lifecycle callers separately reject a missing
    registry when the saved job claims an active native process. Other read,
    parse, identity or process-inspection failures raise rather than disappear.
    """
    file=Path(file)
    try:
        record=json.loads(file.read_text())
    except FileNotFoundError:
        return None
    except (OSError,ValueError,TypeError) as exc:
        raise RuntimeError('Native ownership record could not be inspected: '+str(file)) from exc
    if not isinstance(record,dict):
        raise RuntimeError('Native ownership record is malformed: '+str(file))
    status=record.get('status')
    if status=='stopped':
        return None
    if status not in {'running','running_descendants','inspection_failed'}:
        raise RuntimeError('Native ownership record has an unknown state: '+str(file))
    pgid=record.get('pgid')
    identity,owner=record.get('identity'),record.get('owner')
    if (not _positive_pid(pgid) or not _positive_pid(record.get('owner_pid')) or not _valid_identity(identity) or identity['pid']!=pgid
            or not _valid_identity(owner) or record.get('owner_pid')!=owner['pid']):
        raise RuntimeError('Active native ownership identities are incomplete or inconsistent: '+str(file))
    if status=='running' and not permit_held and matches(owner):
        # Its live service still owns native work and must hold the shared lock.
        # The lifecycle API independently disables retry for that live owner.
        return None
    # Once the caller actually holds the global permit, another live owner
    # cannot legitimately retain native work under it. Inspect its whole group
    # too: an exception during Popen setup may have released that owner's lock.
    # The leader can exit before finally updates the registry; scan the ENTIRE
    # private group for every orphan/teardown state, not just the old member list.
    alive=process_group_identities(pgid)
    if not alive:
        return None
    return {'record':str(file),'job_id':file.parent.name,'identities':alive,
            'reason':('Recorded private native process group is not empty while the caller holds the shared permit'
                      if permit_held else 'Recorded private native process group is not empty after owner interruption or host teardown'),
            'inspection_status':'verified','recorded_status':status,
            'policy':'All current private-group members block; no discovered process is signalled'}


def unresolved_native_records(runs=None, *, permit_held=False):
    found=[]
    for file in sorted(Path(runs or PROJECT/'runs').glob('*/active-native.json')):
        blocker=unresolved_native_record(file,permit_held=permit_held)
        if blocker is not None:found.append(blocker)
    return found
