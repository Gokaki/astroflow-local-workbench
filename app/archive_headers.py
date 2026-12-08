"""Read-only, bounded exact ZIP-member XISF primary XML observations.

This module never extracts, decodes an image array, classifies scientific state,
hashes an entire source, or verifies the entire member payload/CRC. ZIP buffering
may read additional encoded bytes. Elapsed checks are cooperative, not a hard
deadline; an untrusted-I/O caller may add its own bounded worker timeout.
"""
from pathlib import Path, PurePosixPath
from collections import Counter
import base64
import hashlib
import io
import math
import os
import re
import stat
import struct
import time
import xml.etree.ElementTree as ET
import zipfile


CAPS = {'max_central_bytes': 16*1024*1024, 'max_entries': 10000,
        'max_selected': 64, 'max_xml_bytes': 16*1024*1024,
        'max_total_xml_bytes': 64*1024*1024,
        'max_container_read_bytes': 160*1024*1024,
        'max_xml_nodes': 200000, 'max_xml_depth': 64,
        'max_elapsed_seconds': 10.0}
IDENTITY_FIELDS = ('dev', 'inode', 'bytes', 'mtime_ns', 'ctime_ns')


class InspectionError(ValueError):
    pass


def _identity(value):
    return {'dev': value.st_dev, 'inode': value.st_ino, 'bytes': value.st_size,
            'mtime_ns': value.st_mtime_ns, 'ctime_ns': value.st_ctime_ns}


def _limits(overrides):
    result = dict(CAPS)
    if overrides is None:
        return result
    if not isinstance(overrides, dict) or set(overrides)-set(CAPS):
        raise InspectionError('Unsupported inspection limit fields')
    for key, value in overrides.items():
        valid = (type(value) in (int, float) and math.isfinite(value)) if key == 'max_elapsed_seconds' else type(value) is int
        if not valid or value <= 0 or value > CAPS[key]:
            raise InspectionError('Invalid or increased inspection limit: '+key)
        result[key] = value
    return result


def _safe_member(name):
    return (isinstance(name, str) and bool(name) and not name.endswith('/')
            and not name.startswith('/') and '\\' not in name and ':' not in name
            and not any(ord(c) < 32 or ord(c) == 127 for c in name)
            and all(part not in ('', '.', '..') for part in name.split('/')))


def _expected_identity(expected):
    if expected is None:
        return None
    if (not isinstance(expected, dict)
            or not set(IDENTITY_FIELDS[:4]).issubset(expected)
            or set(expected)-set(IDENTITY_FIELDS)
            or any(type(v) is not int or v < 0 for v in expected.values())):
        raise InspectionError('Expected archive identity needs exact integer dev/inode/bytes/mtime_ns and optional ctime_ns')
    return dict(expected)


class _Reader:
    """Bound every encoded-container read, including ZipFile internals."""
    def __init__(self, stream, size, limits, deadline):
        self.stream, self.size, self.limits, self.deadline = stream, size, limits, deadline
        self.bytes_read = 0

    def check(self):
        if time.monotonic() > self.deadline:
            raise InspectionError('Cooperative elapsed inspection limit exceeded')

    def read(self, size=-1):
        self.check()
        if size is None or size < 0:
            size = max(0, self.size-self.tell())
        if size > max(self.limits['max_central_bytes'], self.limits['max_xml_bytes'], 65557):
            raise InspectionError('Encoded container single-read budget exceeded')
        if self.bytes_read+size > self.limits['max_container_read_bytes']:
            raise InspectionError('Encoded container aggregate-read budget exceeded')
        value = self.stream.read(size)
        self.bytes_read += len(value)
        self.check()
        return value

    def seek(self, offset, whence=0):
        self.check()
        return self.stream.seek(offset, whence)

    def tell(self):
        return self.stream.tell()

    def seekable(self):
        return True


