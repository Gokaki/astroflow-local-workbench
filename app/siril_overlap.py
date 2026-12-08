"""Native Siril1.4.4 overlap normalization on a registered pair.

Future caller owns heavy permit/all7 and source selection. This module never
launches a standalone process; only the supplied job.siril may execute native.
Native zero-padding and Float32 output-clamping semantics are explicit.
"""
from pathlib import Path
import hashlib
import json
import math
import re
import time
import numpy as np
from astropy.io import fits
from provenance import atomic_json, utc_now

POLICY = 'siril144-two-registered-bbox-overlap-addscale-feather-v1'
QUALIFICATIONS = [
 'Support is inferred from native scientific nonzero padding; true zeros cannot be distinguished from missing data. Not an independent raw/kernel mask.',
 'Overlap additive-with-scaling matches native location/scale statistics, not stellar photometric throughput or absolute sky background.',
 'Siril1.4.4 Float32 stack output clamps to [0,1]; input range checking does not prove normalization caused no new clipping. No stack noclamp option is claimed.',
 'Two supplied tiles are not two raw exposures or a uniform exposure duration across the mosaic.',
 'Integer placement/cropping adds no geometric interpolation; prior registration limitations and original calibration qualifications remain.',
]


def placement(canvas_shape, rectangle):
    """Array top-origin crop -> original canvas native bottom-origin H."""
    if (len(canvas_shape) != 2 or any(type(n) is not int or n < 1 for n in canvas_shape)
            or len(rectangle) != 4 or any(type(n) is not int for n in rectangle)):
        raise ValueError('Integer canvas/crop geometry required')
    height, width = canvas_shape
    x, y, w, h = rectangle
    if min(x, y) < 0 or min(w, h) < 1 or x+w > width or y+h > height:
        raise ValueError('Crop outside source canvas')
    return [[1, 0, x], [0, 1, height-h-y], [0, 0, 1]]


def maximize_mapping(canvas_shape, rectangles):
    """Exact scale1 integer branch of tagged stack_open_all_files, incl +1."""
    if len(rectangles) != 2:
        raise ValueError('Two rectangles required')
    matrices = [placement(canvas_shape, r) for r in rectangles]
    xmin = min(h[0][2] for h in matrices)
    ymin = min(h[1][2] for h in matrices)
    xmax = max(h[0][2]+r[2] for h, r in zip(matrices, rectangles))
    ymax = max(h[1][2]+r[3] for h, r in zip(matrices, rectangles))
    if all(h == [[1,0,0],[0,1,0],[0,0,1]] for h in matrices):
        raise ValueError('All identity placements disable native maximize/overlap_norm; no fake shift will be added')
    return {'canvas_shape': list(canvas_shape), 'shape': [ymax-ymin+1, xmax-xmin+1],
            'array_origin_xy': [xmin, canvas_shape[0]-1-ymax],
            'native_bounds': [xmin, ymin, xmax, ymax],
            'native_offset_xy': [xmin, -ymin], 'matrices': matrices,
            'extra_padding': 'Tagged +1 framing adds a top row and right column relative to integer crop bounding union; not a measured sky shift.'}


def sequence_text(rectangles, mapping):
    lines = ["S 'tiles_' 1 2 2 5 0 6 1 0 0", 'L 1']
    lines += [f'I {i} 1 {r[2]},{r[3]}' for i, r in enumerate(rectangles, 1)]
    for h in mapping['matrices']:
        tokens = ' '.join(str(v) for row in h for v in row)
        lines.append('R0 0 0 0 0 0 0 H '+tokens)
    return '\n'.join(lines)+'\n'


def _geometry_records(text):
    return [' '.join(line.split()) for line in text.splitlines()
            if line.split() and line.split()[0] in {'S', 'L', 'I', 'R0'}]


def _quote(value):
    text = str(value)
    if any(c in text for c in ('"', '\n', '\r', '\x00')):
        raise ValueError('Unsupported native path character')
    return '"'+text+'"'


