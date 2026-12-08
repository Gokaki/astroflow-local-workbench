"""Exact existing shared QA ROI -> public aperture scale -> relative zero.

The caller
owns canonical linear sources, shared heavy/all7, job/native/cancel lifecycle.
No PMM/STScI dependency, new star discovery, geometry fit or image correction.
"""
from pathlib import Path
from contextlib import contextmanager, ExitStack
import json
import math
import re
import numpy as np
from astropy.io import fits
from provenance import atomic_json, utc_now
from siril_overlap import _seal, _same
from masked_siril_overlap import _sources, _mask
from siril_compressed_overlap import _header
from stellar_photometry import measure_aperture_scale, normalize_settings
from resources import require_disk, ResourceCancelled
from engine import Cancelled

POLICY = 'existing-shared-qa-roi-public-m-relative-constant-v1'
BANDS = ('L','R','G','B')
STAGE = 'F32(F64(F32(m*F64(raw)))-k)'
MAX_ZERO_SAMPLES = 262144
MIN_ZERO_SAMPLES = 256
QUALIFICATIONS = [
    'Relative flux and overlap-level matching only; absolute sky, flats, response and calibration remain unverified.',
    'Same-coordinate scene cancellation assumes the retained geometric correspondence and a spatially constant relative stellar scale; geometry qualifications are not waived.',
    'Stellar ratios and relative zero describe the measured overlap, not all-field throughput or faint diffuse structure.',
    'Spatially correlated samples do not supply independent N, a standard error, confidence interval or physical SNR.',
]


def _digest(value):
    if not isinstance(value,str) or re.fullmatch('[0-9a-f]{64}',value) is None:
        raise ValueError('Canonical SHA256 required')
    return value


@contextmanager
def _readonly():
    stack=ExitStack(); first=None
    try: yield stack
    except BaseException as exc: first=exc; raise
    finally:
        try: stack.close()
        except BaseException as exc:
            if first is None: raise
            first.add_note('Secondary readonly radiometry close failure: '+str(exc))


@contextmanager
def _stream(path,header):
    writer=fits.StreamingHDU(str(path),header); first=None
    try: yield writer
    except BaseException as exc: first=exc; raise
    finally:
        try: writer.close()
        except BaseException as exc:
            if first is None: raise
            first.add_note('Secondary domain ROI close failure: '+str(exc))


def _proxy_profile(path,box,job):
    x,y,w,h=box; low=math.inf; high=-math.inf; samples=0
    with _readonly() as stack:
        hdus=stack.enter_context(fits.open(path,mode='readonly',memmap=False))
        if len(hdus)!=1 or not isinstance(hdus[0],fits.PrimaryHDU):
            raise ValueError('Existing QA proxy must be primary mono F32')
        image=hdus[0]
        if (_header(image)!=[h,w] or image.header.get('ROWORDER')!='TOP-DOWN' or
                image.header.get('AF_LIN') is not True or image.header.get('AF_ORGX')!=x or
                image.header.get('AF_ORGY')!=y):
            raise ValueError('Existing proxy profile/origin differs from sealed geometry')
        for row in range(0,h,128):
            job.check_cancel(); a=np.asarray(image.section[row:min(row+128,h),:])
            if a.dtype.kind!='f' or a.dtype.itemsize!=4 or not np.isfinite(a).all():
                raise ValueError('Existing QA proxy changed finite/F32 profile')
            low=min(low,float(a.min())); high=max(high,float(a.max())); samples+=a.size
    return dict(minimum=low,maximum=high,sample_count=samples,
                supported_measurement_profile=0<=low<=high<=1)


