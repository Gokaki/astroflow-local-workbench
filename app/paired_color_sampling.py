"""Read bounded same-pixel RGB patches from caller-audited published stages.

Only an authenticated integer producer frame is accepted. This does not solve,
resample, correct or write images. Job owns complete source audits/publication.
"""
from contextlib import contextmanager, ExitStack
from copy import deepcopy
from pathlib import Path
from numbers import Integral
import hashlib
import math
import os
import time

import astropy
from astropy.io import fits
import numpy as np
from scipy import __version__ as scipy_version

from image_representation import image_representation
from provenance import select_image_hdu
from poststack_sampling import _source, _identity, _same, _patches, _json, normalize_background_request
from paired_color_field import validate_paired_descriptor, prepare_paired_color_patch, summarize_paired_color_patches

POLICY = 'bounded-published-integer-paired-color-sampling-v1'
MAX_COMPRESSED_SECTION_BYTES = 64 * 1024**2


def _section_bytes(hdu,x,y,size):
    """Astropy decompresses the bounding tile block, then slices that block."""
    if not isinstance(hdu,fits.CompImageHDU):return 3*size*size*4
    shape=list(hdu.shape);tiles=list(hdu.tile_shape)
    if len(tiles)!=3 or any(not isinstance(v,Integral) or isinstance(v,bool) or v<=0 for v in tiles):
        raise ValueError('Explicit positive compressed tile dimensions required')
    tiles=[int(v) for v in tiles]
    extents=[]
    for dim,tile,lo,hi in zip(shape,tiles,(0,y,x),(3,y+size,x+size)):
        extents.append(min(dim,((hi-1)//tile+1)*tile)-(lo//tile)*tile)
    estimated=4*math.prod(extents)
    if estimated>MAX_COMPRESSED_SECTION_BYTES:
        raise ValueError('Compressed tile block exceeds the supported bounded comparison working set; preserve the source and use a lossless row-tiled publication')
    return estimated


@contextmanager
def _resources():
    """Keep the processing/cancellation error if resource closing also fails."""
    stack = ExitStack(); failure = None
    try:
        yield stack
    except BaseException as exc:
        failure = exc
    finally:
        try:
            stack.close()
        except BaseException as exc:
            if failure is None: failure = exc
            else: failure.add_note('Paired sampling resource close: '+str(exc))
    if failure is not None: raise failure


def sample_paired_color(job, artifact, bundle, request):
    start = time.perf_counter(); cpu = time.process_time(); job.check_cancel()
    req = normalize_background_request(request)
    d = deepcopy(bundle['descriptor_base'])
    request_sha = hashlib.sha256(_json(dict(background=req, comparison=bundle['comparison'],
        frame_binding_sha256=d['frame_binding_sha256'])).encode()).hexdigest()
    d['request_sha256'] = request_sha
    d = validate_paired_descriptor(d)
    if hashlib.sha256(_json(bundle['frame_evidence']).encode()).hexdigest() != d['frame_binding_sha256']:
        raise ValueError('Paired frame evidence differs from its reviewed binding')
    stages = bundle['stages']; by_id = {s['stage_id']:s for s in stages}
    if len(by_id) != len(stages) or len(stages) != len(d['stages']):
        raise ValueError('Paired sources differ from the exact stage descriptor')
    for sd in d['stages']:
        if sd != {k:by_id[sd['stage_id']][k] for k in sd}:
            raise ValueError('Resolved stage differs from its source/frame descriptor')
    current = by_id[bundle['current_stage_id']]
    if (artifact['layout'] != 'RGB' or current['ref'] != job.config['poststack_parent'] or
        any(current[k] != artifact[k] for k in ('path','sha256','spatial_shape','signal_linearity'))):
        raise ValueError('Comparison must contain the current audited RGB quality source')
    offset = current['array_offset_xy']; common = d['comparison_rect']
    patches = _patches(artifact['spatial_shape'], req)
    selected = []; omitted = []
    for template in patches:
        b = template['bounds']; bounds = dict(b, x=b['x']+offset[0], y=b['y']+offset[1])
        reasons = list(template['rejection_reasons'])
        if not (common['x'] <= bounds['x'] and common['y'] <= bounds['y'] and
                bounds['x']+bounds['width'] <= common['x']+common['width'] and
                bounds['y']+bounds['height'] <= common['y']+common['height']):
            reasons.append('whole_patch_outside_common_stage_overlap')
        row = dict(id=template['id'], current_bounds=b, common_bounds=bounds, reasons=reasons)
        (omitted if reasons else selected).append(row)
    prepared = []; sources = {}; opened_files = {}
    read_seconds = 0.; color_seconds = 0.; retained_bytes = 0; visits = 0; max_section_bytes = 0
    try:
        with _resources() as stack:
            for stage in stages:
                job.check_cancel()
                source = dict(id=stage['artifact_id'], path=stage['path'], sha256=stage['sha256'],
                    spatial_shape=stage['spatial_shape'], signal_linearity=stage['signal_linearity'], layout='RGB')
                path, before, audit_sha = _source(job, source)
                # Reuse the publication's explicit known primary/q0 profile.
                profile = image_representation(path, stage['image_hdu'])
                raw = stack.enter_context(path.open('rb'))
                opened = _identity(os.fstat(raw.fileno()))
                if not _same(before, opened): raise ValueError('Paired source changed before FITS open')
                hdus = stack.enter_context(fits.open(raw, mode='readonly', memmap=False, lazy_load_hdus=True))
                hdu = select_image_hdu(hdus, stage['image_hdu']); header = hdu.header
                if (list(hdu.shape) != [3,*stage['spatial_shape']] or header.get('BITPIX') != -32 or
                    header.get('BSCALE',1) != 1 or header.get('BZERO',0) != 0 or header.get('GROUPS',False)):
                    raise ValueError('Paired RGB shape/Float32 storage differs from reviewed publication')
                key = stage['stage_id']; opened_files[key] = (path, before, raw, hdu)
                sources[key] = dict(path=str(path), sha256=stage['sha256'], image_hdu=stage['image_hdu'],
                    representation=profile, before=before, opened=opened, audit_json_sha256=audit_sha,
                    header_sha256=hashlib.sha256(header.tostring().encode('ascii')).hexdigest())
            for patch in selected:
                pixels = {}; bounds = patch['common_bounds']; size = bounds['width']
                for stage in stages:
                    job.check_cancel(); key = stage['stage_id']; hdu = opened_files[key][3]
                    x = bounds['x']-stage['array_offset_xy'][0]; y = bounds['y']-stage['array_offset_xy'][1]
                    max_section_bytes=max(max_section_bytes,_section_bytes(hdu,x,y,size))
                    tick = time.perf_counter()
                    pixels[key] = np.asarray(hdu.section[:, y:y+size, x:x+size], dtype=np.float64)
                    if pixels[key].shape != (3,size,size): raise ValueError('Decoded paired patch has an unexpected shape')
                    read_seconds += time.perf_counter()-tick; visits += pixels[key].size
                tick = time.perf_counter()
                item = prepare_paired_color_patch(pixels, patch_id=patch['id'], bounds=bounds,
                    descriptor=d, check_cancel=job.check_cancel)
                prepared.append(item)
                retained_bytes += sum(s['pixels'].nbytes for s in item['stages'].values() if s['pixels'] is not None)
                item = None; pixels.clear(); color_seconds += time.perf_counter()-tick
            tick = time.perf_counter()
            result = summarize_paired_color_patches(prepared, descriptor=d, check_cancel=job.check_cancel)
            prepared.clear(); color_seconds += time.perf_counter()-tick
            for key,(path,before,raw,hdu) in opened_files.items():
                closed = _identity(os.fstat(raw.fileno())); after = _identity(path.stat())
                if not _same(before,closed) or not _same(before,after):
                    raise ValueError('Paired source structural identity changed during sampling')
                sources[key].update(after_fd=closed,after_path=after)
        job.check_cancel()
        # A second path check follows closure. Whole source content is checked
        # by the caller's final Job audit before immutable report publication.
        for key,(path,before,_,_) in opened_files.items():
            if not _same(before,_identity(path.stat())): raise ValueError('Paired source changed after close')
        for source in sources.values():
            for role in ('before','opened','after_fd','after_path'):
                source[role] = {k:str(v) for k,v in source[role].items()}
        result['patch_selection'] = dict(basis='unchanged current primary displayed grid; whole common patches only',
            requested_count=len(patches), user_excluded_count=sum(bool(p['rejection_reasons']) for p in patches),
            outside_common_count=sum('whole_patch_outside_common_stage_overlap' in p['reasons'] for p in omitted),
            compared_count=len(selected), omitted=omitted)
        result['sampling_receipt'] = dict(policy=POLICY, sources=sources, request_sha256=request_sha,
            identity_integer_encoding='exact_decimal_strings', science_pixels_modified=False,
            frame_binding_sha256=d['frame_binding_sha256'], sample_visits=visits,
            retained_vector_bytes=retained_bytes, memory_scope='Retained vectors only, not peak process RSS',
            largest_decoded_section_block_bytes=max_section_bytes,compressed_section_limit_bytes=MAX_COMPRESSED_SECTION_BYTES,
            timing_seconds=dict(wall=time.perf_counter()-start,cpu=time.process_time()-cpu,
                patch_read=read_seconds,color_statistics=color_seconds),
            versions=dict(astropy=astropy.__version__,numpy=np.__version__,scipy=scipy_version),
            integrity_scope='Current complete Job source audit plus structural IO guards; final full source audit required before publication')
        _json(result)
        return result
    finally:
        prepared.clear(); opened_files.clear()
