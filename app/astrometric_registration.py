"""Already-local SIP sequence + one native remap, with original-safe receipts.

No standalone native runner: the owning Job supplies its audited runner. Native
execution and independent geometric acceptance are separate requirements.
"""
from pathlib import Path
import math
import re
import shlex
import shutil

import numpy as np
from astropy import units as u
from astropy.coordinates import Angle
from astropy.io import fits
from astropy.wcs import WCS

from catalog import image_header
from provenance import atomic_json, image_statistics, sha256_file, utc_now
from resources import heavy_stage, require_disk

POLICY = 'siril-sip-sequence-v1'
INTERPOLATIONS = {'nearest', 'cubic', 'lanczos4', 'linear', 'area'}


def _number(value, name, low, high, *, include_low=True):
    if isinstance(value, bool):
        raise ValueError(name+' must be a finite number')
    try:
        value = float(value)
    except (ValueError, TypeError) as exc:
        raise ValueError(name+' is missing or invalid') from exc
    if not math.isfinite(value) or value > high or (value < low if include_low else value <= low):
        raise ValueError(name+' is outside its valid range')
    return value


def _angle(value, *, ra=False, objct=False, degree_evidence=False):
    if isinstance(value, bool) or value is None:
        raise ValueError('Invalid current image sky coordinate')
    text = str(value).strip()
    sexagesimal = bool(re.search(r'[:hmsd°′″]|\d\s+\d', text))
    if ra and not sexagesimal:
        number = _number(value, 'RA', 0, 360)
        if objct or (number <= 24 and not degree_evidence):
            raise ValueError('Ambiguous numeric RA units; explicit degree evidence or sexagesimal OBJCTRA is required')
    try:
        # OBJCTRA is hours in Siril; bare numeric OBJCTRA is blocked above.
        unit = u.hourangle if ra and (objct or sexagesimal) else u.deg
        result = float(Angle(text, unit=unit).degree)
    except (ValueError, TypeError) as exc:
        raise ValueError('Invalid current image sky coordinate') from exc
    return _number(result, 'RA' if ra else 'Dec', 0 if ra else -90, 360 if ra else 90)


