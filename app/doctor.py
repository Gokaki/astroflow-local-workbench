"""Read-only installed-tool evidence refresh; native execution is separate.

The old checker created empty PixInsight profiles and could falsely report the
normal existing profile's three licensed modules unavailable. It is retained
in earlier project snapshots/receipts; this refresh never launches a host or
edits profiles, activation, system preferences or the native verification file.
"""
from datetime import datetime
import uuid
from catalog import PROJECT
from provenance import atomic_json
from pixinsight_adapter import capability_list,pipeline_capability_list,profile_readiness

PROBE_STATUS={'running':False}

def probe_tools():
    PROBE_STATUS.update(running=True,error=None)
    try:
        result={'check_type':'read-only current installed identities and existing verified native receipts',
                'native_execution_performed':False,'date':datetime.now().isoformat(),
                'finishing':capability_list(),'pipeline':pipeline_capability_list(),
                'profile_configuration':profile_readiness(),
                'limits':['This refresh does not rerun scientific processing or activate software.',
                          'Changed module/model identities require new controlled execution evidence.']}
        directory=PROJECT/'diagnostics'/'tool-refreshes'
        path=directory/(datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:8]+'.json')
        atomic_json(path,result,immutable=True)
        PROBE_STATUS.update(running=False,result=result,evidence=str(path))
    except Exception as exc:PROBE_STATUS.update(running=False,error=str(exc))
