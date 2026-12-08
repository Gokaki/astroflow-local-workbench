"""All registered inputs' observed support; never infers coverage from a stack.

Zeros are conservatively unsupported, including interior zeros. This proves
observed finite/nonzero support, not a native interpolation footprint or equal
statistical weight. No scientific image is written or modified here.
"""
from workbench_config import configured_path
from pathlib import Path
import math
import time
import numpy as np
from astropy.io import fits
try:
    from .provenance import atomic_json, sha256_file, utc_now
    from .resources import heavy_stage, require_disk, ResourceCancelled
except ImportError:
    from provenance import atomic_json, sha256_file, utc_now
    from resources import heavy_stage, require_disk, ResourceCancelled

POLICY = 'registered-observed-support-v1'
ROWS = 128


class IntegrationCoverageError(RuntimeError):
    pass


def _cancel(event):
    if event is not None and event.is_set():
        raise ResourceCancelled('Integration coverage assessment cancelled; evidence retained')


def _stat(path):
    s = path.stat()
    return dict(device=s.st_dev, inode=s.st_ino, bytes=s.st_size,
                mtime_ns=s.st_mtime_ns, ctime_ns=s.st_ctime_ns)


def _content_identity(stat):
    # macOS metadata services can change xattrs/ctime after a fresh file write.
    # Full SHA plus inode/device/size/mtime binds pixels without equating a
    # metadata-only ctime event to a scientific content change.
    return tuple(stat[k] for k in ('device','inode','bytes','mtime_ns'))


def _snapshot(path):
    before = _stat(path)
    digest = sha256_file(path)
    after = _stat(path)
    if _content_identity(before) != _content_identity(after):
        raise IntegrationCoverageError('Registered source changed while hashing: ' + str(path))
    return {'path': str(path), 'sha256': digest, 'stat': before}


def _shape(header):
    ndim = int(header.get('NAXIS', 0))
    if ndim not in (2, 3):
        raise IntegrationCoverageError('Registered inputs must be mono or planar RGB FITS')
    shape = tuple(int(header['NAXIS' + str(i)]) for i in range(ndim, 0, -1))
    if min(shape) <= 0 or (ndim == 3 and shape[0] not in (1, 3)):
        raise IntegrationCoverageError('Unsupported registered image geometry')
    return shape


def _roi(value, height, width):
    if value is None:
        return None
    if isinstance(value, dict):
        value = [value.get(k) for k in ('x', 'y', 'width', 'height')]
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ValueError('target_roi must be [x,y,width,height] in registered FITS array coordinates')
    if any(isinstance(v, bool) or not isinstance(v, (int, np.integer)) for v in value):
        raise ValueError('target_roi coordinates must be integers')
    x, y, w, h = map(int, value)
    if min(x, y) < 0 or min(w, h) <= 0 or x+w > width or y+h > height:
        raise ValueError('target_roi lies outside the registered reference canvas')
    return x, y, w, h


def _choose_rectangle(counts, required, roi, cancel_event):
    """Largest all-true block rectangle; exact pixels for images <=1024 short side.

    Large images use conservative 8x8 all-pixel blocks, not subsampling. Partial
    final blocks are excluded unless the entire image has complete support.
    """
    height, width = counts.shape
    step = 8 if min(height, width) > 1024 else 1
    # Fast identity only after checking every pixel.
    full = True
    for y in range(0, height, ROWS):
        _cancel(cancel_event)
        if not np.all(counts[y:y+ROWS] == required):
            full = False
            break
    if full:
        return (0, 0, width, height), step, True
    gh, gw = height//step, width//step
    if gh == 0 or gw == 0:
        raise IntegrationCoverageError('No complete support blocks remain')
    heights = np.zeros(gw, dtype=np.int32)
    best, best_area = None, 0
    for gy in range(gh):
        _cancel(cancel_event)
        block = np.asarray(counts[gy*step:(gy+1)*step, :gw*step]) == required
        row = block.reshape(step, gw, step).all(axis=(0, 2))
        heights = np.where(row, heights+1, 0)
        stack = []
        for gx in range(gw+1):
            current = int(heights[gx]) if gx < gw else 0
            start = gx
            while stack and stack[-1][1] > current:
                sx, sh = stack.pop()
                start = sx
                rect = (sx*step, (gy-sh+1)*step, (gx-sx)*step, sh*step)
                x, y, w, h = rect
                if roi:
                    rx, ry, rw, rh = roi
                    if x > rx or y > ry or x+w < rx+rw or y+h < ry+rh:
                        continue
                area = w*h
                if area > best_area:
                    best_area, best = area, rect
            if current > 0 and (not stack or stack[-1][1] < current):
                stack.append((start, current))
    if best is None:
        raise IntegrationCoverageError('No all-input-support rectangle contains the protected target ROI' if roi else 'No all-input-support rectangle exists')
    return best, step, False


