"""Actual bias-subtraction dependencies of Job.master; no file reads or guesses.

Direct checks matter even if both inputs were separately compared with lights:
an unknown light field cannot establish equality of two known calibration fields.
"""


def convention_conflict(record,role,selection):
    """Known input preparation cannot be replaced by an output convention.

    Raw-dark input still contains bias even when the requested BUILT master
    will be bias-subtracted. Supplied masters are not rebuilt. Unknown header
    history is not promoted to agreement by this contradiction-only guard.
    """
    if role in {'dark','darkflat','flat'} and record.get('calibration_convention_conflict'):
        return 'Current primary header contains conflicting DARKMODE/CALCONV preparation declarations; resolve the source convention before '+role+' correction.'
    observed=record.get('calibration_convention')
    if observed is None:return ''
    if role in {'dark','darkflat'}:
        expected='raw_includes_bias' if selection.get('kind','master')=='raw' else selection.get('convention')
    elif role=='flat':
        expected='raw_needs_correction' if selection.get('kind','master')=='raw' else 'calibrated_normalized'
    else:return ''
    if observed!=expected:
        return ('Current primary header records '+str(observed)+' for '+str(record.get('name',record.get('path')))
                +'; the selected '+role+' input requires '+str(expected)+'. Select its actual preparation; no second bias/flat correction is inferred.')
    return ''


def bias_correction_edges(channel, default_dark_mode='contains_bias'):
    """Yield (target role, original target path, original bias path) lazily.

    A supplied bias-subtracted master is not calibrated again. Raw dark(-flat)
    inputs are bias-subtracted only when constructing that output convention.
    A contains-bias dark-flat replaces bias for raw flats; a bias-subtracted
    dark-flat requires the separate bias in the flat correction exactly once.
    """
    def selection(role):
        value=channel.get(role,{})
        return value if isinstance(value,dict) else {}
    bias=selection('bias').get('files',[])
    if not bias:return
    for role,mode in (('dark',channel.get('dark_mode') or default_dark_mode),
                      ('darkflat',channel.get('darkflat_mode') or default_dark_mode)):
        setting=selection(role)
        if setting.get('kind','master')=='raw' and mode=='bias_subtracted':
            for target in setting.get('files',[]):
                for source in bias:yield role,target,source
    flat=selection('flat');darkflat=selection('darkflat')
    if flat.get('kind','master')=='raw' and (not darkflat.get('files') or channel.get('darkflat_mode')=='bias_subtracted'):
        for target in flat.get('files',[]):
            for source in bias:yield 'flat',target,source
