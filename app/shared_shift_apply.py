"""Candidate: one native common translation for four already projected P2 bands.

Caller owns the selected fit, Job heavy/all-seven admission and original bindings.
No import-time work; native execution is exclusively through the caller's job.siril.
"""
from pathlib import Path
from contextlib import ExitStack
import json
import hashlib
import importlib
import math
import re
import shlex
import time

import numpy as np
from scipy.ndimage import minimum_filter
from astropy.io import fits

from provenance import atomic_json, utc_now
from resources import require_disk
from native_affine_roi import _identity, _same_content, _runner
from siril_compressed_overlap import _reader, _write_donor, _encoding, _header

POLICY = 'shared-panel-native-shift-current-q0-v1'
KEYS = tuple('panel%d_%s' % (p, b) for p in (1, 2) for b in 'LRGB')
RESERVE = 6 * 1024**3
SLACK = 256 * 1024**2
QUALIFICATIONS = [
    'One caller-selected native L translation is shared by all four P2 bands; no color-specific fit or QA-residual correction is made here.',
    'P2 receives one additional native Lanczos4 interpolation after its previous projection; unchanged within-panel mapping is not bitwise preservation of interpolated SCI.',
    'Native interpolation uses noclamp; finite/range checks do not prove physical calibration or remove prior processing qualifications.',
    'Independent domain is the available integrated-master domain, eroded four additional projected pixels before nearest translation; not an all-raw exposure or exact native kernel certificate.',
    'Legacy donor HISTORY mentions inferred bbox support; these are full-array copies, and domain authority is the separately bound binary masks, never SCI nonzero values.',
    'No serialized celestial WCS, uniform exposure, verified filter response, new calibration, merge, DBE or scientific geometry acceptance is asserted.',
    'Full expected hashes at checkpoints are content binding, not filesystem snapshot isolation.'
]
DEPENDENCY_SHA256 = {
    'native_affine_roi': '641679a573be698b2eed0df9c6a8c9e35654ee5f1a6c247cfb547bbf53bdeb5d',
    'siril_compressed_overlap': 'fb1cbe112a00e0da7947545a17a866bb291e1a281aa41140429d3d5ab203c2af',
    'native_xisf': '60bf861f4545eb2ef19948a3528e02a66efb8913a46a79a8ff4c46685d2012f5',
}


def _dependency_seals():
    seals = {}
    for name, expected in DEPENDENCY_SHA256.items():
        module = importlib.import_module(name)
        path = Path(module.__file__).resolve(strict=True)
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError('Pinned helper source differs: ' + name)
        seals[name] = dict(path=str(path), sha256=actual)
    return seals


def _shape(value):
    if (type(value) not in (list, tuple) or len(value) != 2
            or any(type(n) is not int or n < 32 for n in value)
            or math.prod(value) > 250_000_000):
        raise ValueError('Bounded integer full canvas [height,width] required')
    return list(value)


def _translation(value):
    if (type(value) not in (list, tuple) or len(value) != 3
            or any(type(row) not in (list, tuple) or len(row) != 3 for row in value)
            or any(type(v) not in (int, float) or not math.isfinite(v) for row in value for v in row)):
        raise ValueError('Finite numeric pure-translation matrix required')
    a = np.asarray(value, dtype=np.float64)
    if (not np.array_equal(a[:2, :2], np.eye(2))
            or not np.array_equal(a[2], [0., 0., 1.])):
        raise ValueError('Only exact identity linear block and homogeneous row are supported')
    if a[0, 2] == 0 and a[1, 2] == 0:
        raise ValueError('All-identity native apply is unsupported; no artificial shift added')
    return a


def _records(value):
    if type(value) is not dict or set(value) != set(KEYS):
        raise ValueError('Exactly eight canonical panel1/2 L/R/G/B records required')
    rows = {}
    for key in KEYS:
        row = value[key]
        if type(row) is not dict or set(row) != {'path', 'sha256', 'kind', 'mask_path', 'mask_sha256'}:
            raise ValueError('Exact canonical SCI and mask fields required: ' + key)
        if row['kind'] != 'xisf':
            raise ValueError('This boundary accepts the pinned native projected XISF family only')
        for name in ('path', 'mask_path'):
            if (type(row[name]) is not str or not row[name] or '\x00' in row[name]
                    or not Path(row[name]).is_absolute()):
                raise ValueError('Canonical absolute artifact paths required')
        if not row['path'].lower().endswith('.xisf') or not row['mask_path'].lower().endswith(('.fit', '.fits', '.fts')):
            raise ValueError('Canonical XISF SCI and ordinary primary mask required')
        for name in ('sha256', 'mask_sha256'):
            if type(row[name]) is not str or re.fullmatch('[0-9a-f]{64}', row[name]) is None:
                raise ValueError('Exact expected full SHA256 required')
        rows[key] = dict(row)
    if len({Path(r['path']).resolve() for r in rows.values()}) != 8:
        raise ValueError('Eight distinct canonical science paths required')
    return rows


