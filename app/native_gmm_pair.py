"""Domain-bound native GMM pair, using the public stellar measurement boundary.

One source/domain-bound same-band pair -> stock native GMM. Caller owns the
existing heavy permit, all-seven admission, source inventory, Job lifecycle,
fresh private PI host/drain, and final publication. No PMM/vendor code.
"""
from contextlib import contextmanager
from pathlib import Path
import hashlib
import math
import re
import time
import numpy as np
from astropy.io import fits
from provenance import atomic_json, utc_now
from resources import require_disk
from siril_overlap import _seal, _same
from siril_compressed_overlap import _reader
from masked_siril_overlap import _sources, _mask, _block
from native_mosaic_merge import normalize_request, render_native_merge
from native_mosaic_jobs import _native

POLICY = 'domain-bound-public-photometry-native-gmm-pair-v1'
RADIOMETRY_POLICY = 'public-stellar-scale-relative-zero-v1'
STAGE = 'F32(F64(F32(m*F64(raw)))-k)'
QUALIFICATIONS = [
    'Native GMM instrumental output gauge is unverified; no inverse input gain is applied to its output.',
    'Relative stellar scale and a constant overlap zero do not establish an absolute sky, response, flat or spatial background model.',
    'Exterior padding is zeroed only outside the independent input domains; positive supported input is required by native GMM transparency.',
    'Native composition mask is a blending diagnostic, not an independent exposure/kernel support certificate.',
    'No geometry/calibration/physical photometry acceptance is conferred by this merge; preserve upstream qualifications.',
]


def _sha(value):
    if not isinstance(value, str) or re.fullmatch('[0-9a-f]{64}', value) is None:
        raise ValueError('Expected lowercase whole-file SHA256 required')
    return value


def _request(sources, shape, grid_sha256, band, radiometry, parameters):
    sources = _sources(sources)
    if (not isinstance(shape, list) or len(shape) != 2 or
            any(type(n) is not int or n < 32 for n in shape) or math.prod(shape) > 250_000_000):
        raise ValueError('Bounded common mono canvas required')
    _sha(grid_sha256)
    if not isinstance(band, str) or re.fullmatch('[A-Za-z0-9_-]{1,24}', band) is None:
        raise ValueError('Explicit same-filter band required')
    keys = {'policy', 'sources', 'grid_sha256', 'band', 'multiplier', 'sky_offset',
            'relative_offset', 'evidence', 'stage'}
    if not isinstance(radiometry, dict) or set(radiometry) != keys:
        raise ValueError('Server-produced radiometry record required')
    r = radiometry
    if (r['policy'] != RADIOMETRY_POLICY or r['sources'] != sources or
            r['grid_sha256'] != grid_sha256 or r['band'] != band or r['stage'] != STAGE):
        raise ValueError('Radiometry stage/source/domain/grid binding differs')
    for key in ('multiplier', 'sky_offset'):
        values = r[key]
        if (not isinstance(values, list) or len(values) != 2 or
                any(type(v) not in (int, float) or not math.isfinite(v) for v in values)):
            raise ValueError('Two finite typed radiometric scalars required')
    if any(v <= 0 for v in r['multiplier']):
        raise ValueError('Stellar multipliers must be positive')
    if r['relative_offset'] not in ('none', 'reviewed_overlap_constant'):
        raise ValueError('Unsupported relative zero policy')
    if r['relative_offset'] == 'none' and r['sky_offset'] != [0, 0]:
        raise ValueError('No-offset policy must have exact zero offsets')
    if not isinstance(r['evidence'], list) or not r['evidence']:
        raise ValueError('Canonical measurement evidence cannot be omitted')
    for row in r['evidence']:
        if not isinstance(row, dict) or set(row) != {'path', 'sha256'}:
            raise ValueError('Exact measurement evidence path/seal required')
        if not isinstance(row['path'], str) or not Path(row['path']).is_absolute():
            raise ValueError('Absolute server-owned evidence path required')
        _sha(row['sha256'])
    # Reuse existing public native parameter validation; no native launch here.
    sentinel = '/__owned_request_validation__/'
    normalized = normalize_request(dict(
        inputs=[dict(path=sentinel+str(i)+'.fit', sha256=s['sha256'],
                     signal_linearity='linear', grid_sha256=grid_sha256) for i, s in enumerate(sources)],
        output=sentinel+'out.fit', mask_output=sentinel+'mask.fit', receipt=sentinel+'receipt.json',
        shape=shape, band=band, parameters=parameters, qualifications=[]))
    return sources, normalized['parameters']