def _domain_roi(job,source,shape,box,destination):
    x,y,w,h=box
    header=fits.Header(dict(SIMPLE=True,BITPIX=8,NAXIS=2,NAXIS1=w,NAXIS2=h,
                           ROWORDER='TOP-DOWN',AF_ORGX=x,AF_ORGY=y,AFDOMAIN='INDEPENDENT'))
    supported=0
    with _readonly() as stack:
        hdus=stack.enter_context(fits.open(source,mode='readonly',memmap=False))
        mask=_mask(hdus,shape)
        with _stream(destination,header) as writer:
            for row in range(0,h,128):
                job.check_cancel(); end=min(row+128,h)
                a=np.asarray(mask.section[y+row:y+end,x:x+w])
                if not np.isin(a,[0,255]).all(): raise ValueError('Nonbinary independent domain ROI')
                supported+=int(np.count_nonzero(a)); writer.write(np.asarray(a,dtype=np.uint8))
            if not writer.writecomplete: raise RuntimeError('Independent domain ROI write incomplete')
        with _readonly() as saved_stack:
            saved=saved_stack.enter_context(fits.open(destination,mode='readonly',memmap=False))
            out=_mask(saved,[h,w])
            for row in range(0,h,128):
                job.check_cancel(); end=min(row+128,h)
                if not np.array_equal(out.section[row:end,:],mask.section[y+row:y+end,x:x+w]):
                    raise RuntimeError('Independent domain ROI serialization differs')
    if not supported: raise ValueError('Empty independent ROI domain')
    return dict(path=str(destination),supported=supported,total=w*h,stored_true=255,
                exact_source_array_crop=box,serialization_byte_mismatches=0)


def _stars(qa,width,height,aperture):
    stars=[]; available={}
    for role in ('reference','target'):
        detection=qa.get(role+'_detection')
        catalog=detection.get('stars') if isinstance(detection,dict) else None
        if not isinstance(catalog,list): raise ValueError('Missing exact QA detection catalog')
        available[role]=len(catalog)
        for star in catalog:
            if not isinstance(star,dict): raise ValueError('Malformed detected star')
            x,y,f=(star.get(k) for k in ('x','y','fwhm'))
            if (any(type(v) not in (int,float) or not math.isfinite(v) for v in (x,y,f)) or
                    not 0<=x<width or not 0<=y<height or f<=0):
                raise ValueError('Malformed detected-star coordinates/width')
            # Explicit engineering exclusion, not an isophotal/complete-source mask.
            stars.append((float(x),float(y),max(float(aperture),3.*float(f))))
    return stars,available