def _central_directory(stream, limits):
    """Validate classic single-volume structures BEFORE ZipFile allocates them."""
    size = stream.size
    if size < 22:
        raise InspectionError('Truncated ZIP end record')
    stream.seek(max(0, size-65557))
    tail = stream.read(min(size, 65557))
    index = tail.rfind(b'PK\x05\x06')
    if index < 0 or index+22 > len(tail):
        raise InspectionError('ZIP end record is missing or truncated')
    fields = struct.unpack_from('<4s4H2LH', tail, index)
    _, disk, central_disk, disk_count, count, central_size, central_offset, comment = fields
    if index+22+comment != len(tail):
        raise InspectionError('ZIP trailing data or ambiguous end/comment structure is unsupported')
    end_offset = size-len(tail)+index
    if (disk or central_disk or disk_count != count):
        raise InspectionError('Multipart ZIP archives are unsupported')
    if count == 65535 or central_size == 0xffffffff or central_offset == 0xffffffff:
        raise InspectionError('ZIP64 archives are outside this bounded inspector')
    if index >= 20 and tail[index-20:index-16] == b'PK\x06\x07':
        raise InspectionError('ZIP64 locator is outside this bounded inspector')
    if count > limits['max_entries'] or central_size > limits['max_central_bytes']:
        raise InspectionError('ZIP central-directory entry/byte limit exceeded')
    if central_offset+central_size != end_offset or central_offset < 0:
        raise InspectionError('Unsupported or inconsistent ZIP central-directory boundaries')
    stream.seek(central_offset)
    raw = stream.read(central_size)
    if len(raw) != central_size:
        raise InspectionError('Truncated ZIP central directory')
    records, offset = [], 0
    while offset < len(raw):
        stream.check()
        if len(records) >= limits['max_entries'] or offset+46 > len(raw):
            raise InspectionError('ZIP central-directory count/truncation limit')
        values = struct.unpack_from('<4s6H3I5H2I', raw, offset)
        if values[0] != b'PK\x01\x02':
            raise InspectionError('Invalid ZIP central-directory entry signature')
        (_, made, needed, flags, method, _, _, crc, compressed, unpacked,
         name_length, extra_length, comment_length, member_disk, _, external, local) = values
        stop = offset+46+name_length+extra_length+comment_length
        if stop > len(raw) or member_disk:
            raise InspectionError('Truncated or multipart ZIP central member')
        if 0xffffffff in (compressed, unpacked, local):
            raise InspectionError('ZIP64 member sizes/offsets are unsupported')
        name_bytes = raw[offset+46:offset+46+name_length]
        name = name_bytes.decode('utf-8' if flags & 0x800 else 'cp437')
        extra = raw[offset+46+name_length:offset+46+name_length+extra_length]
        pos = 0
        while pos < len(extra):
            if pos+4 > len(extra):
                raise InspectionError('Malformed ZIP extra field')
            kind, length = struct.unpack_from('<HH', extra, pos)
            if pos+4+length > len(extra):
                raise InspectionError('Truncated ZIP extra field')
            if kind == 1:
                raise InspectionError('ZIP64 extra fields are unsupported')
            pos += 4+length
        if local+30 > central_offset or local+30+compressed > central_offset:
            raise InspectionError('ZIP member data overlaps central directory')
        records.append({'name': name, 'name_bytes_base64': base64.b64encode(name_bytes).decode('ascii'),
            'flags': flags, 'method': method, 'crc32_documentary': f'{crc:08x}',
            'compressed_bytes': compressed, 'bytes': unpacked, 'header_offset': local,
            'made_by': made, 'version_needed': needed, 'external_attr': external})
        offset = stop
    if len(records) != count:
        raise InspectionError('ZIP end-record and actual central entry counts differ')
    return {'entry_count': count, 'bytes': central_size, 'offset': central_offset,
            'sha256': hashlib.sha256(raw).hexdigest(), 'scope': 'central-directory metadata only'}, records


def _read_exact(stream, length):
    value = stream.read(length)
    if len(value) != length:
        raise InspectionError('Truncated XISF prefix/XML header')
    return value


def _tag(node):
    return node.tag.rsplit('}', 1)[-1]


def _node_record(node):
    return {'attributes': dict(node.attrib), 'text': node.text or '',
            'xml': ET.tostring(node, encoding='unicode')}


