"""Offline accepted-background plane diagnostic. No file/image/native/agent IO.

Caller authenticates artifact, masks, review and sample uncertainty. This module
validates their declarations and fits only supplied scalar samples. It does not
discover sky, subtract a model, or estimate a causal pollution probability.
"""
import copy
import math
import re
import numpy as np

VERSION = 'accepted_background_huber_plane_v1'
DEFAULTS = dict(minimum_samples=12, minimum_span=.5, minimum_grid_cells=6,
                huber_t=1.345, max_iterations=40, convergence=1e-9,
                rank_cutoff=1e-12, maximum_condition=1e6,
                amplitude_floor_sigma=3., stability_fraction=.25,
                residual_fraction=.5, maximum_uncertainty_ratio=1e6)
LIMITS = ['Caller-supplied evidence is not authenticated by this pure kernel.',
          'A plane cannot identify light pollution, instrumental variation or diffuse astronomical signal.',
          'Decision thresholds are engineering inspection rules, not a significance test or confidence probability.',
          'Amplitude describes accepted sample centers, not an extrapolated full-image range.',
          'Quadrant sensitivity is not proof of arbitrary mask/grid or covariance-model stability.']


class BackgroundContractError(ValueError):
    pass


def _text(v, name):
    if not isinstance(v, str) or not v.strip() or len(v)>4096:
        raise BackgroundContractError(name+' must be a nonempty bounded string')
    return v


def _strings(v, name, required=False):
    if not isinstance(v, list) or len(v)>1000:
        raise BackgroundContractError(name+' must be a bounded string list')
    out=[_text(x,name) for x in v]
    if required and not out:raise BackgroundContractError(name+' requires evidence')
    return out


def _num(v, name):
    if type(v) not in (int,float) or (type(v) is int and abs(v)>2**53-1) or not math.isfinite(v):
        raise BackgroundContractError(name+' must be a finite JSON-safe number, not Boolean')
    return float(v)


def _integer(v,name,lo,hi):
    if type(v) is not int or not lo<=v<=hi:
        raise BackgroundContractError(name+' outside bounded integer domain')
    return v


def _cancel(event):
    if event is not None and event.is_set():raise BackgroundContractError('Background diagnostic cancelled')


def _derived_finite(value, path='derived'):
    """Check the entire exported tree, including Python-scalar calculations.

    NumPy errstate does not replace this guard. Do not cap or replace invalid
    numbers; callers discard incomplete derived diagnostics on numeric failure.
    """
    if value is None or type(value) in (str,bool):return
    if type(value) in (int,float):
        if not math.isfinite(value):raise ArithmeticError('Nonrepresentable finite diagnostic: '+path)
        return
    if isinstance(value,list):
        for i,v in enumerate(value):_derived_finite(v,path+'['+str(i)+']')
        return
    if isinstance(value,dict):
        for k,v in value.items():_derived_finite(v,path+'.'+k)
        return
    raise ArithmeticError('Non-JSON diagnostic type: '+path)


def _options(options):
    p=dict(DEFAULTS)
    if options is not None:
        if not isinstance(options,dict) or set(options)-set(p):
            raise BackgroundContractError('Unknown background parameter')
        p.update(options)
    for k in ('minimum_samples','minimum_grid_cells','max_iterations'):
        _integer(p[k],k,{'minimum_samples':6,'minimum_grid_cells':4,'max_iterations':1}[k],
                 {'minimum_samples':10000,'minimum_grid_cells':9,'max_iterations':200}[k])
    for k in set(p)-{'minimum_samples','minimum_grid_cells','max_iterations'}:
        p[k]=_num(p[k],k)
        if p[k]<=0:raise BackgroundContractError(k+' must be positive')
    if p['minimum_span']>1 or p['rank_cutoff']>=1 or p['convergence']>=1:
        raise BackgroundContractError('Fraction/cutoff parameters outside domain')
    if p['maximum_condition']<1 or p['maximum_uncertainty_ratio']<1:
        raise BackgroundContractError('Condition/uncertainty ratio must be at least1')
    return p