@contextmanager
def _stream(path, header):
    writer = fits.StreamingHDU(str(path), header); first = None
    try:
        yield writer
    except BaseException as exc:
        first = exc
        raise
    finally:
        try:
            writer.close()
        except BaseException as exc:
            if first is None:
                raise
            first.add_note('Secondary donor stream close failure: '+str(exc))


def _corrected(raw, valid, m, k):
    # Domain, not raw!=0, determines support. A valid scientific zero is not
    # silently dropped; its corrected value must meet the same native guard.
    out = np.zeros(raw.shape, dtype=np.float32)
    with np.errstate(over='ignore', invalid='ignore'):
        first = np.asarray(float(m)*np.asarray(raw[valid], dtype=np.float64), dtype=np.float32)
        out[valid] = np.asarray(np.asarray(first, dtype=np.float64)-float(k), dtype=np.float32)
    if not np.isfinite(out).all():
        raise ValueError('Radiometry overflow/nonfinite; no native payload')
    if np.any(out[valid] <= 0):
        raise ValueError('Supported corrected zero/negative is incompatible with native GMM; no pedestal or clipping')
    return out


def _working(c, n):
    work = np.ldexp(c, -n)
    back = np.ldexp(work, n)
    if (not np.isfinite(work).all() or np.any(work < 0) or np.any(work > 1) or
            not np.array_equal(back.view(np.uint32), c.view(np.uint32))):
        raise ValueError('Common power2 range preparation is not exactly reversible in F32')
    return work


def _points(shape):
    h, w = shape
    fractions = ((.07,.11),(.83,.19),(.23,.47),(.71,.59),(.43,.67),(.31,.89),(.91,.79))
    return [(min(w-1,int(w*x)), min(h-1,int(h*y))) for x,y in fractions]


def _render_capture(spec, points):
    text = render_native_merge(spec)
    original = hashlib.sha256(text.encode()).hexdigest()
    def replace_once(old, new):
        nonlocal text
        if text.count(old) != 1:
            raise RuntimeError('Pinned native renderer capture seam changed')
        text = text.replace(old, new)
    replace_once('if(!f.create(path,""))', 'if(!f.create(path,"top-down"))')
    insert = 'result.prewrite_bits=science[0].mainView.image.bitsPerSample;result.output_probes=[];\n'
    for i,(x,y) in enumerate(points):
        insert += 'result.output_probes.push({id:"p%d",x:%d,y:%d,value:science[0].mainView.image.sample(%d,%d,0)});\n' % (i,x,y,x,y)
    old = 'saveFloat32(science[0],spec.output);saveFloat32(masks[0],spec.mask_output);'
    replace_once(old, insert+old)
    replace_once('try{var d=new ImageDescription;', 'var writerFirst=null;try{var d=new ImageDescription;')
    replace_once('}finally{f.close();}', '}catch(writerError){writerFirst=writerError;throw writerError;}finally{try{f.close();}catch(closeError){if(writerFirst===null)throw closeError;console.warningln("Secondary FITS close error: "+String(closeError));}}')
    return text, dict(original_sha256=original, capture_sha256=hashlib.sha256(text.encode()).hexdigest(),
                      delta='Explicit TOP-DOWN F32 serialization/probes/first-error close only; stock GMM call unchanged')


