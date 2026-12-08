"""Pure, non-inferential plane description of sealed background patch medians.

No files, images, native tools, uncertainty estimates or background subtraction.
Caller authenticates source/support/review evidence. Deletion sensitivity is a
deterministic influence check, not resampling variance or a significance test.
"""
from copy import deepcopy
import math
import re

import numpy as np
from poststack_quality import build_metric

VERSION = 'reviewed_patch_plane_descriptive_v1'
RULES = dict(minimum_samples=12, minimum_span=.5, minimum_grid_cells=6,
             required_quadrants=4, rcond=1e-12, maximum_condition=1e6,
             maximum_residual_ratio=1/3, maximum_deletion_ratio=1/4,
             numerical_floor_multiplier=64)
LIMITS = ['Descriptive stored-intensity plane on reviewed accepted centers; no full-field extrapolated amplitude.',
          'No sample-median SE, p-value, confidence interval or noise-sigma interpretation.',
          'Residual and deletion ratios are engineering inspection rules, not statistical significance.',
          'A stable astronomical diffuse structure can imitate a background plane; cause is not identified.',
          'User review is a declaration; caller authenticates source and sampling support.',
          'Numerical floor is an engineering resolution guard, not a proved forward-error bound.',
          'Deletion sensitivity does not establish invariance to arbitrary grid or patch size.']


class DescriptiveContractError(ValueError):
    pass


def _text(value, name):
    if not isinstance(value, str) or not value.strip() or len(value)>4096 or '\x00' in value:
        raise DescriptiveContractError(name+' requires bounded nonempty text')
    return value


def _strings(value, name):
    if not isinstance(value, list) or len(value)>1000:
        raise DescriptiveContractError(name+' requires a bounded text list')
    return [_text(x, name) for x in value]


def _number(value, name):
    if type(value) not in (int, float) or (type(value) is int and abs(value)>2**53-1) or not math.isfinite(value):
        raise DescriptiveContractError(name+' requires finite JSON-safe number, not Boolean')
    return float(value)


def _integer(value, name, low, high):
    if type(value) is not int or not low<=value<=high:
        raise DescriptiveContractError(name+' outside bounded integer domain')
    return value


def _cancel(event):
    if event is not None and event.is_set():
        raise DescriptiveContractError('Descriptive background cancelled')


def _finite_tree(value):
    if value is None or type(value) in (str, bool): return
    if type(value) in (int, float):
        if not math.isfinite(value): raise ArithmeticError('Nonrepresentable derived scalar')
        return
    if isinstance(value, list):
        for v in value: _finite_tree(v)
    elif isinstance(value, dict):
        for v in value.values(): _finite_tree(v)
    else: raise ArithmeticError('Non-JSON derived value')


def _inputs(artifact, samples, context, absolute_floor):
    if not isinstance(artifact, dict): raise DescriptiveContractError('Artifact required')
    a={k:_text(artifact.get(k),'artifact.'+k) for k in ('id','sha256','unit','channel','signal_linearity')}
    if not re.fullmatch('[0-9a-f]{64}', a['sha256']): raise DescriptiveContractError('Canonical content seal required')
    if a['signal_linearity'] not in ('linear','nonlinear','unknown'): raise DescriptiveContractError('Unknown signal state')
    shape=artifact.get('spatial_shape')
    if not isinstance(shape,list) or len(shape)!=2: raise DescriptiveContractError('Canvas [height,width] required')
    a['spatial_shape']=[_integer(x,'canvas',2,2**31-1) for x in shape]
    floor=_number(absolute_floor,'absolute_floor')
    if floor<0: raise DescriptiveContractError('absolute_floor must be nonnegative')
    if not isinstance(samples,list) or len(samples)>10000: raise DescriptiveContractError('At most 10000 samples')
    out=[];ids=set();points=set();characters=0
    for row in samples:
        if not isinstance(row,dict): raise DescriptiveContractError('Sample object required')
        s={k:_number(row.get(k),'sample.'+k) for k in ('x','y','median')}
        s['id']=_text(row.get('id'),'sample.id')
        s['valid_count']=_integer(row.get('valid_count'),'valid_count',1,2**53-1)
        s['evidence']=_strings(row.get('evidence'),'sample evidence')
        if not s['evidence']: raise DescriptiveContractError('Sample evidence required')
        if s['id'] in ids or (s['x'],s['y']) in points: raise DescriptiveContractError('Duplicate sample ID/center')
        if not 0<=s['x']<=shape[1]-1 or not 0<=s['y']<=shape[0]-1: raise DescriptiveContractError('Sample outside canvas')
        if row.get('unit',a['unit'])!=a['unit']: raise DescriptiveContractError('Sample/artifact unit mismatch')
        if row.get('uncertainty') is not None:
            if _number(row['uncertainty'],'unused sample uncertainty')<0: raise DescriptiveContractError('Negative unused uncertainty')
        # It is deliberately not a weight, SE or a decision input.
        s['uncertainty_used']=False
        ids.add(s['id']);points.add((s['x'],s['y']));out.append(s)
        characters+=len(s['id'])+sum(map(len,s['evidence']))
        if characters>2000000: raise DescriptiveContractError('Sample evidence exceeds capacity')
    if not isinstance(context,dict) or context.get('artifact_sha256')!=a['sha256']:
        raise DescriptiveContractError('Context belongs to another source seal')
    c={'artifact_sha256':a['sha256']}
    for key in ('coverage','source_mask'):
        obj=context.get(key)
        if not isinstance(obj,dict): raise DescriptiveContractError(key+' required')
        c[key]={'id':_text(obj.get('id'),key+'.id'),'evidence':_strings(obj.get('evidence'),key+'.evidence')}
    valid=context['coverage'].get('accepted_centers_valid')
    if type(valid) is not bool: raise DescriptiveContractError('Coverage must be a Boolean declaration')
    c['coverage']['accepted_centers_valid']=valid
    b=context.get('background_review')
    if not isinstance(b,dict) or b.get('basis') not in ('user_reviewed','reference_validated','automatic_candidates','unknown'):
        raise DescriptiveContractError('Background review basis required')
    if b.get('diffuse_emission') not in ('excluded_from_support','possible','unknown'):
        raise DescriptiveContractError('Diffuse-signal ambiguity required')
    c['background_review']={k:b[k] for k in ('basis','diffuse_emission')}
    c['background_review']['evidence']=_strings(b.get('evidence'),'review evidence')
    c['qualifications']=_strings(context.get('qualifications',[]),'qualifications')
    return a,out,c,floor


