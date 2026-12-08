"""pure 2–4-stage extension of candidate_color_field.

No IO, source authentication, WCS/reprojection, Job/native calls or correction.
Caller authenticates every source/HDU/integer-frame relation before patch reads.
Caller-owned source audits and publication are required.
"""
from copy import deepcopy
import hashlib
import math
import re

import numpy as np
from scipy.ndimage import binary_dilation
from candidate_color_field import summarize_color_patches, MASK_POLICY, QUALIFICATIONS

POLICY = 'paired-rgb-baseline-mask-color-patches-v1'
RELATION = 'same_pixel_integer_offsets_no_resampling'


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _text(value):
    return type(value) is str and 0 < len(value) <= 4096 and '\x00' not in value


def _digest(value):
    return type(value) is str and re.fullmatch('[0-9a-f]{64}', value) is not None


def _rect(value):
    _require(isinstance(value, dict) and set(value) == {'x','y','width','height'}, 'Exact integer rectangle required')
    _require(all(type(v) is int for v in value.values()) and value['width'] > 0 and value['height'] > 0, 'Positive integer rectangle extents required')
    return value


def _source_bounds(rect, stage):
    ox, oy = stage['array_offset_xy']
    out = dict(x=rect['x']-ox, y=rect['y']-oy, width=rect['width'], height=rect['height'])
    h, w = stage['spatial_shape']
    _require(0 <= out['x'] and 0 <= out['y'] and out['x']+out['width'] <= w and out['y']+out['height'] <= h, 'Common rectangle leaves a stage source')
    return out


def validate_paired_descriptor(descriptor):
    """Pure shape/type checks, NOT validation of the caller's lineage claim."""
    keys = {'frame_id','frame_shape','coordinate_system','frame_relation','frame_binding_sha256',
            'comparison_rect','baseline_stage','request_sha256','stages'}
    _require(isinstance(descriptor, dict) and set(descriptor) == keys, 'Exact paired source/frame descriptor required')
    d = deepcopy(descriptor)
    _require(_text(d['frame_id']) and _text(d['coordinate_system']) and d['frame_relation'] == RELATION, 'Explicit common integer frame relation required')
    _require(_digest(d['frame_binding_sha256']) and _digest(d['request_sha256']), 'Caller-bound lineage and request digests required')
    _require(isinstance(d['frame_shape'], list) and len(d['frame_shape']) == 2 and
             all(type(v) is int and 0 < v <= 2**31-1 for v in d['frame_shape']), 'Common frame [height,width] required')
    rect = _rect(d['comparison_rect']); h, w = d['frame_shape']
    _require(0 <= rect['x'] and 0 <= rect['y'] and rect['x']+rect['width'] <= w and rect['y']+rect['height'] <= h, 'Comparison rectangle outside common frame')
    _require(isinstance(d['stages'], list) and 2 <= len(d['stages']) <= 4, 'Two to four ordered RGB stages required')
    ids = []
    for stage in d['stages']:
        sk = {'stage_id','artifact_id','sha256','image_hdu','spatial_shape','array_offset_xy',
              'unit','signal_linearity','raw_comparison_group'}
        _require(isinstance(stage, dict) and set(stage) == sk, 'Exact stage source/HDU/unit descriptor required')
        _require(all(_text(stage[k]) for k in ('stage_id','artifact_id','unit')) and _digest(stage['sha256']), 'Bounded stage identity and expected SHA required')
        _require(type(stage['image_hdu']) is int and 0 <= stage['image_hdu'] <= 999, 'Explicit image HDU index required')
        _require(isinstance(stage['spatial_shape'], list) and len(stage['spatial_shape']) == 2 and
                 all(type(v) is int and 0 < v <= 2**31-1 for v in stage['spatial_shape']), 'Stage spatial shape required')
        _require(isinstance(stage['array_offset_xy'], list) and len(stage['array_offset_xy']) == 2 and
                 all(type(v) is int and abs(v) <= 2**31-1 for v in stage['array_offset_xy']), 'Explicit integer array offset required')
        _require(type(stage['signal_linearity']) is str and stage['signal_linearity'] in ('linear','nonlinear','unknown'), 'Explicit stage signal state required')
        _require(stage['raw_comparison_group'] is None or _text(stage['raw_comparison_group']), 'Raw comparison group must be explicit or null')
        _source_bounds(rect, stage)
        ids.append(stage['stage_id'])
    _require(len(set(ids)) == len(ids) and d['baseline_stage'] in ids, 'Unique stage IDs and explicit baseline required')
    return d


def _single_descriptor(stage, d):
    return dict(artifact_id=stage['artifact_id'], sha256=stage['sha256'], spatial_shape=stage['spatial_shape'],
                signal_linearity=stage['signal_linearity'], unit=stage['unit'], request_sha256=d['request_sha256'],
                coordinate_system=d['coordinate_system'])


