"""Pure current-image RGB patch descriptor.

No IO, Job/native activity, source authentication or scientific-image output.
Caller supplies bounded decoded patches and owns audited source/request binding.
Caller validates source integrity and releases transient arrays before publication.
"""
from copy import deepcopy
import hashlib
import math
import re

import numpy as np
from scipy.ndimage import binary_dilation

POLICY = 'current-rgb-shared-mask-color-patches-v1'
CHANNELS = ('R', 'G', 'B')
MASK_POLICY = {
    'bright_rule': 'channel > median + 3 * 1.482602218505602 * median(abs(channel-median))',
    'channel_population': 'same current-patch finite RGB intersection',
    'union': 'any RGB bright rule', 'dilation': 'scipy default 2D cross',
    'dilation_iterations': 6, 'minimum_support_fraction': .5,
    'zero_and_negative_values': 'retained unless excluded by the same bright-outlier mask',
}
QUALIFICATIONS = [
    'Candidate regions and a bright-outlier mask do not establish blank sky; faint sources, galaxy halos and diffuse emission can remain.',
    'Mask threshold, cross dilation and half-patch support are fixed engineering choices, not a calibrated source detector or confidence model.',
    'Patch-distribution P95-P5 is descriptive spatial variation, not significance, uncertainty, a fitted gradient amplitude or physical SNR.',
    'Channel normalization depends on DC/background conventions and channel scales; it is not invariant to additive offsets or proof of calibrated color.',
    'Current stored output channels only; no acquisition identity, physical filter response, exposure, electrons or sky acceptance is inferred.',
]


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _descriptor(value):
    keys = {'artifact_id', 'sha256', 'spatial_shape', 'signal_linearity',
            'unit', 'request_sha256', 'coordinate_system'}
    _require(isinstance(value, dict) and set(value) == keys, 'Exact caller-bound color descriptor required')
    out = deepcopy(value)
    for key in ('artifact_id', 'unit', 'coordinate_system'):
        _require(type(out[key]) is str and 0 < len(out[key]) <= 4096 and '\x00' not in out[key], 'Bounded descriptor text required')
    for key in ('sha256', 'request_sha256'):
        _require(type(out[key]) is str and re.fullmatch('[0-9a-f]{64}', out[key]) is not None, 'Complete caller audit/request digest required')
    shape = out['spatial_shape']
    _require(isinstance(shape, list) and len(shape) == 2 and all(type(n) is int and 0 < n <= 2**31-1 for n in shape), 'Spatial shape [height,width] required')
    _require(type(out['signal_linearity']) is str and out['signal_linearity'] in ('linear', 'nonlinear', 'unknown'), 'Explicit signal state required')
    return out


def prepare_color_patch(rgb, *, patch_id, bounds, descriptor, check_cancel=None):
    """Return transient readonly kept vectors plus a JSON-safe patch record.

    Use only caller-accepted patch bounds (same user exclusions as the sampler).
    Does not change existing independent-channel background samples. No zero-as-
    padding rule. Bounds are array half-open x/y/width/height, at most 128 each.
    """
    if check_cancel is not None:
        check_cancel()
    desc = _descriptor(descriptor)
    _require(type(patch_id) is str and 0 < len(patch_id) <= 128, 'Bounded patch ID required')
    _require(isinstance(bounds, dict) and set(bounds) == {'x', 'y', 'width', 'height'}, 'Exact patch bounds required')
    x, y, w, h = (bounds[k] for k in ('x', 'y', 'width', 'height'))
    _require(all(type(n) is int for n in (x, y, w, h)) and 0 <= x and 0 <= y and 1 <= w <= 128 and 1 <= h <= 128 and
             x+w <= desc['spatial_shape'][1] and y+h <= desc['spatial_shape'][0], 'Patch outside bounded source canvas')
    data = np.array(rgb, dtype=np.float64, copy=True)
    _require(data.shape == (3, h, w), 'Decoded RGB array must exactly match bounds')
    finite = np.isfinite(data).all(axis=0)
    record = dict(id=patch_id, bounds=deepcopy(bounds), center=[x+(w-1)/2, y+(h-1)/2],
                  status='inconclusive', reason=None, total_pixels=w*h,
                  finite_rgb_count=int(finite.sum()), retained_count=0, retained_fraction=0.,
                  nonfinite_by_channel=[int(np.count_nonzero(~np.isfinite(c))) for c in data],
                  negative_by_channel=[int(np.count_nonzero(c[np.isfinite(c)] < 0)) for c in data],
                  zero_by_channel=[int(np.count_nonzero(c[np.isfinite(c)] == 0)) for c in data],
                  count_scope='Decoded whole patch per channel; finite_rgb_count is the common RGB intersection',
                  mask_sha256=None, channel_medians=None)
    stars = np.zeros((h, w), dtype=bool)
    if finite.any():
        with np.errstate(all='ignore'):
            for c in data:
                values = c[finite]
                median = float(np.median(values))
                sigma = 1.482602218505602*float(np.median(np.abs(values-median)))
                threshold = median+3*sigma
                if not all(math.isfinite(v) for v in (median, sigma, threshold)):
                    record['reason'] = 'Nonfinite derived mask threshold; no partial mask used'
                    return {'descriptor': desc, 'record': record, 'pixels': None}
                stars |= finite & (c > threshold)
    keep = finite & ~binary_dilation(stars, iterations=6)
    retained = data[:, keep]
    retained.setflags(write=False)
    record.update(retained_count=int(retained.shape[1]), retained_fraction=retained.shape[1]/(w*h),
                  mask_sha256=hashlib.sha256(keep.tobytes(order='C')).hexdigest())
    if retained.shape[1] < w*h*.5:
        record['reason'] = 'Below fixed half-patch shared-mask support'
    else:
        medians = np.median(retained, axis=1)
        if np.isfinite(medians).all():
            record.update(status='supported_descriptive', channel_medians=medians.tolist())
        else:
            record['reason'] = 'Nonfinite retained patch medians'
    if check_cancel is not None:
        check_cancel()
    return {'descriptor': desc, 'record': record, 'pixels': retained if record['status'] == 'supported_descriptive' else None}