def source_solve_hints(path):
    """Bounded current-header evidence; never preferences or prior SPCC hints.

    Coordinate priority follows Siril get_eqs_from_header: complete OBJCT pair,
    complete celestial WCS, then complete decimal RA/DEC. Missing values fail.
    """
    path = Path(path)
    h = image_header(path)
    width = _number(h.get('NAXIS1'), 'width', 1, 1000000)
    height = _number(h.get('NAXIS2'), 'height', 1, 1000000)
    if int(width) != width or int(height) != height:
        raise ValueError('Integer image dimensions are required')
    planes = h.get('NAXIS3', 1)
    if isinstance(planes, bool) or planes != 1:
        raise ValueError('Astrometric SIP initially requires monochrome channels')
    bayer = str(h.get('BAYERPAT', '')).strip().upper()
    if bayer and bayer not in {'NONE', 'INVALID'}:
        raise ValueError('Astrometric SIP does not accept CFA inputs')
    if all(h.get(k) not in ('', None) for k in ('OBJCTRA', 'OBJCTDEC')):
        rakey, deckey = 'OBJCTRA', 'OBJCTDEC'
        ra = _angle(h[rakey], ra=True, objct=True)
        dec = _angle(h[deckey])
    elif all(h.get(k) not in ('', None) for k in ('CTYPE1', 'CTYPE2', 'CRVAL1', 'CRVAL2')) and str(h['CTYPE1']).startswith('RA') and str(h['CTYPE2']).startswith('DEC'):
        rakey, deckey = 'CRVAL1', 'CRVAL2'
        if any(isinstance(h[k], bool) for k in (rakey, deckey)):
            raise ValueError('Invalid celestial WCS coordinate type')
        if not all(k in h for k in ('CRPIX1', 'CRPIX2')) or not (
            all(k in h for k in ('CD1_1', 'CD1_2', 'CD2_1', 'CD2_2')) or all(k in h for k in ('CDELT1', 'CDELT2'))):
            raise ValueError('Complete current celestial WCS is required for CRVAL hints')
        try:
            ra = (float(h[rakey])*u.Unit(h.get('CUNIT1') or 'deg')).to_value(u.deg)
            dec = (float(h[deckey])*u.Unit(h.get('CUNIT2') or 'deg')).to_value(u.deg)
        except (ValueError, TypeError, u.UnitConversionError) as exc:
            raise ValueError('Invalid celestial WCS coordinate units') from exc
        ra = _number(ra, 'RA', 0, 360)
        dec = _number(dec, 'Dec', -90, 90)
        if ra == 0 and dec == 0:
            raise ValueError('Siril sequence cannot use a zero/zero CRVAL-only center; explicit current RA/DEC is required')
    else:
        rakey = next((k for k in ('RA', 'RA_D') if h.get(k) not in ('', None)), 'RA')
        deckey = next((k for k in ('DEC', 'DEC_D') if h.get(k) not in ('', None)), 'DEC')
        comments = h.get('_AF_FITS_COMMENTS', {})
        degree_evidence = bool(re.search(r'\bdeg(?:ree)?s?\b|°', str(comments.get(rakey, '')), re.I))
        degree_evidence = degree_evidence or str(h.get('SWCREATE', '')).startswith('N.I.N.A.')
        ra = _angle(h.get(rakey), ra=True, degree_evidence=degree_evidence)
        dec = _angle(h.get(deckey))
    focal = _number(h.get('FOCALLEN'), 'current header focal length', 0, 1000000, include_low=False)
    xkey = next((k for k in ('XPIXSZ', 'XPIXELSZ', 'PIXSIZE1', 'PIXSIZEX', 'XPIXSIZE') if h.get(k) not in ('', None)), 'XPIXSZ')
    ykey = next((k for k in ('YPIXSZ', 'YPIXELSZ', 'PIXSIZE2', 'PIXSIZEY', 'YPIXSIZE') if h.get(k) not in ('', None)), None)
    pixelx = _number(h.get(xkey), 'current header pixel size', 0, 10000, include_low=False)
    pixely = _number(h[ykey], 'current header Y pixel size', 0, 10000, include_low=False) if ykey else pixelx
    return {'path': str(path), 'spatial_shape': [int(height), int(width)],
            'ra_deg': ra % 360, 'dec_deg': dec, 'focal_mm': focal,
            'pixel_um': max(pixelx, pixely), 'pixel_x_um': pixelx, 'pixel_y_um': pixely,
            'header_keywords': {'ra': rakey, 'dec': deckey, 'focal': 'FOCALLEN', 'pixel_x': xkey, 'pixel_y': ykey},
            'angle_unit_policy': 'OBJCTRA sexagesimal hours; celestial CRVAL uses CUNIT (standard degrees if absent); decimal RA needs degree evidence when <=24',
            'hints_origin': 'current_primary_image_header',
            'interpretation': 'Solver hints, not authenticated telescope identity or astrometric accuracy'}


def validate_sources(channels):
    if not isinstance(channels, dict) or len(channels) < 2:
        raise ValueError('Astrometric SIP requires at least two monochrome channels')
    return {name: source_solve_hints(path) for name, path in channels.items()}


def _quote(value):
    text = str(value)
    if any(c in text for c in '\"\n\r\x00'):
        raise ValueError('Unsupported script path character')
    return '"'+text+'"'


def _identity(path):
    path = Path(path)
    stat = path.stat()
    return {'resolved': str(path.resolve()), 'device': stat.st_dev, 'inode': stat.st_ino,
            'bytes': stat.st_size, 'mtime_ns': stat.st_mtime_ns, 'sha256': sha256_file(path)}