def prepare_paired_color_patch(rgb_by_stage, *, patch_id, bounds, descriptor, check_cancel=None):
    """Receive exact decoded common-pixel patches; return transient vectors.

    bounds are in the common frame. stage source bounds = bounds − array_offset.
    Every stage gets the SAME common finite/baseline-derived mask and patch set.
    """
    if check_cancel is not None: check_cancel()
    d = validate_paired_descriptor(descriptor); b = _rect(bounds); cr = d['comparison_rect']
    _require(_text(patch_id) and len(patch_id) <= 128, 'Bounded patch ID required')
    _require(b['width'] <= 128 and b['height'] <= 128 and cr['x'] <= b['x'] and cr['y'] <= b['y'] and
             b['x']+b['width'] <= cr['x']+cr['width'] and b['y']+b['height'] <= cr['y']+cr['height'], 'Patch outside bounded comparison rectangle')
    ids = [s['stage_id'] for s in d['stages']]
    _require(isinstance(rgb_by_stage, dict) and set(rgb_by_stage) == set(ids), 'Exact ordered descriptor stage population required')
    data = {}; finite = np.ones((b['height'], b['width']), dtype=bool)
    per_stage = {}
    for stage in d['stages']:
        key = stage['stage_id']; a = np.array(rgb_by_stage[key], dtype=np.float64, copy=True)
        _require(a.shape == (3, b['height'], b['width']), 'Every decoded RGB patch must exactly match common bounds')
        data[key] = a; finite &= np.isfinite(a).all(axis=0)
        sb = _source_bounds(b, stage)
        row = dict(id=patch_id, bounds=sb, center=[sb['x']+(sb['width']-1)/2, sb['y']+(sb['height']-1)/2],
            status='inconclusive', reason=None, total_pixels=b['width']*b['height'], finite_rgb_count=int(np.isfinite(a).all(axis=0).sum()),
            retained_count=0, retained_fraction=0., mask_sha256=None, channel_medians=None,
            nonfinite_by_channel=[int(np.count_nonzero(~np.isfinite(c))) for c in a],
            negative_by_channel=[int(np.count_nonzero(c[np.isfinite(c)] < 0)) for c in a],
            zero_by_channel=[int(np.count_nonzero(c[np.isfinite(c)] == 0)) for c in a],
            count_scope='Whole decoded stage patch counts; retained mask is the same across all stages')
        per_stage[key] = dict(descriptor=_single_descriptor(stage,d), record=row, pixels=None)
        if check_cancel is not None: check_cancel()
    common = dict(id=patch_id,bounds=deepcopy(b),center=[b['x']+(b['width']-1)/2,b['y']+(b['height']-1)/2],
                  total_pixels=b['width']*b['height'],common_finite_count=int(finite.sum()),status='inconclusive',reason=None,
                  retained_count=0,retained_fraction=0.,mask_sha256=None)
    result = dict(descriptor=d, record=common, stages=per_stage)
    stars = np.zeros(finite.shape,dtype=bool); reason = None
    with np.errstate(all='ignore'):
        if finite.any():
            for c in data[d['baseline_stage']]:
                values = c[finite]; med = float(np.median(values))
                sigma = 1.482602218505602*float(np.median(np.abs(values-med))); threshold = med+3*sigma
                if not all(math.isfinite(v) for v in (med,sigma,threshold)):
                    reason = 'Nonfinite baseline mask threshold; no partial mask used'; break
                stars |= finite & (c > threshold)
    if reason is None:
        keep = finite & ~binary_dilation(stars,iterations=6)
        count = int(keep.sum()); mask_sha = hashlib.sha256(keep.tobytes(order='C')).hexdigest()
        common.update(retained_count=count,retained_fraction=count/common['total_pixels'],mask_sha256=mask_sha)
        if count < common['total_pixels']*.5:
            reason = 'Below fixed half-patch support shared across all stages'
        else:
            for key in ids:
                retained = data[key][:,keep]; retained.setflags(write=False)
                with np.errstate(all='ignore'): medians = np.median(retained,axis=1)
                if not np.isfinite(medians).all():
                    reason = 'Nonfinite retained median in a stage; patch excluded for every stage'; break
                per_stage[key]['pixels'] = retained
                per_stage[key]['record']['channel_medians'] = medians.tolist()
                if check_cancel is not None: check_cancel()
    common.update(status='supported_descriptive' if reason is None else 'inconclusive',reason=reason)
    for stage in per_stage.values():
        stage['record'].update(status=common['status'],reason=reason,retained_count=common['retained_count'],
            retained_fraction=common['retained_fraction'],mask_sha256=common['mask_sha256'])
        if reason is not None:
            stage['pixels'] = None; stage['record']['channel_medians'] = None
    if check_cancel is not None: check_cancel()
    return result


