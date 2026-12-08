"""Siril union projection, never a native blend.

Bounded native max/row-axis/mask interface checked; actual sky geometry still requires independent QA.
All native calls belong to the supplied Job; no standalone process launcher.
"""
from pathlib import Path
from copy import deepcopy
import hashlib
import json
import math
import re
import shlex
import shutil

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS

from astrometric_registration import _quote, _wcs_record, source_solve_hints
from provenance import atomic_json, sha256_file, utc_now
from resources import heavy_stage, require_disk, retained_native_admission

POLICY = 'siril-union-domain-v1'
RADII = {'lanczos4': 4, 'linear': 1}
GRID_WORLD_TOLERANCE_DEG = 1e-8  # Existing astrometric adapter engineering check.


def identity(path):
    path = Path(path)
    s = path.stat()
    result = dict(path=str(path.resolve()), device=s.st_dev, inode=s.st_ino,
                  bytes=s.st_size, mtime_ns=s.st_mtime_ns)
    result['sha256'] = sha256_file(path)
    t = path.stat()
    if (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns) != (t.st_dev, t.st_ino, t.st_size, t.st_mtime_ns):
        raise ValueError('Source identity changed during binding')
    return result


def clean_header(header, shape):
    """Private F32 image only: no Siril DATAMAX>10 scaling trigger.

    Retain scientific/WCS metadata except storage/scaling/statistics cards.
    Pixel bits are independently checked; no change to source headers.
    """
    if header.get('BITPIX') != -32 or header.get('NAXIS') != 2:
        raise ValueError('Projection requires mono two-dimensional F32')
    if header.get('BSCALE', 1) != 1 or header.get('BZERO', 0) != 0:
        raise ValueError('Scaled FITS is not admitted by this candidate')
    h = fits.Header()
    for k, v in [('SIMPLE', True), ('BITPIX', -32), ('NAXIS', 2),
                 ('NAXIS1', shape[1]), ('NAXIS2', shape[0])]:
        h[k] = v
    excluded = {'SIMPLE', 'BITPIX', 'EXTEND', 'BSCALE', 'BZERO', 'BLANK',
                'DATAMAX', 'DATAMIN', 'CHECKSUM', 'DATASUM', 'END'}
    for card in header.cards:
        if card.keyword not in excluded and not re.fullmatch(r'NAXIS\d*', card.keyword):
            h.append(card)
    return h


def write_rows(path, header, shape, blocks, check, *, binary=False):
    path = Path(path)
    rows = 0
    with path.open('xb') as stream:
        stream.write(header.tostring(endcard=True, padding=True).encode('ascii'))
        for block in blocks:
            check()
            b = np.asarray(block)
            if b.ndim != 2 or b.shape[1] != shape[1] or b.dtype.kind != 'f' or b.dtype.itemsize != 4:
                raise ValueError('Invalid F32 row block')
            if not np.isfinite(b).all():
                raise ValueError('Nonfinite scientific input cannot be replaced by zero')
            if binary:
                if not np.isin(b, [0, 1]).all() or header.get('BITPIX') != 8:
                    raise ValueError('Final domain must be UInt8 binary')
                stream.write(b.astype(np.uint8).tobytes(order='C'))
            else:
                stream.write(b.astype('>f4', copy=False).tobytes(order='C'))
            rows += b.shape[0]
        if rows != shape[0]:
            raise ValueError('Incomplete streamed image')
        stream.write(b'\0' * ((-(1 if binary else 4)*shape[0]*shape[1]) % 2880))


def copy_f32(source, destination, check):
    with fits.open(source, memmap=True, do_not_scale_image_data=True) as src:
        shape = tuple(src[0].shape)
        header = clean_header(src[0].header, shape)
        write_rows(destination, header, shape,
                   (src[0].section[y:y+128, :] for y in range(0, shape[0], 128)), check)
    count = 0
    maximum = -math.inf
    with fits.open(source, memmap=True, do_not_scale_image_data=True) as a, fits.open(destination, memmap=True) as b:
        for y in range(0, shape[0], 128):
            check()
            aa = np.asarray(a[0].section[y:y+128, :], dtype='=f4')
            bb = np.asarray(b[0].section[y:y+128, :], dtype='=f4')
            if not np.array_equal(aa.view('=u4'), bb.view('=u4')):
                raise ValueError('Private header-safe copy changed pixel bits')
            count += aa.size
            maximum = max(maximum, float(aa.max()))
    if maximum > 10:
        raise ValueError('Siril F32 projection does not support maximum > 10 without reader range normalization; source unchanged, no clipping or rescaling is applied')
    return {'sample_count': count, 'bit_mismatches': 0,
            'native_compatibility_maximum': maximum, 'maximum_supported': 10,
            'removed_header_fields': ['DATAMAX', 'DATAMIN', 'BSCALE', 'BZERO', 'BLANK', 'CHECKSUM', 'DATASUM']}