def _seal(path, cancel):
    path = Path(path).resolve(strict=True)
    before = path.stat();digest = hashlib.sha256()
    with path.open('rb') as stream:
        while True:
            cancel();block = stream.read(4*1024**2)
            if not block:break
            digest.update(block)
    after = path.stat()
    stable = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
    if stable(before) != stable(after):
        raise RuntimeError('Artifact changed during content hashing: '+str(path))
    return dict(path=str(path), sha256=digest.hexdigest(), device=after.st_dev,
                inode=after.st_ino, bytes=after.st_size, mtime_ns=after.st_mtime_ns,
                observed_ctime_ns=after.st_ctime_ns)


def _same(a, b):
    return all(a[k] == b[k] for k in ('path','sha256','device','inode','bytes','mtime_ns'))


def _header(hdu):
    h = hdu.header
    if (h.get('NAXIS') != 2 or h.get('BITPIX') != -32
            or float(h.get('BSCALE',1)) != 1 or float(h.get('BZERO',0)) != 0):
        raise ValueError('Only unscaled mono Float32 primary FITS supported')
    shape = list(hdu.shape)
    if len(shape) != 2 or min(shape) < 32 or math.prod(shape) > 250_000_000:
        raise ValueError('Unsupported image dimensions/capacity')
    return shape


def _bbox(path, cancel):
    count = zeros = 0;lo = math.inf;hi = -math.inf
    with fits.open(path, mode='readonly', memmap=True) as hdus:
        hdu = hdus[0];shape = _header(hdu);height, width = shape
        x0, y0, x1, y1 = width, height, -1, -1
        for y in range(0,height,128):
            cancel();a = np.asarray(hdu.section[y:min(y+128,height),:])
            if not np.isfinite(a).all():raise ValueError('Nonfinite source SCI')
            lo = min(lo,float(a.min()));hi = max(hi,float(a.max()))
            nz = a != 0
            rows = np.flatnonzero(nz.any(axis=1));cols = np.flatnonzero(nz.any(axis=0))
            n = int(np.count_nonzero(nz));count += n;zeros += a.size-n
            if len(rows):
                x0 = min(x0,int(cols[0]));x1 = max(x1,int(cols[-1]))
                y0 = min(y0,y+int(rows[0]));y1 = max(y1,y+int(rows[-1]))
        if not count:raise ValueError('Empty nonzero domain')
        if lo < 0 or hi > 1:raise ValueError('This native overlap-normalization family requires source SCI within [0,1]; no rescale/clip applied')
        return dict(shape=shape,array_rectangle=[x0,y0,x1-x0+1,y1-y0+1],
                    nonzero_count=count,zero_count=zeros,minimum=lo,maximum=hi,
                    unit=str(hdu.header.get('BUNIT') or '').strip() or None,
                    filter=str(hdu.header.get('FILTER') or '').strip() or None)


def _copy_crop(source, destination, metadata, cancel):
    x,y,w,h = metadata['array_rectangle']
    header = fits.Header(dict(SIMPLE=True,BITPIX=-32,NAXIS=2,NAXIS1=w,NAXIS2=h,AF_LIN=True))
    if metadata['unit'] is not None:header['BUNIT'] = metadata['unit']
    if metadata['filter'] is not None:header['FILTER'] = metadata['filter']
    header['HISTORY'] = 'Unchanged Float32 bbox crop of registered tile; no interpolation or celestial WCS assertion.'
    writer = fits.StreamingHDU(str(destination),header)
    try:
        with fits.open(source,mode='readonly',memmap=True) as hdus:
            for row in range(y,y+h,128):
                cancel();a = np.asarray(hdus[0].section[row:min(row+128,y+h),x:x+w],dtype=np.float32)
                if not np.isfinite(a).all():raise ValueError('Source changed to nonfinite during crop')
                writer.write(a)
        if not writer.writecomplete:raise RuntimeError('Incomplete cropped donor')
    finally:writer.close()