def _primary_xml(raw, limits, reader):
    text = raw.decode('utf-8-sig')
    if '\x00' in text or re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b', text, re.I):
        raise InspectionError('DTD/entity or non-UTF8-style XML header is unsupported')
    declaration = re.match(r'\A<\?xml\s+([^?]*)\?>', text)
    if declaration:
        encoding = re.search(r'\bencoding\s*=\s*([\"\'])(.*?)\1', declaration.group(1))
        if encoding and encoding.group(2).casefold() != 'utf-8':
            # ElementTree parses bytes according to the XML declaration. A
            # UTF8 decode alone cannot prevent a contrary declaration from
            # silently changing non-ASCII documentary facts into mojibake.
            raise InspectionError('Unsupported XML declared encoding; UTF-8 or no encoding declaration is required')
    count, depth = 0, 0
    parser = ET.iterparse(io.BytesIO(raw), events=('start', 'end'))
    for event, _ in parser:
        if event == 'start':
            count += 1
            depth += 1
            if count > limits['max_xml_nodes'] or depth > limits['max_xml_depth']:
                raise InspectionError('XISF XML node/depth limit exceeded')
        else:
            depth -= 1
        reader.check()
    root = parser.root
    if _tag(root) != 'xisf':
        raise InspectionError('XISF XML root is unsupported')
    images = [node for node in root if _tag(node) == 'Image']
    if not images:
        raise InspectionError('XISF contains no top-level primary Image')
    primary = images[0]
    keywords = [_node_record(node) for node in primary if _tag(node) == 'FITSKeyword']
    properties = [_node_record(node) for node in primary if _tag(node) == 'Property']
    histories, signatures = [], []
    for prop in properties:
        ident = prop['attributes'].get('id', '')
        if ident == 'PixInsight:ProcessingHistory':
            inline = not prop['attributes'].get('location') and not prop['attributes'].get('compression')
            histories.append({**prop, 'inspection': 'inline text retained' if inline else 'unknown external/compressed history; not decoded or dereferenced'})
        if ident.startswith('PCL:Signature:'):
            signatures.append(prop)
    duplicates = lambda entries, key: {name: total for name, total in Counter(
        x['attributes'].get(key, '') for x in entries).items() if total > 1}
    geometry_text = primary.attrib.get('geometry')
    geometry = None
    if geometry_text and re.fullmatch(r'[1-9]\d*(?::[1-9]\d*){1,3}', geometry_text):
        geometry = [int(x) for x in geometry_text.split(':')]
    return {'root_attributes': dict(root.attrib), 'primary_image_index': 0,
        'top_level_image_count': len(images), 'primary_attributes': dict(primary.attrib),
        'primary_id': primary.attrib.get('id'), 'geometry_raw': geometry_text,
        'geometry': geometry, 'sample_format': primary.attrib.get('sampleFormat'),
        'color_space': primary.attrib.get('colorSpace'), 'fits_keywords': keywords,
        'properties': properties, 'processing_histories': histories, 'signatures': signatures,
        'duplicate_keyword_names': duplicates(keywords, 'name'),
        'duplicate_property_ids': duplicates(properties, 'id'),
        'global_metadata': [_node_record(node) for node in root if _tag(node) == 'Metadata'],
        'scientific_state': {'processing_stage': 'unknown', 'signal_linearity': 'unknown',
            'calibration': 'unknown', 'dbe': 'unknown', 'spcc': 'unknown'},
        'scope': 'first top-level Image facts only; raw complete XML includes auxiliary declarations; no image data decoded'}


