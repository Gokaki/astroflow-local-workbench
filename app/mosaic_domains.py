"""Canonical parent bindings for independent selected-exposure domains.

Only retained native homographies and original audited dimensions participate;
the scientific master is not decoded to infer validity from its values.
"""
from pathlib import Path
import hashlib
import json
import shlex
import time
import math


def _bound_json(path):
    data = path.read_bytes()
    if len(data) > 8 * 1024 * 1024:
        raise ValueError('Parent evidence exceeds capacity')
    return json.loads(data), hashlib.sha256(data).hexdigest()


def bind_parent_domain(project, ident, band, crop_sha, image_sha):
    from recovery import parent_run
    run = parent_run(Path(project) / 'runs', ident)
    execution, execution_sha = _bound_json(run / 'execution.json')
    preflight, preflight_sha = _bound_json(run / 'preflight.json')
    before, before_sha = _bound_json(run / 'source-content-before.json')
    after, after_sha = _bound_json(run / 'source-content-after.json')
    options = execution.get('options', {})
    channels = [c for c in execution['channels'] if c['name'] == band]
    if len(channels) == 1 and channels[0].get('input_stage') == 'integrated':
        from product_library import product_source
        from catalog import image_header
        channel = channels[0]
        if (execution.get('workflow') != 'linear' or len(channel['lights']) != 1
                or any(channel.get(role, {}).get('files') for role in ('bias', 'dark', 'flat', 'darkflat'))
                or execution.get('group_contract') or execution.get('recompose_from')
                or execution_sha != crop_sha):
            raise ValueError('Supplied-array domains need one canonical uncalibrated-again integrated input')
        path, product, _ = product_source(run.parent, ident, 'channels/'+band+'_integrated.fit')
        if product.get('sha256') != image_sha or product.get('signal_linearity') != 'linear':
            raise ValueError('Supplied integrated product changed or is not declared linear')
        source = channel['lights'][0]
        old = [a for a in before if a['path'] == source]
        checked = [a for a in after if a['path'] == source]
        if (len(old) != 1 or len(checked) != 1 or checked[0].get('unchanged') is not True
                or checked[0].get('sha256') != old[0].get('sha256')):
            raise ValueError('Supplied original source lacks its completed content audit')
        header = image_header(path)
        shape = [header.get('NAXIS2'), header.get('NAXIS1')]
        if header.get('NAXIS') != 2 or any(type(n) is not int or n <= 0 for n in shape):
            raise ValueError('Supplied master needs a mono array rectangle')
        return {'policy': 'supplied-integrated-array-rectangle-v1',
                'image_sha256': image_sha, 'source_path': source,
                'source_sha256': old[0]['sha256'], 'reference_shape': shape,
                'members': [], 'calibration_applied': {},
                'execution_sha256': execution_sha, 'preflight_sha256': preflight_sha,
                'before_audit_sha256': before_sha, 'after_audit_sha256': after_sha,
                'original_domain_assumption': 'Available supplied-master array only; upstream exposure coverage, padding, rejected pixels and physical calibration are not independently certified.'}
    if (execution.get('workflow') != 'linear'
            or options.get('registration_method', 'stellar') != 'stellar'
            or options.get('interpolation', 'lanczos4') != 'lanczos4'
            or options.get('transform', 'homography') != 'homography'
            or execution.get('group_contract') or execution.get('pair_inputs')
            or execution.get('recompose_from') or float(options.get('keep_percent', 100)) != 100):
        raise ValueError('Independent mosaic domains currently require a regular native homography/Lanczos4 panel integration')
    if len(channels) != 1 or channels[0].get('input_stage') not in {'raw', 'calibrated'}:
        raise ValueError('This panel lacks retained per-exposure registration geometry')
    lights = channels[0]['lights']
    if len(lights) < 2 or len(set(lights)) != len(lights):
        raise ValueError('Choose a multi-exposure panel with unique original members')
    script = run / (band + '_calibrate_integrate') / (band + '_calibrate_integrate.ssf')
    raw = script.read_bytes()
    if len(raw) > 1024 * 1024:
        raise ValueError('Parent native script exceeds capacity')
    commands = [shlex.split(line) for line in raw.decode().splitlines() if line.strip()]
    registers = [r for r in commands if r[0] == 'register']
    if len(registers) != 1 or registers[0][1] not in {'lights', 'pp_lights'}:
        raise ValueError('Parent has no unambiguous native exposure registration')
    registration = registers[0]
    if set(registration[2:]) != {'-transf=homography', '-maxstars=2000', '-minpairs=8', '-interp=lanczos4'}:
        raise ValueError('Parent native registration framing/kernel has unsupported options')
    if [r for r in commands if r[0] == 'setref'] != [['setref', registration[1], '1']]:
        raise ValueError('Parent native reference selection differs')
    runner = script.parent / 'siril.log.runner.json'
    native, native_sha = _bound_json(runner)
    drain = native.get('descendant_drain', {})
    if native.get('returncode') != 0 or drain.get('inspection_status') != 'verified' or drain.get('remaining_members'):
        raise ValueError('Parent registration has no completed owned native receipt')
    argv = native.get('argv', [])
    if not argv or 'Siril-1.4.4.app/' not in str(argv[0]):
        raise ValueError('Parent native version is outside the reviewed domain format')
    seq = run / (band + '_lights') / 'inputs' / 'seq' / (registration[1] + '_.seq')
    seq_raw = seq.read_bytes()
    if len(seq_raw) > 4 * 1024 * 1024:
        raise ValueError('Parent sequence exceeds capacity')
    members = []
    for filenum, path in enumerate(lights, 1):
        row = preflight['records'].get(path)
        old = [a for a in before if a['path'] == path]
        checked = [a for a in after if a['path'] == path]
        if (not row or row.get('planes') != 1 or len(old) != 1 or len(checked) != 1
                or checked[0].get('unchanged') is not True or checked[0].get('sha256') != old[0].get('sha256')):
            raise ValueError('Parent source dimensions/membership lack their completed audit')
        if any(type(row.get(k)) is not int or row[k] <= 0 for k in ('width', 'height')):
            raise ValueError('Original exposure dimensions are unknown')
        members.append({'filenum': filenum, 'frame_id': row['id'],
                        'shape': [row['height'], row['width']], 'source_sha256': old[0]['sha256'],
                        'exposure_seconds': row['exposure'] if type(row.get('exposure')) in (int, float)
                        and math.isfinite(row['exposure']) and row['exposure'] > 0 else None})
    crop_path = run / (band + '_integration_crop.json')
    crop, current_crop_sha = _bound_json(crop_path)
    if current_crop_sha != crop_sha or crop.get('cropped_sha256') != image_sha:
        raise ValueError('Exposure crop changed since mosaic review')
    return {'sequence_path': str(seq), 'sequence_sha256': hashlib.sha256(seq_raw).hexdigest(),
            'crop_receipt_path': str(crop_path), 'crop_receipt_sha256': current_crop_sha,
            'cropped_image_sha256': image_sha, 'reference_shape': crop['input_shape'],
            'members': members, 'native_script_sha256': hashlib.sha256(raw).hexdigest(),
            'native_receipt_sha256': native_sha, 'execution_sha256': execution_sha,
            'preflight_sha256': preflight_sha, 'before_audit_sha256': before_sha,
            'after_audit_sha256': after_sha,
            'calibration_applied': {role: bool(channels[0].get(role, {}).get('files'))
                                    for role in ('bias', 'dark', 'flat', 'darkflat')},
            'original_domain_assumption': 'Geometric original photosite rectangle; detector defects and calibration uncertainty remain qualified.'}