def erode_block(domain, y, count, radius, shape):
    """Bounded separable Chebyshev erosion; exterior is invalid.

    domain=None is allowed ONLY after caller supplied a documented rectangle.
    """
    height, width = shape
    if domain is None:
        out = np.ones((count, width), dtype=np.float32)
        out[:, :radius] = 0
        out[:, max(0, width-radius):] = 0
        out[np.arange(y, y+count) < radius, :] = 0
        out[np.arange(y, y+count) >= height-radius, :] = 0
        return out
    lo, hi = max(0, y-radius), min(height, y+count+radius)
    raw = np.asarray(domain.section[lo:hi, :])
    if not np.isin(raw, [0, 1]).all():
        raise ValueError('Input domain must be binary, independent of scientific intensity')
    pad = np.zeros((count+2*radius, width+2*radius), dtype=bool)
    pad[lo-(y-radius):hi-(y-radius), radius:radius+width] = raw.astype(bool)
    horizontal = np.ones((count+2*radius, width), dtype=bool)
    for dx in range(2*radius+1):
        horizontal &= pad[:, dx:dx+width]
    out = np.ones((count, width), dtype=bool)
    for dy in range(2*radius+1):
        out &= horizontal[dy:dy+count, :]
    return out.astype(np.float32)


def domain_mask(destination, scientific_copy, domain_spec, radius, check):
    if not isinstance(domain_spec, dict) or not str(domain_spec.get('evidence', '')).strip():
        raise ValueError('A documentary source-domain basis is required for every image')
    with fits.open(scientific_copy, memmap=True) as src:
        shape = tuple(src[0].shape)
        h = clean_header(src[0].header, shape)
        if domain_spec.get('kind') == 'verified_full_rectangle':
            write_rows(destination, h, shape,
                       (erode_block(None, y, min(128, shape[0]-y), radius, shape)
                        for y in range(0, shape[0], 128)), check)
        elif domain_spec.get('kind') == 'binary_mask':
            with fits.open(domain_spec['path'], memmap=True) as mask:
                if tuple(mask[0].shape) != shape:
                    raise ValueError('Source-domain shape differs from image')
                write_rows(destination, h, shape,
                           (erode_block(mask[0], y, min(128, shape[0]-y), radius, shape)
                            for y in range(0, shape[0], 128)), check)
        else:
            raise ValueError('Unknown source-domain convention')


def sequence_record(path, count, *, translations=False):
    text = Path(path).read_text()
    lines = [shlex.split(x) for x in text.splitlines() if x and not x.startswith('#')]
    summaries = [x for x in lines if x[0] == 'S']
    if len(summaries) != 1 or summaries[0][1] not in {'panels_', 'r_panels_'}:
        raise ValueError('Unexpected native sequence')
    if list(map(int, summaries[0][2:7])) != [1, count, count, 5, 0]:
        raise ValueError('Native sequence omitted an input')
    if [list(map(int, x[1:3])) for x in lines if x[0] == 'I'] != [[i, 1] for i in range(1, count+1)]:
        raise ValueError('Native sequence order/selection differs')
    regs = [x for x in lines if x[0] == 'R0']
    if len(regs) != count:
        raise ValueError('Missing native per-image registration')
    matrices = []
    for row in regs:
        if row.count('H') != 1:
            raise ValueError('Unknown native registration representation')
        h = list(map(float, row[row.index('H')+1:]))
        if len(h) != 9 or not all(math.isfinite(v) for v in h):
            raise ValueError('Invalid native matrix')
        if abs(float(np.linalg.det(np.asarray(h).reshape(3, 3)))) <= 1e-20:
            raise ValueError('Native matrix is singular or rejected')
        if translations:
            if [h[i] for i in [0, 1, 3, 4, 6, 7, 8]] != [1, 0, 0, 1, 0, 0, 1] or h[2] != int(h[2]) or h[5] != int(h[5]):
                raise ValueError('Max-framed output does not have exact integer residual translation')
        matrices.append(h)
    return {'sha256': sha256_file(path), 'matrices': matrices, 'count': count}


