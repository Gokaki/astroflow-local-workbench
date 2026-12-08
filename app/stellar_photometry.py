"""Public Siril1.4.4 aperture photometry; independent median paired-flux ratio.
The caller owns canonical sources, heavy/all7, preaudit, and after_audit callback.
Uses Job.siril child-only C-locale forwarding, leaving its default path unchanged.
No PMM implementation, Settings, IPC service, image mutation or automatic fallback.
"""
from contextlib import contextmanager, ExitStack
import json
import math
from pathlib import Path
import re
import numpy as np
from astropy.io import fits
from engine import quote, Cancelled
from provenance import atomic_json, sha256_file, utc_now
from resources import ResourceCancelled

POLICY = 'siril144-aperture-mag-ratio-median-v1'
LOCALE = {'LC_ALL':'C', 'LANG':'C'}
DEFAULTS = dict(aperture_px=10, inner_px=20, outer_px=30, selection_margin_px=2,
                neighbour_margin_fwhm=2., centroid_limit_px=1., minimum_pairs=20,
                maximum_pairs=200, timeout_seconds=900)
NUMBER = r'[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?'
# Explicit native failed-flux tokens belong to this star, not a lost wire.
# Keep centroid/selection parsing numeric and reject nonfinite magnitudes below.
MAGNITUDE_NUMBER = r'(?:'+NUMBER+r'|[-+]?(?:nan|inf))'
SELECTION = re.compile(r'Current selection \[x, y, w, h\]:\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)')


def normalize_settings(value=None):
    if value is None: value={}
    if not isinstance(value,dict) or set(value)-set(DEFAULTS):
        raise ValueError('Unsupported aperture-scale settings')
    result={**DEFAULTS, **value}
    for key in ['aperture_px','inner_px','outer_px','selection_margin_px','minimum_pairs','maximum_pairs','timeout_seconds']:
        if type(result[key]) is not int: raise ValueError(key+' must be an integer')
    if not (1<=result['aperture_px']<result['inner_px']<result['outer_px']<=140):
        raise ValueError('Use ordered aperture/annulus radii within the supported selection size')
    if not 1<=result['selection_margin_px']<=8: raise ValueError('Unsupported selection margin')
    if 2*(result['outer_px']+result['selection_margin_px'])+1>300: raise ValueError('Selection exceeds native300px limit')
    if not 3<=result['minimum_pairs']<=result['maximum_pairs']<=500: raise ValueError('Invalid finite pair budget')
    if not 30<=result['timeout_seconds']<=1800: raise ValueError('Unsupported native timeout')
    for key in ['neighbour_margin_fwhm','centroid_limit_px']:
        if type(result[key]) not in (int,float) or not math.isfinite(result[key]) or result[key]<=0:
            raise ValueError(key+' must be positive finite')
    return result


def _seal(value):
    if not isinstance(value,str) or not re.fullmatch('[0-9a-f]{64}',value):
        raise ValueError('Expected full canonical SHA256')
    return value


def _one(pattern,text,label):
    values=re.findall(pattern,text)
    if len(values)!=1: raise ValueError('Missing/duplicate native '+label)
    return values[0]


