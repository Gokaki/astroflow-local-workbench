"""Read-only, bounded linked MTF display previews of published scientific files.

This is a sampled display policy, not a Siril processing command or a bit-exact
replica of its full-image/inverted STF implementation. No scientific file or
existing preview is modified. A reference means one identical numeric transform;
it does not assert registration or radiometric calibration.
"""
from pathlib import Path
import json
import hashlib
import math
import threading
import uuid

import numpy as np
from astropy.io import fits
from PIL import Image
from provenance import atomic_json, sha256_file, select_image_hdu
from image_representation import image_representation

_LOCK = threading.Lock()
_VERIFIED = {}
_MAX_SIDE = 1400


def _stamp(path):
    s = path.stat()
    return (s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_ino)


def _checked_stamp(path, before, expected=None, message='Display source identity changed'):
    """Qualify only ctime-only metadata changes with a known complete digest.

    ctime remains in cache identities. An equal-size/mtime pixel edit therefore
    never receives a cached verification. The fallback is deliberately narrow:
    inode, size and mtime must stay identical before and after a fresh full hash.
    """
    current = _stamp(path)
    if current == before:
        return current
    structural = lambda stamp: (stamp[0], stamp[1], stamp[3])
    if structural(current) != structural(before) or not expected:
        raise ValueError(message)
    actual = sha256_file(path)
    after = _stamp(path)
    if actual != expected or structural(after) != structural(current):
        raise ValueError(message)
    return after


def _verify(path, expected):
    before = _stamp(path)
    key = (str(path), expected, before)
    if key not in _VERIFIED:
        if sha256_file(path) != expected:
            raise ValueError('Published display source content changed')
        before = _checked_stamp(path, before, expected, 'Display source changed during identity verification')
        if len(_VERIFIED) >= 64:
            _VERIFIED.clear()
        _VERIFIED[(str(path), expected, before)] = True
    return before


def _resolve(run, state, relative):
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute() or '..' in Path(relative).parts:
        raise ValueError('Choose a published relative artifact path')
    path = (run / relative).resolve()
    if path.suffix.lower() not in {'.fit', '.fits', '.fts'} and not path.name.lower().endswith(('.fit.fz','.fits.fz','.fts.fz')):
        raise ValueError('Display source must be a published FITS')
    product = next((p for p in state.get('products', []) if p.get('relative') == relative
                    and p.get('validation_status') == 'technical_valid'), None)
    if not product or not product.get('sha256') or not product.get('stats'):
        raise ValueError('This artifact does not have published technical checks and identity')
    if not path.is_relative_to(run):
        # Siril's representative converted inputs can be symlinks to unchanged
        # originals. Reading that exact published source is legitimate only with
        # the run's immutable original-path + content audit, never an arbitrary
        # external path supplied by a request. Output confinement is unchanged.
        audit = run / 'source-content-before.json'
        if not audit.is_file() or audit.is_symlink() or audit.stat().st_size > 32 * 1024 * 1024:
            raise ValueError('External published input has no bounded original-source audit')
        records = json.loads(audit.read_text())
        bound = isinstance(records, list) and any(
            isinstance(r, dict) and isinstance(r.get('path'), str)
            and Path(r['path']).resolve() == path and r.get('sha256') == product['sha256']
            for r in records)
        if not bound:
            raise ValueError('External published input does not match the run original-source path and SHA audit')
    image_representation(path,product.get('image_hdu_index',0))
    return path, product


