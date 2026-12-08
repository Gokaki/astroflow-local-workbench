"""Read-only selected-calibration review and reversible, exact-consent proposals.

Native execution and feature readiness are separate server/preflight gates.
"""
from copy import deepcopy
from schema import normalize_recipe,recipe_hash,RecipeError


def review_calibration(value,catalog,allowed_roots):
    from domain import prepare_recipe,refreshed_source_records
    original=normalize_recipe(value)
    inspection=deepcopy(original)
    # Inspection produces facts, never consent. Existing approval is preserved
    # in the caller's draft, but is not silently checked in a fresh review.
    inspection['calibration_policy']={'mode':'diagnostic','version':'mono-v1','accepted_difference_ids':[]}
    evidence=prepare_recipe(inspection,catalog,allowed_roots)
    report=evidence['calibration_review']
    return {'submitted_recipe_hash':recipe_hash(original),'submitted_revision':original['revision'],
            'report':deepcopy(report),'blockers':deepcopy(evidence['errors']),
            'warnings':deepcopy(evidence['warnings']),
            'refreshed_records':refreshed_source_records(evidence['records'],evidence['source_identity'])}


def propose_calibration(request,catalog,allowed_roots):
    from calibration_decisions import evaluate_acceptance
    from planner import _intent_diff
    original=normalize_recipe(request.get('recipe',{}))
    review=review_calibration(original,catalog,allowed_roots)
    if request.get('report_hash')!=review['report']['report_hash']:
        raise ValueError('Calibration facts changed after inspection. Inspect the current selection again; old choices were not applied.')
    policy={'mode':'diagnostic','version':'mono-v1','accepted_difference_ids':deepcopy(request.get('accepted_difference_ids'))}
    proposal=deepcopy(original);proposal['calibration_policy']=policy
    proposal['revision']=original['revision']+1;proposal=normalize_recipe(proposal)
    decision=evaluate_acceptance(review['report'],proposal['calibration_policy'])
    if decision['errors']:raise RecipeError(decision['errors'])
    return {'submitted_recipe_hash':recipe_hash(original),'submitted_revision':original['revision'],
            'proposal_hash':recipe_hash(proposal),'proposal':proposal,'diff':_intent_diff(original,proposal),
            'decisions':['Use only the exact reviewed calibration differences for a diagnostic result.',
                         'No gain, exposure, optical or pixel scaling is added. Source metadata and files are preserved.',
                         'Apply is reversible. Validate the resulting recipe before starting any processing.'],
            'warnings':[w['message'] for w in decision['warnings']],
            'excluded':deepcopy(proposal['selection_policy']['excluded']),
            'refreshed_records':review['refreshed_records'],'calibration_report':review['report'],
            'current_validation_conditions':review['blockers']}
