"""Exact primary-F32 copies of completed, known-q0 mono scientific products.

Preparation reads bounded publication metadata and selected headers, not pixels
or full SCI hashes. Normal Job.run owns the heavy permit, initial all7/content
audit and terminal failure/cancellation handling. This module starts no native
process and performs no scientific mapping. Import has no filesystem effects.
"""
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import math
import re
import shutil
import stat
import time

SCIENTIFIC_PRIMARY_COPY_READY = True
VERSION = 'scientific-primary-copy-v1'
RESERVE = 6 * 1024**3
HEADROOM = 128 * 1024**2
_RUN = re.compile(r'\d{8}-\d{6}-[0-9a-f]{6}')
_SHA = re.compile(r'[0-9a-f]{64}')
_INTEGRITY = 'all selected original source hashes unchanged'
_FLAGS = ('purpose', 'accepted_mosaic', 'geometry_acceptance', 'inspection_origin',
          'support_scope', 'geometry_accepted', 'processing_family')
_EXPLANATION = ('Only the file representation changes: all finite Float32 sample bits, '
                'scientific signal state and inherited qualifications are preserved. '
                'No calibration, geometry acceptance, interpolation, scaling, clipping, '
                'background extraction, color calibration or stretch is performed.')


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def _digest(value):
    return hashlib.sha256(_canonical(value).encode('utf-8')).hexdigest()


def normalize_request(request):
    _require(type(request) is dict and set(request) == {'version', 'source', 'representation'}
             and request['version'] == VERSION and request['representation'] == 'primary_f32',
             'Choose one exact scientific primary-F32 copy')
    source = request['source']
    _require(type(source) is dict and set(source) == {'kind', 'job_id', 'relative'}
             and source['kind'] == 'product' and type(source['job_id']) is str
             and _RUN.fullmatch(source['job_id']) is not None, 'A canonical published product is required')
    rel = source['relative']
    _require(type(rel) is str and bool(rel) and '\\' not in rel and '\x00' not in rel
             and not Path(rel).is_absolute() and '..' not in Path(rel).parts
             and Path(rel).as_posix() == rel and rel != '.', 'Product path must be canonical and run-relative')
    return deepcopy(request)


def request_digest(request):
    return _digest(normalize_request(request))


def review_digest(config):
    # Available disk space is deliberately absent: it is a fresh capacity fact,
    # not scientific intent and must not make an unchanged review token drift.
    return _digest({k: config[k] for k in ('scientific_primary_copy_request',
        'scientific_primary_copy_artifact', 'scientific_primary_copy_lineage',
        'scientific_primary_copy_policy', 'source_bindings', 'scientific_qualifications',
        'public_recipe', 'output_signal_linearity')})


def _stamp(path):
    s = Path(path).stat()
    _require(stat.S_ISREG(s.st_mode), 'A regular published artifact is required')
    return dict(bytes=s.st_size, mtime_ns=s.st_mtime_ns, device=s.st_dev, inode=s.st_ino)


def _pairs(pairs):
    value = {}
    for key, item in pairs:
        _require(key not in value, 'Duplicate saved publication field')
        value[key] = item
    return value


