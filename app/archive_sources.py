"""Atomic prepared-source publication and canonical archive lineage bindings.

Whole selected-member SHA comes from the streamed preparation. Publication only
rechecks bounded primary metadata and file identity; execution checks full SHA.
"""
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import os
import re
import stat

from archive_headers import _identity
from catalog import describe, bounded_header_identity
from catalog_upgrade import metadata_generation
from provenance import atomic_json


MAX_LEDGER_BYTES = 16*1024*1024
MAX_LEDGER_SOURCES = 10000


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':'), allow_nan=False)


def _ledger_path(project):
    return Path(project)/'diagnostics/archive-source-ledger.json'


def read_archive_ledger(project):
    path = _ledger_path(project)
    if not path.exists():
        return {'schema_version': 1, 'sources': {}}
    with path.open('rb') as stream:
        raw = stream.read(MAX_LEDGER_BYTES+1)
    if len(raw) > MAX_LEDGER_BYTES:
        raise ValueError('Prepared archive source ledger exceeds the bounded reader limit')
    value = json.loads(raw)
    if (not isinstance(value, dict) or type(value.get('schema_version')) is not int or value['schema_version'] != 1
            or not isinstance(value.get('sources'), dict) or len(value['sources']) > MAX_LEDGER_SOURCES):
        raise ValueError('Prepared archive source ledger is malformed')
    _json(value)
    return value


def bound_archive_source(project, path, header_identity, *, ledger=None):
    """Find canonical or same-inode aliases; never trust recipe/catalog labels."""
    path = Path(path).resolve(strict=True)
    cache = (Path(project)/'imports/archive-cache').resolve()
    ledger = read_archive_ledger(project) if ledger is None else ledger
    current = path.stat()
    matches = []
    for canonical, record in ledger['sources'].items():
        if (not isinstance(canonical, str) or not Path(canonical).is_absolute()
                or not isinstance(record, dict) or not isinstance(record.get('output_identity'), dict)):
            raise ValueError('Malformed prepared source record')
        identity = record.get('output_identity', {})
        if canonical == str(path) or (identity.get('dev') == current.st_dev
                                      and identity.get('inode') == current.st_ino):
            matches.append(record)
    if not matches:
        if path.is_relative_to(cache):
            raise ValueError('This prepared-cache source has no canonical archive lineage; it cannot silently become an ordinary exposure')
        return None
    if len({_json(record) for record in matches}) != 1:
        raise ValueError('Conflicting archive lineage records match this source identity')
    record = matches[0]
    if (type(record.get('bytes')) is not int or current.st_size != record['bytes']
            or not isinstance(record.get('sha256'), str) or not re.fullmatch('[0-9a-f]{64}', record['sha256'])
            or not isinstance(header_identity, dict)
            or header_identity.get('sha256') != record.get('header_sha256')):
        raise ValueError('Prepared archive source no longer matches its bound primary header/length evidence')
    if (not isinstance(record.get('qualifications'), list)
            or any(not isinstance(x, str) or len(x) > 4000 for x in record['qualifications'])):
        raise ValueError('Prepared source qualifications are invalid')
    return deepcopy(record)