def _bind(job, path, expected, tracked):
    seal = _identity(path, job.check_cancel)
    if seal['sha256'] != expected:
        raise ValueError('Canonical expected content differs: ' + str(path))
    tracked[str(Path(path).absolute())] = seal
    return seal


def _mask_hdu(hdus, shape):
    hdu = hdus[0]
    h = hdu.header
    if (len(hdus) != 1 or h.get('BITPIX') != 8 or h.get('NAXIS') != 2
            or type(h.get('BSCALE', 1)) is bool or type(h.get('BZERO', 0)) is bool
            or h.get('BSCALE', 1) != 1 or h.get('BZERO', 0) != 0
            or list(hdu.shape) != shape):
        raise ValueError('Ordinary unscaled primary UInt8 domain matching full canvas required')
    return hdu


def _load_panel_masks(job, rows, shape, panel):
    result = np.empty(shape, dtype=np.bool_)
    paths = [rows[panel + '_' + band]['mask_path'] for band in 'LRGB']
    count = 0
    with ExitStack() as stack:
        images = [_mask_hdu(stack.enter_context(fits.open(p, memmap=True)), shape) for p in paths]
        for y in range(0, shape[0], 128):
            job.check_cancel(); end = min(y + 128, shape[0])
            first = np.asarray(images[0].section[y:end, :])
            if not np.logical_or(first == 0, first == 255).all():
                raise ValueError('Domain values must be exact stored0/255')
            for image in images[1:]:
                other = np.asarray(image.section[y:end, :])
                if not np.array_equal(first, other):
                    raise ValueError('Four domains within a panel differ')
            result[y:end] = first == 255
            count += int(np.count_nonzero(result[y:end]))
    if not count:
        raise ValueError('Empty declared panel domain')
    return result, dict(paths=paths, true_count=count, four_masks_equal=True, stored_true=255)


def _inside(job, domain, tx, ty):
    """Check pre-extra-erosion true centers: erosion cannot hide canvas loss."""
    height, width = domain.shape
    bounds = [width, height, -1, -1]
    for y in range(0, height, 128):
        job.check_cancel(); block = domain[y:min(y + 128, height)]
        yy = np.flatnonzero(block.any(axis=1)); xx = np.flatnonzero(block.any(axis=0))
        if len(yy):
            bounds[0] = min(bounds[0], int(xx[0])); bounds[2] = max(bounds[2], int(xx[-1]))
            bounds[1] = min(bounds[1], y + int(yy[0])); bounds[3] = max(bounds[3], y + int(yy[-1]))
    if bounds[2] < 0:
        raise ValueError('Empty translated domain')
    x0, y0, x1, y1 = bounds
    translated = [x0 + tx, y0 + ty, x1 + tx, y1 + ty]
    if not all(math.isfinite(v) for v in translated) or translated[0] < 0 or translated[1] < 0 or translated[2] > width - 1 or translated[3] > height - 1:
        raise ValueError('Translated declared support leaves fixed canvas; choose explicit union/crop rather than hiding valid loss')
    return dict(input_true_center_bounds=bounds, translated_true_center_bounds=translated, within_canvas=True)


def _erode(job, mask):
    height = mask.shape[0]
    result = np.empty_like(mask)
    for y in range(0, height, 128):
        job.check_cancel(); end = min(y + 128, height)
        lo, hi = max(0, y - 4), min(height, end + 4)
        filtered = minimum_filter(mask[lo:hi], size=9, mode='constant', cval=0)
        result[y:end] = filtered[y-lo:end-lo]
    if not result.any():
        raise ValueError('Extra four-pixel domain erosion is empty')
    return result


def _sequence(name, matrices, path):
    n = len(matrices)
    rows = [f"S '{name}_' 1 {n} {n} 5 0 6 0 1 0", 'L 1']
    rows += [f'I {i} 1' for i in range(1, n + 1)]
    rows += ['R0 0 0 0 0 0 0 H ' + ' '.join(format(float(v), '.17g') for v in m.ravel()) for m in matrices]
    text = '\n'.join(rows) + '\n'
    with path.open('x') as stream:
        stream.write(text)
    return text