def union_layout(matrices, shapes):
    # Hs coordinates in Siril rise upward; array rows increase downward.
    # Installation-specific meaning MUST pass the new native probe/WCS checks.
    bounds = [(int(m[2]), int(m[5]), s[1], s[0]) for m, s in zip(matrices, shapes)]
    x0 = min(x for x, y, w, h in bounds)
    x1 = max(x+w for x, y, w, h in bounds)
    y0 = min(y for x, y, w, h in bounds)
    y1 = max(y+h for x, y, w, h in bounds)
    placements = [[x-x0, y1-y-h] for x, y, w, h in bounds]
    return {'shape': [y1-y0, x1-x0], 'origin_xy': [x0, y0], 'placements': placements}


def verify_grid(records, placements):
    reference = fits.Header(records[0]['header'])
    reference['CRPIX1'] += placements[0][0]
    reference['CRPIX2'] += placements[0][1]
    grid = WCS(reference, naxis=2)
    for record, (dx, dy) in zip(records, placements):
        height, width = record['spatial_shape']
        pts = np.array([[0, 0], [width-1, 0], [0, height-1], [width-1, height-1], [(width-1)/2, (height-1)/2]])
        a = WCS(fits.Header(record['header']), naxis=2).all_pix2world(pts, 0)
        b = grid.all_pix2world(pts+[dx, dy], 0)
        delta = (a[:, 0]-b[:, 0]+180) % 360-180
        distance = np.hypot(delta*np.cos(np.deg2rad(b[:, 1])), a[:, 1]-b[:, 1])
        if not np.isfinite(distance).all() or float(distance.max()) > GRID_WORLD_TOLERANCE_DEG:
            raise ValueError('Native residual translation and output WCS disagree on common grid')
    return dict(reference)


def corrected_max_wcs(records, source_shapes):
    """Siril 1.4.4 scale=1 max metadata correction, not a fitted alignment.

    applyreg.c copies reference WCS, then adds dst_height-source_height to
    CRPIX2. The copied WCS instead needs dst_height-reference_source_height.
    Difference is source_height-reference_source_height, irrespective of dst
    height. Keep native files/records, Hs and scientific samples untouched.
    """
    if not records or len(records) != len(source_shapes):
        raise ValueError('Exact source geometry required for native max WCS correction')
    reference_height = source_shapes[0][0]
    corrected, corrections = [], []
    for record, shape in zip(records, source_shapes):
        if len(shape) != 2 or any(type(n) is not int or n <= 0 for n in shape):
            raise ValueError('Invalid original source geometry')
        item = deepcopy(record)
        delta = shape[0]-reference_height
        item['header']['CRPIX2'] = float(record['header']['CRPIX2'])+delta
        w = WCS(fits.Header(item['header']), naxis=2)
        world = np.asarray(w.all_pix2world(item['world_sample_pixels_origin0'], 0))
        if not np.isfinite(world).all():
            raise ValueError('Corrected metadata has a nonfinite world mapping')
        item['world_sample_deg'] = world.tolist()
        corrected.append(item)
        corrections.append({'policy': 'siril-1.4.4-max-reference-height-scale1',
                            'source_height': shape[0], 'reference_source_height': reference_height,
                            'crpix2_delta': delta, 'raw_native_wcs': record,
                            'corrected_wcs': item,
                            'scope': 'metadata-only source-backed correction; no pixel/placement change'})
    return corrected, corrections


def embed(source, destination, shape, placement, wcs_header, check, *, binary=False):
    dx, dy = placement
    with fits.open(source, memmap=True) as src:
        ih, iw = src[0].shape
        h = clean_header(src[0].header, shape)
        # Output native WCS is TAN without SIP; replace all its linear keys.
        for k in list(h):
            if k.startswith(('CTYPE', 'CRPIX', 'CRVAL', 'CDELT', 'CUNIT')) or re.fullmatch(r'(CD|PC)\d_\d', k):
                del h[k]
        for k, v in wcs_header.items():
            if k not in {'NAXIS', 'NAXIS1', 'NAXIS2', 'BITPIX', 'SIMPLE'}:
                h[k] = v
        h['NAXIS1'], h['NAXIS2'] = shape[1], shape[0]
        if binary:
            h['BITPIX'] = 8
        def blocks():
            for y in range(0, shape[0], 128):
                out = np.zeros((min(128, shape[0]-y), shape[1]), dtype=np.float32)
                lo, hi = max(y, dy), min(y+len(out), dy+ih)
                if hi > lo:
                    part = np.asarray(src[0].section[lo-dy:hi-dy, :])
                    if binary and not np.isin(part, [0, 1]).all():
                        raise ValueError('Native nearest domain is not binary')
                    out[lo-y:hi-y, dx:dx+iw] = part
                yield out
        write_rows(destination, h, shape, blocks(), check, binary=binary)