def publish_prepared_archive(project, get_catalog, set_catalog, lock, operation_id,
                             report, observation, member_ids, mapping):
    """Publish one complete stable selected set, preserving concurrent imports.

    Must be called under the outer shared heavy permit. Catalog and source-ledger
    write lock is supplied by the server. Durable intent/snapshots/commit record
    preserve a partial-publication failure for reconciliation; no cleanup occurs.
    """
    project = Path(project)
    if not isinstance(operation_id, str) or not re.fullmatch('[0-9a-f]{32}', operation_id):
        raise ValueError('A canonical archive operation identity is required')
    if report.get('status') != 'completed' or not isinstance(report.get('files'), list):
        raise ValueError('Only a complete verified selected member set may be published')
    selected = [mapping[mid]['name'] for mid in member_ids]
    files = report['files']
    if (not selected or len(set(selected)) != len(selected)
            or selected != report.get('selected_members')
            or selected != [item.get('member') for item in files]):
        raise ValueError('Prepared files do not match the complete exact selected member list')
    source = observation['archive']
    seven = source.get('format') == '7z'
    if seven and (report.get('stream_integrity_verified') is not True
                  or not isinstance(source.get('member_directory'), dict)):
        raise ValueError('7z preparation lacks its completed stream and member-directory evidence')
    requested = Path(source['requested_path'])
    canonical = Path(source['canonical_path'])
    expected = source['before']
    if (_json(expected) != _json(source['after'])
            or requested.resolve(strict=True) != canonical
            or _json(_identity(requested.stat())) != _json(expected)
            or _json(report.get('archive', {}).get('before')) != _json(expected)
            or _json(report.get('archive', {}).get('after')) != _json(expected)):
        raise ValueError('Source archive identity changed before catalog publication')
    cache = (project/'imports/archive-cache').resolve(strict=True)
    if not cache.is_relative_to(project.resolve(strict=True)):
        raise ValueError('Prepared cache resolves outside the owned project')
    rows = []
    records = {}
    public_files = []
    for mid, item in zip(member_ids, files):
        path = Path(item['path'])
        resolved = path.resolve(strict=True)
        if (path != resolved or not resolved.is_relative_to(cache) or path.is_symlink()
                or not stat.S_ISREG(path.stat().st_mode)):
            raise ValueError('Prepared source is not a confined regular cache file')
        before = _identity(path.stat())
        if (_json(before) != _json(item.get('output_identity'))
                or item.get('status') != 'verified_payload'
                or (item.get('stream_integrity_verified') is not True if seven else item.get('crc32_verified') is not True)
                or type(item.get('bytes')) is not int or before['bytes'] != item['bytes']
                or not isinstance(item.get('sha256'), str) or not re.fullmatch('[0-9a-f]{64}', item['sha256'])):
            raise ValueError('Prepared file no longer matches the verified payload identity')
        header = bounded_header_identity(path)
        if header['sha256'] != item.get('header_sha256') or header['sha256'] != mapping[mid]['header_sha256']:
            raise ValueError('Prepared primary XML differs from its exact archive observation')
        row = describe(path)
        after = _identity(path.stat())
        if before != after or row.get('processing_state_evidence', {}).get('header_sha256') != header['sha256']:
            raise ValueError('Prepared source changed while re-describing primary metadata')
        summary = mapping[mid]
        qualifications = list(dict.fromkeys([
            ('Imported from a supplied 7z member; complete selected payload length/SHA and decoder stream integrity were verified, not upstream scientific processing.' if seven else
             'Imported from a supplied archive member; complete selected payload CRC/SHA was verified, not the upstream scientific processing.'),
            *summary.get('unknowns', []), *report.get('qualifications', [])]))
        record = {'operation_id': operation_id, 'path': str(path), 'frame_id': row['id'],
                  'archive_path': str(canonical), 'archive_identity': deepcopy(expected),
                  **({'archive_format': '7z', 'member_directory': deepcopy(source['member_directory'])} if seven else
                     {'central_directory': deepcopy(source['central_directory'])}),
                  'member': item['member'], 'member_id': mid, 'bytes': item['bytes'],
                  'sha256': item['sha256'], 'header_sha256': header['sha256'],
                  'output_identity': before,
                  **({'stream_integrity_verified': True, 'integrity_method': 'libarchive-7z-stream'} if seven else
                     {'crc32_verified': True}),
                  'summary': deepcopy(summary), 'qualifications': qualifications}
        row['archive_provenance'] = deepcopy(record)
        _json(row)
        rows.append(row); records[str(path)] = record
        public_files.append({'member_id': mid, 'frame_id': row['id'], 'name': row['name'],
                             'path': str(path), 'bytes': item['bytes'], 'sha256': item['sha256'],
                             'header_sha256': header['sha256']})
    if len({row['id'] for row in rows}) != len(rows):
        raise ValueError('Prepared catalog identities are not unique')
    folder = project/'diagnostics/archive-operations'/operation_id
    folder.mkdir(parents=True, exist_ok=True)
    with lock:
        current = deepcopy(get_catalog())
        catalog_path = project/'docs/catalog.json'
        original = catalog_path.read_bytes()
        if _json(json.loads(original)) != _json(current):
            raise ValueError('Stored catalog changed outside its shared publication lock')
        ledger = read_archive_ledger(project)
        for path in records:
            if path in ledger['sources']:
                raise ValueError('A prepared source path already has archive lineage; publication is not overwritten')
        existing = {row['id'] for row in current.get('files', [])}
        if any(row['id'] in existing for row in rows):
            raise ValueError('Prepared source already exists in the current catalog; no existing row is overwritten')
        # Recheck after waiting for the catalog lock, without repeating any
        # payload scan or scientific work.
        if _identity(requested.stat()) != expected or requested.resolve(strict=True) != canonical:
            raise ValueError('Archive changed while waiting for catalog publication')
        for item in files:
            if _identity(Path(item['path']).stat()) != item['output_identity']:
                raise ValueError('Prepared file changed while waiting for catalog publication')
        updated = {**current, 'files': list(current.get('files', []))+rows}
        updated_ledger = {**ledger, 'sources': {**ledger['sources'], **records}}
        if len(updated_ledger['sources']) > MAX_LEDGER_SOURCES:
            raise ValueError('Prepared source lineage exceeds the bounded ledger source capacity')
        if len(_json(updated_ledger).encode()) > MAX_LEDGER_BYTES:
            raise ValueError('Prepared source lineage exceeds the bounded ledger capacity')
        atomic_json(folder/'catalog-before.json', current, immutable=True)
        atomic_json(folder/'source-ledger-before.json', ledger, immutable=True)
        intent = {'operation_id': operation_id, 'source_generation': metadata_generation(current),
                  'target_generation': metadata_generation(updated), 'prepared_files': public_files,
                  'source_records': records}
        atomic_json(folder/'catalog-publish-intent.json', intent, immutable=True)
        # Lineage is written first: an interrupted catalog publication cannot
        # leave an admitted cache source without its permanent limitations.
        atomic_json(_ledger_path(project), updated_ledger)
        atomic_json(catalog_path, updated)
        set_catalog(updated)
        result = {'operation_id': operation_id, 'catalog_generation': metadata_generation(updated),
                  'prepared_files': public_files, 'source_generation': metadata_generation(current),
                  'qualifications': list(dict.fromkeys(q for r in records.values() for q in r['qualifications']))}
        atomic_json(folder/'catalog-commit.json', result, immutable=True)
    return result