def _state(path):
    before = _stamp(path)
    with path.open('rb') as stream:
        raw = stream.read(16*1024**2 + 1)
    _require(len(raw) <= 16*1024**2 and before == _stamp(path), 'Saved publication changed or exceeds the metadata limit')
    value = json.loads(raw, object_pairs_hook=_pairs,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Nonfinite saved publication JSON')))
    _require(type(value) is dict, 'Saved publication must be an object')
    _canonical(value)
    return value, dict(path=str(path), expected_sha256=hashlib.sha256(raw).hexdigest(), **before)


def _header(path, expected_shape, signal):
    from astropy.io import fits
    from image_representation import image_representation
    from provenance import select_image_hdu
    _require(image_representation(path, 1) == dict(image_hdu_index=1, storage_profile='gzip2_q0_f32'),
             'Only the explicitly known lossless q0 profile is supported')
    with fits.open(path, mode='readonly', memmap=False, lazy_load_hdus=True) as hdus:
        hdu = select_image_hdu(hdus, 1); h = hdu.header.copy()
        _require(list(hdu.shape) == expected_shape and h.get('NAXIS') == 2 and h.get('BITPIX') == -32,
                 'Selected logical image differs from its mono Float32 publication')
    for key, default in (('BSCALE', 1), ('BZERO', 0)):
        value = h.get(key, default)
        _require(type(value) in (int, float) and math.isfinite(value) and value == default,
                 'Scaled image storage is outside the exact primary-F32 route')
    _require(h.get('AF_FAM') != 'rendered_rgb' and all(h.get(k) in (None, '') for k in ('BAYERPAT', 'BAYPAT', 'CFA')),
             'Rendered or current mono CFA data cannot be promoted by a format copy')
    for key in ('AF_LIN', 'LINEAR'):
        if key not in h:
            continue
        value = h[key]
        declared = ('linear' if value is True else 'nonlinear' if value is False
                    else value.strip().lower() if type(value) is str else None)
        _require(declared in ('linear', 'nonlinear') and declared == signal,
                 'Explicit source header signal state contradicts its canonical publication')
    # No added WCS, pixel size or signal-state header when absent in the source.
    return h, hashlib.sha256(h.tostring(sep='\n', endcard=True, padding=False).encode('utf-8')).hexdigest()


def _qualifications(state, product):
    from product_library import parent_qualifications
    values = list(parent_qualifications(state)) + list(product.get('scientific_qualifications', [])) + [_EXPLANATION]
    result = []; seen = set()
    for item in values:
        q = deepcopy(item) if type(item) is dict else dict(message=item)
        _require(type(q.get('message')) is str and bool(q['message'].strip()), 'Malformed inherited scientific qualification')
        key = _canonical(q)
        if key not in seen:
            result.append(q); seen.add(key)
    return result


def prepare_scientific_primary_copy(request, project):
    """Return (normal Job config, evidence); inadequate space is reviewable."""
    req = normalize_request(request); project = Path(project).resolve(strict=True)
    runs = (project/'runs').resolve(strict=True); run = runs/req['source']['job_id']
    _require(not run.is_symlink() and run.resolve(strict=True).parent == runs, 'Published run escapes its canonical owner')
    _require(not (run/'status.json').is_symlink() and (run/'status.json').resolve(strict=True).parent == run,
             'Publication metadata escapes its canonical owner')
    state, metadata = _state(run/'status.json')
    _require(state.get('id') == run.name and state.get('status') in ('completed', 'completed_with_warnings')
             and state.get('error') is None and state.get('job_kind') != 'source_inspection',
             'Wait for a completed scientific task and its final source checks')
    matches = [p for p in state.get('products', []) if type(p) is dict and p.get('relative') == req['source']['relative']]
    _require(len(matches) == 1, 'Choose one unambiguous published scientific product')
    p = matches[0]; prior = state.get('public_recipe') or {}; stats = p.get('stats', {})
    _require(type(prior) is dict and type(stats) is dict and p.get('validation_status') == 'technical_valid'
             and p.get('source_integrity') == _INTEGRITY and p.get('operation_class') != 'representation_only'
             and p.get('processing_family') != 'rendered_rgb' and prior.get('processing_family') != 'rendered_rgb'
             and p.get('artifact_role') != 'background_model' and 'background_model' not in p.get('stages', []),
             'Only a technically verified scientific image can receive a finishing copy')
    shape = stats.get('shape'); signal = p.get('signal_linearity')
    _require(type(shape) is list and len(shape) == 2 and all(type(n) is int and n > 0 for n in shape)
             and stats.get('bitpix') == -32 and type(stats.get('finite_count')) is int
             and stats['finite_count'] == shape[0]*shape[1] and type(stats.get('nonfinite_count')) is int and stats['nonfinite_count'] == 0
             and signal in ('linear', 'nonlinear') and p.get('channel_layout') in (None, 'unknown', 'mono'),
             'The first finishing-copy route requires fully finite mono Float32 with a known scientific state')
    lo, hi = stats.get('minimum'), stats.get('maximum')
    _require(all(type(v) in (int, float) and math.isfinite(v) for v in (lo, hi)) and lo <= hi,
             'Saved full-image numeric range is incomplete or contradictory')
    _require(type(p.get('image_hdu_index')) is int and p['image_hdu_index'] == 1
             and p.get('storage_profile') == 'gzip2_q0_f32' and type(p.get('sha256')) is str
             and _SHA.fullmatch(p['sha256']) is not None, 'An explicit known-q0 HDU1 publication seal is required')
    source = run/req['source']['relative']
    _require(not source.is_symlink() and source.resolve(strict=True).is_relative_to(run), 'Scientific source escapes its published run')
    source = source.resolve(strict=True); before = _stamp(source)
    header, header_sha = _header(source, shape, signal)
    _require(before == _stamp(source), 'Scientific source changed during header review')
    stage = p.get('processing_stage', 'unknown')
    _require(stage in ('raw', 'calibrated', 'integrated', 'composed', 'unknown'), 'Canonical processing stage is malformed')
    flags = {k: deepcopy(p[k]) for k in _FLAGS if k in p}
    inherited = prior.get('inherited_geometry', {})
    if type(inherited) is dict:
        for key in _FLAGS:
            if key not in flags and key in inherited:
                flags[key] = deepcopy(inherited[key])
    quals = _qualifications(state, p)
    proof = dict(id=run.name, relative=req['source']['relative'], sha256=p['sha256'])
    artifact = dict(path=str(source), sha256=p['sha256'], image_hdu_index=1, storage_profile='gzip2_q0_f32',
        shape=deepcopy(shape), signal_linearity=signal, channel_layout='mono', processing_stage=stage,
        source_header_sha256=header_sha, source_header=header.tostring(sep='\n', endcard=True, padding=False))
    lineage = dict(saved_run_product=proof, inherited_flags=flags,
        inherited_product_lineage={k:deepcopy(p[k]) for k in ('retained_shared_origin', 'source_identity', 'state_provenance') if k in p},
        fresh_source_scope='Selected published mono SCI and its canonical publication JSON only; upstream acquisition and geometry remain inherited')
    input_state = dict(processing_stage=stage, signal_linearity=signal, channel_layout='mono')
    bindings = dict(science=dict(path=str(source), expected_sha256=p['sha256'], **before), publication=metadata)
    public = dict(workflow='scientific_primary_copy', version=VERSION, source=deepcopy(req['source']),
        representation='primary_f32', composition=dict(mode='Mono'), inherited_geometry=deepcopy(flags),
        inputs=[dict(id='science-image', role='science', channel='image', declared_state=input_state,
            provenance=dict(saved_run_product=proof, upstream_qualifications=[q['message'] for q in quals]))],
        output_intent=dict(signal_linearity=signal, separate_l_rgb=False, **flags))
    config = dict(name=(state.get('name') or run.name)+' · standard scientific FITS copy', job_kind='scientific_primary_copy',
        mode='Mono', options={}, channels=[dict(name='image', lights=[str(source)], input_state=input_state)],
        scientific_primary_copy_request=req, scientific_primary_copy_artifact=artifact,
        scientific_primary_copy_lineage=lineage, scientific_primary_copy_policy=VERSION,
        source_bindings=bindings, scientific_qualifications=quals, public_recipe=public, output_signal_linearity=signal)
    config['recipe_hash'] = review_digest(config)
    payload = shape[0]*shape[1]*4; free = shutil.disk_usage(project).free
    capacity = dict(available_bytes=free, required_bytes=payload+HEADROOM+RESERVE,
                    reserve_bytes=RESERVE, ok=free >= payload+HEADROOM+RESERVE)
    evidence = dict(ok=True, errors=[], records={v['path']:deepcopy(v) for v in bindings.values()},
        warnings=[q['message'] for q in quals], qualifications=deepcopy(quals), capacity=capacity,
        steps=['Audit the selected scientific image and publication', 'Write a standard mono Float32 primary without changing samples',
               'Compare every serialized sample bit', 'Verify sources and publish the qualified finishing copy'],
        source_evidence=dict(source=deepcopy(req['source']), artifact=deepcopy(artifact), lineage=deepcopy(lineage),
                             output=dict(representation='primary_f32', shape=shape, signal_linearity=signal, **flags)))
    _canonical(config); _canonical(evidence)
    return config, evidence


def _write_mono_primary(job, artifact, destination):
    import numpy as np
    from astropy.io import fits
    from provenance import select_image_hdu
    source = Path(artifact['path']); shape = artifact['shape']; signal = artifact['signal_linearity']
    header, seal = _header(source, shape, signal)
    _require(seal == artifact['source_header_sha256'], 'Selected source header changed after review')
    destination = Path(destination)
    _require(not destination.exists() and destination.parent.resolve(strict=True).is_relative_to(Path(job.dir).resolve(strict=True)),
             'A fresh owned primary output is required')
    structural = {'SIMPLE', 'XTENSION', 'BITPIX', 'NAXIS', 'NAXIS1', 'NAXIS2', 'NAXIS3', 'PCOUNT', 'GCOUNT',
                  'EXTEND', 'CHECKSUM', 'DATASUM', 'DATAMIN', 'DATAMAX', 'THEAP'}
    out = fits.Header({'SIMPLE': True, 'BITPIX': -32, 'NAXIS': 2, 'NAXIS1': shape[1], 'NAXIS2': shape[0]})
    removed = []
    for card in header.cards:
        if card.keyword in structural or card.keyword.startswith(('ZIMAGE', 'ZBITPIX', 'ZNAXIS', 'ZTILE', 'ZCMPTYPE', 'ZNAME', 'ZVAL', 'ZQUANTIZ', 'ZDITHER', 'ZHECKSUM', 'ZDATASUM')):
            removed.append(str(card)); continue
        out.append(card)
    out.add_history('AstroFlow exact primary F32 representation; no sample mapping or resampling')
    with fits.open(source, mode='readonly', memmap=False, lazy_load_hdus=True) as f:
        src = select_image_hdu(f, 1); writer = None; failure = None
        try:
            writer = fits.StreamingHDU(str(destination), out)
            for row in range(0, shape[0], 128):
                job.check_cancel()
                values = np.asarray(src.section[row:min(row+128, shape[0]), :], dtype=np.float32)
                _require(np.isfinite(values).all(), 'Scientific source contains nonfinite samples')
                writer.write(values)
            _require(writer.writecomplete, 'Primary write did not complete')
        except BaseException as exc:
            failure = exc; raise
        finally:
            if writer is not None:
                try: writer.close()
                except BaseException as exc:
                    if failure is None: raise
                    failure.add_note('Primary writer close also failed: '+str(exc))
    count = 0
    with fits.open(source, mode='readonly', memmap=False, lazy_load_hdus=True) as a, fits.open(destination, mode='readonly', memmap=True) as b:
        src = select_image_hdu(a, 1); dst = select_image_hdu(b, 0)
        _require(list(dst.shape) == shape and dst.header.get('BITPIX') == -32
                 and dst.header.get('BSCALE', 1) == 1 and dst.header.get('BZERO', 0) == 0,
                 'Serialized primary changed dimensions or encoding')
        for row in range(0, shape[0], 128):
            job.check_cancel(); end = min(row+128, shape[0])
            x = np.asarray(src.section[row:end, :], dtype=np.float32)
            y = np.asarray(dst.section[row:end, :], dtype=np.float32)
            _require(np.isfinite(x).all() and np.isfinite(y).all()
                     and np.array_equal(x.view(np.uint32), y.view(np.uint32)), 'Serialized primary changed Float32 sample bits')
            count += x.size
    _require(count == shape[0]*shape[1], 'Serialized comparison did not cover the full image')
    return dict(sample_count=count, bit_mismatches=0, scope='Every selected HDU1 mono Float32 sample versus serialized primary HDU0',
                removed_storage_cards=removed, pixel_operations=[], source_header_sha256=seal)


def run_scientific_primary_copy(job):
    from provenance import atomic_json, utc_now
    from resources import require_disk, retained_native_admission
    config = job.config; artifact = config['scientific_primary_copy_artifact']; lineage = config['scientific_primary_copy_lineage']
    _require(config.get('job_kind') == 'scientific_primary_copy' and config.get('scientific_primary_copy_policy') == VERSION
             and config.get('recipe_hash') == review_digest(config), 'Scientific copy review is stale')
    req = normalize_request(config['scientific_primary_copy_request'])
    _require(req['source']['job_id'] == lineage['saved_run_product']['id']
             and req['source']['relative'] == lineage['saved_run_product']['relative']
             and artifact['sha256'] == lineage['saved_run_product']['sha256']
             and config['channels'][0]['lights'] == [artifact['path']]
             and len(config['channels']) == 1 and config['output_signal_linearity'] == artifact['signal_linearity'],
             'Scientific copy input differs from its reviewed publication')
    root = job.dir/'scientific_primary_copy'; root.mkdir(exist_ok=False)
    (job.dir/'products').mkdir(exist_ok=False)
    target = job.dir/'products/scientific_mono_primary.fit'
    started = time.monotonic(); failure = None; verified = False; admission_attempted = False; candidate = None
    report = dict(policy=VERSION, started=utc_now(), status='running', source=deepcopy(artifact),
        lineage=deepcopy(lineage), scientific_qualifications=deepcopy(config['scientific_qualifications']),
        native_calls=0, new_interpolation_passes=0, pixel_operations=[])
    try:
        job.check_cancel()
        payload = artifact['shape'][0]*artifact['shape'][1]*4
        report['capacity'] = require_disk(payload+HEADROOM, path=job.dir, reserve_bytes=RESERVE)
        job.log('Writing an exact scientific primary copy; inherited quality limits remain', 'Preparing finishing copy')
        report['sample_equivalence'] = _write_mono_primary(job, artifact, target)
        output_stamp = _stamp(target)
        candidate = job.add_product(target, 'Mono · exact standard FITS finishing copy', stage='scientific_primary_copy',
            signal_linearity=artifact['signal_linearity'], image_hdu=0, allow_constant=True, publish=False)
        _require(candidate['stats']['shape'] == artifact['shape'] and candidate['stats']['bitpix'] == -32
                 and candidate['stats']['finite_count'] == payload//4 and candidate['stats']['nonfinite_count'] == 0
                 and candidate['signal_linearity'] == artifact['signal_linearity'], 'Private publication changed the scientific representation')
        candidate.update(deepcopy(lineage['inherited_flags']))
        candidate.update(processing_stage=artifact['processing_stage'], channel_layout='mono',
            scientific_primary_copy_origin=deepcopy(lineage['saved_run_product']),
            fresh_source_scope=lineage['fresh_source_scope'])
        job.verify_sources(); verified = True
        job.check_cancel()
        admission_attempted = True
        retained_native_admission(root/'admission-after.json', project=job.dir.parent.parent)
        job.check_cancel()
        _require(_stamp(target) == output_stamp, 'Owned primary changed during publication')
        candidate['source_integrity'] = _INTEGRITY
        report.update(status='publication_ready', sources_unchanged=True,
            output=dict(relative=candidate['relative'], sha256=candidate['sha256'], image_hdu_index=0,
                        shape=artifact['shape'], signal_linearity=artifact['signal_linearity'],
                        channel_layout='mono', **deepcopy(lineage['inherited_flags'])))
    except BaseException as exc:
        failure = exc; report.update(status='failed', error=str(exc), error_type=type(exc).__name__)
    finally:
        if not verified:
            try: job.verify_sources(cancellable=False); report['sources_unchanged'] = True
            except BaseException as exc:
                report['source_after_error'] = str(exc)
                if failure is None: failure = exc
                else: failure.add_note('Scientific copy final source audit also failed: '+str(exc))
        if not admission_attempted:
            try: retained_native_admission(root/'admission-after.json', project=job.dir.parent.parent)
            except BaseException as exc:
                report['admission_after_error'] = str(exc)
                if failure is None: failure = exc
                else: failure.add_note('Scientific copy final admission also failed: '+str(exc))
        report.update(finished=utc_now(), wall_seconds=time.monotonic()-started)
        if failure is not None:
            report.update(status='failed', error=str(failure), error_type=type(failure).__name__,
                          error_notes=list(getattr(failure, '__notes__', [])))
        try:
            path = root/'report.json'; atomic_json(path, report, immutable=True)
            job.scientific_primary_copy_report = dict(relative=path.relative_to(job.dir).as_posix(),
                sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        except BaseException as exc:
            if failure is None: failure = exc
            else: failure.add_note('Scientific copy report retention also failed: '+str(exc))
    if failure is not None:
        raise failure
    with job.state_lock:
        job.check_cancel(); previous = list(job.products); job.products.append(candidate)
        try:
            job.status = 'completed_with_warnings' if job.quality_warnings else 'completed'
            job.log('Scientific finishing copy published; source state and all inherited qualifications preserved', 'Completed')
        except BaseException:
            job.products[:] = previous
            raise
    return report
