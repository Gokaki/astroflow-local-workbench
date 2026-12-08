"""Independent-domain trim into NEW q0 donors; unchanged native overlap algebra.

No import IO or standalone launch. Caller owns heavy/all7/canonical authority.
"""
from pathlib import Path
import hashlib
import json
import math
import re
import time
import numpy as np
from astropy.io import fits
from provenance import atomic_json, utc_now
from resources import require_disk
import siril_compressed_overlap as base
from siril_overlap import maximize_mapping, sequence_text, _geometry_records, _quote, _seal, _same

POLICY = 'siril144-independent-domain-trim-q0-overlap-v1'
BASE_SHA256 = 'fb1cbe112a00e0da7947545a17a866bb291e1a281aa41140429d3d5ab203c2af'
QUALIFICATIONS = list(base.QUALIFICATIONS) + [
    'Quality inspection only: inherited failed/qualified geometric screens are not waived or relabeled passed.',
    'Only independently unclaimed domain pixels are zeroed in NEW merge donors; original SCI/masks remain unchanged.',
    'No calibration, physical vignetting correction, clipping, offset, rescale or new geometric interpolation in this trim.',
    'Domain authority is bound UInt8 stored0/255 integrated-master/erosion metadata, not SCI nonzero or all-raw/kernel certification.',
    'Inside-domain SCI must be finite and strictly positive <=1 for this native-zero-transparent route; real valid zeros/signed/>1 data are refused, not removed.',
    'Legacy reused donor HISTORY describes inferred bbox support; this policy instead derives bbox/support solely from bound independent masks.'
]


def _sources(value):
    if type(value) not in (list, tuple) or len(value) != 2:
        raise ValueError('Exactly two SCI plus independent-domain records required')
    clean = []
    for row in value:
        if type(row) is not dict or set(row) != {'path', 'sha256', 'kind', 'mask_path', 'mask_sha256'}:
            raise ValueError('Exact SCI path/sha256/kind and mask_path/mask_sha256 required')
        sci = base._normalize_sources([{k: row[k] for k in ('path', 'sha256', 'kind')}] * 2)[0]
        m = row['mask_path']
        if (type(m) is not str or not m or '\0' in m or not Path(m).is_absolute()
                or not m.lower().endswith(('.fit', '.fits', '.fts'))):
            raise ValueError('Absolute ordinary primary FITS mask required')
        if type(row['mask_sha256']) is not str or re.fullmatch('[0-9a-f]{64}', row['mask_sha256']) is None:
            raise ValueError('Expected full independent mask SHA256 required')
        clean.append(dict(sci, mask_path=m, mask_sha256=row['mask_sha256']))
    return clean


def _mask(hdus, shape):
    if len(hdus) != 1 or not isinstance(hdus[0], fits.PrimaryHDU):
        raise ValueError('One ordinary primary independent mask required')
    h = hdus[0].header
    if (h.get('BITPIX') != 8 or h.get('NAXIS') != 2 or list(hdus[0].shape) != shape
            or type(h.get('BSCALE', 1)) is bool or type(h.get('BZERO', 0)) is bool
            or h.get('BSCALE', 1) != 1 or h.get('BZERO', 0) != 0):
        raise ValueError('Unscaled UInt8 mask on the identical SCI canvas required')
    return hdus[0]


def _block(read, mask, y0, y1, x0, x1):
    a = np.asarray(read(y0, y1, x0, x1)); m = np.asarray(mask.section[y0:y1, x0:x1])
    if (a.shape != (y1-y0, x1-x0) or m.shape != a.shape
            or a.dtype.kind != 'f' or a.dtype.itemsize != 4 or not np.isfinite(a).all()):
        raise ValueError('Entire source must remain finite Float32 with exact requested shape')
    if not np.logical_or(m == 0, m == 255).all():
        raise ValueError('Independent domain must contain only exact stored0/255')
    return a, m == 255


