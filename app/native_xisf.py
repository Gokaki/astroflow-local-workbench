"""Read-only array bridge for a narrow, caller-sealed native XISF profile.

No import-time file/dependency actions. Caller owns full-file expected-SHA,
source-before/after audits and memory/heavy-stage admission. Row orientation is
stored XISF order, NEVER guessed to match a particular FITS writer preference.
"""
from contextlib import contextmanager
from pathlib import Path
import hashlib
import importlib
import importlib.metadata
import importlib.util
import math
import re
import struct
import sys
import warnings
import xml.etree.ElementTree as ET

POLICY = 'native-xisf-readonly-f32-stored-order-v1'
BACKEND_VERSION = '1.0.1'
BACKEND_COMMIT = '0cc269b6c6ee2460f000fc89dc47835eecc7b030'
BACKEND_SOURCE_SHA256 = '245fac8fcd8ae84b5890bf8d3735dc4f53cb5b93e432dbf2444dc1b5f635c327'
MAX_XML_BYTES = 16 * 1024**2
MAX_METADATA_BYTES = 64 * 1024**2
MAX_SPATIAL_PIXELS = 250_000_000
MAX_RAW_BYTES = MAX_SPATIAL_PIXELS * 3 * 4
MAX_FILE_BYTES = MAX_RAW_BYTES + MAX_XML_BYTES + MAX_METADATA_BYTES + 16 * 1024**2
_NS = '{http://www.pixinsight.com/xisf}'
_UINT = re.compile(r'(0|[1-9][0-9]*)\Z')
_SHA = re.compile(r'[0-9a-f]{64}\Z')


class XISFProfileError(ValueError):
    pass


class XISFCancelled(InterruptedError):
    pass


def _cancel(event):
    if event is not None:
        if not callable(getattr(event, 'is_set', None)):
            raise TypeError('cancel_event must provide is_set()')
        if event.is_set():
            raise XISFCancelled('XISF read cancelled')


def _stamp(path):
    stat = path.stat()
    return {'resolved_path': str(path.resolve(strict=True)), 'device': stat.st_dev, 'inode': stat.st_ino,
            'bytes': stat.st_size, 'mtime_ns': stat.st_mtime_ns, 'observed_ctime_ns': stat.st_ctime_ns}


def _unchanged(a, b):
    return all(a[k] == b[k] for k in ('resolved_path', 'device', 'inode', 'bytes', 'mtime_ns'))


def _uint(token):
    if not isinstance(token, str) or len(token) > 20 or not _UINT.fullmatch(token):
        raise XISFProfileError('Bounded unsigned integer required in XISF profile')
    return int(token)


def _attachment(value, file_bytes, header_end):
    fields = value.split(':') if isinstance(value, str) else []
    if len(fields) != 3 or fields[0] != 'attachment':
        raise XISFProfileError('Only monolithic attached pixel data is supported')
    offset, size = map(_uint, fields[1:])
    if offset < header_end or size <= 0 or offset + size > file_bytes:
        raise XISFProfileError('Attachment lies outside its bound file or overlaps XML')
    return offset, size