def parse_photometry_log(text, expected):
    """Missing/fit-only PSF rejects a star; malformed association rejects wire.

    expected list order is the SSF selection order, including both source roles.
    CLI status0 alone is not photometry success. No JSON/positional repair.
    """
    if not isinstance(text,str): raise ValueError('Native log must be text')
    text=re.sub(r'\x1b\[[0-9;]*m','',text)
    if not re.search(r'Welcome to siril 1\.4\.4\b',text):
        raise ValueError('This parser supports the recorded Siril1.4.4 wire only')
    starts=list(SELECTION.finditer(text))
    if len(starts)!=len(expected): raise ValueError('Native selection/result association differs')
    rows=[]
    for index,(start,item) in enumerate(zip(starts,expected)):
        if list(map(int,start.groups()))!=item['display_rectangle']:
            raise ValueError('Native selection differs from the source-bound request')
        block=text[start.end():starts[index+1].start() if index+1<len(starts) else len(text)]
        headers=re.findall(r'PSF (photometry|fit) Result \(([^\n]+)\):',block)
        row={**item,'status':'rejected','reason':None}
        if not headers:
            row['reason']='No native PSF result'; rows.append(row); continue
        if len(headers)!=1: raise ValueError('Duplicate PSF result in one selection')
        if headers[0][0]!='photometry':
            row['reason']='Native aperture invalid; fallback fit is not aperture flux'; rows.append(row); continue
        if headers[0][1]!='Gaussian, monochrome channel':
            raise ValueError('Native model/channel differs from the declared mono Gaussian interface')
        if _one(r'Magnitude \(([^)]+)\):',block,'magnitude convention')!='relative':
            raise ValueError('Unexpected calibrated magnitude zero point')
        # Siril's locale logging can render U+00B1 as ASCII '?' under LC_ALL=C.
        # Accept only these observed separators inside the strict native block.
        mag,uncertainty=_one(r'(?m)^[ \t]*m=('+MAGNITUDE_NUMBER+r')[ \t]*(?:±|\?)[ \t]*('+MAGNITUDE_NUMBER+r')[ \t]*$',block,'magnitude')
        x=float(_one(r'\bx0=('+NUMBER+r')px',block,'centroid x'))
        y=float(_one(r'\by0=('+NUMBER+r')px',block,'centroid y'))
        values=[float(mag),float(uncertainty),x,y]
        if not all(math.isfinite(v) for v in values) or not 0<=values[1]<9.999:
            row['reason']='Invalid aperture magnitude/uncertainty'; rows.append(row); continue
        if any(not re.fullmatch(r'[-+]?\d+\.\d{4}',v) for v in [mag,uncertainty]):
            raise ValueError('Unexpected magnitude export precision')
        drift=math.hypot(x-item['expected_display_center'][0],y-item['expected_display_center'][1])
        if drift>item['centroid_limit_px']:
            row.update(reason='Native centroid selected another star or moved beyond the declared limit',centroid_drift_px=drift)
            rows.append(row); continue
        row.update(status='measured',reason=None,magnitude=values[0],native_uncertainty=values[1],
                   native_display_center=[x,y],centroid_drift_px=drift)
        rows.append(row)
    return rows


@contextmanager
def _open_readonly(sources):
    stack=ExitStack(); first=None
    try:
        opened={}
        for role,source in sources.items():
            science=stack.enter_context(fits.open(source['path'],memmap=True))[0]
            domain=stack.enter_context(fits.open(source['mask_path'],memmap=True))[0]
            if science.shape!=tuple(source['shape']) or domain.shape!=science.shape:
                raise ValueError('Canonical source/domain shape changed')
            if science.header.get('BITPIX')!=-32 or science.header.get('NAXIS')!=2:
                raise ValueError('First supported measurement profile is unscaled mono F32 primary FITS')
            if science.header.get('BSCALE',1)!=1 or science.header.get('BZERO',0)!=0:
                raise ValueError('Scaled FITS is outside this first explicit measurement profile')
            opened[role]=(science,domain)
        yield opened
    except BaseException as exc:
        first=exc; raise
    finally:
        try:stack.close()
        except BaseException as exc:
            if first is None:raise
            first.add_note('Readonly source close also failed: '+str(exc))