def _measure(read, mask, meta, check, entry):
    height, width = meta['shape']; x0, y0, x1, y1 = width, height, -1, -1
    r = dict(meta, array_rectangle=None, scanned_pixels=0, inside_count=0, outside_count=0,
        inside_negative_count=0, inside_zero_count=0, inside_over_one_count=0,
        outside_discarded_nonzero_count=0, outside_negative_count=0, outside_zero_count=0,
        outside_over_one_count=0, minimum=None, maximum=None, inside_minimum=None, inside_maximum=None,
        domain_authority='Expected-SHA independent UInt8 mask, true255; never SCI nonzero')
    entry['measurement'] = r
    for y in range(0, height, 128):
        check(); end = min(y+128, height); a, valid = _block(read, mask, y, end, 0, width)
        inside = a[valid]; outside = a[~valid]
        r['scanned_pixels'] += a.size; r['inside_count'] += inside.size; r['outside_count'] += outside.size
        for key, values in [('inside', inside), ('outside', outside)]:
            r[key+'_negative_count'] += int(np.count_nonzero(values < 0))
            r[key+'_zero_count'] += int(np.count_nonzero(values == 0))
            r[key+'_over_one_count'] += int(np.count_nonzero(values > 1))
        r['outside_discarded_nonzero_count'] += int(np.count_nonzero(outside != 0))
        r['minimum'] = float(a.min()) if r['minimum'] is None else min(r['minimum'], float(a.min()))
        r['maximum'] = float(a.max()) if r['maximum'] is None else max(r['maximum'], float(a.max()))
        if inside.size:
            r['inside_minimum'] = float(inside.min()) if r['inside_minimum'] is None else min(r['inside_minimum'], float(inside.min()))
            r['inside_maximum'] = float(inside.max()) if r['inside_maximum'] is None else max(r['inside_maximum'], float(inside.max()))
            yy = np.flatnonzero(valid.any(axis=1)); xx = np.flatnonzero(valid.any(axis=0))
            x0 = min(x0, int(xx[0])); x1 = max(x1, int(xx[-1])); y0 = min(y0, y+int(yy[0])); y1 = max(y1, y+int(yy[-1]))
    if not r['inside_count']:
        raise ValueError('Empty independent source domain')
    r['array_rectangle'] = [x0, y0, x1-x0+1, y1-y0+1]
    if r['inside_negative_count'] or r['inside_zero_count'] or r['inside_over_one_count']:
        raise ValueError('Native zero-transparent overlap refuses negative/realzero/>1 INSIDE independent domain; no clipping')
    return r


