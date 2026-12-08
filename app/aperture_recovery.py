"""Source-bound scalar preparation summary; no IO, defaults edit or native call.

Used only for new source-audited unavailable measurements. Never backfill or
mutate an old failed receipt/status; sizing suggestions do not change recipes.
"""
import math
import re
from collections import Counter

POLICY = 'public-aperture-radius-recovery-v1'
WIDTH_REASON = 'configured aperture too small for the retained PSF'
RADII = ('aperture_px','inner_px','outer_px')


def aperture_recovery_summary(qa, settings, prepared_pairs, rejected_preparation, *,
        band, origin_job_id, geometry_origin_job_id, native_attempted,
        valid_pairs=None, source_receipts=None):
    """Summarize already validated preparation metadata; never select new stars.

    qa is the exact source-bound pairing receipt used by _prepare. The two
    lists are its existing return values. native_attempted is a real stage
    fact, never inferred from absent parsed pairs. IDs come from the canonical
    Job/request, not a browser. Caller preserves receipt SHA associations.
    """
    for value in (origin_job_id,geometry_origin_job_id):
        if type(value) is not str or re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{6}',value) is None:
            raise ValueError('Canonical measurement/geometry origin IDs required')
    if type(band) is not str or not band or type(native_attempted) is not bool:
        raise ValueError('Canonical band and explicit stage fact required')
    if not isinstance(settings,dict) or any(type(settings.get(k)) is not int for k in RADII):
        raise ValueError('Use normalized integer measurement radii')
    a,inner,outer=(settings[k] for k in RADII)
    minimum=settings.get('minimum_pairs'); margin=settings.get('selection_margin_px')
    if (not 1<=a<inner<outer<=140 or type(minimum) is not int or minimum<3 or
            type(margin) is not int or not 1<=margin<=8 or 2*(outer+margin)+1>300):
        raise ValueError('Use existing normalized public aperture settings')
    if not isinstance(prepared_pairs,list) or not isinstance(rejected_preparation,list):
        raise ValueError('Exact preparation result lists required')
    if valid_pairs is not None and (type(valid_pairs) is not int or not 0<=valid_pairs<=len(prepared_pairs)):
        raise ValueError('Valid pair count must be measured or unknown')
    if not native_attempted and valid_pairs is not None:
        raise ValueError('No measured-valid pair count before native work')
    receipts=[]
    for item in source_receipts or []:
        if (not isinstance(item,dict) or set(item)!={'path','sha256'} or type(item['path']) is not str or
                not item['path'] or type(item['sha256']) is not str or
                re.fullmatch('[0-9a-f]{64}',item['sha256']) is None):
            raise ValueError('Source-bound receipt identity required')
        receipts.append(dict(item))
    counts=Counter(); width_only=0; rejected_indices=set()
    for row in rejected_preparation:
        if (not isinstance(row,dict) or type(row.get('pair_index')) is not int or row['pair_index']<0 or
                row['pair_index'] in rejected_indices or not isinstance(row.get('reasons'),list) or
                not row['reasons'] or any(type(v) is not str or not v for v in row['reasons'])):
            raise ValueError('Malformed preparation rejection metadata')
        rejected_indices.add(row['pair_index']); counts.update(row['reasons'])
        if all(v in ('reference: '+WIDTH_REASON,'target: '+WIDTH_REASON) for v in row['reasons']):
            width_only+=1
    record=dict(policy=POLICY,status='unavailable',origin_job_id=origin_job_id,
        geometry_origin_job_id=geometry_origin_job_id,band=band,reason=None,
        counts=dict(prepared_pairs=len(prepared_pairs),valid_pairs=valid_pairs,minimum_pairs=minimum,
            rejected_pairs=len(rejected_preparation),width_only_rejected_pairs=width_only,
            rejected_by_reason=dict(sorted(counts.items()))),
        current_settings={k:settings[k] for k in RADII},native_attempted=native_attempted,
        psf=None,suggestion=None,source_receipts=receipts)
    # _prepare owns scientific catalog validation. A malformed summary cannot
    # convert a task failure into success or hide its original exception.
    try:
        matched=qa['matched_stars']
        matches=qa.get('matches',[] if matched==0 else None)
        if type(matched) is not int or matched<0 or not isinstance(matches,list) or len(matches)!=matched:
            raise ValueError('Pair count/list differs')
        if len(prepared_pairs)+len(rejected_preparation)>matched:
            raise ValueError('Preparation count exceeds paired catalog')
        if any(index>=matched for index in rejected_indices):
            raise ValueError('Rejected preparation index exceeds paired catalog')
        prepared_indices=set()
        for pair in prepared_pairs:
            index=pair['reference']['pair_index']
            if (type(index) is not int or not 0<=index<matched or index in rejected_indices or
                    index in prepared_indices or pair['target']['pair_index']!=index):
                raise ValueError('Prepared pair identity differs')
            prepared_indices.add(index)
        record['counts'].update(matched_pairs=matched,
            unexamined_pairs=matched-len(prepared_pairs)-len(rejected_preparation))
        catalogs={r:qa[r+'_detection']['stars'] for r in ('reference','target')}
        widths={r:[] for r in catalogs};used={r:set() for r in catalogs}
        for pair in matches:
            for role,index_key in (('reference','reference_index'),('target','target_index')):
                index=pair[index_key]
                if (not isinstance(catalogs[role],list) or type(index) is not int or
                        not 0<=index<len(catalogs[role]) or index in used[role]):
                    raise ValueError('Pair index differs from validated mutual catalog')
                used[role].add(index); value=catalogs[role][index]['fwhm']
                if type(value) not in (int,float) or not math.isfinite(value) or value<=0:
                    raise ValueError('Invalid QA FWHM')
                widths[role].append(float(value))
        def summary(values):
            if not values: return dict(count=0,min=None,median=None,max=None)
            ordered=sorted(values); mid=len(ordered)//2
            median=ordered[mid] if len(ordered)%2 else ordered[mid-1]+(ordered[mid]-ordered[mid-1])/2
            return dict(count=len(values),min=ordered[0],median=median,max=ordered[-1])
        combined=widths['reference']+widths['target']
        record['psf']=dict(field='registration_qa.fwhm',unit='native_pixel_fwhm',
            definition='2.354820045*sqrt(sigma_x*sigma_y) from local elliptical Gaussian QA fits',
            scope='Matched QA roles, not a native Siril PSF or uncertainty',
            reference=summary(widths['reference']),target=summary(widths['target']),combined=summary(combined))
    except (KeyError,TypeError,ValueError,IndexError) as exc:
        record['reason']='Validated paired PSF metadata unavailable for a sizing suggestion: '+str(exc)
        return record
    if native_attempted:
        record['reason']='Native photometry was attempted; no aperture-size suggestion is inferred from native invalidity'
        return record
    if len(prepared_pairs)>=minimum:
        record['reason']='Enough pairs passed preparation; no sizing recovery is needed'
        return record
    if width_only<minimum-len(prepared_pairs):
        record['reason']='Not enough width-only rejections explain the deficit; no suggestion from crowding/edge/support failure'
        return record
    maximum=record['psf']['combined']['max']
    required=2.*maximum if maximum is not None else math.inf
    if not math.isfinite(required):
        record['reason']='No finite matched PSF size for a bounded suggestion'
        return record
    radius=max(a,math.ceil(required))
    new_inner=max(inner,radius+5);new_outer=max(outer,new_inner+10)
    proposed=dict(aperture_px=radius,inner_px=new_inner,outer_px=new_outer)
    side=2*(new_outer+margin)+1
    if new_outer>140 or side>300 or not radius<new_inner<new_outer:
        record['reason']='The conservative derived radii exceed this supported selection profile; review manual permitted radii'
        return record
    if proposed==record['current_settings']:
        record['reason']='Recorded widths do not justify changing the current radii'
        return record
    record.update(status='suggestion_available',
        reason='Too few prepared pairs, with enough explicitly width-only rejected pairs for a sizing review',
        suggestion=dict(settings=proposed,
            basis='Recorded matched-star FWHM is at most '+format(maximum,'.6g')+' pixels. The suggested radius clears the existing two-times-FWHM size guard; ordered annulus radii are adjusted with it.',
            sizing=dict(policy='ceil-two-times-maximum-matched-QA-FWHM-v1',
                maximum_matched_fwhm_px=maximum,minimum_aperture_radius_px=math.ceil(required),
                matched_roles=record['psf']['combined']['count'],inner_gap_px=5,annulus_width_px=10,
                selection_side_px=side,clears='Recorded 2*QA-FWHM aperture width guard only'),
            qualification='Reviewable size suggestion, not optimal photometry or guaranteed support/isolation/native validity; no guard waiver, silent recipe change or automatic retry.'))
    return record
