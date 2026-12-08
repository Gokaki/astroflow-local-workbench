"""Post-stack read-only diagnostic adapter, OFFLINE CANDIDATE.

Root owns canonical input resolution, typed Job, heavy/all-seven admission,
source audit, cancellation lifecycle, exposure/report publication and recovery.
No default runner, agent, existing-host IPC, science write or automatic retry.
"""
from workbench_config import configured_path
from pathlib import Path
from copy import deepcopy
from contextlib import ExitStack,contextmanager
import hashlib,os,stat
from poststack_quality import build_metric
POLICY='poststack-native-pi31-component-range-v3'
OUTPUT_COMPONENT_QUALIFICATION = (
    'Measures current stored output components only. R/G/B identify output array planes, '
    'not authenticated physical filters, OSC/debayer history or independent acquisitions. '
    'Mono identifies the current one-plane image, not a proven raw filter exposure. '
    'Capture lineage, exposure, calibration and processing qualifications remain unchanged; '
    'no physical whole-image or nebular SNR is established.')
PI=str(configured_path('PIXINSIGHT', 'unconfigured/PixInsight'))
QUALIFICATION='Native PSF estimator is not physical whole-image or nebular SNR; covariance and estimator fallback details are not exported.'
import csv
import io
import json
import math
import re

STAR_COLUMNS = ['star#','layer','B','A','beta','X','Y','FWHMx [px]','FWHMy [px]',
                'FWHMx ["]','FWHMy ["]','angle','RMSE','mag','Sat','Profile','RA','Dec']
STAT_KEYS = {'mean','median','sigma','noise','min','max','total_pix_count','good_pix_count'}


class NativeEvidenceError(ValueError):
    pass