def prepare_masked_overlap_pair(job, sources, work, feather=64):
    """Exactly one native overlap call after mask-only trim; caller owns permit."""
    rows = _sources(sources)
    if type(feather) is not int or not 0 <= feather <= 2000:
        raise ValueError('Feather integer0..2000 required')
    paths = [Path(r['path']).resolve(strict=True) for r in rows]
    masks = [Path(r['mask_path']).resolve(strict=True) for r in rows]
    if paths[0] == paths[1] or any(p in masks for p in paths):
        raise ValueError('Distinct SCI artifacts separate from mask artifacts required')
    work = Path(work).resolve(); owned = Path(job.dir).resolve(strict=True)
    if work == owned or not work.is_relative_to(owned) or any(work == p or work in p.parents for p in paths+masks):
        raise ValueError('Fresh owned child work; all original inputs outside it required')
    work.mkdir(parents=True, exist_ok=False); receipt = work/'overlap-receipt.json'
    start = time.monotonic(); failure = None; tracked = {}
    record = dict(policy=POLICY, status='preparing', started=utc_now(), sources=[], feather=feather,
        qualifications=list(QUALIFICATIONS), accepted_mosaic=False, no_new_geometric_interpolation=True,
        storage='Independent-domain masked bbox q0 donors directly; no full masked SCI disk twin',
        source_identity_scope='Expected whole SHA before/after plus stable structural hash binding; not snapshot isolation')
    try:
        actual_base = hashlib.sha256(Path(base.__file__).read_bytes()).hexdigest()
        if actual_base != BASE_SHA256:
            raise ValueError('Reviewed compressed overlap dependency source differs')
        record['base_dependency'] = dict(path=str(Path(base.__file__).resolve()), sha256=actual_base)
        # Bind BOTH SCI and domains before any source is decoded or donor written.
        for i, (path, mask, row) in enumerate(zip(paths, masks, rows), 1):
            for role, p, expected in [('source', path, row['sha256']), ('mask', mask, row['mask_sha256'])]:
                before = _seal(p, job.check_cancel); tracked[role+str(i)] = before
                if before['sha256'] != expected:
                    raise RuntimeError('Expected '+role+' SHA mismatch')
        for i, (path, mask_path, row) in enumerate(zip(paths, masks, rows), 1):
            entry = dict(before=tracked['source'+str(i)], mask_before=tracked['mask'+str(i)], kind=row['kind']); record['sources'].append(entry)
            with base._reader(path, row['kind'], job) as (read, meta), fits.open(mask_path, memmap=True) as hdus:
                mask = _mask(hdus, meta['shape'])
                if i == 1:
                    record['capacity'] = require_disk(math.prod(meta['shape'])*4*3+128*1024**2, path=work, reserve_bytes=6*1024**3)
                measured = _measure(read, mask, meta, job.check_cancel, entry)
                def masked_read(y0, y1, x0, x1):
                    a, valid = _block(read, mask, y0, y1, x0, x1)
                    if np.any(valid & ((a <= 0) | (a > 1))):
                        raise ValueError('Inside-domain source changed to unsupported values during copy')
                    return np.where(valid, a, np.float32(0)).astype(np.float32, copy=False)
                dest = work/f'tiles_{i:05d}.fit.fz'; entry['planned_donor'] = str(dest)
                entry['donor_bit_identity'] = base._write_donor(masked_read, measured, dest, job.check_cancel)
                entry['donor_bit_identity']['scope'] = 'Every serialized F32 bit equals copied maskedread; each valid original F32 value unchanged, exterior intentionally positivezero'
            seal = _seal(dest, job.check_cancel); tracked['donor'+str(i)] = seal; entry['cropped_donor'] = seal
        measurements = [r['measurement'] for r in record['sources']]
        if measurements[0]['shape'] != measurements[1]['shape']:
            raise ValueError('Sources must share existing canvas')
        if measurements[0]['unit'] != measurements[1]['unit']:
            raise ValueError('Tile documentary units differ')
        filters = [m['filter'] for m in measurements]
        if all(filters) and filters[0].casefold() != filters[1].casefold():
            raise ValueError('Known FILTER declarations differ')
        rectangles = [m['array_rectangle'] for m in measurements]; mapping = maximize_mapping(measurements[0]['shape'], rectangles); record['mapping'] = mapping
        expected = sequence_text(rectangles, mapping).replace("S 'tiles_' 1 2 2 5 0 6 1 0 0", "S 'tiles_' 1 2 2 5 0 6 1 1 0", 1)
        seq = work/'tiles_.seq'; seq.write_text(expected); record['sequence_before'] = _seal(seq, job.check_cancel)
        output = work/'overlap_linear.fit.fz'; record['planned_output'] = str(output)
        command = 'stack tiles_ rej none -norm=addscale -overlap_norm -feather='+str(feather)+' -maximize -32b '+_quote('-out='+str(work/'overlap_linear'))
        record['command'] = command; record['native_compression_command'] = 'setcompress 1 -type=gzip2 0'
        for before in tracked.values():
            if not _same(before, _seal(before['path'], job.check_cancel)):
                raise RuntimeError('SCI/mask/donor changed before native')
        job.siril('compressed_overlap_stack', ['cd '+_quote(work), 'setext fit', 'setcompress 1 -type=gzip2 0', command, 'close'], cwd=work)
        log = work/'siril.log'; text = log.read_text(errors='replace')
        if any(s in text for s in ('Cannot compute overlap statistics', 'Maximize framing will be ignored', 'Forcing to maximize')):
            raise RuntimeError('Native disabled/changed framing or overlap policy')
        patterns = {'normalization':r'Input normalization \.+\s+additive \+ scaling \(overlaps\)',
            'overlap_computation':r'Computing normalization on overlaps', 'rejection':r'Pixel rejection \.+\s+none',
            'weighting':r'Image weighting \.+\s+disabled', 'output_normalization':r'Output normalization \.+\s+disabled'}
        if feather:
            patterns['feather'] = r'Feathering \.+\s+over\s+'+str(feather)+r' pixels'
        record['native_option_evidence'] = {k:bool(re.search(pattern, text)) for k,pattern in patterns.items()}
        if not all(record['native_option_evidence'].values()):
            raise RuntimeError('Native option evidence missing')
        record['native_log'] = _seal(log, job.check_cancel); runner = work/'siril.log.runner.json'; record['native_runner'] = _seal(runner, job.check_cancel)
        runtime = json.loads(runner.read_text()); drain = runtime.get('descendant_drain', {})
        if runtime.get('returncode') != 0 or drain.get('inspection_status') != 'verified' or drain.get('remaining_members') != []:
            raise RuntimeError('Native return/drain unverified')
        if _geometry_records(seq.read_text()) != _geometry_records(expected):
            raise RuntimeError('Native changed exact membership/placement')
        record['sequence_after'] = _seal(seq, job.check_cancel)
        record['normalization_evidence'] = 'Owned raw log and native O/M cache retained; no fabricated precision coefficients'
        record['output_stats'] = base._output_stats(output, mapping['shape'], job.check_cancel); record['output'] = _seal(output, job.check_cancel)
        job.check_cancel(); record.update(status='completed_with_qualifications', native_normalization='additive_with_scaling_on_nonzero_overlap',
            output_clamping='Native Float32 [0,1] clamp; pre-clamp counts unavailable')
    except BaseException as exc:
        failure = exc; record.update(status='failed', error=str(exc), error_type=type(exc).__name__)
    finally:
        record['after_audits'] = []
        for label, before in tracked.items():
            try:
                after = _seal(before['path'], lambda:None); unchanged = _same(before, after)
                record['after_audits'].append(dict(label=label, after=after, unchanged=unchanged))
                if not unchanged:
                    raise RuntimeError('SCI/mask/donor changed: '+label)
            except BaseException as exc:
                record.setdefault('after_audit_errors', []).append(dict(label=label, error=str(exc)))
                if failure is None:
                    failure = exc; record.update(status='failed', error=str(exc), error_type=type(exc).__name__)
        if failure is not None and getattr(failure, '__notes__', None):
            record['error_notes'] = list(failure.__notes__)
        record.update(finished=utc_now(), elapsed_seconds=time.monotonic()-start)
        try:
            atomic_json(receipt, record, immutable=True)
        except BaseException as exc:
            if failure is None:
                failure = exc
            else:
                failure.add_note('Masked overlap receipt retention failed: '+str(exc))
    if failure is not None:
        raise failure
    return dict(output=record['output']['path'], output_hdu_index=1, receipt=str(receipt),
        receipt_sha256=_seal(receipt, job.check_cancel)['sha256'], mapping=mapping, qualifications=list(QUALIFICATIONS))