def _sample(path, product):
    before = _verify(path, product['sha256'])
    with fits.open(path, mode='readonly', memmap=True, do_not_scale_image_data=True) as hdus:
        image_hdu=product.get('image_hdu_index',0)
        image_representation(path,image_hdu)
        hdu = select_image_hdu(hdus,image_hdu)
        hdr = hdu.header
        shape = tuple(int(hdr['NAXIS' + str(i)]) for i in range(int(hdr.get('NAXIS', 0)), 0, -1))
        if len(shape) not in (2, 3) or (len(shape) == 3 and shape[0] not in (1, 3)) or min(shape) <= 0:
            raise ValueError('Display previews support mono or three-plane RGB FITS')
        if list(shape) != product['stats'].get('shape'):
            raise ValueError('Display source dimensions changed since publication')
        bitpix = int(hdr['BITPIX'])
        scale = float(hdr.get('BSCALE', 1))
        offset = float(hdr.get('BZERO', 0))
        if bitpix not in (8, 16, 32, -32, -64) or not math.isfinite(scale) or scale <= 0 or not math.isfinite(offset):
            raise ValueError('Unsupported or invalid FITS storage scale')
        if bitpix < 0 and (scale != 1.0 or offset != 0.0):
            raise ValueError('Scaled floating FITS needs an explicit display-domain conversion')
        height, width = shape[-2:]
        stride = max(1, math.ceil(max(height, width) / _MAX_SIDE))
        key = (slice(None, None, stride), slice(None, None, stride))
        if image_hdu==1:
            from engine import _preview_sample
            raw = _preview_sample(hdu,height,width,stride)
        else:
            raw = hdu.data[key] if len(shape) == 2 else hdu.data[(slice(None),) + key]
        data = np.array(raw, dtype=np.float64, copy=True)
        data *= scale
        data += offset
        if data.ndim == 2:
            data = data[None, :, :]
        # Float FITS has no mandated normalization. 1 is an explicit conventional
        # viewing-domain choice, not a claim about its physical calibration.
        high = 1.0 if bitpix < 0 else (255.0 if bitpix == 8 else (2.0 ** (bitpix - 1) - 1)) * scale + offset
        identity = {'bitpix': bitpix, 'bscale': scale, 'bzero': offset,
                    'bunit': str(hdr.get('BUNIT', '')).strip(), 'planes': data.shape[0],
                    'signal_linearity': product.get('signal_linearity', 'unknown')}
    before = _checked_stamp(path, before, product['sha256'], 'Display source changed during bounded sampling')
    if not np.isfinite(data).all() or not math.isfinite(high) or high <= 0:
        raise ValueError('Display sample contains invalid values or an unsupported numeric domain')
    return data, identity, {'stride': stride, 'source_shape': list(shape),
                            'sample_shape': list(data.shape), 'sample_count': int(data.size)}, high, before


def encoded_display_transform(icc_sha256, *, declared_encoding='sRGB'):
    """Describe direct encoded samples; this never authenticates source history."""
    if declared_encoding != 'sRGB' or not isinstance(icc_sha256, str) or len(icc_sha256) != 64 or any(c not in '0123456789abcdef' for c in icc_sha256):
        raise ValueError('Direct encoded display requires an identified declared sRGB profile')
    return {'policy': 'encoded_rgb_direct', 'display_only': True,
            'processing_family': 'rendered_rgb', 'declared_encoding': declared_encoding,
            'icc_sha256': icc_sha256, 'low': 0.0, 'high': 1.0,
            'linked_channels': True, 'channel_linking': 'encoded',
            'code_scale': {'source_bits': 16, 'divisor': 65535, 'representation': 'float32_normalized_code'},
            'formula': 'screen=round_to_nearest_even(255*clip(encoded_float,0,1))',
            'screen_quantization_bits': 8, 'extra_stretch': False,
            'gamma_conversion': False, 'icc_conversion': False,
            'scientific_signal_linearity': 'unknown'}


def apply_encoded_display(data, transform):
    """Map a bounded RGB encoded sample to RGB8 only for a screen proxy.

    HDR output outside [0,1] clips here only. No scientific array is modified;
    callers must separately publish sample clipping and profile/source identity.
    """
    if not isinstance(transform, dict):
        raise ValueError('Direct encoded display requires its explicit transform record')
    expected = encoded_display_transform(transform.get('icc_sha256'), declared_encoding=transform.get('declared_encoding'))
    for key in ('policy', 'display_only', 'processing_family', 'linked_channels', 'channel_linking',
                'low', 'high', 'code_scale', 'screen_quantization_bits', 'extra_stretch',
                'gamma_conversion', 'icc_conversion', 'scientific_signal_linearity', 'formula'):
        if transform.get(key) != expected[key]:
            raise ValueError('Direct encoded display does not permit an extra tone or color transform')
    sample = np.asarray(data)
    if sample.ndim != 3 or sample.shape[0] != 3 or min(sample.shape) <= 0 or not np.issubdtype(sample.dtype, np.floating) or not np.isfinite(sample).all():
        raise ValueError('Direct encoded display requires a finite three-plane RGB sample')
    return np.rint(np.clip(sample, 0.0, 1.0) * 255.0).astype(np.uint8)