def prepare_native_gmm_pair(job, sources, work, *, shape, grid_sha256, band, radiometry, parameters):
    """Return explicit primary-HDU native output, never a publishable product.

    radiometry must be built by the canonical server pipeline, not JSON request
    values. Evidence bytes are sealed here; caller validates their scientific
    schema and successful public measurement/sky selection before calling.
    Caller holds shared heavy/all7 and owns _native's registered Job.command.
    """
    job.check_cancel()
    sources, params = _request(sources, shape, grid_sha256, band, radiometry, parameters)
    owned = Path(job.dir).resolve(strict=True); work = Path(work).resolve()
    if work == owned or not work.is_relative_to(owned):
        raise ValueError('Fresh child of this job required')
    expected = {}
    for source in sources:
        for key,digest_key in (('path','sha256'),('mask_path','mask_sha256')):
            p = str(Path(source[key]).resolve(strict=True))
            if p in expected:
                raise ValueError('SCI/domain files must be distinct canonical artifacts')
            expected[p] = source[digest_key]
    for row in radiometry['evidence']:
        p = str(Path(row['path']).resolve(strict=True))
        if p in expected and expected[p] != row['sha256']:
            raise ValueError('Conflicting source/evidence seal')
        expected[p] = row['sha256']
    if len({s['path'] for s in sources}) != 2 or any(work == Path(p) or work in Path(p).parents for p in expected):
        raise ValueError('Distinct immutable inputs must be outside fresh work')
    work.mkdir(parents=True, exist_ok=False)
    receipt = work/'pair-receipt.json'; first = None; tracked = {}; started = time.monotonic()
    record = dict(policy=POLICY, status='preparing', started=utc_now(), sources=sources,
                  radiometry=radiometry, shape=shape, grid_sha256=grid_sha256, band=band,
                  parameters=params, qualifications=list(QUALIFICATIONS), accepted_mosaic=False,
                  source_identity_scope='Whole SHA and device/inode/size/mtime before/after; not snapshot isolation')
    result = None
    try:
        record['capacity'] = require_disk(math.prod(shape)*4*4+128*1024**2,
                                          path=work, reserve_bytes=6*1024**3)
        for p, digest in expected.items():
            before = _seal(p, job.check_cancel); tracked[p] = before
            if before['sha256'] != digest:
                raise RuntimeError('Source/evidence binding changed: '+p)
        stats = []; maximum = 0.0; record['donors'] = []
        # One source/decoder at a time. No two whole-XISF arrays or full F64 copy.
        for i, source in enumerate(sources):
            s = dict(samples=0, supported=0, outside_nonzero=0, raw_supported_zero=0,
                     corrected_minimum=None, corrected_maximum=None)
            with _reader(Path(source['path']), source['kind'], job) as (read, meta), \
                 fits.open(source['mask_path'], mode='readonly', memmap=False) as masks:
                if meta['shape'] != shape:
                    raise ValueError('Canonical source shape differs')
                declared = meta.get('filter')
                aliases={'L':{'L','LUM','LUMINANCE'},'R':{'R','RED'},'G':{'G','GREEN'},'B':{'B','BLUE'}}
                if declared and declared.strip().upper() not in aliases.get(band.upper(),{band.upper()}):
                    raise ValueError('Canonical band/FILTER conflict')
                mh = _mask(masks, shape); s['source_metadata'] = meta
                for y in range(0,shape[0],128):
                    job.check_cancel(); end = min(y+128,shape[0])
                    raw, valid = _block(read, mh, y, end, 0, shape[1])
                    c = _corrected(raw, valid, radiometry['multiplier'][i], radiometry['sky_offset'][i])
                    s['samples'] += raw.size; s['supported'] += int(valid.sum())
                    s['outside_nonzero'] += int(np.count_nonzero(raw[~valid]))
                    s['raw_supported_zero'] += int(np.count_nonzero(raw[valid] == 0))
                    if valid.any():
                        lo, hi = float(c[valid].min()), float(c[valid].max())
                        s['corrected_minimum'] = lo if s['corrected_minimum'] is None else min(s['corrected_minimum'],lo)
                        s['corrected_maximum'] = hi if s['corrected_maximum'] is None else max(s['corrected_maximum'],hi)
                        maximum = max(maximum,hi)
            if not s['supported']:
                raise ValueError('Empty independent panel domain')
            stats.append(s)
        if stats[0]['source_metadata']['unit'] != stats[1]['source_metadata']['unit']:
            raise ValueError('Documentary pair units differ or known/unknown mix')
        exponent = 0 if maximum <= 1 else math.frexp(maximum)[1]
        if exponent and math.ldexp(maximum,-exponent+1) <= 1:
            exponent -= 1
        record['range_preparation'] = dict(exponent=exponent, gain=math.ldexp(1.,-exponent),
                    inverse_gain=math.ldexp(1.,exponent), basis='maximum of both corrected supported F32 arrays',
                    scope='Exact inverse/serialization of input C only; no inverse of native GMM output', inputs=stats)
        unit = stats[0]['source_metadata']['unit']
        for i, source in enumerate(sources):
            path = work/('donor-'+str(i+1)+'.fit')
            header = fits.Header(dict(SIMPLE=True,BITPIX=-32,NAXIS=2,NAXIS1=shape[1],NAXIS2=shape[0],
                                      ROWORDER='TOP-DOWN',AF_LIN=True,AFQUAL='NOT_ACCEPTED',FILTER=band))
            header['BUNIT'] = 'scaled relative' if exponent else 'relative instrumental'
            if unit: header['AF_ORGUN'] = unit
            header.add_history(STAGE+' inside independent domain only; exterior zero; common n='+str(exponent))
            checks = dict(samples=0, inverse_bit_mismatches=0, serialization_bit_mismatches=0)
            with _reader(Path(source['path']), source['kind'], job) as (read, meta), \
                 fits.open(source['mask_path'], mode='readonly', memmap=False) as masks:
                mh = _mask(masks, shape)
                with _stream(path,header) as writer:
                    for y in range(0,shape[0],128):
                        job.check_cancel(); end = min(y+128,shape[0])
                        raw,valid = _block(read,mh,y,end,0,shape[1])
                        writer.write(_working(_corrected(raw,valid,radiometry['multiplier'][i],radiometry['sky_offset'][i]),exponent))
                    if not writer.writecomplete: raise RuntimeError('Donor serialization incomplete')
                with fits.open(path,mode='readonly',memmap=False) as saved:
                    if saved[0].shape != tuple(shape) or saved[0].header.get('ROWORDER') != 'TOP-DOWN':
                        raise RuntimeError('Donor shape/orientation serialization differs')
                    for y in range(0,shape[0],128):
                        job.check_cancel(); end = min(y+128,shape[0])
                        raw,valid = _block(read,mh,y,end,0,shape[1])
                        c = _corrected(raw,valid,radiometry['multiplier'][i],radiometry['sky_offset'][i])
                        a = np.asarray(saved[0].section[y:end,:],dtype=np.float32)
                        expected_work = _working(c,exponent)
                        if not np.array_equal(a.view(np.uint32),expected_work.view(np.uint32)):
                            raise RuntimeError('Whole donor serialization bits differ')
                        if not np.array_equal(np.ldexp(a,exponent).view(np.uint32),c.view(np.uint32)):
                            raise RuntimeError('Whole serialized donor inverse bits differ')
                        checks['samples'] += a.size
            seal = _seal(path,job.check_cancel)
            record['donors'].append(dict(path=str(path),sha256=seal['sha256'],checks=checks))
        out = work/'native-gmm.fit'; mask = work/'native-composition-mask.fit'; native_receipt = work/'native'/'receipt.json'
        spec = dict(inputs=[dict(path=d['path'],sha256=d['sha256'],signal_linearity='linear',
                                 grid_sha256=grid_sha256) for d in record['donors']],
                    output=str(out),mask_output=str(mask),receipt=str(native_receipt),shape=shape,
                    band=band,parameters={k:params[k] for k in ('combination','shrink_radius','feather_radius')},
                    qualifications=record['qualifications'])
        text, record['capture_wrapper'] = _render_capture(spec,_points(shape))
        atomic_json(work/'native-request.json',spec,immutable=True)
        record['native'] = _native(job,work/'native',text,receipt=native_receipt)
        extrema = dict(samples=0,negative=0,zero=0,over_one=0,minimum=None,maximum=None)
        with fits.open(out,mode='readonly',memmap=False) as saved:
            h = saved[0]
            if (len(saved) != 1 or h.shape != tuple(shape) or h.header.get('BITPIX') != -32 or
                    h.header.get('BSCALE',1) != 1 or h.header.get('BZERO',0) != 0):
                raise RuntimeError('Native primary F32 output profile differs')
            probes = record['native'].get('output_probes')
            if not isinstance(probes,list) or len(probes) != 7:
                raise RuntimeError('Missing native serialization probes')
            for probe, (x,y) in zip(probes,_points(shape)):
                if probe.get('x') != x or probe.get('y') != y or not math.isfinite(probe['value']):
                    raise RuntimeError('Native output probe identity differs')
                if h.section[y:y+1,x:x+1][0,0] != np.float32(probe['value']):
                    raise RuntimeError('Native F32 TOP-DOWN serialization probe differs')
            for y in range(0,shape[0],128):
                job.check_cancel(); a = np.asarray(h.section[y:min(y+128,shape[0]),:],dtype=np.float32)
                if not np.isfinite(a).all(): raise RuntimeError('Nonfinite native SCI output')
                extrema['samples'] += a.size
                for key,test in (('negative',a<0),('zero',a==0),('over_one',a>1)):
                    extrema[key] += int(np.count_nonzero(test))
                extrema['minimum'] = float(a.min()) if extrema['minimum'] is None else min(extrema['minimum'],float(a.min()))
                extrema['maximum'] = float(a.max()) if extrema['maximum'] is None else max(extrema['maximum'],float(a.max()))
        record['native_statistics'] = extrema
        for d in record['donors']:
            if _seal(d['path'],job.check_cancel)['sha256'] != d['sha256']:
                raise RuntimeError('Native donor changed')
        output_seal = _seal(out,job.check_cancel); composition_seal = _seal(mask,job.check_cancel)
        record.update(status='completed_with_qualifications',output_seal=output_seal,
                      composition_mask_seal=composition_seal)
        result = dict(output=str(out),output_sha256=output_seal['sha256'],image_hdu_index=0,
                      mapping=dict(shape=shape,array_origin_xy=[0,0],canvas_shape=shape),
                      native_unit='GMM native units',photometric_gauge='unverified',
                      native_composition_mask=str(mask),independent_domains=sources,
                      range_preparation=record['range_preparation'],qualifications=record['qualifications'],
                      receipt=str(receipt),accepted_mosaic=False)
    except BaseException as exc:
        first = exc; record.update(status='failed',error=str(exc),error_type=type(exc).__name__)
    finally:
        record['source_after'] = []
        for p,before in tracked.items():
            try:
                after = _seal(p,lambda:None); unchanged = _same(before,after)
                record['source_after'].append(dict(path=p,unchanged=unchanged,after=after))
                if not unchanged: raise RuntimeError('Source/evidence changed: '+p)
            except BaseException as exc:
                record.setdefault('source_after_errors',[]).append(dict(path=p,error=str(exc)))
                if first is None: first = exc
                else: first.add_note('Secondary source-after failure: '+str(exc))
        if first is None:
            try: job.check_cancel()
            except BaseException as exc: first = exc
        if first is not None:
            record.update(status='failed',error=str(first),error_type=type(first).__name__,
                          error_notes=list(getattr(first,'__notes__',[])))
        record.update(finished=utc_now(),elapsed_seconds=time.monotonic()-started)
        try: atomic_json(receipt,record,immutable=True)
        except BaseException as exc:
            if first is None: first = exc
            else: first.add_note('Secondary pair-receipt failure: '+str(exc))
    if first is not None: raise first
    result['receipt_sha256'] = _seal(receipt,job.check_cancel)['sha256']
    return result