def _input(artifact,samples,context):
    if not isinstance(artifact,dict):raise BackgroundContractError('Artifact required')
    a={k:_text(artifact.get(k),'artifact.'+k) for k in ('id','sha256','unit','channel','signal_linearity')}
    if not re.fullmatch('[0-9a-f]{64}',a['sha256']):raise BackgroundContractError('Canonical artifact SHA required')
    if a['signal_linearity'] not in ('linear','nonlinear','unknown'):raise BackgroundContractError('Unknown signal state')
    shape=artifact.get('spatial_shape')
    if not isinstance(shape,list) or len(shape)!=2:raise BackgroundContractError('Canvas [height,width] required')
    a['spatial_shape']=[_integer(n,'canvas',2,2**31-1) for n in shape]
    if not isinstance(samples,list) or len(samples)>10000:raise BackgroundContractError('At most10000 samples')
    rows=[];ids=set();points=set();evidence_items=0;text_characters=0
    for s in samples:
        if not isinstance(s,dict):raise BackgroundContractError('Each sample must be an object')
        row={k:_num(s.get(k),'sample.'+k) for k in ('x','y','median')}
        row['id']=_text(s.get('id'),'sample.id')
        if row['id'] in ids or (row['x'],row['y']) in points:raise BackgroundContractError('Duplicate sample identity/center')
        ids.add(row['id']);points.add((row['x'],row['y']))
        if not 0<=row['x']<=shape[1]-1 or not 0<=row['y']<=shape[0]-1:raise BackgroundContractError('Sample outside pixel-center canvas')
        if 'unit' in s and s['unit']!=a['unit']:raise BackgroundContractError('Sample/artifact units disagree')
        row['valid_count']=_integer(s.get('valid_count'),'sample.valid_count',1,2**53-1)
        row['uncertainty']=None if s.get('uncertainty') is None else _num(s['uncertainty'],'sample.uncertainty')
        if row['uncertainty'] is not None and row['uncertainty']<0:raise BackgroundContractError('Negative sample uncertainty')
        row['evidence']=_strings(s.get('evidence'),'sample.evidence',True)
        evidence_items+=len(row['evidence'])
        text_characters+=len(row['id'])+sum(map(len,row['evidence']))
        if evidence_items>20000 or text_characters>2000000:
            raise BackgroundContractError('Sample documentary evidence exceeds bounded capacity')
        rows.append(row)
    if not isinstance(context,dict):raise BackgroundContractError('Coverage/mask/review context required')
    if context.get('artifact_sha256')!=a['sha256']:raise BackgroundContractError('Background context belongs to a different artifact seal')
    c={'artifact_sha256':a['sha256']}
    for name in ('coverage','source_mask'):
        obj=context.get(name)
        if not isinstance(obj,dict):raise BackgroundContractError(name+' identity required')
        c[name]={'id':_text(obj.get('id'),name+'.id'),'evidence':_strings(obj.get('evidence'),name+'.evidence')}
    cv=context['coverage'].get('accepted_centers_valid')
    if type(cv) is not bool:raise BackgroundContractError('Coverage validity must be Boolean')
    c['coverage']['accepted_centers_valid']=cv
    b=context.get('background_review');u=context.get('uncertainty')
    if not isinstance(b,dict) or not isinstance(u,dict):raise BackgroundContractError('Background and uncertainty review required')
    if b.get('basis') not in ('user_reviewed','reference_validated','automatic_candidates','unknown'):
        raise BackgroundContractError('Unknown background review basis')
    if b.get('diffuse_emission') not in ('excluded_from_support','possible','unknown'):
        raise BackgroundContractError('Declare diffuse-signal ambiguity')
    if u.get('kind') not in ('sample_median_uncertainty','unknown') or u.get('correlation_handling') not in ('documented','unknown'):
        raise BackgroundContractError('Declare sample-median uncertainty and correlation handling')
    c['background_review']={k:b[k] for k in ('basis','diffuse_emission')}
    c['background_review']['evidence']=_strings(b.get('evidence'),'background review evidence')
    c['uncertainty']={k:u[k] for k in ('kind','correlation_handling')}
    c['uncertainty']['evidence']=_strings(u.get('evidence'),'uncertainty evidence')
    c['qualifications']=_strings(context.get('qualifications',[]),'qualifications')
    return a,rows,c