def _relative_zero(job,sources,qa,multiplier,photometry):
    ref,tgt=sources['reference'],sources['target']; h,w=ref['shape']
    stride=max(1,math.ceil(math.sqrt(h*w/MAX_ZERO_SAMPLES)))
    # Ceiling accounting bounds the actual lattice count, including short axes.
    while math.ceil(h/stride)*math.ceil(w/stride)>MAX_ZERO_SAMPLES: stride+=1
    xs=np.arange(0,w,stride); ys=np.arange(0,h,stride)
    stars,catalog_counts=_stars(qa,w,h,photometry['aperture_px'])
    values=[]; coordinates=[]; supported=halo_rejected=0
    with _readonly() as stack:
        images=[stack.enter_context(fits.open(s['path'],mode='readonly',memmap=False))[0] for s in (ref,tgt)]
        masks=[_mask(stack.enter_context(fits.open(s['mask_path'],mode='readonly',memmap=False)),[h,w]) for s in (ref,tgt)]
        for y in range(0,h,128):
            job.check_cancel(); end=min(y+128,h); gy=ys[(ys>=y)&(ys<end)]
            if not len(gy): continue
            local=gy-y
            blocks=[np.asarray(image.section[y:end,:])[local[:,None],xs[None,:]] for image in images]
            if any(a.dtype.kind!='f' or a.dtype.itemsize!=4 or not np.isfinite(a).all() for a in blocks):
                raise ValueError('Relative-level source is not finite F32')
            domains=[np.asarray(mask.section[y:end,:])[local[:,None],xs[None,:]] for mask in masks]
            if any(not np.isin(d,[0,255]).all() for d in domains): raise ValueError('Invalid relative-level domain')
            valid=(domains[0]==255)&(domains[1]==255); supported+=int(valid.sum())
            halos=np.zeros(valid.shape,dtype=bool)
            for x0,y0,radius in stars:
                if y0+radius<gy[0] or y0-radius>gy[-1]: continue
                halos |= (xs[None,:]-x0)**2+(gy[:,None]-y0)**2<=radius**2
            halo_rejected+=int(np.count_nonzero(valid&halos)); valid &= ~halos
            with np.errstate(over='ignore',invalid='ignore'):
                a=np.asarray(float(multiplier[0])*np.asarray(blocks[0],dtype=np.float64),dtype=np.float32)
                b=np.asarray(float(multiplier[1])*np.asarray(blocks[1],dtype=np.float64),dtype=np.float32)
            if not np.isfinite(a).all() or not np.isfinite(b).all(): raise ValueError('Multiplier F32 store overflow')
            d=np.asarray(b,dtype=np.float64)-np.asarray(a,dtype=np.float64)
            if not np.isfinite(d).all(): raise ValueError('Relative-level difference overflow')
            iy,ix=np.nonzero(valid); values.append(d[valid]); coordinates.append((xs[ix],gy[iy]))
    data=np.concatenate(values) if values else np.empty(0,dtype=np.float64)
    record=dict(estimator='same-coordinate-post-F32-multiplier-median-difference-v1',
                stage='T_i=F32(m_i*F64(raw_i)); D=F64(T_2)-F64(T_1)',
                stride_xy=[stride,stride],lattice_origin_xy=[0,0],lattice_candidate_count=len(xs)*len(ys),
                common_supported_count=supported,halo_rejected_count=halo_rejected,retained_count=int(data.size),
                mask='independent domain intersection plus both existing detected-star catalogs',
                halo_policy='radius=max(aperture_px,3*detected_FWHM), engineering exclusion only',
                detected_stars=catalog_counts,uncertainty=None,status='unavailable',
                assumptions=['Same physical scene at the same retained grid coordinate.',
                    'Scalar stellar multiplier applies to the extended common scene.',
                    'A constant discrepancy is useful as a relative convention; it does not establish true background.'],
                qualification='No diffuse-source mask or independent-noise model; stars below detection/wings, geometry and scale residuals can remain.')
    if data.size<MIN_ZERO_SAMPLES:
        record['reason']='Fewer than 256 common non-halo lattice samples (engineering minimum, not significance)'
        return None,record
    delta=float(np.median(data)); q=np.percentile(data,[5,25,50,75,95])
    if not math.isfinite(delta) or not np.isfinite(q).all(): raise ValueError('Nonfinite descriptive zero statistics')
    cx=np.concatenate([v[0] for v in coordinates]); cy=np.concatenate([v[1] for v in coordinates])
    quadrants={}
    for name,select in [('left_top',(cx<w/2)&(cy<h/2)),('right_top',(cx>=w/2)&(cy<h/2)),
                        ('left_bottom',(cx<w/2)&(cy>=h/2)),('right_bottom',(cx>=w/2)&(cy>=h/2))]:
        part=data[select]; quadrants[name]=dict(count=int(part.size),median=float(np.median(part)) if part.size else None)
    record.update(status='available_qualified',delta=delta,
                  difference_quantiles=dict(zip(('p05','p25','p50','p75','p95'),map(float,q))),
                  descriptive_p95_p05=float(q[-1]-q[0]),quadrants=quadrants,
                  sky_offset=[0.,delta] if delta>=0 else [-delta,0.],
                  direction='Subtract k from both scaled arrays; match down to the lower relative convention')
    return record['sky_offset'],record