def _wire(before, after):
    """N-member adaptation of the reviewed exact native %g rewrite guard."""
    parse = lambda text: [shlex.split(s) for s in text.splitlines() if s.strip() and not s.lstrip().startswith('#')]
    old, new = parse(before), parse(after)
    n = len([r for r in old if r[0] == 'I'])
    allowed = {'S', 'L', 'I', 'R0'} | {'M0-' + str(i) for i in range(n)}
    if any(r[0] not in allowed for r in new):
        raise ValueError('Unexpected native SEQ record')
    for kind in ('S', 'L', 'I'):
        if [r for r in old if r[0] == kind] != [r for r in new if r[0] == kind]:
            raise ValueError('Native sequence changed membership/reference/geometry/encoding')
    prior, actual = [r for r in old if r[0] == 'R0'], [r for r in new if r[0] == 'R0']
    if len(prior) != n or len(actual) != n:
        raise ValueError('Native registration row count differs')
    modes = []
    for p, a in zip(prior, actual):
        if len(a) != 17 or a[7] != 'H' or a[6] != p[6]:
            raise ValueError('Native registration row structure/count differs')
        indices = list(range(1, 6)) + list(range(8, 17))
        pv, av = [float(p[i]) for i in indices], [float(a[i]) for i in indices]
        if not all(math.isfinite(v) for v in av):
            raise ValueError('Nonfinite native registration values')
        if av == pv:
            modes.append('unchanged')
        elif av == [float(format(v, '.6g')) for v in pv]:
            modes.append('exact_native_percent_g_six_significant_digits')
        else:
            raise ValueError('Native matrix changed beyond exact writer serialization')
    for kind in allowed - {'S', 'L', 'I', 'R0'}:
        selected = [r for r in new if r[0] == kind]
        if len(selected) > 1 or any(len(r) != 15 or not all(math.isfinite(float(v)) for v in r[1:]) for r in selected):
            raise ValueError('Malformed optional native statistics')
    return dict(rows=modes, input_matrix_prerounded=False)


def _science_stats(job, path, shape):
    profile = _encoding(path)
    count = negative = zero = over_one = 0
    lo, hi = math.inf, -math.inf
    with fits.open(path, memmap=False, lazy_load_hdus=True) as hdus:
        if len(hdus) != 2 or _header(hdus[1]) != shape:
            raise ValueError('Native actual image-HDU1 shape differs')
        for y in range(0, shape[0], 128):
            job.check_cancel(); a = np.asarray(hdus[1].section[y:min(y+128, shape[0]), :])
            if a.dtype.kind != 'f' or a.dtype.itemsize != 4 or not np.isfinite(a).all():
                raise ValueError('Native SCI must remain entirely finite Float32')
            count += a.size; negative += int(np.count_nonzero(a < 0)); zero += int(np.count_nonzero(a == 0)); over_one += int(np.count_nonzero(a > 1))
            lo = min(lo, float(a.min())); hi = max(hi, float(a.max()))
    return dict(shape=shape, bitpix=-32, finite_count=count, minimum=lo, maximum=hi,
                negative_count=negative, zero_count=zero, over_one_count=over_one,
                image_hdu_index=1, encoding=profile)


def _reference_bits(job, donor, output, shape):
    count = 0
    with fits.open(donor, memmap=False) as aa, fits.open(output, memmap=False) as bb:
        for y in range(0, shape[0], 128):
            job.check_cancel(); end = min(y + 128, shape[0])
            a = np.asarray(aa[1].section[y:end], dtype=np.float32)
            b = np.asarray(bb[1].section[y:end], dtype=np.float32)
            if a.shape != b.shape or not np.array_equal(a.view(np.uint32), b.view(np.uint32)):
                raise ValueError('Redundant native P1L reference output changed F32 bits')
            count += a.size
    return dict(sample_count=count, bit_mismatches=0)