def finite(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise NativeEvidenceError(label + ' must be a finite native number')
    return value


def count(value, label):
    value = finite(value, label)
    if value < 0 or value != int(value) or value > 2**53-1:
        raise NativeEvidenceError(label + ' is not a safely exact nonnegative count')
    return str(int(value))


def load_json(text):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result: raise NativeEvidenceError('Duplicate JSON key: ' + key)
            result[key] = value
        return result
    def bad(value): raise NativeEvidenceError('Nonstandard JSON number: ' + value)
    return json.loads(text, object_pairs_hook=pairs, parse_constant=bad)


def parse_statistics(text, expected_channels):
    if expected_channels not in (1, 3) or type(expected_channels) is not int:
        raise NativeEvidenceError('Only known mono or RGB layout is supported')
    raw = load_json(text)
    if not isinstance(raw, dict) or not isinstance(raw.get('headers'), list):
        raise NativeEvidenceError('Native headers array missing')
    stats = raw.get('statistics')
    if not isinstance(stats, dict): raise NativeEvidenceError('Native statistics object missing')
    expected = {'channel'+str(i) for i in range(expected_channels)}
    extra = set(stats)-expected
    if extra: raise NativeEvidenceError('Unexpected native statistics channels')
    result = {}
    for channel in sorted(expected):
        row = stats.get(channel)
        if row is None:
            result[channel] = {'status':'unavailable','reason':'Native channel statistics absent','value':None}
            continue
        if not isinstance(row, dict) or set(row) != STAT_KEYS:
            raise NativeEvidenceError('Native channel fields changed')
        values = {k:finite(row[k], channel+'.'+k) for k in STAT_KEYS}
        if values['min'] > values['max'] or values['sigma'] < 0 or values['noise'] < 0:
            raise NativeEvidenceError('Invalid extrema or negative dispersion')
        total = count(values['total_pix_count'], 'total count')
        good = count(values['good_pix_count'], 'good count')
        if int(good) > int(total): raise NativeEvidenceError('Good count exceeds total')
        if int(total)==0 or int(good)==0:
            reason='No native total samples' if int(total)==0 else 'No native valid samples'
            result[channel]={'status':'unavailable','value':None,'reason':reason,
                'statistics':values,'sample_count':total,'good_sample_count':good,
                'noise_status':'unavailable','noise_reason':reason}
            continue
        result[channel] = {'status':'measured','statistics':values,
            'sample_count':total,'good_sample_count':good,
            'noise_status':'qualified' if values['noise'] > 0 else 'unavailable',
            'noise_reason':'Native row-difference noise; structure/correlation/zero exclusion apply'
                if values['noise'] > 0 else 'Zero/degenerate native noise does not establish zero uncertainty'}
    return result


def parse_stars(text, expected_layer):
    if type(expected_layer) is not int or expected_layer not in (0,1,2):
        raise NativeEvidenceError('Explicit layer 0,1,2 is required')
    lines=text.splitlines(); declared=[];headers=[];data=[];parameter_layers=[]
    for line in lines:
        if line.startswith('# star#'): headers.append(line[2:].split('\t'))
        elif line.startswith('#'):
            n=re.match(r'#\s+(\d+) stars found',line)
            if n:declared.append(int(n.group(1)))
            n=re.search(r'\blayer=(\d+)\b',line)
            if n:parameter_layers.append(int(n.group(1)))
        elif line.strip():data.append(line)
    if headers != [STAR_COLUMNS] or len(declared)!=1 or parameter_layers != [expected_layer]:
        raise NativeEvidenceError('Native star table declaration/layer changed')
    rows=[];seen=set()
    for line in data:
        fields=[x.strip() for x in line.split('\t')]
        if len(fields)!=len(STAR_COLUMNS):raise NativeEvidenceError('Malformed star row')
        row=dict(zip(STAR_COLUMNS,fields))
        if not row['star#'].isdigit() or int(row['star#']) in seen:
            raise NativeEvidenceError('Bad or duplicate star identity')
        seen.add(int(row['star#']))
        if row['layer']!=str(expected_layer):raise NativeEvidenceError('Wrong measured star layer')
        values={k:finite(float(row[k]),k) for k in ('X','Y','FWHMx [px]','FWHMy [px]','B','A','RMSE')}
        if row['Sat'] not in ('0','1') or row['Profile']!='Gaussian':
            raise NativeEvidenceError('Unrecognized native profile/saturation flag')
        usable=row['Sat']=='0' and min(values['FWHMx [px]'],values['FWHMy [px]'],values['A'])>0 and values['RMSE']>=0
        rows.append({'native':row,'values':values,'usable':usable})
    if len(rows)!=declared[0]:raise NativeEvidenceError('Declared/fitted star count differs')
    return {'rows':rows,'expected_layer':expected_layer,'fwhm_quantization_px':0.01,
            'SNR':None,'SNR_reason':'findstar does not perform valid aperture photometry'}



def siril_statistics_readiness(text, *, raw_artifact):
    """Retain strict parser failure as unavailable, never rename native keys.

    This is wire-readiness evidence, not a validated metric/report. A schema
    success is only parseable_not_measured and does not prove native accuracy.
    """
    if not isinstance(raw_artifact,str) or not raw_artifact:
        raise NativeEvidenceError('Raw JSON evidence identity required')
    try:
        parse_statistics(text,3)
    except (NativeEvidenceError, json.JSONDecodeError) as exc:
        return {'status':'unavailable','value':None,'reason':'Native Siril statistics wire rejected',
                'native_error':str(exc),'raw_artifact':raw_artifact,'repaired':False}
    return {'status':'parseable_not_measured','raw_artifact':raw_artifact,'repaired':False}


def _subframe_scope(case,expected_path):
    if not isinstance(case,dict) or case.get('path')!=expected_path:
        raise NativeEvidenceError('PSF source path mismatch')
    required={'routine':'SubframeSelector.prototype.MeasureSubframes','fileCache':'false',
        'scaleUnit':'SubframeSelector.prototype.Pixel','dataUnit':'SubframeSelector.prototype.Normalized',
        'roiX0':'0','roiY0':'0','roiX1':'0','roiY1':'0'}
    for name in ('process_before','process_after'):
        source=case.get(name)
        if not isinstance(source,str):raise NativeEvidenceError('Native process readback missing')
        for field,expected in required.items():
            values=re.findall(r'(?m)^\s*P\.'+re.escape(field)+r'\s*=\s*([^;]+);',source)
            if len(values)!=1 or values[0].strip()!=expected:
                raise NativeEvidenceError('Native process readback differs: '+name+'.'+field)
    return required


def parse_subframe_case(case, expected_path):
    scope=_subframe_scope(case,expected_path)
    if case.get('executeGlobal') is not True:
        return {'status':'unavailable','value':None,'reason':case.get('error','Native measurement failed'),
                'native_readback':scope}
    rows=case.get('rows')
    if not isinstance(rows,list) or len(rows)!=1 or not isinstance(rows[0],list) or len(rows[0])!=31:
        raise NativeEvidenceError('Expected the observed installed31-column SubframeSelector schema')
    row=rows[0]
    if row[3]!=expected_path:raise NativeEvidenceError('Native measurement row points to a different source')
    if type(row[1]) is not bool or type(row[2]) is not bool:
        raise NativeEvidenceError('Native row enabled/locked flags must be Boolean')
    for i in range(31):
        if i not in (1,2,3,7,28):finite(row[i],'measurement column '+str(i))
    for i in (0,14,25):count(row[i],'native index/count '+str(i))
    for i in (5,9,12,14,21,22,23,24,25,26,27):
        if row[i]<0:raise NativeEvidenceError('Negative native count/flux/noise/PSF value')
    if not 0<=row[6]<=1:raise NativeEvidenceError('Native eccentricity outside[0,1]')
    degenerate=any(row[i]==0 for i in (12,14,21,25))
    marker={'invalid_number':'NaN'}
    if degenerate:
        for i in (7,28):
            if row[i]!=marker:
                finite(row[i],'degenerate native estimator column '+str(i))
                if row[i]!=0:raise NativeEvidenceError('Positive native PSF estimator contradicts zero measurement domain')
        return {'status':'unavailable','value':None,
            'reason':'Zero valid-star/PSF/flux/noise domain; native PSFSNR is not defined',
            'raw_psfsnr':row[28],'raw_psf_signal_weight':row[7],'native_readback':scope,'native_row':row,
            'noise':{'status':'qualified' if row[12]>0 else 'unavailable',
                'value':row[12] if row[12]>0 else None,
                'estimator_id':'pi.subframeselector.native_noise','unit':'native_intensity',
                'reason':'Native estimator selection/fallback not exported; not Siril/MRS-only/Sn-scaled noise'}}
    finite(row[7],'positive-domain PSFSignalWeight')
    if row[7]<0:raise NativeEvidenceError('Negative native PSFSignalWeight')
    finite(row[28],'positive-domain PSFSNR') # Exact marker only allowed above.
    if row[28]<=0 or row[5]<=0:raise NativeEvidenceError('Nonpositive PSFSNR/FWHM in positive fitted-star domain')
    return {'status':'qualified','value':row[28],'estimator_id':'pi.psf_snr_estimator',
        'unit':'native_psf_snr_estimator','scope':{'domain':'full_frame','channel':'explicit_mono_plane'},
        'physical_claim':False,'covariance_components':'unknown','native_psf_count':count(row[25],'PSF count'),
        'source_signal_total_flux':row[21],'native_noise_sigma':row[12],'native_readback':scope,
        'noise':{'status':'qualified','value':row[12],'estimator_id':'pi.subframeselector.native_noise',
            'unit':'native_intensity','reason':'Native estimator selection/fallback not exported; not Siril/MRS-only/Sn-scaled noise'},
        'reason':'Native PSF estimator, not full-image/nebula/physical SNR'}

PI_SCRIPT_TEMPLATE='/* Native adapter template; caller owns canonical source/Job admission.\n * One fresh stock host; no image processing/output routine or existing IPC.\n */\nfunction requireValue(ok, message) { if (!ok) throw new Error(message); }\nfunction numberCell(v) {\n   // JSON.stringify silently turns NaN/Infinity into null: retain the distinction.\n   if (typeof v == \'number\' && !isFinite(v))\n      return {invalid_number:String(v)};\n   return v;\n}\nfunction runQuality59(config) {\n   var report = {ok:false, process:\'SubframeSelector\', cases:[],\n      measurement_origin:\'current exact mono measurement copies, no inherited signal/noise metadata\',\n      scope:\'full-frame selected mono plane; no physical whole-image SNR claim\'};\n   try {\n      requireValue(config.cases.length >= 1 && config.cases.length <= 3,\n                   \'One to three eligible components required\');\n      var mono = config.cases[0].id === \'Mono\';\n      requireValue(!mono || config.cases.length === 1, \'Mono must be measured alone\');\n      var previous = -1, paths = {};\n      for (var j = 0; j < config.cases.length; ++j) {\n         var c = config.cases[j];\n         var rank = mono ? (c.id === \'Mono\' ? 0 : -1) : [\'R\',\'G\',\'B\'].indexOf(c.id);\n         requireValue(rank >= 0 && rank > previous, \'Unknown, mixed, duplicate or reordered component\');\n         requireValue(typeof c.path === \'string\' && c.path.length > 0 && !paths[c.path],\n                      \'Distinct exact component paths required\');\n         previous = rank;\n         paths[c.path] = true;\n      }\n      for (var i=0; i<config.cases.length; ++i) {\n         var item=config.cases[i], result={id:item.id,path:item.path,ok:false};\n         var P = new SubframeSelector;\n         requireValue(typeof SubframeSelector.prototype.Pixel == \'number\', \'Pixel enum unavailable\');\n         requireValue(typeof SubframeSelector.prototype.Normalized == \'number\', \'Normalized enum unavailable\');\n         P.routine=SubframeSelector.prototype.MeasureSubframes;\n         P.nonInteractive=true;\n         P.fileCache=false; // Never borrow an old stat/mtime-keyed process cache.\n         P.noNoiseAndSignalWarnings=false;\n         P.scaleUnit=SubframeSelector.prototype.Pixel;\n         P.dataUnit=SubframeSelector.prototype.Normalized;\n         P.subframes=[[true,item.path]]; // Installed official WBPP two-column route.\n         // No ROI: current official implementation measures signal/noise before\n         // cropping the geometric PSF detector. An ROI claim would be false.\n         P.roiX0=P.roiY0=P.roiX1=P.roiY1=0;\n         result.process_before=P.toSource();\n         try {\n            result.executeGlobal=P.executeGlobal();\n            result.rows=[];\n            for(var r=0;r<P.measurements.length;++r) {\n               var row=[];\n               for(var c=0;c<P.measurements[r].length;++c)row.push(numberCell(P.measurements[r][c]));\n               result.rows.push(row);\n            }\n            result.ok=result.executeGlobal === true;\n         } catch(e) { result.error=String(e); }\n         result.process_after=P.toSource();\n         report.cases.push(result);\n         // Keep per-component failure as unavailable; never retry or invent a value.\n         // A constant image may be inapplicable. Native failure/zero result\n         // remains unavailable; a zero or infinite PSFSNR is never "excellent".\n      }\n      report.ok=true;\n   } catch(e) { report.error=String(e); throw e; }\n   finally { File.writeTextFile(config.receipt,JSON.stringify(report,null,2)+\'\\n\'); }\n}\n// Materializer appends ONLY literal sealed JSON config + runQuality59(config).\n'


def _text(v,label):
    if not isinstance(v,str) or not v.strip() or '\x00' in v or len(v)>4096:
        raise NativeEvidenceError(label+' requires bounded nonempty text')
    return v


def component_plan(artifact):
    """Pure current-plane admission; acquisition metadata remains documentary."""
    if not isinstance(artifact, dict):
        raise NativeEvidenceError('Canonical artifact object required')
    a = deepcopy(artifact)
    for k in ('id', 'path', 'target', 'filter', 'stage'):
        _text(a.get(k), 'artifact.'+k)
    if (not Path(a['path']).is_absolute() or not isinstance(a.get('sha256'), str) or
            not re.fullmatch('[0-9a-f]{64}', a['sha256'])):
        raise NativeEvidenceError('Canonical absolute path and complete expected SHA required')
    shape = a.get('spatial_shape')
    if (not isinstance(shape, list) or len(shape) != 2 or
            any(type(n) is not int or not 0 < n <= 2**31-1 for n in shape) or shape[0]*shape[1] > 2**53-1):
        raise NativeEvidenceError('Spatial shape must be positive integer [height,width]')
    if a.get('signal_linearity') not in ('linear', 'nonlinear', 'unknown'):
        raise NativeEvidenceError('Explicit signal state required')
    layout = a.get('layout'); mode = a.get('acquisition_mode'); reason = None
    if layout not in ('mono', 'RGB', 'CFA') or mode not in ('mono', 'osc', 'unknown'):
        raise NativeEvidenceError('Explicit layout/acquisition mode required')
    evidence = a.get('acquisition_evidence', [])
    if (not isinstance(evidence, list) or len(evidence) > 1000 or
            any(not isinstance(v, str) or not v.strip() for v in evidence)):
        raise NativeEvidenceError('Acquisition evidence must be strings')
    if Path(a['path']).suffix.lower() not in ('.fit', '.fits', '.fts'):
        reason = 'First adapter requires a canonical FITS primary; no implicit XISF decoder or format conversion is run.'
    elif a['stage'] != 'integrated':
        reason = 'The current-output native family requires the existing supported integrated-artifact stage, not raw exposure analysis.'
    elif layout == 'CFA':
        reason = 'CFA subgrid/native metric mapping has not been verified; no automatic debayer is performed.'
    if reason is None and mode == 'osc' and (layout != 'RGB' or not evidence):
        reason = 'Claimed OSC acquisition requires current RGB layout and documentary provenance; no acquisition identity is inferred.'
    names = ['R', 'G', 'B'] if layout == 'RGB' else ['Mono']
    inherited = a.get('qualifications', [])
    if (not isinstance(inherited, list) or len(inherited) > 1000 or
            any(not isinstance(q, str) or not q.strip() for q in inherited)):
        raise NativeEvidenceError('Artifact qualifications must be explicit strings')
    quals = list(dict.fromkeys(inherited+[OUTPUT_COMPONENT_QUALIFICATION, QUALIFICATION,
        'Native intensity is the current stored scale, not electrons or a calibrated photon count.']))
    if a['signal_linearity'] != 'linear':
        quals.append('Scientific signal linearity is '+a['signal_linearity']+'; postprocessing can change noise and PSF interpretation.')
    scope = dict(policy='stored-output-component-scope-v1', basis='current_stored_array',
        channels={name:index for index, name in enumerate(names)},
        channel_semantics='output plane labels, not authenticated acquisition/filter identities',
        acquisition_mode=mode, acquisition_identity_inferred=False, physical_snr_claim=False)
    return dict(artifact=a, supported=reason is None, reason=reason, components=names, qualifications=quals,
        measurement_scope=scope, measurement_qualification=OUTPUT_COMPONENT_QUALIFICATION,
        rows_default=128, python_block_budget_bytes=64*1024**2,
        memory_scope='Row-streamed decomposition is bounded; PI native full-frame buffers are not bounded by this Python block size.')


def _scope(domain,channel,evidence):return {'domain':domain,'channel':channel,'evidence':list(evidence)}


def component_metrics(case,component,spatial_shape,raw_evidence):
    """Map exact observed PI schema into b4d2 typed domain definitions."""
    _text(component,'component');_text(raw_evidence,'raw evidence')
    parsed=parse_subframe_case(case,case['path']);row=case['rows'][0] if case.get('executeGlobal') is True else None
    if row is not None and (row[1] is not True or row[2] is not False):
        raise NativeEvidenceError('Measurement row must be enabled and unlocked for this owned analysis')
    full=_scope('full_image',component,[raw_evidence]);stars=_scope('stellar_sample',component,[raw_evidence])
    pixels=str(spatial_shape[0]*spatial_shape[1]);out=[]
    def metric(suffix,kind,estimator,value,status,unit,scope,samples,reason,**extra):
        return build_metric(metric_id=component+'.'+suffix,kind=kind,estimator_id=estimator,value=value,status=status,
            unit=unit,scope=scope,sample_count=samples,reason=reason,
            assumptions=[OUTPUT_COMPONENT_QUALIFICATION,QUALIFICATION,'No cross-target, cross-filter or differently processed quality ranking is implied.'] if status=='qualified' else [],
            source_evidence=[raw_evidence],**extra)
    active=parsed['status']=='qualified'
    psf_count=count(row[25],'PSF count') if row else '0'
    detected=count(row[14],'detected count') if row else '0'
    noise=parsed.get('noise',{'status':'unavailable','value':None,'reason':parsed['reason']})
    out.append(metric('noise','noise','pi.subframeselector.native_noise',noise['value'],noise['status'],'native_intensity',full,pixels,
        noise['reason'],native_noise_sample_count=None,sample_count_basis='input_canvas_pixels; native valid-noise subset count not exported'))
    model={'covariance_components':'unknown','physical_claim':False,'validated':False,'source_poisson':'not_modelled',
        'components':[{'component':'native_estimator','included_in':'native_formula','scope':full,'evidence':[raw_evidence]}] if active else [],
        'cross_scope_handling':'Signal is aggregated fitted stellar flux; native noise is evaluated on the full measurement plane. No ROI or common physical covariance is claimed.'}
    out.append(metric('psf_snr','snr','pi.psf_snr_estimator',parsed['value'],parsed['status'],'native_psf_snr_estimator',stars,psf_count,
        parsed['reason'],snr_definition='native_psf_estimator',signal_scope=stars,noise_scope=full,error_model=model,
        native_psf_count=psf_count,source_signal_total_flux=parsed.get('source_signal_total_flux'),
        formula_validation='native value retained; no Python exact-equality runtime oracle'))
    for suffix,index,unit in [('fwhm',5,'px'),('eccentricity',6,'dimensionless_eccentricity')]:
        available=row is not None and int(detected)>0 and row[5]>0
        out.append(metric(suffix,'psf','pi.subframeselector.'+suffix,row[index] if available else None,'qualified' if available else 'unavailable',
            unit,stars,detected,'Native detector/PSF sample median; not a physical whole-image quality score.' if available else 'No usable native stellar width/shape sample.'))
    out.append(metric('detected_stars','descriptive','pi.subframeselector.detected_star_count',int(detected) if row else None,
        'measured' if row else 'unavailable','count',full,pixels,'Detected stars in the full component, not an exposure or independent-noise count.'))
    out.append(metric('psf_fits','descriptive','pi.subframeselector.psf_fit_count',int(psf_count) if row else None,
        'measured' if row else 'unavailable','count',full,pixels,'Native successful PSF fit count, separate from total detected stars.'))
    return out,parsed


def unavailable_metrics(plan,reason,status='unavailable'):
    if status not in ('unavailable','failed'):raise NativeEvidenceError('Unsupported failure status')
    metrics=[]
    for channel in plan['components']:
        full=_scope('full_image',channel,[]);stellar=_scope('stellar_sample',channel,[])
        fields=[('noise','noise','pi.subframeselector.native_noise','native_intensity',full),
            ('psf_snr','snr','pi.psf_snr_estimator','native_psf_snr_estimator',stellar),
            ('fwhm','psf','pi.subframeselector.fwhm','px',stellar),
            ('eccentricity','psf','pi.subframeselector.eccentricity','dimensionless_eccentricity',stellar),
            ('detected_stars','descriptive','pi.subframeselector.detected_star_count','count',full),
            ('psf_fits','descriptive','pi.subframeselector.psf_fit_count','count',full)]
        for suffix,kind,estimator,unit,scope in fields:
            extra={}
            if kind=='snr':extra={'snr_definition':'native_psf_estimator','signal_scope':stellar,'noise_scope':full,
                'error_model':{'covariance_components':'unknown','physical_claim':False,'validated':False,
                'source_poisson':'not_modelled','components':[],'cross_scope_handling':'No applicable native stellar measurement was obtained.'}}
            metrics.append(build_metric(metric_id=channel+'.'+suffix,estimator_id=estimator,kind=kind,
                value=None,status=status,unit=unit,scope=scope,sample_count='0',reason=_text(reason,'reason'),assumptions=[OUTPUT_COMPONENT_QUALIFICATION],source_evidence=[],**extra))
    return metrics


def _hash(path,job):
    p=Path(path);a=p.stat();h=hashlib.sha256()
    if not stat.S_ISREG(a.st_mode):raise NativeEvidenceError('Regular image/evidence file required')
    with p.open('rb') as f:
        while True:
            job.check_cancel();block=f.read(4*1024**2)
            if not block:break
            h.update(block)
    z=p.stat()
    if (a.st_dev,a.st_ino,a.st_size,a.st_mtime_ns)!=(z.st_dev,z.st_ino,z.st_size,z.st_mtime_ns):
        raise NativeEvidenceError('File structure changed during content check')
    return h.hexdigest()


def _bounded_bytes(path,limit=16*1024**2):
    a=path.stat()
    if a.st_size>limit:raise NativeEvidenceError('Native metadata exceeds bounded capacity')
    with path.open('rb') as f:raw=f.read(limit+1)
    b=path.stat()
    if len(raw)>limit or (a.st_dev,a.st_ino,a.st_size,a.st_mtime_ns)!=(b.st_dev,b.st_ino,b.st_size,b.st_mtime_ns):raise NativeEvidenceError('Native metadata changed or exceeded capacity while reading')
    return raw


def _json_file(path):return load_json(_bounded_bytes(path).decode('utf-8'))


def _sealed_json(path,job):
    raw=_bounded_bytes(path);digest=hashlib.sha256(raw).hexdigest();data=load_json(raw.decode('utf-8'))
    if _hash(path,job)!=digest:raise NativeEvidenceError('Native metadata differs from the bytes actually parsed')
    return data,digest


def _sealed_stars(path,job):
    raw=_bounded_bytes(path);digest=hashlib.sha256(raw).hexdigest()
    data=parse_stars(raw.decode('utf-8'),0)
    if _hash(path,job)!=digest:raise NativeEvidenceError('Native star table differs from the bytes actually parsed')
    return {'raw_sha256':digest,'table':data}


def _write_json(path,value):
    from provenance import atomic_json
    atomic_json(path,value,immutable=True)


def _audit(job,artifact):
    rows=_json_file(Path(job.dir)/'source-content-before.json')
    if not isinstance(rows,list):raise NativeEvidenceError('Current Job source audit list is required')
    exact=[r for r in rows if isinstance(r,dict) and r.get('path')==artifact['path']]
    if len(exact)!=1 or exact[0].get('sha256')!=artifact['sha256']:
        raise NativeEvidenceError('Artifact differs from the current Job complete source audit')
    if Path(artifact['path']).resolve()!=Path(artifact['path']):raise NativeEvidenceError('Artifact must use the canonical audited path')
    s=Path(artifact['path']).stat()
    for key,value in [('device',s.st_dev),('inode',s.st_ino),('bytes',s.st_size),('mtime_ns',s.st_mtime_ns)]:
        if key not in exact[0] or exact[0][key]!=value:raise NativeEvidenceError('Current source identity differs from execution audit: '+key)
    return exact[0]


class NativeOwnershipError(NativeEvidenceError):pass


def _runner(job,log):
    p=log.with_suffix(log.suffix+'.runner.json');relative=p.relative_to(Path(job.dir)).as_posix()
    if relative not in job.native_receipts or p.resolve()!=p or not p.is_relative_to(Path(job.dir).resolve()):
        raise NativeOwnershipError('Only this Job registered runner receipt is eligible')
    try:data,digest=_sealed_json(p,job)
    except Exception as exc:raise NativeOwnershipError('Registered native ownership receipt could not be read') from exc
    drain=data.get('descendant_drain',{})
    if drain.get('inspection_status')!='verified' or drain.get('remaining_members')!=[]:
        raise NativeOwnershipError('Native private group was not verified empty')
    if data.get('returncode')!=0:raise NativeEvidenceError('Registered native process did not exit successfully')
    return {'relative':relative,'sha256':digest,'record':data}


def _cfa_metadata(header, artifact, shape):
    """Only exact current RGB3 can retain historical CFA tags as documentary."""
    tags = {k:deepcopy(header[k]) for k in ('BAYERPAT', 'BAYPAT', 'CFA')
            if header.get(k) not in (None, '')}
    if not tags:
        return {}, None
    h, w = artifact['spatial_shape']
    if not (shape == [3, h, w] and artifact['layout'] == 'RGB' and component_plan(artifact)['supported']):
        return None, 'CFA keyword on a source without verified current RGB3 layout; no debayer or automatic CFA assignment was performed.'
    return dict(retained_acquisition_cfa_keywords=tags, current_layout='RGB',
        interpretation='Retained documentary acquisition keywords, not current one-plane CFA; acquisition mode remains unchanged',
        acquisition_evidence=deepcopy(artifact.get('acquisition_evidence', [])),
        qualifications=['Historical CFA tags on exact RGB3 data do not establish OSC lineage. Current output planes are measured without debayering; capture provenance remains unchanged.']), None


@contextmanager
def _range_stack():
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
            else: failure.add_note('Measurement resource close: '+str(exc))
    if failure is not None:
        raise failure


def _component_subset(components):
    """Only canonical ordered RGB subsets or Mono alone, with unique paths."""
    if not isinstance(components, list) or not 1 <= len(components) <= 3:
        raise NativeEvidenceError('One to three exact eligible components required')
    if any(not isinstance(c, dict) or type(c.get('id')) is not str for c in components):
        raise NativeEvidenceError('Typed eligible component IDs required')
    names = [c['id'] for c in components]
    if names != ['Mono']:
        if any(name not in ('R', 'G', 'B') for name in names):
            raise NativeEvidenceError('Unknown or mixed Mono/RGB component')
        ranks = [('R', 'G', 'B').index(name) for name in names]
        if any(a >= b for a, b in zip(ranks, ranks[1:])):
            raise NativeEvidenceError('Duplicate or reordered eligible components')
    paths = [_text(c.get('path'), 'component.path') for c in components]
    if any(not Path(path).is_absolute() for path in paths) or len(set(paths)) != len(paths):
        raise NativeEvidenceError('Distinct canonical absolute component paths required')
    return names


def _planes(job, artifact, work, rows):
    """Complete all plane copies/readback before independent PI range admission."""
    import numpy as np
    from astropy.io import fits
    from resources import require_disk
    h, w = artifact['spatial_shape']; rgb = artifact['layout'] == 'RGB'
    names = ['R', 'G', 'B'] if rgb else ['Mono']
    primary_bytes = h*w*len(names)*4; row_bytes = w*len(names)*16
    if row_bytes > 64*1024**2:
        return None, 'One full source row exceeds the64MiB Python block budget; no native metrics were launched.'
    rows = min(rows, max(1, (64*1024**2)//row_bytes))
    require_disk(primary_bytes+128*1024**2, path=work)
    source = Path(artifact['path']); outputs = []; statistics = {}; writes = []
    with _range_stack() as stack:
        hdus = stack.enter_context(fits.open(source, mode='readonly', memmap=False, do_not_scale_image_data=True))
        image = hdus[0]; header = image.header
        shape = [header.get('NAXIS'+str(i)) for i in range(header.get('NAXIS', 0), 0, -1)]
        allowed = [[3, h, w]] if rgb else [[h, w], [1, h, w]]
        if shape not in allowed:
            raise NativeEvidenceError('Audited shape/layout contradicts the current primary')
        if (header.get('BITPIX') != -32 or type(header.get('BSCALE', 1)) is bool or
                type(header.get('BZERO', 0)) is bool or header.get('BSCALE', 1) != 1 or header.get('BZERO', 0) != 0):
            return None, 'Native adapter supports unscaled primary F32 only; no conversion/normalization was performed.'
        acquisition_metadata, why = _cfa_metadata(header, artifact, shape)
        if why:
            return None, why
        for name in names:
            target = work/(name+'.fit')
            minimal = fits.Header({'SIMPLE':True, 'BITPIX':-32, 'NAXIS':2, 'NAXIS1':w, 'NAXIS2':h})
            if isinstance(header.get('BUNIT'), str): minimal['BUNIT'] = header['BUNIT']
            minimal['HISTORY'] = 'AstroFlow exact component copy; no inherited PCL signal/noise estimates; source untouched.'
            dst = stack.enter_context(open(target, 'ab+', opener=lambda path, flags:os.open(path, flags|os.O_CREAT|os.O_EXCL, 0o600)))
            writer = fits.StreamingHDU(dst, minimal); stack.callback(writer.close); writes.append(writer)
            outputs.append({'id':name, 'path':str(target), 'source_acquisition_metadata':deepcopy(acquisition_metadata)})
            statistics[name] = dict(sample_count=0, nonfinite=0, negative=0, over_one=0,
                                    zero=0, one=0, minimum=None, maximum=None)
        for y in range(0, h, rows):
            job.check_cancel(); sl = (slice(y, min(y+rows, h)), slice(None))
            block = np.asarray(image.section[(slice(None), *sl)] if len(shape) == 3 else image.section[sl], dtype=np.float32)
            if block.ndim == 2: block = block[None, ...]
            for i, name in enumerate(names):
                b = block[i]
                if not np.isfinite(b).all():
                    return None, 'Nonfinite source samples: no PI components were launched; whole-source finite admission failed.'
                s = statistics[name]; s['sample_count'] += int(b.size)
                s['negative'] += int(np.count_nonzero(b < 0))
                s['over_one'] += int(np.count_nonzero(b > 1))
                s['zero'] += int(np.count_nonzero(b == 0))
                s['one'] += int(np.count_nonzero(b == 1))
                low, high = float(b.min()), float(b.max())
                s['minimum'] = low if s['minimum'] is None else min(s['minimum'], low)
                s['maximum'] = high if s['maximum'] is None else max(s['maximum'], high)
                writes[i].write(b)  # Original signed/>1 bits retained; no numeric mapping.
        if any(not writer.writecomplete for writer in writes) or any(s['sample_count'] != h*w for s in statistics.values()):
            raise NativeEvidenceError('Incomplete component primary')
    mismatches = {name:0 for name in names}
    with _range_stack() as stack:
        src = stack.enter_context(fits.open(source, mode='readonly', memmap=False, do_not_scale_image_data=True))
        copied = [stack.enter_context(fits.open(c['path'], mode='readonly', memmap=False, do_not_scale_image_data=True))[0] for c in outputs]
        if any(list(image.shape) != [h, w] for image in copied):
            raise NativeEvidenceError('Serialized component geometry differs')
        for y in range(0, h, rows):
            job.check_cancel(); sl = (slice(y, min(y+rows, h)), slice(None))
            a = np.asarray(src[0].section[(slice(None), *sl)] if len(shape) == 3 else src[0].section[sl], dtype=np.float32)
            if a.ndim == 2: a = a[None, ...]
            for i, name in enumerate(names):
                b = np.asarray(copied[i].section[sl], dtype=np.float32)
                if a[i].shape != b.shape:
                    raise NativeEvidenceError('Serialized component block geometry differs')
                mismatches[name] += int(np.count_nonzero(a[i].view('u4') != b.view('u4')))
    if any(mismatches.values()):
        raise NativeEvidenceError('Serialized measurement component differs from its source plane bits')
    for component in outputs:
        s = statistics[component['id']]
        eligible = s['negative'] == 0 and s['over_one'] == 0
        reason = ('Complete exact F32 component satisfies the verified PI[0,1] profile.' if eligible else
            'PI F32[0,1] unsupported for output '+component['id']+': negative_count='+str(s['negative'])+
            ', over_one_count='+str(s['over_one'])+', minimum='+repr(s['minimum'])+', maximum='+repr(s['maximum'])+
            '. No clipping, offset or scaling was applied.')
        component.update(sha256=_hash(component['path'], job),
            statistics={k:str(v) if k in ('sample_count', 'nonfinite', 'negative', 'over_one', 'zero', 'one') else v for k, v in s.items()},
            bit_mismatches=str(mismatches[component['id']]),
            pi_admission=dict(eligible=eligible, profile='unscaled_f32_0_1', reason=reason))
    return outputs, None


def _preserved(job,components):
    for row in components:
        if _hash(row['path'],job)!=row['sha256']:raise NativeEvidenceError('Measurement plane changed after serialization or native measurement')


def _measure_pi(job, components, work):
    names = _component_subset(components)  # Before script, Job.command or host.
    raw = work/'native-pi.json'; script = work/'measure-pi.js'; log = work/'pi.log'
    config = {'cases':[{'id':c['id'], 'path':c['path']} for c in components], 'receipt':str(raw)}
    with _range_stack() as stack:
        stream = stack.enter_context(script.open('x'))
        stream.write(PI_SCRIPT_TEMPLATE+'\nvar config='+json.dumps(config, ensure_ascii=True, allow_nan=False)+';\nrunQuality59(config);\n')
    argv = [PI, '--new', '--automation-mode', '--no-startup-scripts', '--no-startup-check-updates', '--no-startup-gui-messages', '--no-splash', '--run='+str(script), '--force-exit']
    job.command(argv, work, log, timeout=900)
    runner = _runner(job, log); console = _bounded_bytes(log, 64*1024**2); text = console.decode('utf-8')
    console_sha = hashlib.sha256(console).hexdigest()
    if _hash(log, job) != console_sha: raise NativeEvidenceError('Native console changed during version binding')
    if not re.search(r'\bPixInsight Core 1\.9\.3(?:\s|$)', text):
        raise NativeEvidenceError('Observed PI version is not the verified1.9.3 schema; native metrics remain unavailable')
    native, raw_sha = _sealed_json(raw, job)
    cases = native.get('cases') if isinstance(native, dict) else None
    if (not isinstance(native, dict) or native.get('ok') is not True or not isinstance(cases, list) or
            len(cases) != len(components) or any(not isinstance(c, dict) for c in cases) or
            [c.get('id') for c in cases] != names or [c.get('path') for c in cases] != [c['path'] for c in components]):
        raise NativeEvidenceError('Native envelope/case identities incomplete, reordered or mismatched')
    return native, {'relative':raw.relative_to(job.dir).as_posix(), 'sha256':raw_sha, 'console_sha256':console_sha,
        'runner':runner, 'script_sha256':_hash(script, job), 'pixinsight_version':'1.9.3',
        'version_basis':'native console; not an extra host query', 'argv':argv}


def analyze_artifact(job, artifact, *, work_name='poststack-native', rows=128, measure_siril_stars=False):
    """Same owned quality lifecycle, mixed per-component range applicability."""
    if not isinstance(work_name, str) or not re.fullmatch('[a-z0-9][a-z0-9-]{0,63}', work_name):
        raise NativeEvidenceError('Owned work leaf required')
    if type(rows) is not int or not 1 <= rows <= 128 or type(measure_siril_stars) is not bool:
        raise NativeEvidenceError('Bounded row count and typed optional measurement required')
    plan = component_plan(artifact); job.check_cancel()
    work = Path(job.dir)/work_name; work.mkdir(exist_ok=False)
    result = dict(policy=POLICY, artifact=plan['artifact'], qualifications=plan['qualifications'],
        measurement_scope=deepcopy(plan['measurement_scope']), components=[], component_admission={},
        statistics_wire={'status':'unavailable', 'value':None,
            'reason':'Siril1.4.4 jsonmetadata statistics key lifetime is unverified/known defective; it is not invoked by default or repaired.',
            'basis':'QUALITY59_NATIVE_JSON_FAILURE.md; saved native duplicate-key failure'}, raw_evidence=[], metrics=[])
    components = None
    try:
        if not plan['supported']:
            result.update(metrics=unavailable_metrics(plan, plan['reason']), status='unavailable')
        else:
            _audit(job, artifact)
            components, why = _planes(job, artifact, work, rows)
            if components is None:
                result.update(metrics=unavailable_metrics(plan, why), status='unavailable')
            else:
                if [c['id'] for c in components] != plan['components']:
                    raise NativeEvidenceError('Complete copied components differ from the original plan')
                result['components'] = components
                for component in components:
                    for qualification in component.get('source_acquisition_metadata', {}).get('qualifications', []):
                        if qualification not in result['qualifications']: result['qualifications'].append(qualification)
                if _hash(artifact['path'], job) != artifact['sha256']:
                    raise NativeEvidenceError('Source changed during measurement-plane preparation')
                _preserved(job, components)
                eligible = [c for c in components if c['pi_admission']['eligible']]
                result['component_admission'] = {c['id']:deepcopy(c['pi_admission']) for c in components}
                by_id = {}
                for component in components:
                    if not component['pi_admission']['eligible']:
                        by_id[component['id']] = unavailable_metrics(
                            {**plan, 'components':[component['id']]}, component['pi_admission']['reason'])
                result['metrics'] = [metric for name in plan['components'] for metric in by_id.get(name, [])]
                result['pi_requested_components'] = [c['id'] for c in eligible]
                if eligible:
                    try:
                        native, evidence = _measure_pi(job, eligible, work)
                        raw = evidence['relative']+'#sha256='+evidence['sha256']; result['raw_evidence'].append(evidence)
                        for component, case in zip(eligible, native['cases']):
                            metrics, parsed = component_metrics(case, component['id'], artifact['spatial_shape'], raw)
                            by_id[component['id']] = metrics; component['native'] = parsed
                    except Exception as exc:
                        job.check_cancel()
                        if isinstance(exc, NativeOwnershipError) or (getattr(job, 'native_process', None) and
                                job.native_process.get('status') in ('running_descendants', 'inspection_failed')):
                            raise
                        for component in eligible:
                            by_id[component['id']] = unavailable_metrics({**plan, 'components':[component['id']]},
                                'Native measurement failed: '+str(exc), 'failed')
                        result['native_error'] = {'type':type(exc).__name__, 'message':str(exc), 'raw_files_retained':True}
                result['metrics'] = [metric for name in plan['components'] for metric in by_id[name]]
                result['status'] = ('qualified' if any(m['status'] in ('measured', 'qualified') for m in result['metrics'])
                    else 'failed' if result.get('native_error') else 'unavailable')
                # Includes rejected B: complete copies never escape integrity checks.
                _preserved(job, components)
                if measure_siril_stars and eligible:
                    commands = ['requires 1.4.4', 'setfindstar reset -sigma=3 -radius=8 -roundness=0.05 -gaussian -relax=off']
                    for component in eligible:
                        commands += ['load '+json.dumps(component['path']), 'findstar -layer=0 -maxstars=2000 -out='+component['id']+'.lst', 'close']
                    try:
                        siril = work/'siril'; job.siril('poststack_stars', commands, cwd=siril, timeout=900)
                        result['optional_siril_stars'] = {c['id']:_sealed_stars(siril/(c['id']+'.lst'), job) for c in eligible}
                        result['optional_siril_runner'] = _runner(job, siril/'siril.log')
                    except Exception as exc:
                        job.check_cancel()
                        if isinstance(exc, NativeOwnershipError) or (getattr(job, 'native_process', None) and
                                job.native_process.get('status') in ('running_descendants', 'inspection_failed')):
                            raise
                        result['optional_siril_error'] = {'status':'failed', 'message':str(exc), 'raw_files_retained':True}
                if measure_siril_stars:
                    result['optional_siril_scope'] = {'requested_components':[c['id'] for c in eligible],
                        'skipped_components':[c['id'] for c in components if not c['pi_admission']['eligible']],
                        'no_host_when_empty':True}
                _preserved(job, components)
            if _hash(artifact['path'], job) != artifact['sha256']:
                raise NativeEvidenceError('Source changed during native quality measurement')
        job.check_cancel(); path = work/'receipt.json'; _write_json(path, result)
        return {**result, 'receipt_path':str(path), 'receipt_sha256':_hash(path, job)}
    except BaseException as exc:
        # Failure does not skip complete-copy/source checks or replace first error.
        if components and all('sha256' in c for c in components):
            try: _preserved(job, components)
            except BaseException as after: exc.add_note('Final component integrity: '+str(after))
        try:
            if _hash(artifact['path'], job) != artifact['sha256']:
                raise NativeEvidenceError('Source changed on failed native quality path')
        except BaseException as after:
            exc.add_note('Final source integrity: '+str(after))
        result.update(status='failed', error={'type':type(exc).__name__, 'message':str(exc)},
                      error_notes=list(getattr(exc, '__notes__', [])))
        try: _write_json(work/'failure-receipt.json', result)
        except BaseException as after: exc.add_note('Failure receipt retention: '+str(after))
        raise