def _rendered_encoding(run, product):
    encoding = product.get('rendered_encoding')
    required = {'declared_encoding', 'icc_sha256', 'icc_relative', 'xmp_sha256', 'xmp_relative', 'code_scale', 'scientific_signal_linearity'}
    if product.get('processing_family') != 'rendered_rgb' or not isinstance(encoding, dict) or not required.issubset(encoding):
        raise ValueError('Direct display requires canonical rendered RGB encoding evidence')
    transform = encoded_display_transform(encoding.get('icc_sha256'), declared_encoding=encoding.get('declared_encoding'))
    if encoding.get('code_scale') != transform['code_scale'] or encoding.get('scientific_signal_linearity') != 'unknown' or product.get('signal_linearity') != 'unknown':
        raise ValueError('Rendered encoding scale or unknown scientific state is inconsistent')
    paths = {}
    for kind, limit in (('icc', 4 * 1024 * 1024), ('xmp', 16 * 1024 * 1024)):
        relative, expected = encoding.get(kind + '_relative'), encoding.get(kind + '_sha256')
        if kind == 'xmp' and relative is None and expected is None:
            continue
        if not isinstance(relative, str) or not relative or Path(relative).is_absolute() or '..' in Path(relative).parts or not isinstance(expected, str) or len(expected) != 64 or any(c not in '0123456789abcdef' for c in expected):
            raise ValueError('Rendered ' + kind.upper() + ' sidecar identity is missing or invalid')
        path = run / relative
        if path.is_symlink() or not path.resolve().is_relative_to(run) or not path.is_file() or path.stat().st_size > limit:
            raise ValueError('Rendered encoding sidecar is not a bounded file inside this run')
        stamp = _verify(path, expected)
        paths[kind] = (path, stamp)
    return encoding, transform, paths


def _build_encoded_preview(run, state, relative, reference_relative, background):
    if background != .2:
        raise ValueError('Direct encoded display has no target-background stretch parameter')
    path, product = _resolve(run, state, relative)
    if not path.is_relative_to(run):
        raise ValueError('Direct encoded display requires its owned imported working copy inside this run')
    encoding, transform, sidecars = _rendered_encoding(run, product)
    data, storage, sample, high, stamp = _sample(path, product)
    if storage['bitpix'] != -32 or storage['planes'] != 3 or storage['bscale'] != 1 or storage['bzero'] != 0:
        raise ValueError('Rendered display requires its verified normalized-code float32 RGB working copy')
    reference_relative = reference_relative or relative
    refpath, reference = _resolve(run, state, reference_relative)
    if not refpath.is_relative_to(run):
        raise ValueError('Direct encoded comparison requires an owned working-copy reference')
    refencoding, _, refsides = _rendered_encoding(run, reference)
    identity_keys = ('declared_encoding', 'icc_sha256', 'code_scale', 'scientific_signal_linearity')
    if any(encoding.get(k) != refencoding.get(k) for k in identity_keys):
        raise ValueError('Direct encoded comparison requires the same declared encoding, profile and code scale')
    if relative == reference_relative:
        refstamp, refsample = stamp, sample
    else:
        refdata, refstorage, refsample, refhigh, refstamp = _sample(refpath, reference)
        if storage != refstorage or sample['source_shape'] != refsample['source_shape']:
            raise ValueError('Direct encoded comparison requires compatible RGB geometry and normalized-code storage')
    mapped = apply_encoded_display(data, transform)
    transform.update({'reference_relative': reference_relative, 'reference_sha256': reference['sha256'],
                      'reference_sampling': refsample,
                      'sampled_source_clipping': {'below_black_fraction': float(np.mean(data < 0)),
                                                  'above_white_fraction': float(np.mean(data > 1)),
                                                  'scope': 'bounded display sample only; scientific codes are unchanged'}})
    message = 'Rendered source, reference or encoding evidence changed before preview publication'
    _checked_stamp(path, stamp, product['sha256'], message)
    _checked_stamp(refpath, refstamp, reference['sha256'], message)
    for source_encoding, pinned in ((encoding, sidecars), (refencoding, refsides)):
        for kind, (sidepath, sidestamp) in pinned.items():
            _checked_stamp(sidepath, sidestamp, source_encoding[kind + '_sha256'], message)
    folder = run / 'display-previews'
    if not folder.resolve().is_relative_to(run):
        raise ValueError('Display destination resolves outside this run')
    folder.mkdir(exist_ok=True)
    stem = uuid.uuid4().hex
    dest = folder / (stem + '.png')
    # Embed the declared profile; no pixel color conversion is performed here.
    profile_bytes = sidecars['icc'][0].read_bytes()
    _checked_stamp(sidecars['icc'][0], sidecars['icc'][1], encoding['icc_sha256'], 'Rendered profile changed during display publication')
    if hashlib.sha256(profile_bytes).hexdigest() != encoding['icc_sha256']:
        raise ValueError('Rendered profile changed during display publication')
    with dest.open('xb') as stream:
        Image.fromarray(np.moveaxis(mapped, 0, -1)).save(stream, format='PNG', icc_profile=profile_bytes)
    result = {'job_id': state.get('id', run.name), 'relative': relative,
              'preview': str(dest.relative_to(run)), 'source_sha256': product['sha256'],
              'reference_relative': reference_relative, 'reference_sha256': reference['sha256'],
              'processing_family': 'rendered_rgb', 'rendered_encoding': encoding,
              'display_transform': transform, 'sampling': sample, 'storage': storage,
              'width': int(data.shape[2]), 'height': int(data.shape[1]),
              'comparison': 'fixed_encoding' if relative != reference_relative else 'own_encoding',
              'linking': 'encoded', 'warnings': [
                  'Direct encoded RGB display; no extra stretch, gamma inverse, white balance or pixel color conversion.',
                  'Original calibration and tone history are unverified; the embedded sRGB profile is a declaration.',
                  'This PNG is an 8-bit screen proxy. The float32 working copy and original 16-bit codes remain unchanged.',
                  'Values outside the normalized encoding range clip only in this sampled screen view.',
                  'Matching display codes do not establish physical color calibration or recover clipped detail.']}
    atomic_json(folder / (stem + '.json'), result, immutable=True)
    return result