def _domain_output(job, path, destination, shape, expected_reference=None):
    profile = _encoding(path); count = true_count = 0
    writer = None; failure = None
    try:
        if destination is not None:
            if destination.exists():
                raise FileExistsError('New domain output already exists')
            header = fits.Header(dict(SIMPLE=True, BITPIX=8, NAXIS=2, NAXIS1=shape[1], NAXIS2=shape[0],
                AFDOMAIN='INTEGRATED_ERODE4_NEAREST', ROWORDER='TOP-DOWN'))
            writer = fits.StreamingHDU(str(destination), header)
        with fits.open(path, memmap=False, lazy_load_hdus=True) as hdus:
            if len(hdus) != 2 or _header(hdus[1]) != shape:
                raise ValueError('Native domain image-HDU1 shape differs')
            for y in range(0, shape[0], 128):
                job.check_cancel(); end = min(y + 128, shape[0])
                a = np.asarray(hdus[1].section[y:end])
                if not np.isfinite(a).all() or not np.logical_or(a == 0, a == 1).all():
                    raise ValueError('Nearest native domain is not exact binary0/1')
                binary = a == 1
                if expected_reference is not None and not np.array_equal(binary, expected_reference[y:end]):
                    raise ValueError('Native reference domain changed')
                if writer is not None:
                    writer.write(binary.astype(np.uint8) * np.uint8(255))
                count += a.size; true_count += int(np.count_nonzero(binary))
        if writer is not None and not writer.writecomplete:
            raise ValueError('Incomplete ordinary UInt8 domain write')
    except BaseException as exc:
        failure = exc
        raise
    finally:
        if writer is not None:
            try:
                writer.close()
            except BaseException as close_error:
                if failure is None:
                    raise
                failure.add_note('Secondary domain writer close failed: ' + str(close_error))
    if not true_count:
        raise ValueError('Transformed independent domain is empty')
    if destination is not None:
        with fits.open(path, memmap=False) as aa, fits.open(destination, memmap=True) as bb:
            out = _mask_hdu(bb, shape)
            for y in range(0, shape[0], 128):
                job.check_cancel(); end = min(y + 128, shape[0])
                want = (np.asarray(aa[1].section[y:end]) == 1).astype(np.uint8) * np.uint8(255)
                if not np.array_equal(want, out.section[y:end]):
                    raise ValueError('Ordinary output domain serialization changed values')
    return dict(sample_count=count, true_count=true_count, native_binary_values=[0, 1],
                stored_values=[0, 255] if destination is not None else None,
                serialized_bit_mismatches=0, native_encoding=profile)


def _native(job, folder, name, matrices, interpolation, record):
    before = _sequence(name, matrices, folder / (name + '_.seq'))
    record['input_sequence'] = before
    commands = ['cd "' + str(folder) + '"', 'setcompress 1 -type=gzip2 0',
                f'seqapplyreg {name} -framing=current -interp={interpolation} -noclamp -prefix=r_ -filter-included', 'close']
    record.update(commands=commands, interpolation=interpolation, clamp=False)
    job.siril('shared_shift_' + interpolation, commands, cwd=folder)
    record['native_runner'] = _runner(folder)
    after = (folder / (name + '_.seq')).read_text()
    record['post_native_sequence'] = after
    record['sequence_validation'] = _wire(before, after)
    return [folder / ('r_' + name + '_%05d.fit.fz' % i) for i in range(1, len(matrices) + 1)]