def build_shared_radiometry(job,rows,geometry,shape,grid_sha,settings,work,*,geometry_context=None):
    """Return {status,bands,receipt,receipt_sha256,qualifications}.

    geometry is CURRENT _geometry_qa output, not client data or a cached-path
    guess. settings exact {photometry,relative_offset}. Unit authority is the
    existing canonical job.config.mosaic_band_units, including explicit None.
    Caller proceeds to pair helpers only for status available_qualified/all4.
    """
    if (not isinstance(settings,dict) or set(settings)!={'photometry','relative_offset'} or
            settings['relative_offset'] not in ('none','reviewed_overlap_constant')):
        raise ValueError('Explicit photometry and relative zero settings required')
    photometry=normalize_settings(settings['photometry']); _digest(grid_sha)
    keys={p+'_'+b for p in ('panel1','panel2') for b in BANDS}
    if not isinstance(rows,dict) or set(rows)!=keys: raise ValueError('Eight canonical rows required')
    if (not isinstance(shape,list) or len(shape)!=2 or any(type(v) is not int or v<32 for v in shape) or
            math.prod(shape)>250_000_000): raise ValueError('Bounded canonical grid required')
    owned=Path(job.dir).resolve(strict=True); work=Path(work).resolve()
    if work==owned or not work.is_relative_to(owned): raise ValueError('Fresh owned child required')
    authorized_inputs=None; authorized_root=None
    if geometry_context is not None:
        context=geometry_context
        configured=job.config.get('shared_geometry_resume',{}).get('geometry_context')
        if (type(context) is not dict or context!=configured or
                set(context)!={'policy','origin_job_id','geometry_receipt','source_root','allowed_inputs'} or
                context['policy']!='bound-shared-geometry-source-v1' or
                type(context['origin_job_id']) is not str or
                re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{6}',context['origin_job_id']) is None):
            raise ValueError('Exact server-bound saved-geometry context required')
        origin=owned.parent/context['origin_job_id']/'shared_mosaic'
        authorized_root=Path(context['source_root']).resolve(strict=True)
        if authorized_root not in ((origin/'initial_geometry').resolve(),(origin/'final_geometry').resolve()):
            raise ValueError('Saved geometry namespace differs from recorded origin')
        geo=context['geometry_receipt']
        if (type(geo) is not dict or set(geo)!={'path','sha256'} or
                Path(geo['path']).resolve(strict=True)!=authorized_root/'receipt.json' or
                geometry.get('receipt')!=geo['path'] or geometry.get('receipt_sha256')!=geo['sha256']):
            raise ValueError('Saved geometry receipt differs from reviewed component')
        _digest(geo['sha256']); authorized_inputs=context['allowed_inputs']
        if type(authorized_inputs) is not dict or not authorized_inputs:
            raise ValueError('Saved geometry input allowlist missing')
        for name,digest in authorized_inputs.items():
            if type(name) is not str or not Path(name).is_absolute() or str(Path(name))!=name:
                raise ValueError('Canonical saved geometry input path required')
            _digest(digest)
            if not any(binding.get('path')==name and binding.get('expected_sha256')==digest
                       for binding in job.config.get('source_bindings',{}).values()):
                raise ValueError('Saved geometry input lacks its reviewed Job source binding: '+name)
    work.mkdir(parents=True,exist_ok=False); receipt=work/'radiometry-receipt.json'
    first=None; tracked={}; report=dict(policy=POLICY,status='running',started=utc_now(),bands={},
         grid_sha256=grid_sha,shape=shape,settings=dict(photometry=photometry,relative_offset=settings['relative_offset']),
         qualifications=list(QUALIFICATIONS),accepted_mosaic=False)
    def track(path,expected=None):
        p=Path(path).resolve(strict=True)
        if authorized_inputs is not None:
            if str(p) not in authorized_inputs:
                raise ValueError('Input is outside the reviewed saved geometry component: '+str(p))
            if expected is not None and expected!=authorized_inputs[str(p)]:
                raise ValueError('Saved geometry input expectation differs: '+str(p))
            expected=authorized_inputs[str(p)]
        seal=_seal(p,job.check_cancel)
        if expected is not None and seal['sha256']!=_digest(expected): raise ValueError('Bound source changed: '+str(p))
        if str(p) in tracked and not _same(tracked[str(p)],seal): raise ValueError('Input changed while preparing radiometry')
        tracked[str(p)]=seal; return seal
    def after_audit(expected):
        return {p:_seal(p,lambda:None)['sha256'] for p in expected}
    try:
        job.check_cancel(); geo_path=Path(geometry['receipt']).resolve(strict=True)
        if (not geo_path.is_relative_to(owned) and authorized_root is None) or geo_path.is_relative_to(work):
            raise ValueError('Current Job geometry receipt outside allowed source namespace')
        if authorized_root is not None:
            report['saved_geometry_context']=geometry_context
        geo_seal=track(geo_path,geometry['receipt_sha256']); saved=json.loads(geo_path.read_text())
        if any(geometry.get(k)!=saved.get(k) for k in ('boxes','proxies','qa','source_seals')):
            raise ValueError('In-memory geometry differs from its immutable receipt')
        box=saved['boxes']['overlap']
        if (not isinstance(box,list) or len(box)!=4 or any(type(v) is not int for v in box) or
                min(box[:2])<0 or min(box[2:])<32 or box[0]+box[2]>shape[1] or box[1]+box[3]>shape[0]):
            raise ValueError('Invalid common ROI on canonical grid')
        x,y,w,h=box
        report['capacity']=require_disk(8*w*h+64*1024**2,path=work,reserve_bytes=6*1024**3)
        report.update(geometry_receipt=dict(path=str(geo_path),sha256=geo_seal['sha256']),array_roi=box,
                      roi_to_full='x_full=x_local+roi_x; y_full=y_local+roi_y; no coordinate relabel/redetection')
        for band in BANDS:
            for panel,source in zip(('panel1','panel2'),_sources([rows[p+'_'+band] for p in ('panel1','panel2')])):
                fields={k:source[k] for k in ('path','sha256','mask_path','mask_sha256')}
                key=panel+'_'+band
                if saved['source_seals'].get(key)!=fields: raise ValueError('Geometry/full-source/domain lineage differs')
                track(source['path'],source['sha256']); track(source['mask_path'],source['mask_sha256'])
        for band in BANDS:
            job.check_cancel(); folder=work/band; folder.mkdir(exist_ok=False)
            pair=[dict(rows[p+'_'+band]) for p in ('panel1','panel2')]
            qa_path=geo_path.parent/('qa_overlap_'+band)/'registration-qa.json'; qa_seal=track(qa_path)
            qa=json.loads(qa_path.read_text()); original_qa={k:v for k,v in saved['qa']['overlap_'+band].items() if k!='mosaic_overlap'}
            if qa!=original_qa: raise ValueError('Existing QA file differs from bound geometry receipt')
            unit=job.config['mosaic_band_units'][band]
            if unit is not None and (not isinstance(unit,str) or not unit.strip()): raise ValueError('Invalid canonical documentary unit')
            computational_unit=unit or 'undeclared stored intensity (computational only)'
            sources={}; profiles={}; domain_receipts={}
            for role,panel in (('reference','panel1'),('target','panel2')):
                proxy=saved['proxies'][panel+'_'+band+'_overlap']; row=rows[panel+'_'+band]
                if (proxy['source_path']!=row['path'] or proxy['source_sha256']!=row['sha256'] or proxy['box']!=box):
                    raise ValueError('Proxy is for another source/grid ROI')
                p=Path(proxy['path']).resolve(strict=True)
                if not p.is_relative_to(geo_path.parent): raise ValueError('Proxy escapes current geometry namespace')
                ps=track(p,proxy['sha256']); profile=_proxy_profile(p,box,job); profiles[role]=profile
                domain=folder/(role+'-domain.fit')
                dr=_domain_roi(job,row['mask_path'],shape,box,domain); ds=_seal(domain,job.check_cancel)
                tracked[str(domain)]=ds
                domain_receipts[role]=dict(dr,sha256=ds['sha256'],source_path=row['mask_path'],source_sha256=row['mask_sha256'])
                sources[role]=dict(path=str(p),sha256=ps['sha256'],mask_path=str(domain),mask_sha256=ds['sha256'],
                    mask_encoding='binary_0_255',shape=[h,w],band=band,unit=computational_unit,
                    grid_sha256=grid_sha,signal_linearity='linear',numeric_profile='unscaled_primary_f32',
                    native_range={k:profile[k] for k in ('minimum','maximum')})
            lineage=dict(geometry_receipt=report['geometry_receipt'],full_sources=pair,array_roi=box,
                         proxy_sources=sources,proxy_profiles=profiles,domain_roi_copies=domain_receipts,
                         grid_sha256=grid_sha,documentary_unit=unit,computational_unit=computational_unit,
                         unit_qualification='No physical unit is fabricated when documentary unit is unknown',
                         qa_receipt=dict(path=str(qa_path),sha256=qa_seal['sha256']))
            lp=folder/'roi-lineage.json'; atomic_json(lp,lineage,immutable=True); ls=_seal(lp,job.check_cancel)
            tracked[str(lp)]=ls
            report.setdefault('measurements',{})[band]=dict(lineage_receipt=str(lp),lineage_sha256=ls['sha256'])
            if any(not p['supported_measurement_profile'] for p in profiles.values()):
                report.update(status='unavailable',reason='Existing '+band+' ROI exceeds the public primary F32 [0,1] measurement profile; explicit preparation needed')
                break
            audit={sources[r][pk]:sources[r][sk] for r in sources for pk,sk in (('path','sha256'),('mask_path','mask_sha256'))}
            audit[str(qa_path)]=qa_seal['sha256']
            measured=measure_aperture_scale(job,sources,dict(path=str(qa_path),sha256=qa_seal['sha256']),
                     photometry,folder/'aperture',audit_before=audit,after_audit=after_audit)
            mp=folder/'aperture'/'receipt.json'; ms=_seal(mp,job.check_cancel)
            tracked[str(mp)]=ms
            report['measurements'][band].update(public_measurement_receipt=str(mp),public_measurement_sha256=ms['sha256'])
            if measured['status']!='available_qualified':
                report.update(status='unavailable',reason='Public '+band+' aperture scale unavailable; no unity fallback')
                # Optional recovery metadata never changes the measurement or
                # substitutes for its original unavailable result.
                from aperture_recovery import aperture_recovery_summary
                try:
                    report['aperture_recovery']=aperture_recovery_summary(
                        qa,photometry,measured['prepared_pairs'],measured['rejected_preparation'],
                        band=band,origin_job_id=job.id,
                        geometry_origin_job_id=geometry_context['origin_job_id'] if geometry_context else job.id,
                        native_attempted=measured['native_attempted'],valid_pairs=measured['valid_pairs'],
                        source_receipts=[dict(path=str(qa_path),sha256=qa_seal['sha256']),
                                         dict(path=str(mp),sha256=ms['sha256'])])
                except (KeyError,TypeError,ValueError) as exc:
                    report['aperture_recovery_error']=str(exc)
                break
            m=measured['m']
            if type(m) not in (int,float) or not math.isfinite(m) or m<=0: raise ValueError('Invalid public multiplier')
            multiplier=[1.,float(m)]
            if settings['relative_offset']=='none':
                k=[0.,0.]; zero=dict(status='disabled',sky_offset=k,delta=None,reason='Explicit no-offset policy')
            else:
                k,zero=_relative_zero(job,sources,qa,multiplier,photometry)
            zp=folder/'relative-zero.json'; atomic_json(zp,zero,immutable=True); zs=_seal(zp,job.check_cancel)
            tracked[str(zp)]=zs
            report['measurements'][band].update(relative_zero_receipt=str(zp),relative_zero_sha256=zs['sha256'])
            if k is None:
                report.update(status='unavailable',reason='Insufficient '+band+' relative-zero support; no zero fallback')
                break
            report['bands'][band]=dict(policy='public-stellar-scale-relative-zero-v1',sources=pair,
                grid_sha256=grid_sha,band=band,multiplier=multiplier,sky_offset=k,
                relative_offset=settings['relative_offset'],stage=STAGE,
                evidence=[dict(path=str(p),sha256=s['sha256']) for p,s in ((geo_path,geo_seal),(qa_path,qa_seal),(lp,ls),(mp,ms),(zp,zs))])
        else: report['status']='available_qualified'
    except BaseException as exc:
        first=exc; report.update(status='cancelled' if isinstance(exc,(Cancelled,ResourceCancelled)) else 'error',
                                error=str(exc),error_type=type(exc).__name__)
    finally:
        report['source_after']=[]
        for p,before in tracked.items():
            try:
                after=_seal(p,lambda:None); unchanged=_same(before,after)
                report['source_after'].append(dict(path=p,unchanged=unchanged,after=after))
                if not unchanged: raise ValueError('Radiometry source/evidence changed: '+p)
            except BaseException as exc:
                if first is None: first=exc
                else: first.add_note('Secondary radiometry source-after failure: '+str(exc))
        if first is None:
            try: job.check_cancel()
            except BaseException as exc: first=exc
        if first is not None: report.update(status='cancelled' if isinstance(first,(Cancelled,ResourceCancelled)) else 'error',
            error=str(first),error_type=type(first).__name__,error_notes=list(getattr(first,'__notes__',[])))
        report['finished']=utc_now()
        try: atomic_json(receipt,report,immutable=True)
        except BaseException as exc:
            if first is None: first=exc
            else: first.add_note('Secondary radiometry receipt failure: '+str(exc))
    if first is not None: raise first
    return dict(status=report['status'],bands=report['bands'],receipt=str(receipt),
                receipt_sha256=_seal(receipt,job.check_cancel)['sha256'],qualifications=report['qualifications'],
                **({'aperture_recovery':report['aperture_recovery']} if 'aperture_recovery' in report else {}),
                reason=report.get('reason'),accepted_mosaic=False)