def _output_stats(path, shape, cancel):
    result = dict(shape=shape,finite_count=0,zero_count=0,one_count=0,
                  minimum=math.inf,maximum=-math.inf)
    with fits.open(path,mode='readonly',memmap=True) as hdus:
        if _header(hdus[0]) != shape:raise RuntimeError('Native maximize dimensions differ from predeclared tagged mapping')
        for y in range(0,shape[0],128):
            cancel();a = np.asarray(hdus[0].section[y:min(y+128,shape[0]),:])
            if not np.isfinite(a).all():raise RuntimeError('Nonfinite native merge output')
            result['finite_count'] += a.size
            result['zero_count'] += int(np.count_nonzero(a == 0));result['one_count'] += int(np.count_nonzero(a == 1))
            result['minimum'] = min(result['minimum'],float(a.min()));result['maximum'] = max(result['maximum'],float(a.max()))
    if result['minimum'] == result['maximum']:raise RuntimeError('Native merge output is constant; normalization not accepted')
    if result['minimum'] < 0 or result['maximum'] > 1:raise RuntimeError('Native output outside declared clamped family')
    return result


def prepare_overlap_pair(job, paths, workdir, feather=64):
    """Prepare cropped donor sequence and run one native stack via existing job.

    Call only under the caller's shared heavy permit/all7/source audit. Returns
    actual cropped-union mapping, not a promise of original-canvas dimensions.
    All failure files remain. Source-after errors never replace a first error.
    """
    if type(paths) not in (list,tuple) or len(paths) != 2:
        raise ValueError('Exactly two registered FITS sources required')
    if type(feather) is not int or not 0 <= feather <= 2000:
        raise ValueError('Feather must be integer0..2000')
    sources = [Path(p).resolve(strict=True) for p in paths]
    if sources[0] == sources[1]:raise ValueError('Distinct tiles required')
    work = Path(workdir).resolve();owned = Path(job.dir).resolve(strict=True)
    if work == owned or not work.is_relative_to(owned):raise ValueError('Fresh work directory must be below this job')
    work.mkdir(parents=True,exist_ok=False)
    receipt = work/'overlap-receipt.json'
    record = dict(policy=POLICY,status='preparing',started=utc_now(),sources=[],
                  feather=feather,qualifications=list(QUALIFICATIONS),no_new_geometric_interpolation=True)
    tracked = {};failure = None;start = time.monotonic()
    try:
        for index,p in enumerate(sources,1):
            before = _seal(p,job.check_cancel);tracked['source'+str(index)] = before
            meta = _bbox(p,job.check_cancel)
            record['sources'].append(dict(before=before,measurement=meta))
        measurements = [r['measurement'] for r in record['sources']]
        if measurements[0]['shape'] != measurements[1]['shape']:raise ValueError('Sources must already share the same canvas')
        if measurements[0]['unit'] != measurements[1]['unit']:raise ValueError('Tile intensity units differ')
        filters = [m['filter'] for m in measurements]
        if all(filters) and filters[0].casefold() != filters[1].casefold():raise ValueError('Known tile FILTER values differ')
        rectangles = [m['array_rectangle'] for m in measurements]
        mapping = maximize_mapping(measurements[0]['shape'],rectangles);record['mapping'] = mapping
        for index,(p,meta) in enumerate(zip(sources,measurements),1):
            dest = work/f'tiles_{index:05d}.fit';_copy_crop(p,dest,meta,job.check_cancel)
            seal = _seal(dest,job.check_cancel);tracked['donor'+str(index)] = seal
            record['sources'][index-1]['cropped_donor'] = seal
            record['sources'][index-1]['copy_method'] = 'Float32-to-Float32 row copy with no arithmetic; not whole-FITS-byte identity'
        seq = work/'tiles_.seq';expected = sequence_text(rectangles,mapping);seq.write_text(expected)
        record['sequence_before'] = _seal(seq,job.check_cancel)
        output = work/'overlap_linear.fit'
        command = 'stack tiles_ rej none -norm=addscale -overlap_norm -feather='+str(feather)+' -maximize -32b '+_quote('-out='+str(output))
        record['command'] = command
        # Content-bound inputs must still match after preparation, before native.
        for before in tracked.values():
            if not _same(before,_seal(before['path'],job.check_cancel)):raise RuntimeError('Source/donor changed before native')
        job.siril('overlap_stack',['cd '+_quote(work),command,'close'],cwd=work)
        log = work/'siril.log'
        if not log.is_file():raise RuntimeError('Missing owned native log')
        text = log.read_text(errors='replace')
        if ('Cannot compute overlap statistics' in text or 'Maximize framing will be ignored' in text
                or 'Forcing to maximize' in text):
            raise RuntimeError('Native disabled or changed the declared framing/overlap policy')
        required = {
            'normalization': r'Input normalization \.+\s+additive \+ scaling \(overlaps\)',
            'overlap_computation': r'Computing normalization on overlaps',
            'rejection': r'Pixel rejection \.+\s+none',
            'weighting': r'Image weighting \.+\s+disabled',
            'output_normalization': r'Output normalization \.+\s+disabled',
        }
        if feather:
            required['feather'] = r'Feathering \.+\s+over\s+'+str(feather)+r' pixels'
        evidence = {key: bool(re.search(pattern,text)) for key,pattern in required.items()}
        record['native_option_evidence'] = evidence
        if not all(evidence.values()):raise RuntimeError('Required native option/log evidence missing; retain raw log, do not infer normalization')
        record['native_log'] = _seal(log,job.check_cancel)
        runner = work/'siril.log.runner.json';record['native_runner'] = _seal(runner,job.check_cancel)
        runtime = json.loads(runner.read_text())
        if runtime.get('returncode') != 0 or runtime.get('descendant_drain',{}).get('inspection_status') != 'verified' or runtime['descendant_drain'].get('remaining_members') != []:
            raise RuntimeError('Native return/drain unverified')
        if _geometry_records(seq.read_text()) != _geometry_records(expected):raise RuntimeError('Native sequence membership/placement changed')
        record['sequence_after'] = _seal(seq,job.check_cancel)
        record['normalization_evidence'] = 'Raw owned native log and post-stack sequence including any native O/M cache records; no invented full-precision coefficients.'
        record['output_stats'] = _output_stats(output,mapping['shape'],job.check_cancel)
        record['output'] = _seal(output,job.check_cancel)
        record.update(status='completed_with_qualifications',native_normalization='additive_with_scaling_on_nonzero_overlap',
                      output_clamping='native Float32 [0,1] clamp; actual pre-clamp endpoint count not exported by this helper')
    except BaseException as exc:
        failure = exc;record.update(status='failed',error=str(exc),error_type=type(exc).__name__)
    finally:
        record['after_audits'] = []
        for label,before in tracked.items():
            try:
                after = _seal(before['path'],lambda:None);unchanged = _same(before,after)
                record['after_audits'].append(dict(label=label,after=after,unchanged=unchanged))
                if not unchanged:raise RuntimeError('Source/cropped donor changed: '+label)
            except BaseException as exc:
                record.setdefault('after_audit_errors',[]).append(dict(label=label,error=str(exc)))
                if failure is None:failure = exc;record.update(status='failed',error=str(exc),error_type=type(exc).__name__)
        record.update(finished=utc_now(),elapsed_seconds=time.monotonic()-start)
        try:
            atomic_json(receipt,record,immutable=True)
        except BaseException as exc:
            # Do not replace the original processing/source exception on a
            # secondary receipt failure; atomic_json retains any pending file.
            if failure is None:failure = exc
    if failure is not None:raise failure
    return dict(output=record['output']['path'],receipt=str(receipt),receipt_sha256=_seal(receipt,job.check_cancel)['sha256'],
                mapping=record['mapping'],qualifications=list(QUALIFICATIONS))
