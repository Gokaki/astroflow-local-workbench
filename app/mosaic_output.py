"""Common valid-band rectangle and unchanged F32 export of mosaic products.

Coverage comes only from independent masks. Scientific zeros never determine
the crop. Full per-band unions stay available separately.
"""
from contextlib import ExitStack
from pathlib import Path
import numpy as np
from astropy.io import fits
from astropy.wcs import WCS
from provenance import atomic_json, sha256_file


def valid_rectangle(mask_paths, check, step=8, *, on_value=1):
    if type(on_value) is not int or on_value not in (1,255):
        raise ValueError('Explicit binary mask true value must be 1 or 255')
    if type(step) is not int or step != 8:
        raise ValueError('Invalid conservative rectangle sampling')
    with ExitStack() as stack:
        masks = [stack.enter_context(fits.open(p, memmap=True))[0] for p in mask_paths]
        shape = masks[0].shape
        if len(shape) != 2 or any(m.shape != shape for m in masks):
            raise ValueError('Band coverage masks do not share a canvas')
        h, w = shape
        gh, gw = h // step, w // step
        if min(gh, gw) == 0:
            raise ValueError('Insufficient valid-band image size')
        coarse = np.ones((gh, gw), bool)
        valid_count = 0
        for y in range(0, h, 128):
            check()
            end = min(y + 128, h)
            domain = np.ones((end - y, w), bool)
            for m in masks:
                b = np.asarray(m.section[y:end, :])
                if not np.isin(b, [0, on_value]).all():
                    raise ValueError('Binary independent coverage required')
                domain &= b.astype(bool)
            valid_count += int(np.count_nonzero(domain))
            usable = min(end, gh * step) - y
            if usable > 0:
                coarse[y // step:(y + usable) // step] = domain[:usable, :gw * step].reshape(
                    usable // step, step, gw, step).all(axis=(1, 3))
        heights = np.zeros(gw, dtype=np.int64)
        best = (0, 0, 0, 0, 0)
        for y, row in enumerate(coarse):
            check()
            heights = np.where(row, heights + 1, 0)
            pending = []
            for x in range(gw + 1):
                height = int(heights[x]) if x < gw else 0
                left = x
                while pending and pending[-1][1] > height:
                    sx, sh = pending.pop()
                    area = sh * (x - sx)
                    if area > best[0]:
                        best = (area, sx, y - sh + 1, x - sx, sh)
                    left = sx
                if not pending or pending[-1][1] < height:
                    pending.append((left, height))
        _, x, y, width, height = best
        rectangle = [x * step, y * step, width * step, height * step]
        x, y, width, height = rectangle
        if min(width, height) < 16:
            raise ValueError('No useful fully supported rectangle across all bands')
        for m in masks:
            for yy in range(y, y + height, 128):
                check()
                if not np.all(m.section[yy:min(yy + 128, y + height), x:x + width] == on_value):
                    raise ValueError('Rectangle includes invalid band coverage')
    return {'array_rectangle': rectangle, 'full_shape': list(shape),
            'common_valid_pixels': str(valid_count),
            'retained_valid_fraction': width * height / valid_count,
            'retained_canvas_fraction': width * height / (h * w),
            'method': 'Conservative 8-pixel block rectangle, verified at every full-resolution mask sample',
            'limitations': 'May omit narrow valid strips. Per-band full union mosaics and masks are preserved.'}


def export_rgb_l(job, bands, masks, grid, *, band_units=None):
    band_units = band_units or {b: None for b in ('L', 'R', 'G', 'B')}
    if len({band_units[b] for b in ('R', 'G', 'B')}) != 1:
        raise ValueError('RGB export requires compatible recorded intensity units')
    crop = valid_rectangle([masks[b] for b in ('L', 'R', 'G', 'B')], job.check_cancel)
    x, y, width, height = crop['array_rectangle']
    header = WCS(fits.Header(grid['wcs_header']), naxis=2).to_header(relax=True)
    header['CRPIX1'] -= x
    header['CRPIX2'] -= y
    header['AF_LIN'] = True
    header['HISTORY'] = 'Common independent coverage crop; RGB channels copied unchanged, L separate; no color calibration or stretch.'
    products = job.dir / 'products'
    products.mkdir(exist_ok=True)
    paths = {}
    for label, order in [('RGB', ['R', 'G', 'B']), ('L', ['L'])]:
        inspection = job.config.get('mosaic_inspection_projection') is not None
        path = products / (label + ('_inspection_linear.fit' if inspection else '_linear.fit'))
        h = fits.Header({'SIMPLE': True, 'BITPIX': -32,
                         'NAXIS': 3 if label == 'RGB' else 2,
                         'NAXIS1': width, 'NAXIS2': height})
        if label == 'RGB':
            h['NAXIS3'] = 3
        h.extend(header)
        if inspection:
            h['AFQUAL'] = 'NOT_ACCEPTED'
            h['HISTORY'] = 'Inspection copy only: original overlap geometry failed; see mosaic-report.json.'
        h['FILTER'] = label
        unit = band_units[order[0]]
        if unit:
            h['BUNIT'] = unit
        writer = fits.StreamingHDU(str(path), h)
        try:
            for band in order:
                with fits.open(bands[band], memmap=True) as src:
                    for yy in range(y, y + height, 128):
                        job.check_cancel()
                        block = np.asarray(src[0].section[yy:min(yy + 128, y + height), x:x + width], dtype=np.float32)
                        if not np.isfinite(block).all():
                            raise ValueError('Nonfinite band samples cannot be hidden by export')
                        writer.write(block)
            if not writer.writecomplete:
                raise ValueError('Incomplete mosaic product export')
        finally:
            writer.close()
        paths[label] = path
    crop.update(grid_sha256=grid['grid_sha256'],
                masks={b: {'path': str(p), 'sha256': sha256_file(p)} for b, p in masks.items()},
                output={b: {'path': str(p), 'sha256': sha256_file(p)} for b, p in paths.items()})
    atomic_json(job.dir / 'mosaic-product-crop.json', crop, immutable=True)
    return paths, crop