def render_encoded_tiles(path, folder, encoding, *, run_root, source_sha256=None):
    """Publish five bounded, native-pixel RGB8 PNGs of a caller-audited copy.

    The caller owns the heavy permit and full source-pixel/SHA checks. This
    helper pins that file's stat identity around bounded reads and independently
    verifies the encoding sidecars. It never rewrites scientific pixels.
    """
    run = Path(run_root).resolve()
    source, destination = Path(path), Path(folder)
    if source.is_symlink() or not source.resolve().is_relative_to(run) or not source.is_file():
        raise ValueError('Encoded tiles require an owned working copy inside this run')
    if not destination.resolve().is_relative_to(run) or destination.resolve() == run or destination.exists() or destination.is_symlink():
        raise ValueError('Encoded tiles require a fresh folder inside this run')
    source, destination = source.resolve(), destination.absolute()
    _, transform, sidecars = _rendered_encoding(run, {
        'processing_family': 'rendered_rgb', 'signal_linearity': 'unknown',
        'rendered_encoding': encoding})
    profile_path, profile_stamp = sidecars['icc']
    profile = profile_path.read_bytes()
    _checked_stamp(profile_path, profile_stamp, encoding['icc_sha256'], 'Rendered profile changed before native-pixel display')
    if hashlib.sha256(profile).hexdigest() != encoding['icc_sha256']:
        raise ValueError('Rendered profile changed before native-pixel display')
    before = _stamp(source)
    result = []
    with _LOCK, fits.open(source, mode='readonly', memmap=True, do_not_scale_image_data=True) as hdus:
        header = hdus[0].header
        if (header.get('BITPIX') != -32 or header.get('NAXIS') != 3 or header.get('NAXIS3') != 3
                or header.get('BSCALE', 1) != 1 or header.get('BZERO', 0) != 0):
            raise ValueError('Encoded tiles require unscaled float32 three-plane RGB storage')
        width, height = int(header.get('NAXIS1', 0)), int(header.get('NAXIS2', 0))
        if width <= 0 or height <= 0:
            raise ValueError('Encoded tiles require positive image dimensions')
        tw, th = min(512, width), min(512, height)
        positions = [(0, 0), (width-tw, 0), (0, height-th),
                     (width-tw, height-th), ((width-tw)//2, (height-th)//2)]
        destination.mkdir(parents=True, exist_ok=False)
        for index, (x, y) in enumerate(positions, 1):
            sample = np.array(hdus[0].section[:, y:y+th, x:x+tw], dtype=np.float32, copy=True)
            mapped = apply_encoded_display(sample, transform)
            target = destination / f'region_{index:02d}.png'
            with target.open('xb') as stream:
                Image.fromarray(np.moveaxis(mapped, 0, -1)).save(stream, format='PNG', icc_profile=profile)
            result.append({'relative': str(target.relative_to(run)), 'x': x, 'y': y,
                           'width': tw, 'height': th,
                           'sampling': 'one source pixel per preview pixel',
                           'coordinate_system': 'FITS array [y,x]; no assumed north-up display',
                           'display_only': True, 'processing_family': 'rendered_rgb',
                           'display_transform': dict(transform),
                           'screen_clipping': {'below_black_count': int(np.count_nonzero(sample < 0)),
                                               'above_white_count': int(np.count_nonzero(sample > 1)),
                                               'scope': 'this display tile only; scientific codes unchanged'}})
    message = 'Rendered source or encoding evidence changed during native-pixel display'
    _checked_stamp(source, before, source_sha256, message)
    for kind, (sidepath, sidestamp) in sidecars.items():
        _checked_stamp(sidepath, sidestamp, encoding[kind + '_sha256'], message)
    return result


def _mtf(x, midtones):
    x = np.clip(x, 0.0, 1.0)
    return ((midtones - 1.0) * x) / ((2.0 * midtones - 1.0) * x - midtones)


def _derive(data, background, high):
    medians = np.median(data, axis=(1, 2))
    mads = np.median(np.abs(data - medians[:, None, None]), axis=(1, 2))
    median = float(np.mean(medians))
    sigma = float(np.mean(mads) * 1.4826)
    low = max(0.0, median - 2.8 * sigma)
    x = (median - low) / (high - low) if high > low else 0.0
    if sigma <= 0 or not 0.0 < x < 1.0:
        raise ValueError('The sampled median/MAD leaves no usable display range; inspect native pixels or choose another reference')
    # Solve MTF(m, x)=background analytically after shadow/highlight normalization.
    midtones = x * (1.0 - background) / (background + x * (1.0 - 2.0 * background))
    if not 0.0 < midtones < 1.0:
        raise ValueError('The display midtones solution is outside its valid range')
    return {'policy': 'linked_target_median_mtf', 'display_only': True, 'linked_channels': True,
            'low': low, 'high': high, 'midtones': midtones, 'target_background': background,
            'shadows_sigma': -2.8, 'sigma_estimator': '1.4826 × sampled channel MAD; arithmetic mean across channels',
            'channel_medians': medians.tolist(), 'channel_mads': mads.tolist(),
            'linked_median': median, 'linked_sigma': sigma,
            'percentile_clipping': None, 'highlights_policy': 'fixed normalized-float viewing white=1, or physical integer-storage maximum; not percentile autorange',
            'formula': 'x=clip((value-low)/(high-low),0,1); display=((m-1)*x)/((2*m-1)*x-m)',
            'implementation': 'bounded sampled linked MTF; exact normalized target-median solve; not native Siril execution'}


def _derive_independent(data, background, high):
    if data.shape[0] != 3:
        raise ValueError('Independent display requires three-plane RGB; choose Linked for a mono image')
    channels = []
    for index, channel in enumerate(('R', 'G', 'B')):
        derived = _derive(data[index:index + 1], background, high)
        channels.append({'channel': channel, 'low': derived['low'],
                         'high': derived['high'], 'midtones': derived['midtones'],
                         'median': derived['channel_medians'][0],
                         'mad': derived['channel_mads'][0],
                         'sigma': derived['linked_sigma']})
    return {'policy': 'independent_target_median_mtf', 'display_only': True,
            'linked_channels': False, 'channel_linking': 'independent',
            'target_background': background, 'channel_transforms': channels,
            'shadows_sigma': -2.8, 'sigma_estimator': '1.4826 × sampled MAD, separately per channel',
            'percentile_clipping': None,
            'highlights_policy': 'fixed viewing white per storage domain; not percentile autorange',
            'formula': 'per channel: x=clip((value-low)/(high-low),0,1); display=((m-1)*x)/((2*m-1)*x-m)',
            'implementation': 'explicit independent sampled MTF inspection; no white balance or color calibration'}


def build_display_preview(run, state, relative, background=.2, reference_relative=None, linking='linked'):
    if linking not in ('linked', 'independent', 'encoded'):
        raise ValueError('Choose display linking: linked, independent or encoded')
    if isinstance(background, bool):
        raise ValueError('Choose a numeric display background between 0.05 and 0.40')
    try:
        background = float(background)
    except (TypeError, ValueError):
        raise ValueError('Choose a numeric display background between 0.05 and 0.40') from None
    if not math.isfinite(background) or not .05 <= background <= .4:
        raise ValueError('Choose a numeric display background between 0.05 and 0.40')
    run = Path(run).resolve()
    with _LOCK:
        path, product = _resolve(run, state, relative)
        if product.get('processing_family') == 'rendered_rgb':
            if linking != 'encoded':
                raise ValueError('Rendered RGB requires direct encoded display; linked or independent stretching is unavailable for this family')
            return _build_encoded_preview(run, state, relative, reference_relative, background)
        if linking == 'encoded':
            raise ValueError('Scientific images cannot use an unverified encoded RGB display contract')
        data, storage, sample, high, stamp = _sample(path, product)
        reference_relative = reference_relative or relative
        refpath, reference = _resolve(run, state, reference_relative)
        if reference_relative == relative:
            refdata, refstorage, refsample, refhigh, refstamp = data, storage, sample, high, stamp
        else:
            refdata, refstorage, refsample, refhigh, refstamp = _sample(refpath, reference)
            # No inferred ADU→normalized conversion, color/mono projection, or
            # undocumented radiometric normalization is allowed in this route.
            if storage != refstorage:
                raise ValueError('Fixed comparison requires matching BITPIX, BSCALE/BZERO, units, plane count and signal state; raw ADU and normalized float cannot be compared without a proven conversion')
        if linking == 'independent':
            transform = _derive_independent(refdata, background, refhigh)
        else:
            transform = _derive(refdata, background, refhigh)
            transform['channel_linking'] = 'linked'
        transform.update({'reference_relative': reference_relative,
                          'reference_sha256': reference['sha256'], 'reference_sampling': refsample})
        if linking == 'independent':
            parameters = transform['channel_transforms']
            normalized = np.stack([(data[i] - t['low']) / (t['high'] - t['low'])
                                   for i, t in enumerate(parameters)])
            mapped = np.stack([_mtf(normalized[i], t['midtones'])
                               for i, t in enumerate(parameters)])
        else:
            normalized = (data - transform['low']) / (transform['high'] - transform['low'])
            mapped = _mtf(normalized, transform['midtones'])
        transform['sampled_source_clipping'] = {
            'below_or_at_black_fraction': float(np.mean(normalized <= 0)),
            'above_or_at_white_fraction': float(np.mean(normalized >= 1)),
            'scope': 'bounded source sample only; scientific pixels are unchanged'}
        transform['sampled_source_clipping']['per_channel'] = [
            {'channel': ('R', 'G', 'B')[i] if data.shape[0] == 3 else 'Mono',
             'below_or_at_black_fraction': float(np.mean(plane <= 0)),
             'above_or_at_white_fraction': float(np.mean(plane >= 1))}
            for i, plane in enumerate(normalized)]
        image = np.moveaxis(np.rint(mapped * 255).astype(np.uint8), 0, -1)
        if image.shape[-1] == 1:
            image = image[:, :, 0]
        _checked_stamp(path, stamp, product['sha256'], 'Display source changed before preview publication')
        _checked_stamp(refpath, refstamp, reference['sha256'], 'Display reference changed before preview publication')
        folder = run / 'display-previews'
        if not folder.resolve().is_relative_to(run):
            raise ValueError('Display destination resolves outside this run')
        folder.mkdir(exist_ok=True)
        stem = uuid.uuid4().hex
        dest = folder / (stem + '.jpg')
        # Exclusive creation preserves every earlier display and scientific file.
        with dest.open('xb') as stream:
            Image.fromarray(image).save(stream, format='JPEG', quality=92)
        result = {'job_id': state.get('id', run.name), 'relative': relative,
                  'preview': str(dest.relative_to(run)), 'source_sha256': product['sha256'],
                  'reference_relative': reference_relative, 'reference_sha256': reference['sha256'],
                  'display_transform': transform, 'sampling': sample, 'storage': storage,
                  'width': int(data.shape[2]), 'height': int(data.shape[1]),
                  'comparison': 'fixed_reference' if relative != reference_relative else 'own_basis',
                  'linking': linking,
                  'warnings': ['Screen-only sampled display; this does not change or validate scientific pixels.',
                               'The median is a robust image statistic, not a measured empty-sky background. Extended nebulosity can bias it.',
                               'Float white=1 is an explicit viewing-domain choice; floating FITS storage alone does not establish normalization.',
                               'Identical display coefficients do not prove spatial registration or equal photometric units when unit metadata is absent.',
                               'Negative shadows and bright values can clip on screen; fractions describe samples, not full-image QA.']}
        if linking == 'independent':
            result['warnings'].insert(0, 'Independent channel display changes displayed color relationships. It is not white balance, SPCC, background neutralization or scientific color approval; do not assess calibrated colors in this view.')
        atomic_json(folder / (stem + '.json'), result, immutable=True)
        return result