def _copy_new(source, destination):
    # The destination is in a fresh private directory; no overwrite or unlink.
    with Path(source).open('rb') as incoming, Path(destination).open('xb') as outgoing:
        shutil.copyfileobj(incoming, outgoing, 4*1024*1024)


def _sequence(path, count, *, registration=False):
    lines = [shlex.split(line) for line in Path(path).read_text().splitlines() if line and not line.startswith('#')]
    summaries = [line for line in lines if line[0] == 'S']
    if len(summaries) != 1:
        raise ValueError('Native sequence summary is missing or ambiguous')
    s = summaries[0]
    if len(s) < 8 or s[1] != 'colors_' or list(map(int, s[2:7])) != [1, count, count, 5, 0]:
        raise ValueError('Native sequence count / selection / reference mapping changed')
    images = [line for line in lines if line[0] == 'I']
    if [list(map(int, line[1:3])) for line in images] != [[i, 1] for i in range(1, count+1)]:
        raise ValueError('Not every expected channel is selected in the native sequence')
    if registration and len([line for line in lines if line[0] == 'R0']) != count:
        raise ValueError('Missing per-channel native registration data')
    return {'image_count': count, 'selected_count': count, 'reference_sequence_index': 1,
            'reference_internal_index': 0, 'sha256': sha256_file(path)}


def _wcs_record(path, *, sip_order=None):
    h = fits.getheader(path)
    if int(h.get('NAXIS', 0)) != 2 or int(h.get('BITPIX', 0)) != -32:
        raise ValueError('Native channel must be a two-dimensional F32 image')
    w = WCS(h, naxis=2)
    if not w.has_celestial or list(w.wcs.ctype)[:2] not in (['RA---TAN', 'DEC--TAN'], ['RA---TAN-SIP', 'DEC--TAN-SIP']):
        raise ValueError('Native channel lacks a TAN celestial solution')
    matrix = np.asarray(w.pixel_scale_matrix, dtype=float)
    if not np.isfinite(matrix).all() or abs(float(np.linalg.det(matrix))) <= 1e-20:
        raise ValueError('Native WCS is singular or nonfinite')
    if sip_order is not None:
        if w.sip is None or int(h.get('A_ORDER', 0)) != sip_order or int(h.get('B_ORDER', 0)) != sip_order:
            raise ValueError('Every channel needs the requested native SIP solution')
        for coefficients in (w.sip.a, w.sip.b, w.sip.ap, w.sip.bp):
            if coefficients is not None and not np.isfinite(coefficients).all():
                raise ValueError('Native SIP contains nonfinite coefficients')
    elif w.sip is not None:
        raise ValueError('Registered output still contains unremoved SIP distortion')
    height, width = int(h['NAXIS2']), int(h['NAXIS1'])
    points = np.array([[0, 0], [width-1, 0], [0, height-1], [width-1, height-1], [(width-1)/2, (height-1)/2]])
    world = np.asarray(w.all_pix2world(points, 0))
    if not np.isfinite(world).all():
        raise ValueError('Native WCS does not map the full canvas finitely')
    keys = ('CTYPE1', 'CTYPE2', 'CUNIT1', 'CUNIT2', 'CRVAL1', 'CRVAL2', 'CRPIX1', 'CRPIX2', 'CDELT1', 'CDELT2', 'PC1_1', 'PC1_2', 'PC2_1', 'PC2_2', 'CD1_1', 'CD1_2', 'CD2_1', 'CD2_2', 'RADESYS', 'EQUINOX', 'PLTSOLVD')
    metadata = {key: h[key] for key in h if key in keys or re.fullmatch(r'(A|B|AP|BP)_(ORDER|\d+_\d+)', key)}
    return {'spatial_shape': [height, width], 'header': metadata,
            'world_sample_pixels_origin0': points.tolist(), 'world_sample_deg': world.tolist(),
            'pixel_scale_matrix': matrix.tolist(), 'sip_order': sip_order}