def inspect_zip_xisf_headers(archive_path, member_names, allowed_roots, *, expected_identity=None, limits=None):
    """Return JSON-friendly raw-XML observations or explicit bounded errors.

    ``xml_base64`` is the complete original XML, not a reserialization. It and
    its SHA bind header bytes only; documentary ZIP CRC is not reverified.
    A changed source invalidates ALL member observations, including earlier ones.
    """
    started = time.monotonic()
    result = {'status': 'failed', 'archive': {'requested_path': str(archive_path)},
        'members': [], 'errors': [], 'payload_integrity_verified': False,
        'scientific_arrays_read': False, 'extracted': False,
        'elapsed_cap': 'cooperative checks; not a hard I/O or parse deadline'}
    stream = None
    before = None
    requested = None
    canonical = None
    reader = None
    try:
        bounds = _limits(limits)
        result['limits'] = bounds
        expected = _expected_identity(expected_identity)
        if (not isinstance(member_names, (list, tuple)) or not member_names
                or len(member_names) > bounds['max_selected']
                or any(not isinstance(name, str) for name in member_names)
                or len(set(member_names)) != len(member_names)):
            raise InspectionError('Select a bounded nonempty list of unique exact member names')
        if not isinstance(allowed_roots, (list, tuple)) or not allowed_roots:
            raise InspectionError('Canonical allowed roots are required')
        requested = Path(archive_path).absolute()
        canonical = requested.resolve(strict=True)
        roots = [Path(root).resolve(strict=True) for root in allowed_roots]
        if not any(canonical.is_relative_to(root) for root in roots):
            raise InspectionError('Archive escapes canonical allowed roots')
        if requested.suffix.lower() != '.zip' or canonical.suffix.lower() != '.zip':
            raise InspectionError('Only complete nominal .zip archives are supported')
        if any(re.search(r'\.(?:downloading|part|crdownload|download)(?:\.|$)', part, re.I)
               for path in (requested, canonical) for part in path.parts):
            raise InspectionError('Incomplete download path is excluded')
        initial = canonical.stat()
        if not stat.S_ISREG(initial.st_mode):
            raise InspectionError('Archive must be a regular file')
        before = _identity(initial)
        if expected is not None and any(before[key] != value for key, value in expected.items()):
            raise InspectionError('Archive differs from exact expected discovery identity')
        descriptor = os.open(canonical, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        stream = os.fdopen(descriptor, 'rb')
        if (_identity(os.fstat(stream.fileno())) != before or requested.resolve(strict=True) != canonical
                or _identity(requested.stat()) != before):
            raise InspectionError('Archive path/identity changed before inspection')
        result['archive'].update(canonical_path=str(canonical), before=before)
        reader = _Reader(stream, before['bytes'], bounds, started+bounds['max_elapsed_seconds'])
        central, records = _central_directory(reader, bounds)
        result['archive']['central_directory'] = central
        grouped = {}
        for record in records:
            grouped.setdefault(record['name'], []).append(record)
        total_xml = 0
        consumed_xml = 0
        with zipfile.ZipFile(reader, mode='r', allowZip64=False) as archive:
            infos = archive.infolist()
            if len(infos) != len(records):
                raise InspectionError('ZIP parser disagrees with bounded central membership')
            indexed = {id(record): info for record, info in zip(records, infos)}
            for name in member_names:
                reader.check()
                item = {'member': name, 'status': 'failed', 'payload_integrity_verified': False}
                try:
                    if not _safe_member(name) or PurePosixPath(name).suffix.lower() != '.xisf':
                        raise InspectionError('Unsafe or non-XISF exact member name')
                    matches = grouped.get(name, [])
                    if len(matches) != 1:
                        raise InspectionError('Selected member is missing or ambiguously duplicated')
                    record = matches[0]
                    info = indexed[id(record)]
                    item['zip_member'] = dict(record)
                    if (info.orig_filename != name or info.filename != name
                            or info.header_offset != record['header_offset']
                            or info.file_size != record['bytes'] or info.compress_size != record['compressed_bytes']):
                        raise InspectionError('ZIP parser member identity is inconsistent')
                    mode = (record['external_attr'] >> 16) & 0xffff
                    kind = stat.S_IFMT(mode)
                    if info.is_dir() or record['external_attr'] & 0x10 or kind not in (0, stat.S_IFREG):
                        raise InspectionError('Directory/symlink/device member types are unsupported')
                    if record['flags'] & (1 | 0x40):
                        raise InspectionError('Encrypted members are unsupported')
                    if record['method'] not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                        raise InspectionError('Only stored/deflated member headers are supported')
                    with archive.open(info, mode='r') as member:
                        prefix = _read_exact(member, 16)
                        if prefix[:8] != b'XISF0100':
                            raise InspectionError('Unsupported XISF0100 signature')
                        length, reserved = struct.unpack('<II', prefix[8:])
                        if reserved or not 0 < length <= bounds['max_xml_bytes']:
                            raise InspectionError('Invalid/reserved/oversized XISF XML header')
                        if 16+length > info.file_size:
                            raise InspectionError('XISF XML exceeds declared member length')
                        if consumed_xml+length > bounds['max_total_xml_bytes']:
                            raise InspectionError('Aggregate requested XML byte limit exceeded')
                        # Invalid XML still consumes the inspection budget.
                        consumed_xml += length
                        raw = _read_exact(member, length)
                    reader.check()
                    facts = _primary_xml(raw, bounds, reader)
                    total_xml += length
                    item.update(status='inspected', xml_bytes=length,
                        requested_member_prefix_bytes=16+length, xml_sha256=hashlib.sha256(raw).hexdigest(),
                        xml_base64=base64.b64encode(raw).decode('ascii'), facts=facts)
                except Exception as exc:
                    item['error'] = str(exc)
                result['members'].append(item)
        reader.check()
        result['xml_bytes_returned'] = total_xml
        result['xml_bytes_requested'] = consumed_xml
        failures = sum(item['status'] != 'inspected' for item in result['members'])
        result['status'] = 'partial' if failures and failures < len(result['members']) else 'failed' if failures else 'inspected'
    except Exception as exc:
        result['errors'].append(str(exc))
        result['status'] = 'failed'
        result['members'] = []
    finally:
        if stream is not None:
            try:
                after = _identity(os.fstat(stream.fileno()))
                path_after = _identity(requested.stat())
                result['archive']['after'] = after
                if before != after or path_after != before or requested.resolve(strict=True) != canonical:
                    raise InspectionError('Archive source/path changed during inspection; all observations invalid')
            except Exception as exc:
                result['status'] = 'source_changed'
                result['members'] = []
                result['xml_bytes_returned'] = 0
                result['errors'].append(str(exc))
            stream.close()
        if reader is not None:
            result['encoded_container_bytes_read'] = reader.bytes_read
        result['elapsed_seconds'] = time.monotonic()-started
    return result