def apply_shared_shift(job, panel_records, array_correction, canvas_shape, work):
    """Return all eight bound records; no fit, publication or acceptance decision."""
    rows = _records(panel_records); shape = _shape(canvas_shape); a = _translation(array_correction)
    owned = Path(job.dir).resolve(strict=True); proposed = Path(work)
    parent = proposed.parent.resolve(strict=True)
    if not parent.is_relative_to(owned) or proposed.name in ('', '.', '..'):
        raise ValueError('Fresh child work inside the owned Job required')
    work = parent / proposed.name
    if any(Path(r['path']).resolve().is_relative_to(work) or Path(r['mask_path']).resolve().is_relative_to(work) for r in rows.values()):
        raise ValueError('Canonical inputs must remain outside fresh work')
    if any(c in str(work) for c in ('"', '\n', '\r', '\x00')):
        raise ValueError('Unsupported native work path')
    work.mkdir(exist_ok=False)
    record = dict(policy=POLICY, started=utc_now(), status='preparing', canvas_shape=shape,
                  array_correction=a.tolist(), sources=rows, qualifications=list(QUALIFICATIONS),
                  scientific_geometry_acceptance=False, native_science={}, native_domain={})
    tracked = {}; failure = None; result = None; started = time.perf_counter()
    try:
        job.check_cancel()
        record['dependency_seals'] = _dependency_seals()
        pixels = math.prod(shape); science_bytes = 10 * pixels * 4
        domain_bytes = 4 * pixels * 4 + pixels
        record['capacity'] = require_disk(science_bytes + domain_bytes + SLACK, path=work, reserve_bytes=RESERVE)
        record['capacity_components'] = dict(ten_full_F32_science_payloads=science_bytes,
            two_F32_domain_donors_two_F32_native_domain_outputs_one_U8=domain_bytes,
            slack=SLACK, reserve=RESERVE, assumed_compression_ratio=None)
        for row in rows.values():
            _bind(job, row['path'], row['sha256'], tracked)
            _bind(job, row['mask_path'], row['mask_sha256'], tracked)
        p1, info1 = _load_panel_masks(job, rows, shape, 'panel1')
        p2, info2 = _load_panel_masks(job, rows, shape, 'panel2')
        record['mask_checks'] = dict(panel1=info1, panel2=info2)
        record['pre_extra_erosion_canvas_check'] = _inside(job, p2, float(a[0, 2]), float(a[1, 2]))
        eroded = _erode(job, p2)
        record['eroded_canvas_check'] = _inside(job, eroded, float(a[0, 2]), float(a[1, 2]))
        record['additional_domain_erosion'] = dict(radius=4, square_size=9, false_exterior=True,
            original_true_count=int(np.count_nonzero(p2)), eroded_true_count=int(np.count_nonzero(eroded)))
        del p2
        f = np.array([[1., 0., 0.], [0., -1., shape[0]-1.], [0., 0., 1.]])
        native = f @ a @ f; record['native_matrix'] = native.tolist()
        science = work / 'science'; science.mkdir()
        ordered = ['panel1_L'] + ['panel2_' + b for b in 'LRGB']
        record['science_member_order'] = ordered
        donor_meta = {}; record['donors'] = {}; record['input_science_checks'] = {}
        for key in KEYS:
            job.check_cancel(); row = rows[key]
            with _reader(Path(row['path']), 'xisf', job) as (read, meta):
                if meta['shape'] != shape:
                    raise ValueError('Source SCI shape differs from common canvas')
                maximum = -math.inf; minimum = math.inf
                for y in range(0, shape[0], 128):
                    job.check_cancel(); block = np.asarray(read(y, min(y+128, shape[0]), 0, shape[1]))
                    if block.dtype.kind != 'f' or block.dtype.itemsize != 4 or not np.isfinite(block).all():
                        raise ValueError('Entire source must be finite native Float32')
                    minimum = min(minimum, float(block.min())); maximum = max(maximum, float(block.max()))
                if key in ordered and maximum > 10:
                    raise ValueError('Source exceeds the reviewed Siril Float32 reader range; no rescale applied')
                meta = dict(meta, array_rectangle=[0, 0, shape[1], shape[0]])
                donor_meta[key] = dict(meta, minimum=minimum, maximum=maximum)
                record['input_science_checks'][key] = dict(shape=shape, finite_count=pixels,
                    minimum=minimum, maximum=maximum, unit=meta['unit'], filter=meta['filter'])
                if key in ordered:
                    i = ordered.index(key) + 1
                    donor = science / ('shared_%05d.fit.fz' % i)
                    copy = _write_donor(read, meta, donor, job.check_cancel)
                    seal = _identity(donor, job.check_cancel)
                    tracked[str(donor.absolute())] = seal
                    record['donors'][key] = dict(path=str(donor), seal=seal, copy=copy, input_minimum=minimum, input_maximum=maximum)
        for band in 'LRGB':
            first, second = donor_meta['panel1_' + band], donor_meta['panel2_' + band]
            if first['unit'] != second['unit']:
                raise ValueError('Same-band documentary units differ')
            if first['filter'] and second['filter'] and first['filter'].casefold() != second['filter'].casefold():
                raise ValueError('Same-band known filter declarations differ')
        # All sources, including the P1 colors not converted above, remain bound.
        for before in tracked.values():
            if not _same_content(before, _identity(before['path'], job.check_cancel)):
                raise ValueError('Canonical input changed before native SCI apply')
        outputs = _native(job, science, 'shared', [np.eye(3)] + [native] * 4, 'lanczos4', record['native_science'])
        record['science_output_stats'] = {key: _science_stats(job, path, shape) for key, path in zip(ordered, outputs)}
        record['redundant_reference_bits'] = _reference_bits(job, science/'shared_00001.fit.fz', outputs[0], shape)
        domain = work / 'domain'; domain.mkdir()
        record['domain_donors'] = []
        for i, binary in enumerate((p1, eroded), 1):
            meta = dict(shape=shape, unit=None, filter=None, array_rectangle=[0, 0, shape[1], shape[0]])
            read = lambda y0,y1,x0,x1, b=binary: b[y0:y1, x0:x1].astype(np.float32)
            dest = domain / ('domain_%05d.fit.fz' % i)
            copy = _write_donor(read, meta, dest, job.check_cancel)
            seal = _identity(dest, job.check_cancel)
            tracked[str(dest.absolute())] = seal
            record['domain_donors'].append(dict(path=str(dest), copy=copy, seal=seal))
        domain_outputs = _native(job, domain, 'domain', [np.eye(3), native], 'nearest', record['native_domain'])
        record['reference_domain_output'] = _domain_output(job, domain_outputs[0], None, shape, expected_reference=p1)
        mask_path = work / 'panel2_shift_domain.fit'
        record['transformed_domain_output'] = _domain_output(job, domain_outputs[1], mask_path, shape)
        records = {key: dict(row) for key, row in rows.items()}
        for key, path in zip(ordered[1:], outputs[1:]):
            # Install final artifact seals below, once after all native work.
            records[key] = dict(path=str(path), sha256=None, kind='fits', image_hdu_index=1,
                mask_path=str(mask_path), mask_sha256=None,
                additional_interpolation_passes=1, geometry_acceptance='not_accepted')
        record['outputs'] = records
        record['extra_interpolation_scope'] = dict(panel1=0, panel2=1, fitted_L_translation_shared_all_four=True)
        result = records
    except BaseException as exc:
        failure = exc
        record.update(error_type=type(exc).__name__, error=str(exc))
    finally:
        record['source_after'] = []
        for before in tracked.values():
            try:
                after = _identity(before['path'], lambda: None)
                unchanged = _same_content(before, after)
                record['source_after'].append(dict(before=before, after=after, unchanged=unchanged))
                if not unchanged:
                    raise ValueError('Canonical source changed: ' + before['path'])
            except BaseException as exc:
                record.setdefault('audit_errors', []).append(str(exc))
                if failure is None:
                    failure = exc
        # Own namespace only; partial native outputs/logs are kept and sealed.
        record['artifacts'] = {}
        try:
            artifact_paths = sorted(work.rglob('*'))
        except BaseException as exc:
            artifact_paths = []
            record.setdefault('audit_errors', []).append(str(exc))
            if failure is None:
                failure = exc
        for path in artifact_paths:
            if path.is_file() and not path.is_symlink() and path.name not in ('receipt.json', 'receipt-write-failure.json'):
                try:
                    record['artifacts'][str(path.relative_to(work))] = _identity(path, lambda: None)
                except BaseException as exc:
                    record.setdefault('audit_errors', []).append(str(exc))
                    if failure is None:
                        failure = exc
        if result is not None:
            try:
                for key in ('panel2_' + band for band in 'LRGB'):
                    row = result[key]
                    row['sha256'] = record['artifacts'][str(Path(row['path']).relative_to(work))]['sha256']
                    row['mask_sha256'] = record['artifacts'][str(Path(row['mask_path']).relative_to(work))]['sha256']
            except BaseException as exc:
                record.setdefault('audit_errors', []).append('Required final output seal unavailable: '+str(exc))
                if failure is None:
                    failure = exc
        if failure is None:
            try:
                job.check_cancel()
            except BaseException as exc:
                failure = exc
        record.update(status='failed' if failure else 'completed_pending_independent_geometry',
            finished=utc_now(), wall_seconds=time.perf_counter()-started)
        if failure is not None:
            record.update(error_type=type(failure).__name__, error=str(failure))
            if getattr(failure, '__notes__', None):
                record['error_notes'] = list(failure.__notes__)
        try:
            atomic_json(work/'receipt.json', record, immutable=True)
        except BaseException as seal_error:
            record.update(status='failed', receipt_write_error=str(seal_error))
            try:
                atomic_json(work/'receipt-write-failure.json', record, immutable=True)
            except BaseException as secondary:
                seal_error.add_note('Secondary receipt retention failed: '+str(secondary))
            if failure is not None:
                failure.add_note('Receipt write failed: '+str(seal_error))
                raise failure from seal_error
            raise
    if failure is not None:
        raise failure
    receipt = _identity(work/'receipt.json', job.check_cancel)
    return dict(outputs=result, canvas_shape=shape, array_correction=a.tolist(),
                receipt=str(work/'receipt.json'), receipt_sha256=receipt['sha256'],
                qualifications=list(QUALIFICATIONS), geometry_acceptance='not_accepted')