def _same_pixels(first, second, check_cancel):
    with fits.open(first, memmap=False) as a, fits.open(second, memmap=False) as b:
        if a[0].shape != b[0].shape:
            raise ValueError('Header-only solve changed scientific image shape')
        count = 0
        for row in range(0, a[0].shape[-2], 128):
            check_cancel()
            aa = a[0].section[row:row+128, :]
            bb = b[0].section[row:row+128, :]
            if not np.isfinite(aa).all() or not np.isfinite(bb).all() or not np.array_equal(aa, bb):
                raise ValueError('Header-only solve altered scientific pixels')
            count += aa.size
    return {'coverage': 'full row-streamed comparison', 'sample_count': count, 'max_abs_difference': 0.0}


def align_channels(job, channels, refname):
    """Return all native-aligned channels, including undistorted reference.

    The caller MUST subsequently crop/independently verify geometry. This helper
    never publishes scientific products or claims those downstream checks passed.
    """
    if refname not in channels:
        raise ValueError('Requested SIP reference is absent')
    config, options = job.config, job.options
    if config.get('registration_backend', 'siril') != 'siril' or config.get('workflow') == 'finishing' or config.get('pair_inputs') or config.get('mode') == 'OSC' or options.get('target_roi'):
        raise ValueError('SIP route requires Siril mono channels without pair/finishing/protected ROI')
    order = options.get('sip_order', 3)
    if isinstance(order, bool) or not isinstance(order, int) or not 2 <= order <= 5:
        raise ValueError('sip_order must be an integer from 2 to 5')
    timeout = _number(options.get('solve_timeout_seconds', 900), 'solve timeout', 1, 7200)
    interpolation = options.get('interpolation', 'lanczos4')
    if interpolation not in INTERPOLATIONS:
        raise ValueError('SIP requires a supported interpolating kernel')
    local_sequence=options.get('local_registration_sequence')
    if not local_sequence or not Path(local_sequence).is_file():
        raise ValueError('Supply local_registration_sequence for the already-calibrated local SIP images; no solving is performed')
    _sequence(local_sequence,len(channels),registration=True)
    for source in channels.values():_wcs_record(source,sip_order=order)
    stage = Path(job.dir)/'astrometric_alignment' 
    stage.mkdir(exist_ok=False)
    receipt = {'policy': POLICY, 'started': utc_now(), 'status': 'preparing', 'reference': refname,
               'sip_order': order, 'interpolation': interpolation, 'solve_timeout_seconds': timeout,
               'catalog_policy': 'already-local calibrated WCS and registration sequence only',
               'sources': {}, 'native_calls': [], 'limitations': [
                   'Independent stellar geometry, common crop and DBE guards remain the caller responsibility.',
                   'Output is the reference linearized canvas, not original distorted photosite coordinates.',
                   'Interpolation changes noise covariance; no flux conservation claim.',
                   'Inputs must already contain the requested SIP WCS and matching local registration records.']}
    result = None
    error = None
    with heavy_stage(cancel_event=getattr(job, 'cancel_event', None), label='SIP astrometric registration'):
        try:
            hints = {name:_wcs_record(path,sip_order=order) for name,path in channels.items()}
            names = [refname]+sorted(name for name in channels if name != refname)
            receipt['order'] = names
            receipt['local_wcs_inputs'] = hints
            require_disk(sum(Path(p).stat().st_size for p in channels.values())*4, path=stage)
            inputs, generated, working = (stage/name for name in ('input_copies', 'generated_sequence', 'working_sequence'))
            for directory in (inputs, generated, working):
                directory.mkdir(exist_ok=False)
            for index, name in enumerate(names, 1):
                job.check_cancel()
                source = Path(channels[name])
                with fits.open(source, memmap=False) as hdus:
                    if int(hdus[0].header.get('BITPIX', 0)) != -32 or len(hdus[0].shape) != 2:
                        raise ValueError('SIP execution requires converted two-dimensional F32 FITS')
                before = _identity(source)
                receipt['sources'][name] = {'path': str(source), 'before': before, 'sequence_index': index}
                copy = inputs/f'input_{index:05d}.fit'
                _copy_new(source, copy)
                if sha256_file(copy) != before['sha256']:
                    raise ValueError('Source copy failed its SHA binding')
            for index,name in enumerate(names,1):
                destination=working/f'colors_{index:05d}.fit'
                _copy_new(inputs/f'input_{index:05d}.fit',destination)
                receipt['sources'][name]['working_before_solve_sha256']=sha256_file(destination)
            _copy_new(local_sequence,working/'colors_.seq')
            receipt['local_registration_sequence']={'path':str(Path(local_sequence).resolve()),'sha256':sha256_file(local_sequence)}
            receipt['solved_sequence'] = _sequence(working/'colors_.seq', len(names), registration=True)
            receipt['solved'] = {}
            for index, name in enumerate(names, 1):
                path = working/f'colors_{index:05d}.fit'
                if path.is_symlink():
                    raise ValueError('Solved sequence unexpectedly contains a symlink')
                receipt['solved'][name] = {'path': str(path), 'sha256': sha256_file(path),
                    'wcs': _wcs_record(path, sip_order=order),
                    'scientific_pixel_preservation': _same_pixels(inputs/f'input_{index:05d}.fit', path, job.check_cancel)}
            commands = ['cd '+_quote(working), 'setref colors 1',
                        'seqapplyreg colors -framing=current -interp='+interpolation, 'close']
            receipt['native_calls'].append({'stage': 'apply', 'commands': commands})
            apply_cwd = Path(job.siril('sip_apply', commands, cwd=stage/'apply_command', timeout=timeout))
            if 'undistortion will be applied' not in (apply_cwd/'siril.log').read_text(errors='replace'):
                raise ValueError('Native remap did not confirm distortion correction')
            outputs = {}
            reference_world = None
            receipt['outputs'] = {}
            for index, name in enumerate(names, 1):
                job.check_cancel()
                path = working/f'r_colors_{index:05d}.fit'
                if path.is_symlink() or not path.is_file():
                    raise ValueError('A required native remapped channel is missing or aliased')
                wcs = _wcs_record(path)
                if wcs['spatial_shape'] != hints[refname]['spatial_shape']:
                    raise ValueError('Native output differs from reference canvas dimensions')
                world = np.asarray(wcs['world_sample_deg'])
                if reference_world is None:
                    reference_world = world
                else:
                    dra = (world[:, 0]-reference_world[:, 0]+180)%360-180
                    error_deg = np.hypot(dra*np.cos(np.deg2rad(reference_world[:, 1])), world[:, 1]-reference_world[:, 1])
                    if float(np.max(error_deg)) > 1e-8:
                        raise ValueError('Remapped channels do not share one celestial grid')
                receipt['outputs'][name] = {'path': str(path), 'sha256': sha256_file(path),
                    'statistics': image_statistics(path), 'wcs': wcs}
                outputs[name] = path
            receipt.update(status='native_alignment_validated_pending_independent_geometry',
                           coordinate_domain='reference_linearized_canvas', interpolation_passes=1)
            result = outputs
        except Exception as exc:
            error = exc
            receipt.update(status='failed', error=str(exc), error_type=type(exc).__name__)
        finally:
            for name, record in receipt['sources'].items():
                try:
                    after = _identity(record['path'])
                    record['after'] = after
                    record['unchanged'] = after == record['before']
                    if not record['unchanged']:
                        raise ValueError('SIP source changed during native execution: '+name)
                except Exception as exc:
                    record['preservation_error'] = str(exc)
                    error = exc
                    receipt.update(status='failed', error=str(exc), error_type=type(exc).__name__)
            receipt['finished'] = utc_now()
            atomic_json(stage/'receipt.json', receipt, immutable=True)
    if error is not None:
        raise error
    return result