def parent_domains(job):
    from exposure_domain import build_exposure_domain, DomainCancelled
    from provenance import atomic_json, sha256_file
    start = time.perf_counter()
    root = job.dir / 'mosaic_domains'
    root.mkdir(exist_ok=False)
    result = {}
    for parent in job.config['mosaic_parents']:
        for band, source in parent['sources'].items():
            job.check_cancel()
            binding = bind_parent_domain(job.dir.parent.parent, parent['job_id'], band,
                                         source['coverage_receipt_sha256'], source['sha256'])
            if binding != source['domain_binding']:
                raise ValueError('Parent exposure geometry changed since mosaic review')
            key = source['key']
            mask = root / (key + '.fit')
            receipt = root / (key + '.json')
            if binding.get('policy') == 'supplied-integrated-array-rectangle-v1':
                from astropy.io import fits
                import numpy as np
                from mosaic_projection import write_rows
                shape = binding['reference_shape']
                header = fits.Header({'SIMPLE': True, 'BITPIX': 8, 'NAXIS': 2,
                                      'NAXIS1': shape[1], 'NAXIS2': shape[0]})
                write_rows(mask, header, shape,
                           (np.ones((min(128, shape[0]-y), shape[1]), dtype=np.float32)
                            for y in range(0, shape[0], 128)), job.check_cancel, binary=True)
                proof = {**binding, 'domain_path': str(mask), 'domain_sha256': sha256_file(mask)}
                atomic_json(receipt, proof, immutable=True)
                result[key] = {'kind': 'binary_mask', 'path': str(mask), 'sha256': proof['domain_sha256'],
                               'receipt_path': str(receipt), 'receipt_sha256': sha256_file(receipt),
                               'evidence': str(receipt)+' SHA256 '+sha256_file(receipt)}
                continue
            try:
                built = build_exposure_domain(
                    binding['sequence_path'], binding['crop_receipt_path'], mask, receipt,
                    members=binding['members'], reference_shape=binding['reference_shape'],
                    expected_sequence_sha256=binding['sequence_sha256'],
                    expected_crop_sha256=binding['crop_receipt_sha256'],
                    expected_cropped_sha256=binding['cropped_image_sha256'], cancel_event=job.cancel_event)
            except DomainCancelled:
                job.check_cancel()
                raise
            result[key] = {'kind': 'binary_mask', 'path': str(mask),
                           'sha256': built['sha256'], 'receipt_path': str(receipt),
                           'receipt_sha256': built['evidence']['sha256'],
                           'evidence': str(receipt) + ' SHA256 ' + built['evidence']['sha256']}
    atomic_json(root / 'bindings.json', {'bindings': result,
                                       'wall_seconds': time.perf_counter() - start}, immutable=True)
    return result