def assess_integration_coverage(paths, work_dir, cancel_event=None,
                                minimum_retained_fraction=.5, target_roi=None):
    """Return immutable SHA-bound crop receipt, retaining full support counts.

    native_crop=[x, H-array_y-height, width, height] is Siril's bottom-origin
    crop convention; array_offset=[x,array_y] is Astropy/FITS array indexing.
    target_roi uses the latter reference canvas. Call BEFORE every DBE on a
    raw integration; this does not verify cross-channel astrometric alignment.
    A fresh nonexistent work_dir is mandatory. Raises on insufficient retained
    field, invalid ROI, input mutation, noncommon geometry or cancellation.
    """
    if not isinstance(minimum_retained_fraction, (int, float)) or isinstance(minimum_retained_fraction, bool) or not math.isfinite(minimum_retained_fraction) or not 0 < minimum_retained_fraction <= 1:
        raise ValueError('minimum_retained_fraction must be in (0,1]')
    paths = [Path(p).resolve(strict=True) for p in paths]
    if not paths or len(paths) > 65535:
        raise ValueError('Expected 1..65535 registered input frames')
    if len(set(paths)) != len(paths):
        raise ValueError('Repeated registered path cannot count as an independent frame')
    work = Path(work_dir).resolve()
    archive = configured_path('ARCHIVE', 'inputs').resolve()
    if work == archive or archive in work.parents:
        raise ValueError('Evidence must be written outside the read-only astronomy archive')
    if any(p == work or work in p.parents for p in paths):
        raise ValueError('Source inputs must be outside the fresh evidence directory')
    work.mkdir(parents=True, exist_ok=False)
    receipt_path = work/'integration-coverage.json'
    result = {'ok': False, 'policy': POLICY, 'created': utc_now(),
              'scope': 'observed full-resolution finite/nonzero registered pixels; not native interpolation footprints, equal weights, or rejection-map coverage',
              'support_definition': 'mono finite and nonzero; planar RGB all planes finite and at least one plane nonzero; interior zero holes are not filled',
              'frame_count': len(paths), 'sources': [], 'receipt': str(receipt_path),
              'target_roi_array': target_roi, 'minimum_retained_fraction': minimum_retained_fraction}
    started = time.monotonic()
    counts = None
    try:
        with heavy_stage(cancel_event=cancel_event, label='Registered frame common coverage'):
            identities = set()
            geometry = None
            for path in paths:
                _cancel(cancel_event)
                source = _snapshot(path)
                identity = (source['stat']['device'], source['stat']['inode'])
                if identity in identities:
                    raise IntegrationCoverageError('Same registered file object was supplied more than once')
                identities.add(identity)
                with fits.open(path, mode='readonly', memmap=False, lazy_load_hdus=True) as hdus:
                    hdu = hdus[0]
                    shape = _shape(hdu.header)
                    if geometry is None:
                        geometry = shape
                        height, width = shape[-2:]
                        roi = _roi(target_roi, height, width)
                        result['target_roi_array'] = list(roi) if roi else None
                        require_disk(height*width*2 + 1024*1024, path=work)
                        counts = np.lib.format.open_memmap(work/'support-counts.npy', mode='w+', dtype=np.uint16, shape=(height, width))
                        counts[:] = 0
                    elif shape != geometry:
                        raise IntegrationCoverageError('All registered frame dimensions and channel layouts must match')
                    supported = nonfinite = 0
                    for y in range(0, height, ROWS):
                        _cancel(cancel_event)
                        key = (slice(y,min(y+ROWS,height)),slice(None)) if len(shape)==2 else (slice(None),slice(y,min(y+ROWS,height)),slice(None))
                        block = np.asarray(hdu.section[key])
                        finite = np.isfinite(block)
                        nonfinite += int(block.size-np.count_nonzero(finite))
                        valid = finite & (block != 0) if len(shape)==2 else finite.all(axis=0) & np.any(block != 0, axis=0)
                        supported += int(np.count_nonzero(valid))
                        counts[y:y+valid.shape[0]] += valid
                    source.update(shape=list(shape), planes=1 if len(shape)==2 else shape[0], supported_pixels=supported,
                                  unsupported_pixels=height*width-supported, nonfinite_samples=nonfinite)
                    result['sources'].append(source)
            counts.flush()
            global_min = len(paths)
            common_pixels = 0
            for y in range(0,height,ROWS):
                _cancel(cancel_event)
                block = counts[y:y+ROWS]
                global_min = min(global_min,int(block.min()))
                common_pixels += int(np.count_nonzero(block == len(paths)))
            result.update(input_shape=list(geometry), spatial_shape=[height,width],
                          counts_path=str(work/'support-counts.npy'), global_minimum_support=global_min,
                          common_supported_pixels=common_pixels, common_supported_fraction=common_pixels/(height*width))
            if roi:
                rx, ry, rw, rh = roi
                for yy in range(ry,ry+rh,ROWS):
                    _cancel(cancel_event)
                    if not np.all(counts[yy:min(yy+ROWS,ry+rh),rx:rx+rw] == len(paths)):
                        raise IntegrationCoverageError('Protected target ROI contains pixels unsupported by at least one registered frame')
            rect, step, identity = _choose_rectangle(counts,len(paths),roi,cancel_event)
            x,y,w,h = rect
            fraction = w*h/(height*width)
            result.update(array_crop=[x,y,w,h], array_offset=[x,y], native_crop=[x,height-y-h,w,h],
                          output_shape=([geometry[0]] if len(geometry)==3 else [])+[h,w],
                          retained_fraction=fraction, rectangle_algorithm='histogram maximal rectangle on all-true blocks',
                          block_size=step, exact_global_maximum=(step==1 or identity),
                          partial_edge_blocks_excluded=not identity and step>1)
            crop_min = len(paths)
            for yy in range(y,y+h,ROWS):
                _cancel(cancel_event)
                crop_min = min(crop_min,int(counts[yy:min(yy+ROWS,y+h),x:x+w].min()))
            result['minimum_support_in_crop'] = crop_min
            if crop_min != len(paths):
                raise IntegrationCoverageError('Internal error: chosen rectangle is not supported by every input')
            if fraction < minimum_retained_fraction:
                raise IntegrationCoverageError(f'Common registered coverage retains {fraction:.4f}, below {minimum_retained_fraction:.4f}')
            # Rebind every source after every read, before a receipt can be successful.
            for source in result['sources']:
                _cancel(cancel_event)
                after = _snapshot(Path(source['path']))
                source['sha256_after'] = after['sha256']
                source['stat_after'] = after['stat']
                source['metadata_ctime_changed'] = after['stat']['ctime_ns'] != source['stat']['ctime_ns']
                if after['sha256'] != source['sha256'] or _content_identity(after['stat']) != _content_identity(source['stat']):
                    raise IntegrationCoverageError('Registered input changed during coverage assessment: '+source['path'])
            result['ok'] = True
            result['validation'] = 'full-resolution crop count equals every supplied registered frame; full SHA and file identities unchanged'
    except Exception as exc:
        result['error'] = str(exc)
        result['error_type'] = type(exc).__name__
        raise
    finally:
        if counts is not None:
            counts.flush()
        result['elapsed_seconds'] = time.monotonic()-started
        atomic_json(receipt_path,result,immutable=True)
    return result