def _paired_change(base, target, raw_allowed):
    result = dict(status='inconclusive',raw_change=None,normalized_color_change=None,
                  reason='At least two common supported patches and finite derived descriptors required')
    rb, rt = base['raw_patch_medians'], target['raw_patch_medians']
    if rb is None or rt is None: return result
    _require(rb['patch_ids'] == rt['patch_ids'], 'Per-stage selected patch populations differ')
    if raw_allowed and rb['status'] == rt['status'] == 'available_descriptive':
        with np.errstate(all='ignore'):
            delta = np.asarray(rt['channel_medians'])-np.asarray(rb['channel_medians'])
            span = np.ptp(np.quantile(delta,[.05,.95],axis=0,method='linear'),axis=0)
            center = np.median(delta,axis=0)
        if np.isfinite(delta).all() and np.isfinite(span).all() and np.isfinite(center).all():
            result['raw_change'] = dict(status='available_descriptive',unit=rb['unit'],patch_ids=rb['patch_ids'],
                target_minus_baseline_patch_medians=delta.tolist(),median_change=center.tolist(),delta_spatial_p95_minus_p5=span.tolist())
        else:
            result['raw_change'] = dict(status='inconclusive',reason='Nonfinite derived raw paired difference; no partial raw comparison')
    else:
        result['raw_change'] = dict(status='inconclusive',reason='Raw units/gauge comparison not explicitly authorized by the caller, or raw summary unavailable')
    cb, ct = base['normalized_color'], target['normalized_color']
    if cb is not None and ct is not None:
        _require(cb['patch_ids'] == ct['patch_ids'], 'Normalized paired patch populations differ')
        with np.errstate(all='ignore'):
            delta = np.asarray(ct['patch_values_pp'])-np.asarray(cb['patch_values_pp'])
            span_change = np.asarray(ct['spatial_p95_minus_p5_pp'])-np.asarray(cb['spatial_p95_minus_p5_pp'])
            delta_span = np.ptp(np.quantile(delta,[.05,.95],axis=0,method='linear'),axis=0)
        if np.isfinite(delta).all() and np.isfinite(span_change).all() and np.isfinite(delta_span).all():
            result['normalized_color_change'] = dict(status='available_descriptive',unit='normalized_difference_percentage_points',
                patch_ids=cb['patch_ids'],target_minus_baseline_patch_values_pp=delta.tolist(),
                target_minus_baseline_spatial_span_pp=span_change.tolist(),delta_spatial_p95_minus_p5_pp=delta_span.tolist(),
                interpretation='Each stage uses its own positive channel normalizers; changes depend on DC and scaling, not physical sky improvement')
            result.update(status='available_descriptive',reason=None)
    return result


def summarize_paired_color_patches(prepared, *, descriptor, check_cancel=None):
    """Return scalar report only; caller must release all transient vectors."""
    if check_cancel is not None: check_cancel()
    d = validate_paired_descriptor(descriptor)
    _require(isinstance(prepared,list) and len(prepared) <= 81,'At most 81 common patches')
    ids=set(); boxes=set(); rows=[]
    for p in prepared:
        _require(isinstance(p,dict) and p.get('descriptor') == d,'Mixed paired descriptor')
        r=p['record']; box=tuple(r['bounds'][k] for k in ('x','y','width','height'))
        _require(r['id'] not in ids and box not in boxes,'Duplicate common patch identity/geometry')
        ids.add(r['id']); boxes.add(box); rows.append(deepcopy(r))
    stages = {}
    paired_mask_policy={**deepcopy(MASK_POLICY),'channel_population':'finite RGB intersection across every selected stage',
                        'outlier_source':'explicit baseline stage only; same final keep mask used everywhere'}
    for stage in d['stages']:
        key=stage['stage_id']
        stages[key]=summarize_color_patches([p['stages'][key] for p in prepared],
            descriptor=_single_descriptor(stage,d),check_cancel=check_cancel)
        stages[key]['mask_policy']=deepcopy(paired_mask_policy)
        stages[key]['qualifications'].append('Paired baseline-derived mask and all-stage common finite support; not an independently recomputed mask for this stage.')
    base=d['baseline_stage']; source={s['stage_id']:s for s in d['stages']}; comparisons={}
    for key in stages:
        if key == base: continue
        b,t=source[base],source[key]
        raw_allowed=b['raw_comparison_group'] is not None and b['raw_comparison_group'] == t['raw_comparison_group'] and b['unit'] == t['unit']
        comparisons[key]=_paired_change(stages[base],stages[key],raw_allowed)
        if check_cancel is not None: check_cancel()
    return dict(policy=POLICY,status='available_descriptive' if all(s['status']=='available_descriptive' for s in stages.values()) and
                all(c['status']=='available_descriptive' for c in comparisons.values()) else 'inconclusive',
        descriptor=d,baseline_stage=base,patch_count=len(rows),supported_patch_count=sum(r['status']=='supported_descriptive' for r in rows),
        common_patches=rows,stages=stages,baseline_comparisons=comparisons,
        mask_policy=paired_mask_policy,
        physical_claim=False,qualifications=list(QUALIFICATIONS)+[
            'Caller-authenticated producer lineage and integer offsets establish same-pixel correspondence; equal shapes or similar WCS alone do not.',
            'The common finite population and explicit baseline determine this paired mask. It is not an old independent-stage mask or a true-sky certificate.',
            'Raw paired differences require an explicit caller-authorized shared unit/gauge group; normalization does not confer DC invariance.',
            'Negative span change is a descriptive change on these samples, not a percent improvement, flux-loss estimate, causal test or physical acceptance.'])
