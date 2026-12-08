"""Pure migration membership and compare-and-swap merge for imported metadata.

No source inspection, filesystem access, role inference or publication happens
here. The caller owns bounded authoritative reads, alias fan-out, locking and
persist-before-swap. A schema marker means inspected, not scientifically proven.
"""
from copy import deepcopy
import hashlib
import json
import math
import re


_ID = re.compile(r'[0-9a-f]{20}\Z')
_OPERATION = re.compile(r'[0-9a-f]{32}\Z')
_ROLES = frozenset(('bias', 'dark', 'darkflat', 'flat'))
_IDENTITY = frozenset(('id', 'path', 'name', 'folder'))
# Candidate comparison facts, plus documentary role/stage/linearity. Requiring
# origins for unknown values prevents a partially populated row from earning a
# complete migration marker. These are evidence fields, not physical proofs.
_EVIDENCE_FIELDS = frozenset((
    'width', 'height', 'camera', 'bin_x', 'bin_y', 'gain', 'offset',
    'read_mode', 'roi_x', 'roi_y', 'planes', 'bayer', 'cfa_x', 'cfa_y',
    'temperature', 'exposure', 'filter', 'telescope', 'focal', 'pixel_size',
    'rotation', 'role', 'stage', 'signal_linearity'))
_ORIGINS = frozenset(('header', 'unknown', 'discovery_inference', 'filename',
                      'path', 'format_default', 'current_primary_header'))


def _typed(value, depth=0):
    """Strict finite JSON identity; bool/int/float and signed zero differ."""
    if depth > 64:
        raise ValueError('Catalog metadata nesting exceeds64 levels')
    if value is None:
        return ['null']
    if type(value) is bool:
        return ['boolean', value]
    if type(value) is int:
        return ['integer', str(value)]
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError('Catalog metadata must be finite')
        return ['number', value.hex()]
    if type(value) is str:
        return ['string', value]
    if type(value) is list:
        return ['array', [_typed(item, depth + 1) for item in value]]
    if type(value) is dict:
        if any(type(key) is not str for key in value):
            raise ValueError('Catalog object keys must be strings')
        return ['object', [[key, _typed(value[key], depth + 1)]
                           for key in sorted(value)]]
    raise ValueError('Catalog metadata must use JSON scalar/list/object types')


def _row_hash(row):
    return hashlib.sha256(json.dumps(_typed(row), separators=(',', ':'),
                                    allow_nan=False).encode()).hexdigest()


def _rows(rows, label):
    if type(rows) is not list:
        raise ValueError(label + ' must be a list')
    index = {}
    for row in rows:
        if type(row) is not dict:
            raise ValueError(label + ' entries must be objects')
        fid = row.get('id')
        if type(fid) is not str or not _ID.fullmatch(fid):
            raise ValueError(label + ' IDs must be20 lowercase hexadecimal characters')
        if fid in index:
            raise ValueError(label + ' contains a duplicate ID: ' + fid)
        if any(type(row.get(key)) is not str or not row[key]
               for key in _IDENTITY):
            raise ValueError(label + ' requires nonempty id/path/name/folder strings')
        _row_hash(row)  # Validate every fact, including nonselected rows.
        index[fid] = row
    return index


def _catalog(catalog):
    if type(catalog) is not dict or 'files' not in catalog:
        raise ValueError('Catalog must be an object with a files list')
    index = _rows(catalog['files'], 'Catalog files')
    if 'errors' in catalog:
        if type(catalog['errors']) is not list:
            raise ValueError('Catalog errors must be a list')
        _typed(catalog['errors'])
    return index


def _completed(row):
    marker = row.get('metadata_schema_version')
    return type(marker) is int and marker == 1


def _eligible(row):
    return type(row.get('role')) is str and row['role'] in _ROLES and not _completed(row)


def metadata_upgrade_members(catalog):
    """Deep-copy exact cached calibration members not already version1.

    IDs, aliases and list order remain intact. Versioned inferred/unknown rows
    are inspected already; they are not repeatedly migrated to obtain a family.
    """
    _catalog(catalog)
    return deepcopy([row for row in catalog['files'] if _eligible(row)])


