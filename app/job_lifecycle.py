"""Read-only recovery eligibility for persisted jobs after service interruption.

Historical status files remain untouched. A live Job is handled by its owner;
absence from one service's memory alone never establishes owner death.
"""
from copy import deepcopy
from pathlib import Path

NONTERMINAL={'running','queued','waiting_resources','waiting_catalog','cancel_requested'}
RETRYABLE={'failed','cancelled','interrupted'}


def effective_saved_state(saved, run, *, owner_cache=None):
    from native_ownership import matches,unresolved_native_records
    state=deepcopy(saved)
    primary_copy=saved.get('job_kind')=='scientific_primary_copy'
    state.update(recorded_status=saved.get('status'),cancel_available=False,
                 retry_available=saved.get('status') in RETRYABLE and not primary_copy)
    if primary_copy:state['retry_policy']='fresh_task_review'
    if saved.get('status') not in NONTERMINAL:
        return state
    state['retry_available']=False
    state['retry_policy']='fresh_task_review' if primary_copy else 'fresh_run'
    def uncertain(reason):
        state.update(status='inspection_required',service_ownership='unknown',
                     recovery_reason=reason,error=reason)
        return state
    owner=saved.get('owner')
    if (not isinstance(owner,dict) or type(owner.get('pid')) is not int
            or owner['pid']<=0 or not isinstance(owner.get('started'),str) or not owner['started']
            or not isinstance(owner.get('executable'),str) or not owner['executable']):
        return uncertain('Previous service ownership is not recorded reliably. No retry is started; the recipe and files are preserved.')
    key=(owner['pid'],owner['started'],owner['executable'])
    try:
        if owner_cache is not None and key in owner_cache:
            alive=owner_cache[key]
            if isinstance(alive,Exception):raise alive
        else:
            try:alive=matches(owner)
            except RuntimeError as exc:
                if owner_cache is not None:owner_cache[key]=exc
                raise
            if owner_cache is not None:owner_cache[key]=alive
    except RuntimeError:
        return uncertain('Previous service ownership could not be inspected. Refresh when inspection is available; no retry is started.')
    if alive:
        state.update(service_ownership='other_live',recovery_reason='Another live service still owns this run. Follow its progress here; retry and cancellation are unavailable in this service.')
        return state
    run=Path(run)
    try:
        native=saved.get('native_process')
        if native is not None and (not isinstance(native,dict) or native.get('status') not in {'running','running_descendants','inspection_failed','stopped'}):
            return uncertain('Previous native ownership evidence is malformed. Files are preserved; retry is blocked until it can be inspected.')
        if (isinstance(native,dict) and native.get('status') in {'running','running_descendants','inspection_failed'}
                and not (run/'active-native.json').is_file()):
            return uncertain('Previous native processing has no readable ownership record. Files are preserved; retry is blocked until it can be inspected.')
        unresolved=unresolved_native_records(run.parent)
        if unresolved:
            state.update(status='interrupted',service_ownership='stopped',
                recovery_reason='Preserved native processing is still running. Retry is blocked until its private process group has stopped.',
                error='Preserved native processing is still running; no new native work is started.')
            return state
    except RuntimeError:
        return uncertain('Previous native processing could not be inspected. Files are preserved; no retry is started on uncertain process state.')
    reason=('The previous service stopped. Review a new finishing copy from the saved scientific source; all existing files are preserved.' if primary_copy else
            'The previous service stopped. Restart creates a new fully audited run from the preserved recipe; unsealed interrupted checkpoints are not reused.')
    state.update(status='interrupted',service_ownership='stopped',retry_available=not primary_copy,
                 recovery_reason=reason,error=reason)
    return state