def _prepare(job,sources,qa,settings,opened):
    """Coordinates are array pixel-index centers from existing independent QA.

    Siril PSF uses half-integer pixel centers and native FITS-buffer display Y.
    For stored array rectangle [x,y,w,h], boxselect=[x,H-y-h,w,h].
    Expected native centroid=(array_x+.5,H-array_y-.5), not H-1-y twice.
    This first-profile boundary still needs one new asymmetric native control.
    """
    job.check_cancel()
    count=qa.get('matched_stars')
    if type(count) is not int or count<0:raise ValueError('Malformed QA matched-star count')
    names={'mirror_x','mirror_y','rotate180'}
    parity=qa.get('parity_hypotheses')
    if not isinstance(parity,dict) or set(parity)!=names:
        raise ValueError('Malformed QA parity hypotheses')
    for value in parity.values():
        if not isinstance(value,dict) or type(value.get('matched_stars')) is not int or value['matched_stars']<0:
            raise ValueError('Malformed QA parity matched-star count')
        median=value.get('median_px')
        if ((value['matched_stars']==0 and median is not None) or
                (value['matched_stars']>0 and (type(median) not in (int,float) or not math.isfinite(median) or median<0))):
            raise ValueError('Malformed QA parity residual')
    mismatch=qa.get('likely_mismatch',[])
    if not isinstance(mismatch,list) or any(not isinstance(v,str) or v not in names for v in mismatch):
        raise ValueError('Malformed QA parity mismatch evidence')
    if mismatch:raise ValueError('QA indicates reflection/rotation mismatch; no photometric pairing accepted')
    matches=qa.get('matches',[] if count==0 else None)
    if not isinstance(matches,list) or len(matches)!=count:
        raise ValueError('QA match list missing or inconsistent with positive matched-star count')
    half=settings['outer_px']+settings['selection_margin_px']; side=2*half+1
    catalogs={role:qa[role+'_detection']['stars'] for role in sources}
    for role,stars in catalogs.items():
        height,width=sources[role]['shape']
        for star in stars:
            x,y,fwhm=(float(star[k]) for k in ['x','y','fwhm'])
            if not all(math.isfinite(v) for v in [x,y,fwhm]) or fwhm<=0 or not (0<=x<width and 0<=y<height):
                raise ValueError('Malformed source-bound detection catalog')
    rejected=[]; retained=[]; used={role:set() for role in sources}
    for pair_index,pair in enumerate(matches):
        job.check_cancel(); points={}; reasons=[]
        for role,key in [('reference','reference_index'),('target','target_index')]:
            index=pair[key]
            if type(index) is not int or not 0<=index<len(catalogs[role]) or index in used[role]:
                raise ValueError('Invalid/non-unique source-bound mutual pair')
            used[role].add(index); star=catalogs[role][index]
            x,y,fwhm=(float(star[k]) for k in ['x','y','fwhm'])
            if not all(math.isfinite(v) for v in [x,y,fwhm]) or fwhm<=0:
                raise ValueError('Malformed source-bound star position/shape')
            height,width=sources[role]['shape']; x0,y0=math.floor(x)-half,math.floor(y)-half
            if x0<0 or y0<0 or x0+side>width or y0+side>height:
                reasons.append(role+': outer selection outside source'); continue
            if settings['aperture_px']<2*fwhm:
                reasons.append(role+': configured aperture too small for the retained PSF'); continue
            if any(math.hypot(x-float(other['x']),y-float(other['y'])) <
                   settings['outer_px']+settings['neighbour_margin_fwhm']*float(other['fwhm'])
                   for n,other in enumerate(catalogs[role]) if n!=index):
                reasons.append(role+': detected neighbour can contaminate aperture/annulus'); continue
            science,domain=opened[role]
            pixels=np.asarray(science.section[y0:y0+side,x0:x0+side],dtype=np.float32)
            mask=np.asarray(domain.section[y0:y0+side,x0:x0+side])
            allowed=[0,1] if sources[role]['mask_encoding']=='binary_0_1' else [0,255]
            if not np.isfinite(mask).all() or not np.isin(mask,allowed).all():
                raise ValueError('Canonical domain contains malformed values')
            if not (mask>0).all(): reasons.append(role+': complete outer selection not supported'); continue
            if not np.isfinite(pixels).all(): raise ValueError('Selected source contains nonfinite samples')
            if not ((pixels>0)&(pixels<1)).all():
                reasons.append(role+': selected source contains zero/negative or digital-ceiling pixels'); continue
            points[role]=dict(pair_index=pair_index,role=role,array_center=[x,y],
                array_rectangle=[x0,y0,side,side],display_rectangle=[x0,height-y0-side,side,side],
                expected_display_center=[x+.5,height-y-.5],centroid_limit_px=settings['centroid_limit_px'])
        if reasons:rejected.append(dict(pair_index=pair_index,reasons=reasons))
        else:retained.append(points)
        if len(retained)>=settings['maximum_pairs']:break
    return retained,rejected