def _fit(X,z,sigma,p,event):
    # A common relative scale avoids enormous inverse-square weights. This
    # algebraic weight normalization does not modify input medians or units.
    base=(float(sigma.min())/sigma)**2
    w=base.copy();previous=None;converged=False
    for iteration in range(p['max_iterations']):
        _cancel(event);sw=np.sqrt(w)
        beta,_,rank,singular=np.linalg.lstsq(X*sw[:,None],z*sw,rcond=p['rank_cutoff'])
        if rank!=3 or singular[-1]<=0:raise ArithmeticError('Sample design is rank deficient')
        condition=float(singular[0]/singular[-1])
        if condition>p['maximum_condition']:raise ArithmeticError('Weighted sample design is ill conditioned')
        prediction=X@beta;residual=z-prediction
        if not np.all(np.isfinite(beta)) or not np.all(np.isfinite(residual)):raise ArithmeticError('Nonfinite fit')
        if previous is not None and float(np.max(np.abs(prediction-previous)))<=p['convergence']:
            converged=True;break
        previous=prediction
        standardized=np.abs(residual/sigma)
        robust=np.ones(len(z));outside=standardized>p['huber_t']
        robust[outside]=p['huber_t']/standardized[outside]
        w=base*robust
        if not np.all(np.isfinite(w)) or np.any(w<=0):raise ArithmeticError('Invalid robust weights')
    if not converged:raise ArithmeticError('Huber fit did not converge within the configured budget')
    return beta,w,dict(iterations=iteration+1,condition_number=condition,
                       base_weights=base.tolist(),robust_factors=(w/base).tolist())