def _fit(X,z):
    beta,_,rank,singular=np.linalg.lstsq(X,z,rcond=RULES['rcond'])
    if rank!=3 or len(singular)!=3 or singular[-1]<=0: raise ArithmeticError('Plane design rank is not three')
    condition=float(singular[0]/singular[-1])
    if not math.isfinite(condition) or condition>RULES['maximum_condition']:
        raise ArithmeticError('Plane design exceeds condition limit')
    if not np.isfinite(beta).all(): raise ArithmeticError('Nonfinite plane coefficients')
    return beta,condition


def diagnose_descriptive_background(*,artifact,samples,context,absolute_floor=0.0,cancel_event=None):
    """Return typed {metric,diagnostic}; every positive result stays qualified.

    N is accepted sample count, never independent acquisition/pixel count.
    D uses arithmetic-mean-centered predictions on SAME original centers for
    full and deleted fits. No reported quantity is an uncertainty estimate.
    """
    _cancel(cancel_event);a,s,c,floor=_inputs(artifact,samples,context,absolute_floor)
    n=len(s);reasons=[]
    m=dict(metric_id='background_descriptive_plane_'+a['channel'],estimator_id=VERSION,kind='gradient',
           value=None,unit=a['unit'],status='unavailable',reason='Description incomplete',
           scope={'domain':'accepted_background_centers','channel':a['channel'],
                  'evidence':c['background_review']['evidence'],'mask_id':c['source_mask']['id']},
           sample_count=str(n),assumptions=LIMITS.copy(),source_evidence=[a['id']+'#sha256='+a['sha256']],
           gradient={'decision':'inconclusive','direction_degrees':None,'coordinate_system':'image_x_right_y_down',
                     'accepted_centers':[[r['x'],r['y']] for r in s],'weights':[],
                     'model_id':VERSION,'amplitude_definition':'model_p95_minus_p5_at_accepted_centers',
                     'quantile_method':'numpy.linear.unweighted'})
    d=dict(algorithm_version=VERSION,numpy_version=np.__version__,artifact=a,samples=s,context=c,
           parameters={**RULES,'absolute_floor':floor},support=None,fit=None,sensitivity=None,resolution_guard=None,
           uncertainty_estimator=None,statistical_significance=False,causal_claim=False,
           probability=None,science_pixels_modified=False,limitations=LIMITS.copy())
    def invalid(exc):
        m.update(value=None,status='unavailable');m['gradient'].update(decision='inconclusive',direction_degrees=None,weights=[])
        d.update(fit=None,sensitivity=None,resolution_guard=None,numeric_failure=str(exc))
        reasons.append('Description inapplicable: '+str(exc))
    def finish():
        try: _finite_tree(d);_finite_tree(m)
        except ArithmeticError as exc: invalid(exc);_finite_tree(d);_finite_tree(m)
        m['reason']='; '.join(reasons)
        if a['signal_linearity']!='linear': m['assumptions'].append('Unknown/nonlinear signal linearity: trend is in stored intensity only.')
        return {'metric':build_metric(**m),'diagnostic':deepcopy(d)}
    b=c['background_review']
    if b['basis'] not in ('user_reviewed','reference_validated') or not b['evidence']:
        reasons.append('Accepted support has no user-reviewed or reference-supported background declaration')
    if b['diffuse_emission']!='excluded_from_support': reasons.append('Diffuse astronomical structure may occupy the support')
    if not c['coverage']['accepted_centers_valid'] or not c['coverage']['evidence'] or not c['source_mask']['evidence']:
        reasons.append('Finite support and source-mask evidence are incomplete')
    if n<RULES['minimum_samples']:
        reasons.append('Fewer than 12 accepted centers');return finish()
    height,width=a['spatial_shape']
    u=np.array([r['x']/(width-1) for r in s]);v=np.array([r['y']/(height-1) for r in s])
    quadrants=(u>=.5).astype(int)+2*(v>=.5).astype(int)
    cells={(min(2,int(x*3)),min(2,int(y*3))) for x,y in zip(u,v)}
    d['support']={'x_span':float(np.ptp(u)),'y_span':float(np.ptp(v)),
                  'grid_cells':len(cells),'quadrants':len(set(quadrants.tolist())),'accepted_count':n}
    if min(d['support']['x_span'],d['support']['y_span'])<RULES['minimum_span'] or len(cells)<6 or len(set(quadrants.tolist()))<4:
        reasons.append('Accepted centers lack required spans, grid cells or quadrants');return finish()
    X=np.column_stack((np.ones(n),u-.5,v-.5));z=np.array([r['median'] for r in s],dtype=np.float64)
    scale=float(np.max(np.abs(z)));zn=z/scale if scale>0 else z.copy()
    try:
        with np.errstate(over='raise',invalid='raise',divide='raise',under='ignore'):
            _cancel(cancel_event);beta,condition=_fit(X,zn);p=X@beta
            center=p-float(np.mean(p));residual=zn-p
            amplitude_n=float(np.diff(np.quantile(p,[.05,.95],method='linear'))[0])
            residual_n=float(np.quantile(np.abs(residual),.9,method='linear'))
            amp=amplitude_n*scale;R=residual_n*scale
            factor=float(RULES['numerical_floor_multiplier']*n*np.finfo(np.float64).eps*condition)
            numerical_floor=factor*scale
            guard=max(floor,numerical_floor)
            _finite_tree([amp,R,numerical_floor,guard,condition])
            betas=(beta*scale).tolist();pred=(p*scale).tolist();res=(residual*scale).tolist()
            _finite_tree([betas,pred,res])
            deletions=[];max_change=0.
            def deletion_masks():
                for i in range(n): yield 'leave_one_out',s[i]['id'],np.arange(n)!=i
                for q in range(4): yield 'leave_quadrant_out',str(q),quadrants!=q
            for mode,key,keep in deletion_masks():
                _cancel(cancel_event);b_del,cond_del=_fit(X[keep],zn[keep]);p_del=X@b_del
                centered=p_del-float(np.mean(p_del))
                change=float(np.max(np.abs(centered-center)))
                max_change=max(max_change,change)
                deletions.append({'mode':mode,'excluded':key,'retained_count':int(np.count_nonzero(keep)),
                                  'condition_number':cond_del,'centered_prediction_change':change*scale})
            D=max_change*scale
            d['fit']={'coordinate_basis':'[1,x/(width-1)-0.5,y/(height-1)-0.5]',
                      'coefficients':betas,'predictions_at_accepted_centers':pred,'residuals':res,
                      'amplitude':amp,'absolute_residual_q90':R,'condition_number':condition,
                      'scaling_for_arithmetic':scale,'fit_weights':'uniform one per accepted center; no SE weighting'}
            d['sensitivity']={'centering':'arithmetic mean over same original accepted centers for every fit',
                              'maximum_centered_prediction_change':D,'deletions':deletions}
            d['resolution_guard']={'numerical_floor':numerical_floor,'absolute_floor':floor,'threshold':guard,
                                   'definition':'64*N*eps64*condition*maxabsmedian; engineering guard, not a proven error bound'}
            _finite_tree(d)
            if not amp>guard:
                reasons.append('Plane amplitude does not exceed the inspection/resolution floor; no no-gradient claim')
                return finish()
            # Normalized ratios avoid avoidable physical-unit overflow/underflow.
            r_ratio=residual_n/amplitude_n;d_ratio=max_change/amplitude_n
            _finite_tree([r_ratio,d_ratio]);d['fit']['residual_ratio']=r_ratio;d['sensitivity']['deletion_ratio']=d_ratio
            if r_ratio>RULES['maximum_residual_ratio']:reasons.append('Patch medians are not sufficiently close to a plane under the inspection rule')
            if d_ratio>RULES['maximum_deletion_ratio']:reasons.append('Plane is sensitive to deleting individual centers or quadrants')
            if not reasons:
                angle=math.degrees(math.atan2(float(beta[2])/(height-1),float(beta[1])/(width-1)))
                _finite_tree(angle);m.update(value=amp,status='qualified')
                m['gradient'].update(decision='potential_variation',direction_degrees=angle,weights=[1.]*n)
                reasons.append('Reviewed support has a coherent deletion-stable plane under descriptive engineering rules; not statistical significance or a causal background classification')
    except (ArithmeticError,np.linalg.LinAlgError) as exc: invalid(exc)
    return finish()
