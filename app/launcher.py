"""Offline local-launcher candidate; import does not inspect or launch anything."""
from contextlib import contextmanager
from pathlib import Path
import argparse,errno,fcntl,hashlib,json,os,queue,re,subprocess,sys,threading,time,urllib.error,urllib.request,uuid,webbrowser

BASE_URL='http://127.0.0.1:8765'
APPLICATION_ID='astroflow.local'
PROTOCOL_SCHEMA=2
REQUIRED_FEATURES={'product_workflow','open_pixinsight','reveal_artifact'}
MAX_BOOTSTRAP_BYTES=2*1024*1024

class LaunchError(RuntimeError):pass
class ServiceAbsent(Exception):pass

def project_identity(project):
    path=str(Path(project).resolve())
    return path,hashlib.sha256(path.encode('utf-8')).hexdigest()

def validate_bootstrap(value,project,*,expected_instance=None,expected_pid=None):
    if not isinstance(value,dict):raise LaunchError('The local response is not an AstroFlow bootstrap object.')
    service=value.get('service_identity');path,digest=project_identity(project)
    if not isinstance(service,dict) or service.get('application_id')!=APPLICATION_ID:
        raise LaunchError('Port 8765 belongs to another application or an older AstroFlow service. Nothing was stopped. Use the correct project, or resolve the occupied port before reopening.')
    if type(service.get('protocol_schema')) is not int or service['protocol_schema']!=PROTOCOL_SCHEMA:
        raise LaunchError('The running AstroFlow protocol is incompatible. A reviewed service update is needed; this launcher will not restart it.')
    if service.get('project_path')!=path or service.get('project_id')!=digest:
        raise LaunchError('Port 8765 is serving a different AstroFlow project. Open that project, or resolve the port conflict. Nothing was stopped.')
    if service.get('ready') is not True:raise LaunchError('AstroFlow answered but has not declared itself ready. Nothing was restarted.')
    instance=service.get('instance_id');pid=service.get('pid')
    if not isinstance(instance,str) or not re.fullmatch('[0-9a-f]{32}',instance) or type(pid) is not int or pid<=0:
        raise LaunchError('The running service has incomplete instance identity.')
    if expected_instance is not None and (instance!=expected_instance or pid!=expected_pid):
        raise LaunchError('The listener is not the service instance started by this attempt. No second service will be launched.')
    schema=value.get('schema');features=value.get('features')
    if not isinstance(schema,dict) or type(schema.get('schema_version')) is not int or schema['schema_version']!=2:
        raise LaunchError('The running workbench schema is incompatible.')
    if not isinstance(features,dict) or any(type(v) is not bool for v in features.values()):
        raise LaunchError('The running workbench returned an invalid capability inventory.')
    missing=sorted(k for k in REQUIRED_FEATURES if features.get(k) is not True)
    if missing:raise LaunchError('The running service is missing required local actions: '+', '.join(missing)+'. A reviewed update is needed; no automatic restart was attempted.')
    return {k:service[k] for k in ('application_id','protocol_schema','project_path','project_id','instance_id','pid','ready')}

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        raise LaunchError('Port 8765 redirected the local identity request. No service was started.')

def decode_json(raw):
    def unique(items):
        result={}
        for k,v in items:
            if k in result:raise LaunchError('The local bootstrap contains duplicate fields.')
            result[k]=v
        return result
    def invalid(_):raise LaunchError('The local bootstrap contains invalid numbers.')
    try:return json.loads(raw.decode('utf-8'),object_pairs_hook=unique,parse_constant=invalid)
    except (ValueError,UnicodeError) as exc:raise LaunchError('Port 8765 did not return valid AstroFlow JSON.') from exc

def read_bootstrap(*,opener=None):
    # Per-opener settings only; do not change system proxies or global opener.
    opener=opener or urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    try:
        with opener.open(BASE_URL+'/api/bootstrap',timeout=2) as r:
            if r.status!=200 or r.geturl()!=BASE_URL+'/api/bootstrap':raise LaunchError('The local identity response changed address or status.')
            if r.headers.get_content_type()!='application/json':raise LaunchError('Port 8765 returned a non-JSON service response.')
            raw=r.read(MAX_BOOTSTRAP_BYTES+1)
            if len(raw)>MAX_BOOTSTRAP_BYTES:raise LaunchError('The local bootstrap exceeded its bounded response size.')
    except urllib.error.HTTPError as exc:raise LaunchError('Port 8765 answered HTTP '+str(exc.code)+'. It is occupied or not ready; no replacement was started.') from exc
    except urllib.error.URLError as exc:
        reason=exc.reason
        if isinstance(reason,OSError) and reason.errno==errno.ECONNREFUSED:raise ServiceAbsent() from exc
        raise LaunchError('The local service could not be identified. Check its existing log or the port conflict; no replacement was started.') from exc
    except (TimeoutError,OSError) as exc:raise LaunchError('The local identity request failed or timed out; absence was not established.') from exc
    return decode_json(raw)