def diagnose_background(*,artifact,samples,context,options=None,cancel_event=None):
    """Return {metric,diagnostic}; caller seals/persists and authenticates inputs.

    Unsupported background is inconclusive/null, not an automatic sky fit.
    All data are supplied scalars; no file paths are opened and no pixel arrays
    are accepted. Every returned value describes this accepted support only.
    """
    _cancel(cancel_event);p=_options(options);a,rows,c=_input(artifact,samples,context)
    n=len(rows);h,w=a['spatial_shape'];reasons=[]
    metric=dict(metric_id='background_variation_'+a['channel'],estimator_id=VERSION,kind='gradient',
        value=None,unit=a['unit'],status='unavailable',reason='Background assessment incomplete',
        scope=dict(domain='accepted_background_centers',channel=a['channel'],
                   evidence=c['background_review']['evidence'],mask_id=c['source_mask']['id']),
        sample_count=str(n),assumptions=LIMITS.copy(),source_evidence=[a['id']+'#sha256='+a['sha256']],
        gradient=dict(decision='inconclusive',direction_degrees=None,coordinate_system='image_x_right_y_down',
            accepted_centers=[[s['x'],s['y']] for s in rows],weights=[],model_id=VERSION,
            amplitude_definition='model_p95_minus_p5_at_accepted_centers',quantile_method='numpy.linear.unweighted'))
    d=dict(algorithm_version=VERSION,numpy_version=np.__version__,artifact=a,samples=rows,
           context=c,parameters=p,fit=None,coverage=None,stability=None,limitations=LIMITS.copy(),
           causal_claim=False,probability=None,science_pixels_modified=False)
    def numeric_failure(exc):
        # Retain finite original samples/evidence, not a partly invalid model.
        metric.update(value=None,status='unavailable')
        metric['gradient'].update(decision='inconclusive',direction_degrees=None,weights=[])
        d.update(fit=None,stability=None,numeric_failure=str(exc))
        reasons.append('Plane diagnostic is inapplicable: '+str(exc))
    def finish():
        try:_derived_finite({'metric':metric,'diagnostic':d})
        except ArithmeticError as exc:
            numeric_failure(exc)
            d['coverage']=None
            _derived_finite({'metric':metric,'diagnostic':d})
        metric['reason']='; '.join(reasons)
        if a['signal_linearity']!='linear':
            metric['assumptions'].append('Unknown/nonlinear signal linearity: trend is in stored intensity only.')
        return copy.deepcopy({'metric':metric,'diagnostic':d})
    b=c['background_review'];u=c['uncertainty']
    if b['basis'] not in ('user_reviewed','reference_validated') or not b['evidence']:
        reasons.append('No reviewed or reference-supported background basis; automatic candidates are not proved sky')
    if b['diffuse_emission']!='excluded_from_support':reasons.append('Diffuse astronomical structure may occupy the sample support')
    if not c['coverage']['accepted_centers_valid'] or not c['coverage']['evidence'] or not c['source_mask']['evidence']:
        reasons.append('Valid coverage and source-mask evidence are required')
    if u['kind']!='sample_median_uncertainty' or u['correlation_handling']!='documented' or not u['evidence']:
        reasons.append('Sample-median uncertainty/correlation basis is not documented')
    if any(s['uncertainty'] is None or s['uncertainty']<=0 for s in rows):reasons.append('Positive sample-median uncertainty is unavailable')
    if n<p['minimum_samples']:reasons.append('Insufficient accepted background centers')
    if reasons:return finish()
    xy=np.array([[s['x']/(w-1),s['y']/(h-1)] for s in rows],dtype=float)
    spans=np.ptp(xy,axis=0);cells={(min(2,int(x*3)),min(2,int(y*3))) for x,y in xy}
    quadrants=(xy[:,0]>=.5).astype(int)+2*(xy[:,1]>=.5).astype(int)
    d['coverage']=dict(span_fraction=spans.tolist(),occupied_grid_cells=len(cells),grid_shape=[3,3],
                       quadrant_counts=[int(np.count_nonzero(quadrants==q)) for q in range(4)],
                       meaning='Distribution of supplied centers, not a full-image mask coverage fraction')
    if min(spans)<p['minimum_span'] or len(cells)<p['minimum_grid_cells'] or len(set(quadrants.tolist()))!=4:
        reasons.append('Insufficient two-dimensional spatial support');return finish()
    sigma=np.array([s['uncertainty'] for s in rows],dtype=float)
    if float(sigma.max()/sigma.min())>p['maximum_uncertainty_ratio']:
        reasons.append('Uncertainty dynamic range exceeds the weighted-fit budget');return finish()
    values=np.array([s['median'] for s in rows],dtype=float);origin=float(np.median(values))
    X=np.column_stack((np.ones(n),xy[:,0]-.5,xy[:,1]-.5))
    try:
        with np.errstate(over='raise',invalid='raise',divide='raise'):
            scale=max(float(np.max(np.abs(values-origin))),float(np.median(sigma)))
            z=(values-origin)/scale;su=sigma/scale
            beta,weights,details=_fit(X,z,su,p,cancel_event)
            predictions=origin+scale*(X@beta);residual=values-predictions
            amplitude=float(np.quantile(predictions,.95,method='linear')-np.quantile(predictions,.05,method='linear'))
            floor=p['amplitude_floor_sigma']*float(np.median(sigma))
            residual_p95=float(np.quantile(np.abs(residual),.95,method='linear'))
            _derived_finite(dict(scale=scale,amplitude=amplitude,amplitude_floor=floor,
                                 residual_abs_p95=residual_p95))
            stability=[]
            for q in range(4):
                keep=quadrants!=q
                if int(np.count_nonzero(keep))<6:raise ArithmeticError('Too few centers for quadrant sensitivity')
                alt,_,_= _fit(X[keep],z[keep],su[keep],p,cancel_event)
                delta=scale*(X@(alt-beta));delta-=float(np.median(delta))
                stability.append(dict(omitted_quadrant=q,retained_count=int(np.count_nonzero(keep)),
                                      centered_prediction_difference_p95=float(np.quantile(np.abs(delta),.95,method='linear'))))
            stability_limit=max(floor,p['stability_fraction']*amplitude)
            residual_limit=max(floor,p['residual_fraction']*amplitude)
            _derived_finite(dict(stability=stability,limit=stability_limit,residual_limit=residual_limit))
            d['fit']=dict(center_value=float(origin+scale*beta[0]),
                slope_x_per_pixel=float(scale*beta[1]/(w-1)),slope_y_per_pixel=float(scale*beta[2]/(h-1)),
                normalization=dict(x_center=(w-1)/2,y_center=(h-1)/2,x_extent=w-1,y_extent=h-1),
                predictions_at_accepted_centers=predictions.tolist(),residuals=residual.tolist(),
                residual_abs_p95=residual_p95,weighted_rms=float(np.sqrt(np.average(residual**2,weights=weights))),
                amplitude_at_accepted_centers=amplitude,**details)
            d['stability']=dict(method='leave_one_spatial_quadrant_out_centered_predictions',variants=stability,
                                limit=stability_limit,residual_limit=residual_limit,amplitude_floor=floor,
                                statistical_significance_test=False)
            metric['gradient']['weights']=(weights/weights.max()).tolist()
            if max(s['centered_prediction_difference_p95'] for s in stability)>stability_limit:
                reasons.append('Trend is sensitive to omitted spatial support');return finish()
            if residual_p95>residual_limit:
                reasons.append('A low-order plane does not adequately describe the accepted samples');return finish()
            metric.update(value=amplitude,status='qualified')
            if amplitude>floor:
                metric['gradient']['decision']='potential_variation'
                metric['gradient']['direction_degrees']=math.degrees(math.atan2(d['fit']['slope_y_per_pixel'],d['fit']['slope_x_per_pixel']))
                reasons.append('Potential variation exceeds the configured amplitude-to-sample-uncertainty inspection rule')
            else:
                metric['gradient']['decision']='no_significant_trend_under_test'
                reasons.append('Trend is not above the configured inspection rule; this is not a significance test or proof of no gradient')
    except (np.linalg.LinAlgError,ArithmeticError,FloatingPointError,OverflowError) as exc:
        numeric_failure(exc)
    return finish()