def measure_aperture_scale(job,sources,pair_receipt,settings,work_dir,*,audit_before,after_audit):
    """Internal caller API, never browser-controlled paths/flags/scalars.

    sources exact roles reference/target. Each source carries path/sha256,
    mask_path/mask_sha256/mask_encoding, shape[h,w], band, unit, grid_sha256,
    native_range={minimum,maximum} from the same canonical verified artifact,
    signal_linearity='linear', numeric_profile='unscaled_primary_f32'.
    pair_receipt={path,sha256}: existing registration_qa receipt, array coords.
    audit_before is the caller's full SHA map for these files; no duplicate
    normal prehash here. after_audit(expected_map) must run noncancellably and
    return the actual full SHA map even after cancellation/failure.
    Caller owns heavy/all7 and ordinary final source admission. No deletion.
    """
    settings=normalize_settings(settings)
    if not isinstance(sources,dict) or set(sources)!={'reference','target'}:
        raise ValueError('Exactly one canonical same-band reference/target pair is required')
    expected={}
    for role,source in sources.items():
        if source['signal_linearity']!='linear' or source['numeric_profile']!='unscaled_primary_f32':
            raise ValueError('Use a declared unstretched supported measurement source')
        if source['mask_encoding'] not in ('binary_0_1','binary_0_255'):
            raise ValueError('Unsupported independent-domain representation')
        bounds=source['native_range']
        low,high=bounds['minimum'],bounds['maximum']
        if any(type(v) not in (int,float) or not math.isfinite(v) for v in [low,high]) or not 0<=low<=high<=1:
            raise ValueError('Use the source-bound native [0,1] measurement profile; no hidden normalization')
        if not isinstance(source['shape'],list) or len(source['shape'])!=2 or any(type(v) is not int or v<32 for v in source['shape']):
            raise ValueError('Invalid canonical mono shape')
        for path_key,seal_key in [('path','sha256'),('mask_path','mask_sha256')]:
            path=Path(source[path_key]).resolve(strict=True); seal=_seal(source[seal_key])
            if str(path)!=source[path_key] or audit_before.get(str(path))!=seal:
                raise ValueError('Canonical source differs from the caller full preaudit')
            if str(path) in expected:raise ValueError('Source/domain paths must be distinct')
            expected[str(path)]=seal
    ref,tgt=sources['reference'],sources['target']
    if (not isinstance(ref['band'],str) or not ref['band'].strip() or ref['band']!=tgt['band']
            or not isinstance(ref['unit'],str) or not ref['unit'].strip() or ref['unit']!=tgt['unit']
            or ref['shape']!=tgt['shape'] or _seal(ref['grid_sha256'])!=_seal(tgt['grid_sha256'])):
        raise ValueError('Same band, recorded unit, shape and canonical grid required')
    receipt_path=Path(pair_receipt['path']).resolve(strict=True)
    if sha256_file(receipt_path)!=_seal(pair_receipt['sha256']):raise ValueError('Pair receipt changed')
    expected[str(receipt_path)]=pair_receipt['sha256']
    qa=json.loads(receipt_path.read_text())
    for key in ['source_sha256_before','source_sha256_after']:
        if any(qa[key].get(source['path'])!=source['sha256'] for source in sources.values()):
            raise ValueError('Pair receipt is for different source pixels')
    if qa['reference']!=ref['path'] or qa['target']!=tgt['path']:
        raise ValueError('Pair receipt source order differs')
    work=Path(work_dir).resolve()
    if not work.is_relative_to(Path(job.dir).resolve()):raise ValueError('Measurement outputs must be owned by this Job')
    work.mkdir(parents=True,exist_ok=False)
    report=dict(policy=POLICY,started=utc_now(),status='running',m=None,native_version='1.4.4',
                sources=sources,pair_receipt=pair_receipt,settings=settings,source_seals=expected,
                geometry_acceptable=qa.get('acceptable') is True,
                geometry_status=qa.get('status'),geometry_reason=qa.get('reason'),
                direction='reference_flux = m * target_flux; no fitted intercept applied',
                magnitude_export_decimals=4,output_unit='dimensionless instrumental flux ratio',
                native_attempted=False,valid_pairs=None,
                qualifications=['Aperture magnitude ratio, not PMM-equivalent or total-to-infinity PSF flux.',
                    'Local sky/PSF wings/crowding/selection bias and resampling correlation remain.',
                    'Unknown effective gain: no physical SNR, inverse-variance weights or statistical confidence interval.',
                    'Geometry receipt is inherited, not refitted or promoted by this scalar measurement.'],
                scratch_policy='Retain raw log/SSF/INI/partial receipt; root exact stage-end cleanup only')
    first=None
    try:
        job.check_cancel()
        with _open_readonly(sources) as opened:
            retained,rejected=_prepare(job,sources,qa,settings,opened)
        job.check_cancel()
        report.update(prepared_pairs=retained,rejected_preparation=rejected)
        if len(retained)<settings['minimum_pairs']:
            report.update(status='unavailable',reason='Insufficient supported isolated pairs before native photometry')
        else:
            expected_blocks=[]; commands=['requires 1.4.4','setfindstar reset','setfindstar -gaussian']
            for role,source in sources.items():
                commands+=['load '+quote(source['path']),
                    f"setphot -inner={settings['inner_px']} -outer={settings['outer_px']} -aperture={settings['aperture_px']} -gain=1 -min_val=0 -max_val=65535"]
                for pair in retained:
                    item=pair[role]; expected_blocks.append(item)
                    commands+=['boxselect '+' '.join(map(str,item['display_rectangle'])),'psf 0']
            # Narrow future engine patch adds optional env_overrides forwarding;
            # no environment mutation, new launcher or private Siril IPC here.
            report['native_attempted']=True
            native=job.siril('aperture_scale',commands,cwd=work/'native',
                timeout=settings['timeout_seconds'],env_overrides=LOCALE)
            log=Path(native)/'siril.log'
            report.update(native_log=str(log),native_log_sha256=sha256_file(log))
            measurements=parse_photometry_log(log.read_text(),expected_blocks)
            report['measurements']=measurements
            by_key={(row['pair_index'],row['role']):row for row in measurements}
            ratios=[]
            for pair in retained:
                index=pair['reference']['pair_index']; a=by_key[(index,'reference')]; b=by_key[(index,'target')]
                if a['status']!='measured' or b['status']!='measured':continue
                ratio=10.**(-.4*(a['magnitude']-b['magnitude']))
                if not math.isfinite(ratio) or ratio<=0:raise ValueError('Invalid native aperture flux ratio')
                ratios.append(dict(pair_index=index,ratio=ratio,reference_magnitude=a['magnitude'],target_magnitude=b['magnitude']))
            report['paired_ratios']=ratios
            report['valid_pairs']=len(ratios)
            if len(ratios)<settings['minimum_pairs']:
                report.update(status='unavailable',reason='Insufficient valid native aperture pairs')
            else:
                values=np.asarray([row['ratio'] for row in ratios],dtype=np.float64)
                report.update(status='available_qualified',m=float(np.median(values)),accepted_pairs=len(ratios),
                    descriptive_ratio_p95_p5=float(np.percentile(values,95)-np.percentile(values,5)),
                    uncertainty=None,quantization_relative_bound=10.**(.4*1e-4)-1)
    except BaseException as exc:
        first=exc; report.update(status='cancelled' if isinstance(exc,(Cancelled,ResourceCancelled)) else 'error',
                                 error=str(exc),error_type=type(exc).__name__,m=None)
    finally:
        try:
            observed=after_audit(dict(expected))
            if observed!=expected:raise ValueError('Measurement source/domain/receipt content changed')
            report['source_after_unchanged']=True
        except BaseException as exc:
            report['after_audit_error']=str(exc)
            report.update(status='cancelled' if isinstance(first,(Cancelled,ResourceCancelled)) else 'error',m=None)
            if first is None:first=exc
            else:first.add_note('Source after-audit also failed: '+str(exc))
        report['finished']=utc_now()
        try:atomic_json(work/'receipt.json',report,immutable=True)
        except BaseException as exc:
            if first is None:first=exc
            else:first.add_note('Measurement receipt also failed: '+str(exc))
    if first:raise first
    return report