def probe(*,reader=read_bootstrap,wall_seconds=2.5):
    # urllib's socket timeout is per operation, not a total slow-response limit.
    # A daemon reader provides a finite launcher wait without killing a server.
    result=queue.Queue(maxsize=1)
    def read():
        try:result.put((True,reader()))
        except BaseException as exc:result.put((False,exc))
    thread=threading.Thread(target=read,daemon=True);thread.start();thread.join(wall_seconds)
    if thread.is_alive():raise LaunchError('The local service did not identify itself in time. No replacement was started.')
    ok,value=result.get_nowait()
    if not ok:raise value
    return value

def check_runtime(project):
    python=project/'.venv/bin/python';server=project/'app/server.py'
    if not python.is_file() or not os.access(python,os.X_OK):raise LaunchError('The project Python runtime is missing or not executable: '+str(python)+'. Restore the supplied runtime; nothing was installed.')
    if not server.is_file():raise LaunchError('The AstroFlow server entry is missing: '+str(server))

def launch(project,*,probe_fn=probe,spawn=subprocess.Popen,open_browser=webbrowser.open,
           runtime_check=check_runtime,clock=time.monotonic,sleep=time.sleep,nonce=uuid.uuid4):
    project=Path(project).resolve();runtime_check(project)
    try:
        identity=validate_bootstrap(probe_fn(),project);started=False
    except ServiceAbsent:
        started=True;instance=nonce().hex
        logpath=project/'diagnostics'/'launcher-server.log';logpath.parent.mkdir(parents=True,exist_ok=True)
        try:
            with logpath.open('ab') as log:
                child=spawn([str(project/'.venv/bin/python'),str(project/'app/server.py'),'--port','8765','--instance-id',instance],
                            cwd=project,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        except OSError as exc:raise LaunchError('AstroFlow could not start: '+type(exc).__name__+'. See '+str(logpath)+'. No retry was attempted.') from exc
        deadline=clock()+30
        while True:
            code=child.poll()
            if code is not None:raise LaunchError('The new service exited with code '+str(code)+'. See '+str(logpath)+'. It was not relaunched.')
            remaining=deadline-clock()
            if remaining<=0:raise LaunchError('The new service did not become ready. See '+str(logpath)+'. It was left untouched; do not repeatedly launch it.')
            try:
                value=probe_fn();identity=validate_bootstrap(value,project,expected_instance=instance,expected_pid=child.pid)
                if child.poll() is not None:raise LaunchError('The new service exited before readiness could be confirmed. See '+str(logpath))
                break
            except ServiceAbsent:sleep(min(.25,remaining))
    if open_browser(BASE_URL) is not True:
        raise LaunchError('AstroFlow is ready, but the browser did not confirm opening. Open '+BASE_URL+' manually. The service was not restarted.')
    return {'status':'ready','started_new_service':started,'identity':identity,'url':BASE_URL}

@contextmanager
def launcher_lock(project):
    folder=project/'diagnostics';folder.mkdir(parents=True,exist_ok=True)
    with (folder/'launcher.lock').open('a+b') as lock:
        deadline=time.monotonic()+6
        while True:
            try:fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB);break
            except BlockingIOError:
                if time.monotonic()>=deadline:raise LaunchError('Another AstroFlow launch is in progress. Wait for its result, then reopen once. Nothing was stopped.')
                time.sleep(.1)
        try:yield
        finally:fcntl.flock(lock.fileno(),fcntl.LOCK_UN)

def main():
    raise RuntimeError("Historical service entry point is disabled in this source-review edition. Open historical_ui/index.html instead.")
    parser=argparse.ArgumentParser();parser.add_argument('--project',required=True);args=parser.parse_args()
    project=Path(args.project).resolve()
    try:
        with launcher_lock(project):result=launch(project)
        print('AstroFlow is ready: '+result['url']+'\nYou can close this Terminal window.');return 0
    except (LaunchError,OSError) as exc:
        message='AstroFlow could not open: '+str(exc)
        print(message,file=sys.stderr)
        try:
            (project/'diagnostics').mkdir(parents=True,exist_ok=True)
            with (project/'diagnostics/launcher-errors.log').open('a') as f:f.write(time.strftime('%Y-%m-%d %H:%M:%S')+' '+message+'\n')
        except OSError:print('The project log could not be written; retain this Terminal message.',file=sys.stderr)
        return 1

if __name__=='__main__':raise SystemExit(main())