def project_union(job, images, *, reference, interpolation='lanczos4',
                  source_domains=None, solve_order=3, solve_timeout=900):
    if not isinstance(images, dict) or not 2 <= len(images) <= 16 or reference not in images:
        raise ValueError('Two to sixteen explicitly identified mono inputs and reference required')
    if interpolation not in RADII or type(solve_order) is not int or not 2 <= solve_order <= 5:
        raise ValueError('Unsupported interpolation / SIP order')
    if isinstance(solve_timeout, bool) or not isinstance(solve_timeout, (int, float)) or not math.isfinite(solve_timeout) or not 1 <= solve_timeout <= 7200:
        raise ValueError('Solve timeout must be finite and between 1 and 7200 seconds')
    if not isinstance(source_domains, dict) or set(source_domains) != set(images):
        raise ValueError('Every input needs an explicit valid-domain basis')
    if any(not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', key) for key in images):
        raise ValueError('Unsafe panel key')
    if len({str(Path(p).resolve()) for p in images.values()}) != len(images):
        raise ValueError('One source cannot silently become two mosaic panels')
    names = [reference]+[k for k in images if k != reference]
    local_sequence=job.options.get('local_mosaic_registration_sequence')
    if not local_sequence or not Path(local_sequence).is_file():
        raise ValueError('Supply local_mosaic_registration_sequence and already-calibrated local WCS images; no solving is performed')
    sequence_record(local_sequence,len(names))
    stage = Path(job.dir)/'mosaic_projection'
    stage.mkdir(exist_ok=False)
    receipt = {'policy': POLICY, 'status': 'preparing', 'started': utc_now(),
               'order': names, 'reference': reference, 'sources': {}, 'native_calls': [],
               'interpolation': interpolation, 'erosion_radius': RADII[interpolation],
               'mask_semantics': 'conservative full-kernel source-domain support; nearest projection of independently eroded binary domain',
               'scientific_interpolation_passes': 1, 'grid_world_tolerance_deg': GRID_WORLD_TOLERANCE_DEG,
               'limitations': ['Not flux-conserving or noise-independent.',
                              'No intensity/background matching or blend performed.',
                              'Bounded generated native interface verified using retained5af9c5 outputs and source-backed WCS correction; this is not actual sky geometry acceptance.']}
    failure = None
    result = None
    with heavy_stage(cancel_event=getattr(job, 'cancel_event', None), label='Mosaic native projection'):
        try:
            retained_native_admission(stage/'native-admission.json')
            sizes = sum(Path(p).stat().st_size for p in images.values())
            require_disk(sizes*12, path=stage)  # Plus explicit union-size guard before embedding below.
            inputs, science, masks, output = [stage/x for x in ['inputs', 'science', 'masks', 'union']]
            for directory in [inputs, science, masks, output]:
                directory.mkdir(exist_ok=False)
            for n, name in enumerate(names, 1):
                job.check_cancel()
                before = identity(images[name])
                receipt['sources'][name] = {'before': before}
                domain = source_domains[name]
                if isinstance(domain, dict) and domain.get('kind') == 'binary_mask':
                    receipt['sources'][name]['domain_before'] = identity(domain['path'])
                hints = source_solve_hints(images[name])
                copy = inputs/f'input_{n:05d}.fit'
                preserved = copy_f32(images[name], copy, job.check_cancel)
                receipt['sources'][name].update(hints=hints, private_copy=preserved,
                                               domain_evidence={k: str(v) if isinstance(v, Path) else v
                                                                for k, v in source_domains[name].items()})
            for n,name in enumerate(names,1):
                from astrometric_registration import _wcs_record as local_wcs_record
                local_wcs_record(inputs/f'input_{n:05d}.fit',sip_order=solve_order)
                copy_f32(inputs/f'input_{n:05d}.fit',science/f'panels_{n:05d}.fit',job.check_cancel)
            with Path(local_sequence).open('rb') as incoming,(science/'panels_.seq').open('xb') as outgoing:
                import shutil
                shutil.copyfileobj(incoming,outgoing)
            receipt['local_registration_sequence']={'path':str(Path(local_sequence).resolve()),'sha256':sha256_file(local_sequence)}
            receipt['solved_sequence'] = sequence_record(science/'panels_.seq', len(names))
            solved_text = (science/'panels_.seq').read_text()
            # Preserve full registration/distortion, drop only stale statistics.
            (masks/'panels_.seq').write_text('\n'.join(x for x in solved_text.splitlines() if not re.match(r'^M\d', x))+'\n')
            for n, name in enumerate(names, 1):
                src = science/f'panels_{n:05d}.fit'
                # Solving must change headers only, not scientific array values.
                with fits.open(src, memmap=True) as a, fits.open(inputs/f'input_{n:05d}.fit', memmap=True) as b:
                    if a[0].shape != b[0].shape:
                        raise ValueError('Solve changed source dimensions')
                    for y in range(0, a[0].shape[0], 128):
                        job.check_cancel()
                        aa = np.asarray(a[0].section[y:y+128, :], dtype='=f4')
                        bb = np.asarray(b[0].section[y:y+128, :], dtype='=f4')
                        if not np.array_equal(aa.view('=u4'), bb.view('=u4')):
                            raise ValueError('Native solve/convert changed source pixels')
                domain_mask(masks/f'panels_{n:05d}.fit', src, source_domains[name], RADII[interpolation], job.check_cancel)
            for directory, kind, interp in [(science, 'science', interpolation), (masks, 'domain', 'nearest')]:
                commands = ['cd '+_quote(directory), 'setref panels 1',
                            'seqapplyreg panels -framing=max -interp='+interp+' -noclamp', 'close']
                receipt['native_calls'].append({'stage': kind, 'commands': commands})
                job.siril('mosaic_apply_'+kind, commands, cwd=stage/('apply_'+kind), timeout=solve_timeout)
            sci_seq = sequence_record(science/'r_panels_.seq', len(names), translations=True)
            mask_seq = sequence_record(masks/'r_panels_.seq', len(names), translations=True)
            if sci_seq['matrices'] != mask_seq['matrices']:
                raise ValueError('Mask and science use different residual placements')
            records = [_wcs_record(science/f'r_panels_{n:05d}.fit') for n in range(1, len(names)+1)]
            for n, record in enumerate(records, 1):
                if _wcs_record(masks/f'r_panels_{n:05d}.fit') != record:
                    raise ValueError('Mask and science native WCS/shape differ')
            layout = union_layout(sci_seq['matrices'], [x['spatial_shape'] for x in records])
            h, w = layout['shape']
            if h <= 0 or w <= 0 or h*w > 600_000_000:
                raise ValueError('Union exceeds disclosed 600M-pixel engineering cap')
            require_disk(h*w*8*len(names)+sizes*2, path=stage)
            records, corrections = corrected_max_wcs(
                records, [receipt['sources'][name]['hints']['spatial_shape'] for name in names])
            receipt['native_wcs_corrections'] = corrections
            wcs_header = verify_grid(records, layout['placements'])
            grid = dict(layout, wcs_header=wcs_header)
            grid['grid_sha256'] = hashlib.sha256(json.dumps(grid, sort_keys=True, allow_nan=False).encode()).hexdigest()
            panels = {}
            for n, (name, placement) in enumerate(zip(names, layout['placements']), 1):
                science_out, mask_out = output/(name+'.fit'), output/(name+'_domain.fit')
                embed(science/f'r_panels_{n:05d}.fit', science_out, layout['shape'], placement, wcs_header, job.check_cancel)
                embed(masks/f'r_panels_{n:05d}.fit', mask_out, layout['shape'], placement, wcs_header, job.check_cancel, binary=True)
                panels[name] = {'image': str(science_out), 'valid_mask': str(mask_out),
                                'placement_xy': placement, 'source_sha256': receipt['sources'][name]['before']['sha256'],
                                'image_sha256': sha256_file(science_out), 'mask_sha256': sha256_file(mask_out),
                                'support_policy': receipt['mask_semantics']}
            receipt.update(status='projected_pending_independent_geometry', grid=grid, panels=panels,
                           output_sequence=sci_seq, mask_sequence=mask_seq)
            result = {'grid': grid, 'panels': panels, 'receipt': str(stage/'receipt.json')}
        except Exception as exc:
            failure = exc
            receipt.update(status='failed', error=str(exc), error_type=type(exc).__name__)
        finally:
            for name, record in receipt['sources'].items():
                try:
                    after = identity(images[name])
                    record.update(after=after, unchanged=after == record['before'])
                    if not record['unchanged']:
                        raise ValueError('Projection source changed: '+name)
                    if 'domain_before' in record:
                        domain_after = identity(source_domains[name]['path'])
                        record.update(domain_after=domain_after, domain_unchanged=domain_after == record['domain_before'])
                        if not record['domain_unchanged']:
                            raise ValueError('Projection source domain changed: '+name)
                except Exception as exc:
                    failure = exc
                    receipt.update(status='failed', error=str(exc), error_type=type(exc).__name__)
            receipt['finished'] = utc_now()
            atomic_json(stage/'receipt.json', receipt, immutable=True)
    if failure:
        raise failure
    return result