def summarize_color_patches(prepared, *, descriptor, check_cancel=None):
    """Return scalar-only candidate_color_field; release transient inputs after.

    Normalizer[c] = median of the supported masked patch medians in channel c.
    Per-patch color = median over SAME kept pixels of R/a-G/b and B/c-G/b;
    never substitute a difference of independently computed channel medians.
    """
    if check_cancel is not None:
        check_cancel()
    desc = _descriptor(descriptor)
    _require(isinstance(prepared, list) and len(prepared) <= 81, 'At most 81 prepared patches')
    records = []; selected = []; ids = set(); rectangles = set()
    for patch in prepared:
        _require(isinstance(patch, dict) and patch.get('descriptor') == desc, 'Mixed source/request patch descriptors')
        row = patch['record']; key = tuple(row['bounds'][k] for k in ('x', 'y', 'width', 'height'))
        _require(row['id'] not in ids and key not in rectangles, 'Duplicate patch identity/geometry')
        ids.add(row['id']); rectangles.add(key); records.append(deepcopy(row))
        if row['status'] == 'supported_descriptive':
            pixels = patch['pixels']
            _require(isinstance(pixels, np.ndarray) and pixels.dtype == np.float64 and pixels.shape == (3, row['retained_count']) and
                     np.isfinite(pixels).all(), 'Malformed prepared RGB vectors')
            selected.append(patch)
        if check_cancel is not None:
            check_cancel()
    out = dict(policy=POLICY, status='inconclusive', source=desc, channels=list(CHANNELS),
               mask_policy=deepcopy(MASK_POLICY), patches=records, supported_patch_count=len(selected),
               patch_count=len(records), raw_patch_medians=None, normalized_color=None,
               qualifications=list(QUALIFICATIONS), physical_claim=False,
               reason='Fewer than two supported candidate patches')
    if len(selected) < 2:
        return out
    medians = np.asarray([p['record']['channel_medians'] for p in selected], dtype=np.float64)
    normal = np.median(medians, axis=0)
    with np.errstate(all='ignore'):
        raw_span = np.ptp(np.quantile(medians, [.05, .95], axis=0, method='linear'), axis=0)
        raw_range = np.ptp(medians, axis=0)
    out['raw_patch_medians'] = dict(status='inconclusive', unit=desc['unit'],
        patch_ids=[p['record']['id'] for p in selected], channel_medians=medians.tolist(),
        median_of_patch_medians=[float(v) if math.isfinite(float(v)) else None for v in normal], p95_minus_p5=None, range=None)
    if not (np.isfinite(raw_span).all() and np.isfinite(raw_range).all() and np.isfinite(normal).all()):
        out['reason'] = 'Nonfinite derived patch distribution; no partial color summary'
        return out
    out['raw_patch_medians'].update(status='available_descriptive', p95_minus_p5=raw_span.tolist(), range=raw_range.tolist())
    if not (normal > 0).all():
        out['reason'] = 'Strictly positive finite median-of-patch-medians normalizers required; raw signed/zero data retained'
        return out
    colors = []
    with np.errstate(all='ignore'):
        for patch in selected:
            p = patch['pixels']
            colors.append([float(np.median(p[0]/normal[0]-p[1]/normal[1])),
                           float(np.median(p[2]/normal[2]-p[1]/normal[1]))])
            if check_cancel is not None:
                check_cancel()
        colors = np.asarray(colors, dtype=np.float64)
        span_pp = 100*np.ptp(np.quantile(colors, [.05, .95], axis=0, method='linear'), axis=0)
        values_pp = 100*colors
    if not (np.isfinite(values_pp).all() and np.isfinite(span_pp).all()):
        out['reason'] = 'Nonfinite normalized color arithmetic; raw patch distribution remains descriptive'
        return out
    out.update(status='available_descriptive', reason=None, normalized_color=dict(
        status='available_descriptive', unit='normalized_difference_percentage_points',
        channel_normalizers=normal.tolist(), normalizer_rule='median of supported masked patch medians, strictly positive; no epsilon or absolute-value rescue',
        pairs=['R/normal_R - G/normal_G', 'B/normal_B - G/normal_G'],
        patch_ids=[p['record']['id'] for p in selected], patch_values_pp=values_pp.tolist(),
        spatial_p95_minus_p5_pp=span_pp.tolist(), statistic='median of pixelwise normalized differences; unweighted linear patch quantiles'))
    return out