def metadata_generation(catalog):
    """Exact candidate catalog_revision: files only, list order significant.

    The default ensure_ascii=True and sorted object keys deliberately match
    calibration_candidates._hash, not the separate typed compare-and-swap hash.
    """
    _catalog(catalog)
    return hashlib.sha256(json.dumps(catalog['files'], sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _same(left, right):
    return _row_hash(left) == _row_hash(right)


def _refresh(row, captured):
    if not _completed(row):
        raise ValueError('Refreshed rows require integer metadata_schema_version1')
    # Alias-bearing fields are identity, not a license to create new members.
    protected = _IDENTITY | {key for key in set(captured) | set(row)
                             if 'alias' in key.casefold()}
    protected |= {'canonical_source_id'} & (set(captured) | set(row))
    for key in protected:
        if (key in row) != (key in captured) or not _same(row.get(key), captured.get(key)):
            raise ValueError('Refreshed row changes protected identity field: ' + key)
    evidence = row.get('metadata_evidence')
    if type(evidence) is not dict or not _EVIDENCE_FIELDS <= set(evidence):
        raise ValueError('Refreshed row requires per-field metadata evidence')
    for field, item in evidence.items():
        if (type(item) is not dict or type(item.get('origin')) is not str
                or item['origin'] not in _ORIGINS):
            raise ValueError('Refreshed metadata evidence has an invalid origin: ' + field)
        if ((field in _EVIDENCE_FIELDS and 'value' not in item)
                or ('value' in item and not _same(item['value'], row.get(field)))):
            raise ValueError('Refreshed evidence value does not match its field: ' + field)
    role = evidence['role']
    if role['origin'] not in {'header', 'discovery_inference', 'unknown'}:
        raise ValueError('Refreshed role origin must remain observed, inferred or unknown')
    if role['origin'] == 'header':
        if (type(role.get('keyword')) is not str or not role['keyword'].strip()
                or type(role.get('reported_value')) is not str
                or not role['reported_value'].strip()):
            raise ValueError('Observed role requires its actual keyword and reported_value')


def merge_metadata_upgrade(current_catalog, captured_rows, refreshed_by_id,
                           errors, operation_id):
    """Merge sealed captured membership into a possibly newer catalog copy.

    Only exact typed full-row matches are replaced. Missing, failed or concurrently
    changed members are skipped, never reinserted. Errors use exact captured
    id/path; the caller fans source-level failures out to all captured aliases.
    This function neither upgrades origins nor resolves or reads any path.
    """
    current = _catalog(current_catalog)
    captured = _rows(captured_rows, 'Captured rows')
    if any(not _eligible(row) for row in captured_rows):
        raise ValueError('Captured rows must be eligible calibration migration members')
    if type(operation_id) is not str or not _OPERATION.fullmatch(operation_id):
        raise ValueError('Operation ID must be32 lowercase hexadecimal characters')
    if type(refreshed_by_id) is not dict:
        raise ValueError('Refreshed rows must be keyed by exact captured IDs')
    if any(type(fid) is not str or fid not in captured for fid in refreshed_by_id):
        raise ValueError('Refreshed row is not a captured member')
    _rows(list(refreshed_by_id.values()), 'Refreshed rows')
    for fid, row in refreshed_by_id.items():
        if row['id'] != fid:
            raise ValueError('Refreshed mapping key does not match its row ID')
        _refresh(row, captured[fid])
    if type(errors) is not list:
        raise ValueError('Upgrade errors must be a list')
    failed = set()
    new_errors = []
    for error in errors:
        if type(error) is not dict or set(error) - {'id', 'path', 'error', 'phase'}:
            raise ValueError('Upgrade error has unsupported fields')
        fid = error.get('id')
        if type(fid) is not str or fid not in captured or fid in failed:
            raise ValueError('Upgrade error ID must be a unique captured member')
        if error.get('path') != captured[fid]['path']:
            raise ValueError('Upgrade error path must match its captured member')
        if type(error.get('error')) is not str or not error['error'].strip():
            raise ValueError('Upgrade error requires concrete nonempty text')
        if 'phase' in error and (type(error['phase']) is not str or not error['phase'].strip()):
            raise ValueError('Upgrade error phase must be nonempty text')
        if fid in refreshed_by_id:
            raise ValueError('A failed member cannot also be reported as refreshed')
        failed.add(fid)
        new_errors.append({**deepcopy(error), 'operation_id': operation_id})
    result = deepcopy(current_catalog)
    replacements = {}
    applied, skipped = [], []
    for fid, old in captured.items():
        if (fid not in refreshed_by_id or fid in failed or fid not in current
                or not _same(current[fid], old)):
            skipped.append(fid)
            continue
        replacements[fid] = deepcopy(refreshed_by_id[fid])
        applied.append(fid)
    result['files'] = [replacements.get(row['id'], row) for row in result['files']]
    if new_errors:
        result.setdefault('errors', []).extend(new_errors)
    return {'catalog': result, 'applied_ids': applied, 'skipped_ids': skipped}
