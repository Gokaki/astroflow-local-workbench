"""Explainable case ordering from current documentary discovery, not acceptance.

No file reads, source replacement, calibration override or execution occurs here.
Counts of nearby calibration files are deliberately not ranking evidence.
"""
from schema import MODES


def debugging_priority(group):
    rec=group.get('recommendation',{})
    recipe=rec.get('recipe_proposal',{})
    mode=recipe.get('composition',{}).get('mode')
    channels=set(group.get('channels',{}))
    required=MODES.get(mode,[])
    selected={i.get('channel'):i.get('frame_ids',[]) for i in recipe.get('inputs',[])}
    actual={c:set(entry.get('frame_ids',[])) for c,entry in group.get('channels',{}).items()}
    complete=(mode in {'SHO','HOO','LRGB','RGB','OSC'} and bool(required)
              and set(required)<=channels
              and all(selected.get(c) and actual.get(c) and set(selected[c])<=actual[c] for c in required))
    stage=group.get('stage');linear=group.get('signal_linearity')=='linear'
    cal=recipe.get('calibration',[])
    inputs=recipe.get('inputs',[])
    # A high-priority raw B/D/F case needs positive selected matches for EVERY
    # selected channel plus the existing convention/metadata blockers resolved.
    # It is still only a documentary proposal, never a physical-calibration pass.
    scopes={entry.get('scope'):entry for entry in cal}
    reports=group.get('calibration_candidates',{})
    def selected_match(channel,role):
        ids=scopes.get(channel,{}).get(role,{}).get('frame_ids',[])
        evidence=reports.get(channel,{}).get(role,{})
        matched=evidence.get('selected_frame_ids',[])
        count=evidence.get('compatible_count',0)
        if (not ids or len(set(ids))!=len(ids) or set(ids)!=set(matched)
                or type(count) is not int or count<len(ids)):
            return False
        # Near-match lists are deliberately bounded; an omitted match is not
        # evidence of failure. A listed contradictory match must not be ignored.
        return not any(c.get('frame_id') in ids and (c.get('status')!='compatible_metadata'
            or c.get('errors') or c.get('unknowns')) for c in evidence.get('near_matches',[]))
    bdf=bool(inputs) and all(all(selected_match(i.get('channel'),role)
        for role in ('bias','dark','flat')) for i in inputs)
    bdf=bdf and not rec.get('blockers') and rec.get('status')=='ready_for_preflight'
    if complete and linear and stage=='raw' and bdf:
        tier=0;label='Complete channels · selected compatible B/D/F'
        basis='selected_compatible_metadata_not_physical_acceptance'
        reasons=['Every selected channel has documented bias, dark and flat selections; fresh preflight and native verification are still required.']
    elif complete and linear and stage in {'integrated','calibrated'}:
        tier=1;label='Complete channels · existing processed continuation'
        basis='historical_processing_not_revalidated'
        reasons=['The required spectral channels are present with linear-state evidence. Continue from these products without repeating calibration. Original calibration quality is not newly proven.']
    elif complete and linear and stage=='raw':
        tier=2;label='Complete channels · calibration evidence incomplete'
        basis='incomplete_or_unresolved_raw_calibration'
        reasons=['The color channels are present, but a complete selected B/D/F match is not established. Any diagnostic must retain its calibration qualifications.']
    elif linear and stage in {'raw','calibrated','integrated'}:
        tier=3;label='Limited channels · targeted diagnostic'
        basis='limited_channel_coverage'
        reasons=['Useful for a specific mono or incomplete-channel test; it cannot replace a complete multi-channel validation.']
    else:
        tier=4;label='Source-state review required'
        basis='state_unresolved_or_different_workflow'
        reasons=['This is not a proven linear multi-channel preparation case; preserve its actual state and use its appropriate workflow.']
    if rec.get('blockers'):reasons.append('The listed source/workflow blockers remain; this ranking does not authorize execution.')
    return dict(tier=tier,label=label,reasons=reasons,spectral_channels=sorted(channels),
                spectral_complete=bool(complete),calibration_basis=basis,
                scientific_acceptance=False)


def prioritize_groups(groups):
    """Attach reviewable rationale and return a stable ordered list."""
    for group in groups:group['debugging_priority']=debugging_priority(group)
    return sorted(groups,key=lambda g:(g['debugging_priority']['tier'],
        {'ready_for_preflight':0,'review_required':1,'blocked':2}.get(g.get('recommendation',{}).get('status'),3),
        -len(g['debugging_priority']['spectral_channels']),
        str(g.get('target','')).casefold(),str(g.get('folder','')),str(g.get('id',''))))
