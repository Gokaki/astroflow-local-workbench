"""Transport a native common-plane affine without resampling a proxy as SCI."""
import hashlib
import json
import math
import numpy as np
from astropy.io import fits
from mosaic_anchor_geometry import projective, projective_bounds

POLICY = 'l-anchor-common-plane-affine-original-donors-v1'
KEYS = tuple(f'panel{i}_{band}' for i in (1, 2) for band in 'LRGB')


def affine(value):
    h = np.asarray(value, dtype=np.float64)
    if (h.shape != (3, 3) or not np.isfinite(h).all()
            or not np.array_equal(h[2, :2], [0., 0.]) or h[2, 2] == 0):
        raise ValueError('Refinement requires a finite affine matrix')
    h = h / h[2, 2]
    if not np.isfinite(h).all():
        raise ValueError('Affine normalization exceeds finite coordinate range')
    if np.linalg.det(h[:2, :2]) <= 1e-12:
        raise ValueError('Refinement is singular or reverses orientation')
    return h


def _translation(x, y):
    return np.array([[1., 0., x], [0., 1., y], [0., 0., 1.]])


def refined_grid(baseline, transforms):
    """Affine extrema enclose an already bounded nonlinear source footprint."""
    if set(transforms) != set(KEYS) or set(baseline['source_bounds_on_base_grid']) != set(KEYS):
        raise ValueError('Refinement requires all eight source maps')
    old_x, old_y = baseline['origin_xy']
    boxes, maps = {}, {}
    for key in KEYS:
        k = affine(transforms[key])
        if key.startswith('panel1_') and not np.array_equal(k, np.eye(3)):
            raise ValueError('The selected first panel must remain fixed')
        on_base = _translation(old_x, old_y) @ k @ _translation(-old_x, -old_y)
        box = projective_bounds(on_base, baseline['source_bounds_on_base_grid'][key],
                                positive_denominator=True)
        boxes[key] = [list(a) for a in box]
        maps[key] = k.tolist()
    x0 = math.floor(min(b[0][0] for b in boxes.values())) - 2
    y0 = math.floor(min(b[1][0] for b in boxes.values())) - 2
    x1 = math.ceil(max(b[0][1] for b in boxes.values())) + 2
    y1 = math.ceil(max(b[1][1] for b in boxes.values())) + 2
    shape = [y1-y0+1, x1-x0+1]
    if min(shape) < 1 or math.prod(shape) > 600_000_000:
        raise ValueError('Refined union exceeds the 600M-pixel engineering cap')
    header = fits.Header(baseline['wcs_header'])
    header['CRPIX1'] -= x0-old_x
    header['CRPIX2'] -= y0-old_y
    grid = {'shape': shape, 'wcs_header': dict(header), 'origin_xy': [x0, y0],
            'bounds_policy': 'outward affine enclosure of full nonlinear source enclosures',
            'source_bounds_on_base_grid': boxes, 'numerical_edge_guard_pixels': 2,
            'baseline_grid_sha256': baseline['grid_sha256'],
            'baseline_origin_xy': list(baseline['origin_xy']),
            'common_plane_affines': maps, 'projection_policy': POLICY}
    grid['grid_sha256'] = hashlib.sha256(json.dumps(grid, sort_keys=True, allow_nan=False).encode()).hexdigest()
    return grid


def inverse_refined_points(points, grid, inverse):
    """Return new-grid coordinates of the pre-refinement sky position.

    q_old = q_new + new_origin - old_origin, then undo K in old array
    coordinates and transport back. The caller's full SIP inverse and original
    donor-domain test remain responsible for scientific interpolation.
    """
    shift = np.asarray(grid['origin_xy'], dtype=np.float64) - grid['baseline_origin_xy']
    return projective(inverse, np.asarray(points, dtype=np.float64) + shift) - shift