def _profile(path, before, event):
    if not 16 <= before['bytes'] <= MAX_FILE_BYTES:
        raise XISFProfileError('Native XISF exceeds the supported file capacity')
    with path.open('rb') as stream:
        prefix = stream.read(16)
        if len(prefix) != 16 or prefix[:8] != b'XISF0100':
            raise XISFProfileError('XISF0100 signature required')
        length, reserved = struct.unpack('<II', prefix[8:])
        if reserved or not 0 < length <= MAX_XML_BYTES or 16 + length > before['bytes']:
            raise XISFProfileError('Invalid/reserved/oversized XISF XML header')
        raw = stream.read(length)
    _cancel(event)
    if len(raw) != length:
        raise XISFProfileError('Truncated XISF XML')
    text = raw.rstrip(b'\0').decode('utf-8', errors='strict')
    if '<!DOCTYPE' in text.upper() or '<!ENTITY' in text.upper():
        raise XISFProfileError('XML document/entity declarations are unsupported')
    declaration = re.match(r'\ufeff?\s*<\?xml\b[^?]*encoding\s*=\s*[\"\']([^\"\']+)', text, re.I)
    if declaration and declaration[1].casefold() != 'utf-8':
        raise XISFProfileError('XISF XML must declare UTF-8 when encoding is explicit')
    root = ET.fromstring(text)
    if root.tag != _NS + 'xisf' or root.get('version') != '1.0':
        raise XISFProfileError('Namespaced monolithic XISF1.0 required')
    images = root.findall(_NS + 'Image')
    if len(images) != 1:
        raise XISFProfileError('Exactly one primary image and no auxiliary images supported')
    image = images[0]
    geometry = image.get('geometry', '').split(':')
    if len(geometry) != 3:
        raise XISFProfileError('Two spatial dimensions plus channels required')
    w, h, channels = map(_uint, geometry)
    if min(w, h) < 1 or w * h > MAX_SPATIAL_PIXELS or channels not in (1, 3):
        raise XISFProfileError('Unsupported mono/RGB geometry or pixel capacity')
    if image.get('sampleFormat') != 'Float32' or image.get('colorSpace') != ('Gray' if channels == 1 else 'RGB'):
        raise XISFProfileError('Native mono/RGB Float32 image required')
    if image.get('pixelStorage', 'Planar') != 'Planar' or image.get('byteOrder', 'little') != 'little':
        raise XISFProfileError('Only planar little-endian native Float32 supported')
    offset, stored_size = _attachment(image.get('location'), before['bytes'], 16 + length)
    raw_size = w * h * channels * 4
    compression = image.get('compression', '').split(':')
    if len(compression) != 3 or compression[0] != 'zlib+sh' or _uint(compression[1]) != raw_size or compression[2] != '4':
        raise XISFProfileError('Only exact native zlib+sh Float32 shuffle4 profile supported')
    if stored_size > raw_size + 16 * 1024**2:
        raise XISFProfileError('Compressed pixel block exceeds supported capacity')
    if image.get('subblocks') not in (None, f'{stored_size},{raw_size}'):
        raise XISFProfileError('Multiple/unsupported compressed subblocks are not decoded')
    checksum = image.get('checksum', '').split(':')
    if len(checksum) != 2 or checksum[0] != 'sha256' or not _SHA.fullmatch(checksum[1]):
        raise XISFProfileError('Exact SHA256 pixel-block checksum required')
    bounds = image.get('bounds')
    if bounds is not None:
        parts = bounds.split(':')
        if len(parts) != 2 or not all(math.isfinite(float(v)) for v in parts) or float(parts[0]) >= float(parts[1]):
            raise XISFProfileError('Malformed documentary floating-point bounds')
    # The pinned backend also parses properties. Bound all declared secondary
    # attachments/decoded sizes before it may touch them; no external objects.
    count = 0; metadata_bytes = 0; pending = [(root, 0)]
    while pending:
        node, depth = pending.pop(); count += 1
        if count > 100_000 or depth > 64:
            raise XISFProfileError('XML node/depth capacity exceeded')
        pending.extend((child, depth + 1) for child in node)
        if node is image:
            continue
        if node.get('subblocks') is not None:
            raise XISFProfileError('Secondary compressed subblocks unsupported')
        loc = node.get('location')
        stored = 0
        if loc:
            if loc.startswith('attachment:'):
                _, stored = _attachment(loc, before['bytes'], 16 + length)
            elif not (loc.startswith('inline:') or loc == 'embedded'):
                raise XISFProfileError('External/unsupported metadata block location')
        comp = node.get('compression')
        declared = stored
        if comp:
            fields = comp.split(':')
            if len(fields) not in (2, 3) or fields[0] not in ('zlib', 'zlib+sh'):
                raise XISFProfileError('Unsupported secondary metadata compression')
            declared = max(declared, _uint(fields[1]))
            if len(fields) == 3 and not 1 <= _uint(fields[2]) <= 16:
                raise XISFProfileError('Unsupported metadata shuffle width')
        metadata_bytes += declared
        if metadata_bytes > MAX_METADATA_BYTES:
            raise XISFProfileError('Declared metadata payload capacity exceeded')
    keyword_rows = [{'name': n.get('name'), 'value': n.get('value'), 'comment': n.get('comment')}
                    for n in image.findall(_NS + 'FITSKeyword')]
    units = [r['value'] for r in keyword_rows if r['name'] == 'BUNIT']
    return {'policy': POLICY, 'geometry_whc': [w, h, channels], 'shape': [h, w] if channels == 1 else [channels, h, w],
            'spatial_shape': [h, w], 'channels': channels, 'channel_layout': 'mono' if channels == 1 else 'RGB',
            'sample_format': 'Float32', 'pixel_storage': 'Planar', 'byte_order': 'little',
            'attachment': {'offset': offset, 'stored_bytes': stored_size, 'decoded_bytes': raw_size,
                           'compression': image.get('compression'), 'checksum': image.get('checksum'),
                           'subblocks': image.get('subblocks')},
            'xml_bytes': length, 'header_identity_sha256': hashlib.sha256(prefix + raw).hexdigest(),
            'declared_metadata_payload_bytes': metadata_bytes, 'fits_keywords': keyword_rows,
            'unit_declarations': units, 'image_bounds_documentary_only': bounds,
            'orientation': {'stored_row_order': 'serialized XISF row0 to row(height-1)',
                            'native_view_mapping': 'unverified_by_format_control',
                            'canonical_fits_mapping': 'unverified', 'canonical_orientation_verified': False,
                            'pixel_flip_applied': False},
            'qualifications': ['Array is in stored XISF row order; canonical FITS orientation awaits the owned signed asymmetric format control.',
                               'FITSKeyword units/bounds/history are documentary; no scientific-state/calibration/WCS inference or metadata round-trip certification.',
                               'Complete image inflation is used; read_region is a view after decode, not compressed-row streaming.',
                               'Caller must bind the complete expected source SHA and audit before/after; local stat checks are not snapshot isolation.',
                               'Strict owned native output only: declared/encoded caps are not hard inflater limits against malicious streams; untrusted uploads are outside this interface.']}


def _backend():
    spec = importlib.util.find_spec('xisf')
    if spec is None or not spec.origin or not spec.origin.endswith('.py'):
        raise RuntimeError('Pinned xisf1.0.1 Python source/dependencies must be provisioned by the caller; no installation is performed')
    origin = Path(spec.origin).resolve(strict=True)
    digest = hashlib.sha256(origin.read_bytes()).hexdigest()
    try:
        version = importlib.metadata.version('xisf')
    except importlib.metadata.PackageNotFoundError as exc:
        raise RuntimeError('Pinned xisf distribution metadata is unavailable') from exc
    if digest != BACKEND_SOURCE_SHA256 or version != BACKEND_VERSION:
        raise RuntimeError('xisf backend source/version differs from the reviewed pin')
    module = importlib.import_module('xisf')
    if Path(module.__file__).resolve(strict=True) != origin or getattr(module, '__version__', None) != BACKEND_VERSION:
        raise RuntimeError('Loaded xisf backend differs from the validated source/version')
    return module, {'version': version, 'commit': BACKEND_COMMIT, 'source_sha256': digest, 'source_path': str(origin)}


class ReadOnlyXISFImage:
    def __init__(self, array, metadata):
        self._array = array
        self.metadata = metadata

    @property
    def array(self):
        if self._array is None:
            raise RuntimeError('XISF context is closed')
        return self._array

    def read_region(self, y0, y1, x0, x1, channel=None):
        h, w = self.metadata['spatial_shape']
        if any(type(v) is not int for v in (y0, y1, x0, x1)) or not (0 <= y0 < y1 <= h and 0 <= x0 < x1 <= w):
            raise ValueError('Region must be an in-bounds nonempty integer array rectangle')
        channels = self.metadata['channels']
        if channel is not None and (type(channel) is not int or not 0 <= channel < channels):
            raise ValueError('Invalid channel index')
        a = self.array
        if channels == 1:
            return a[y0:y1, x0:x1]
        return a[:, y0:y1, x0:x1] if channel is None else a[channel, y0:y1, x0:x1]

    def close(self):
        # Escaped user-held views retain their own Python reference; no memory
        # reclamation promise is made for arrays retained beyond this context.
        self._array = None


@contextmanager
def open_xisf_image(path, cancel_event=None):
    """Decode one caller-sealed owned native output, without flip/rescale/copy.

    Caller owns full-file hash authority and memory admission. No writer or
    package installation is exposed. Cancellation is cooperative before/after
    library inflation and during finite/range checks, not inside zlib itself.
    """
    _cancel(cancel_event)
    source = Path(path).absolute(); before = _stamp(source)
    metadata = _profile(source, before, cancel_event)
    backend, backend_info = _backend()
    _cancel(cancel_event)
    import numpy as np
    if sys.byteorder != 'little':
        raise XISFProfileError('This first native profile is validated only on a little-endian host')
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        decoder = backend.XISF(str(source), verify_checksums=True)
        native = decoder.read_image(0, data_format='channels_first')
    _cancel(cancel_event)
    expected = (metadata['channels'], *metadata['spatial_shape'])
    if (not isinstance(native, np.ndarray) or native.shape != expected or native.dtype != np.dtype('<f4')
            or not native.flags.c_contiguous):
        raise XISFProfileError('Decoded native array shape/dtype/layout differs from admitted profile')
    array = native[0] if metadata['channels'] == 1 else native
    array.setflags(write=False)
    limits = []
    for channel in range(metadata['channels']):
        plane = array if metadata['channels'] == 1 else array[channel]
        low, high = math.inf, -math.inf
        for y in range(0, plane.shape[0], 128):
            _cancel(cancel_event); block = plane[y:y + 128]
            if not np.isfinite(block).all():
                raise XISFProfileError('Native XISF contains nonfinite scientific samples')
            low = min(low, float(block.min())); high = max(high, float(block.max()))
        limits.append({'channel_index': channel, 'minimum': low, 'maximum': high, 'finite_count': int(plane.size)})
    after = _stamp(source)
    if not _unchanged(before, after):
        raise XISFProfileError('Source identity changed during decode')
    _cancel(cancel_event)
    metadata.update(backend=backend_info, source_stat_before=before, source_stat_after_decode=after,
                    finite_range_by_channel=limits, warnings=[str(w.message) for w in caught][:256],
                    source_full_sha256_authority='caller_expected_hash_required',
                    memory_policy='Whole compressed/decoded buffers, then F32 views; no full F64 cast or disk decode cache')
    image = ReadOnlyXISFImage(array, metadata)
    first_error = None
    try:
        yield image
    except BaseException as exc:
        first_error = exc
        raise
    finally:
        image.close()
        try:
            final = _stamp(source); metadata['source_stat_after_context'] = final
            if not _unchanged(before, final):
                raise XISFProfileError('Source identity changed while array was in use')
        except BaseException as exc:
            if first_error is not None:
                first_error.add_note('Source closeout also failed: ' + str(exc))
            else:
                raise
