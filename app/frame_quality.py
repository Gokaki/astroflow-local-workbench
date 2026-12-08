"""Pre-registration native measurements of individual mono FITS exposures.

No calibration, registration, integration, selection or image writes occur here.
The caller owns the audited async Job and seals the complete quality report.
"""
from copy import deepcopy
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import re

import numpy as np

from catalog import bounded_header_identity, describe, image_header
from provenance import atomic_json, sha256_file
from resources import heavy_stage

POLICY = 'siril-1.4.4-individual-mono-quality-v1'
DETECTOR_PARAMETERS = {'sigma':3.0,'radius':8,'roundness':0.05,'profile':'Gaussian',
                       'relax':False,'convergence':1,'minA':0.0,'maxA':0.0,'maxR':1.0}
STAR_COLUMNS = ['star#','layer','B','A','beta','X','Y','FWHMx [px]','FWHMy [px]',
                'FWHMx ["]','FWHMy ["]','angle','RMSE','mag','Sat','Profile','RA','Dec']
STATISTICS_COLUMNS = ['image','chan','mean','median','sigma','min','max','noise','avgDev','mad','sqrtbwmv']
METRIC_UNITS = {'fwhm_major_px':'native pixels','axis_ratio':'minor/major, dimensionless',
    'eccentricity':'derived sqrt(1 - axis_ratio^2), dimensionless',
    'stars_detected':'native fitted-star count; may be capped', 'stars_usable':'nonflagged valid-fit count',
    'native_saturation_flags':'native relative-dynamic-range heuristic, not physical clipping count',
    'background_median':'native intensity units; compare cohort only',
    'background_noise':'native background-noise estimate in native intensity units; compare cohort only'}
MIN_USABLE_STARS = 20
MIN_OCCUPIED_QUADRANTS = 3


def _integer(value, label):
    if isinstance(value,bool):raise ValueError(label+' must be an integer')
    number=float(value)
    if not math.isfinite(number) or number!=int(number):raise ValueError(label+' must be an integer')
    return int(number)


def _finite(value, label):
    number=float(value)
    if not math.isfinite(number):raise ValueError(label+' is nonfinite')
    return number


def parse_statistics(text, expected_indices):
    """Parse exact 1.4.4 TSV; index errors never shift measurements to a neighbor.

    Structural/global errors are returned separately; an invalid/duplicate frame
    row invalidates that index. Missing frames remain missing, never become zero.
    """
    expected=set(expected_indices)
    reader=csv.DictReader(io.StringIO(text),delimiter='\t')
    result={'columns':reader.fieldnames or [],'rows':{},'errors':{},'global_errors':[],'missing_indices':[]}
    if reader.fieldnames!=STATISTICS_COLUMNS:
        result['global_errors'].append('Unexpected native statistics TSV columns')
        result['missing_indices']=sorted(expected)
        return result
    seen=set()
    for line,row in enumerate(reader,2):
        idx=None
        try:
            idx=_integer(row.get('image'),'image index')
            if idx not in expected:raise ValueError('Unexpected image index '+str(idx))
            if idx in seen:
                result['rows'].pop(idx,None)
                result['errors'].setdefault(idx,[]).append('Duplicate native statistics index')
                continue
            seen.add(idx)
            if None in row or any(v is None for v in row.values()):raise ValueError('Malformed native statistics row')
            if _integer(row['chan'],'channel')!=0:raise ValueError('Expected mono statistics channel 0')
            values={k:_finite(row[k],k) for k in STATISTICS_COLUMNS[2:]}
            if any(values[k]<0 for k in ('sigma','noise','avgDev','mad','sqrtbwmv')):
                raise ValueError('Negative native spread/noise statistic')
            if values['min']>values['max']:raise ValueError('Native minimum exceeds maximum')
            result['rows'][idx]=values
        except (ValueError,TypeError,OverflowError) as exc:
            message='Line '+str(line)+': '+str(exc)
            if idx in expected:
                result['rows'].pop(idx,None);result['errors'].setdefault(idx,[]).append(message)
            else:result['global_errors'].append(message)
    result['missing_indices']=sorted(expected-set(result['rows']))
    return result


def parse_starlist(text, *, image_shape=None, max_stars=2000):
    """Return native fields + robust geometric summaries, never physical saturation.

    Malformed table/index/layer data raises ValueError. Nonfinite or nonpositive
    fit values are explicitly counted/excluded; missing/all-flagged PSF -> null.
    RA/Dec are not quality metrics and uncalibrated 9.99e9 sentinels are ignored.
    """
    columns=None;data=[];declared=None
    for line in text.splitlines():
        if line.startswith('# star#'):
            if columns is not None:raise ValueError('Duplicate native star-list header')
            columns=line[2:].split('\t')
        elif line.startswith('#'):
            found=re.match(r'#\s+(\d+) stars found',line)
            if found:declared=int(found.group(1))
        elif line.strip():data.append(line)
    if columns!=STAR_COLUMNS:raise ValueError('Unexpected native star-list TSV columns')
    stars=[];seen=set();usable=[];flagged=invalid=0;quadrants=set()
    for line in data:
        parts=[p.strip() for p in line.split('\t')]
        if len(parts)!=len(STAR_COLUMNS):raise ValueError('Malformed native star-list row')
        row=dict(zip(STAR_COLUMNS,parts));index=_integer(row['star#'],'star index')
        if index<1 or index in seen:raise ValueError('Duplicate or invalid native star index')
        seen.add(index)
        if _integer(row['layer'],'star layer')!=0:raise ValueError('Expected mono star layer 0')
        flag=_integer(row['Sat'],'native saturation flag')
        if flag not in (0,1):raise ValueError('Invalid native saturation flag')
        flagged+=flag
        if row['Profile']!='Gaussian':raise ValueError('Unexpected fitted PSF profile')
        parsed={'star_index':index,'native_saturation_flag':bool(flag),'profile':row['Profile']}
        valid=True
        for key in ('B','A','beta','X','Y','FWHMx [px]','FWHMy [px]','angle','RMSE','mag'):
            try:parsed[key]=_finite(row[key],key)
            except (ValueError,TypeError):parsed[key]=None;valid=False
        if valid:
            valid=min(parsed['FWHMx [px]'],parsed['FWHMy [px]'],parsed['A'])>0 and parsed['RMSE']>=0
            if image_shape is not None:
                height,width=image_shape
                valid=valid and 0<=parsed['X']<width and 0<=parsed['Y']<height
        parsed['fit_usable']=bool(valid and not flag)
        if not valid:invalid+=1
        if parsed['fit_usable']:
            major=max(parsed['FWHMx [px]'],parsed['FWHMy [px]'])
            ratio=min(parsed['FWHMx [px]'],parsed['FWHMy [px]'])/major
            usable.append((major,ratio,math.sqrt(max(0.,1.-ratio*ratio))))
            if image_shape is not None:
                height,width=image_shape
                quadrants.add((int(parsed['X']>=width/2),int(parsed['Y']>=height/2)))
        stars.append(parsed)
    if declared is not None and declared!=len(stars):raise ValueError('Declared native star count differs from saved rows')
    if seen and seen!=set(range(1,len(stars)+1)):raise ValueError('Native star indices are not contiguous')
    def median(index):return float(np.median([s[index] for s in usable])) if usable else None
    return {'columns':columns,'detected_count':len(stars),'usable_count':len(usable),
        'native_saturation_flag_count':flagged,'invalid_fit_count':invalid,
        'possible_detection_cap':len(stars)>=max_stars,
        'occupied_quadrants':len(quadrants) if image_shape is not None else None,
        'metrics':{'fwhm_major_px':median(0),'axis_ratio':median(1),'eccentricity':median(2)},
        'stars':stars,
        'qualification':'Native saturation flags are relative dynamic-range/fit heuristics; not physical detector clipping evidence.'}


def _identity(path):
    path=Path(path);stat=path.stat()
    return {'resolved_path':str(path.resolve(strict=True)),'device':stat.st_dev,'inode':stat.st_ino,
            'bytes':stat.st_size,'mtime_ns':stat.st_mtime_ns}


def _digest(value):
    if not isinstance(value,str) or not re.fullmatch('[0-9a-fA-F]{64}',value):
        raise ValueError('A full audited source SHA256 is required before quality measurement')
    return value.lower()


def _read_text_evidence(path):
    """Bind parsed small native text to its stable file object and exact SHA."""
    path=Path(path);before=_identity(path);digest=sha256_file(path)
    text=path.read_text()
    if _identity(path)!=before or sha256_file(path)!=digest:
        raise ValueError('Native quality text changed while reading: '+path.name)
    return text,digest


def _canonical(value):
    if value is None or value=='':return None
    if isinstance(value,bool):return value
    try:
        number=float(value)
        if math.isfinite(number):return number
    except (TypeError,ValueError):pass
    return str(value).strip().casefold()


def _cohort(row, header, state, frame_id, channel):
    fields=['object','camera','filter','telescope','focal','pixel_size','bin_x','bin_y','exposure',
            'gain','offset','read_mode','width','height','roi_x','roi_y','rotation']
    numeric={'focal','pixel_size','bin_x','bin_y','exposure','gain','offset',
             'width','height','roi_x','roi_y','rotation'}
    values={key:(_canonical(row.get(key)) if key in numeric else
                 str(row[key]).strip().casefold() if row.get(key) not in (None,'') else None) for key in fields}
    for key in numeric:
        if not isinstance(values[key],(float,int)) or isinstance(values[key],bool):values[key]=None
    if row.get('filter_source')!='header':values['filter']=None
    for key in ('focal','pixel_size','bin_x','bin_y','exposure','width','height'):
        if isinstance(values[key],(int,float)) and values[key]<=0:values[key]=None
    values.update(bitpix=int(header['BITPIX']),bscale=_canonical(header.get('BSCALE',1)),
                  bzero=_canonical(header.get('BZERO',0)),processing_stage=state['processing_stage'],
                  signal_linearity=state.get('signal_linearity','unknown'),channel_layout='mono',
                  declared_channel=channel)
    unknowns=sorted(k for k,v in values.items() if v is None)
    critical={'object','camera','filter','telescope','focal','pixel_size','bin_x','bin_y','exposure','gain','width','height'}
    comparable=not critical.intersection(unknowns)
    # Unknown essential acquisition identity must not silently join two sources.
    key={**values,**({'unproved_identity_frame_id':frame_id} if not comparable else {})}
    cid='cohort-'+hashlib.sha256(json.dumps(key,sort_keys=True,separators=(',',':')).encode()).hexdigest()[:20]
    return {'id':cid,'values':values,'unknown_fields':unknowns,'comparable':comparable,
            'comparison_scope':'Only this compatible acquisition/channel/processing/intensity cohort; no universal SNR ranking'}


def analyze_channel(job, channel, input_item, records_by_id, *, max_stars=2000):
    """Measure the exact ordered paths in channel.lights, including chosen aliases.

    Caller supplies source-content-before.json (or SHA-bearing source_bindings),
    has already audited original files, owns all native lifecycle/cancellation,
    and seals the aggregate report. Source/membership changes are fatal errors.
    Native per-frame measurement failures stay visible and cannot shift indices.
    """
    max_stars=_integer(max_stars,'max_stars')
    if not 100<=max_stars<=2000:raise ValueError('Siril 1.4.4 max_stars must be between 100 and 2000')
    state=deepcopy(input_item.get('declared_state',{}))
    if state.get('processing_stage') not in ('raw','calibrated') or state.get('channel_layout')!='mono':
        raise ValueError('Quality measurement initially supports individual raw/calibrated mono FITS exposures')
    if state.get('signal_linearity','unknown') not in ('linear','unknown'):
        raise ValueError('Nonlinear images cannot be presented as raw/calibrated quality measurements')
    requested=input_item.get('frame_ids',[])
    if not isinstance(requested,list) or not requested or len(set(requested))!=len(requested):
        raise ValueError('Unique requested source IDs are required')
    bindings=job.config.get('source_bindings',{})
    by_path={}
    for fid in requested:
        record=records_by_id.get(fid)
        binding=bindings.get(fid,{})
        source=binding.get('path') or (record or {}).get('path')
        if not source:raise ValueError('Missing requested source path: '+str(fid))
        path=str(Path(source).resolve(strict=True))
        if record and str(Path(record['path']).resolve(strict=True))!=path:
            raise ValueError('Requested record path differs from its audited source binding')
        if path in by_path:raise ValueError('Requested aliases duplicate one physical source path')
        by_path[path]=fid
    paths=[Path(p).resolve(strict=True) for p in channel.get('lights',[])]
    if not paths or len(paths)>65535 or len(set(map(str,paths)))!=len(paths):raise ValueError('Unique selected quality paths are required (at most 65535)')
    if any(str(p) not in by_path for p in paths):raise ValueError('Quality path is not a requested source ID')
    audit_path=Path(job.dir)/'source-content-before.json'
    audit=json.loads(audit_path.read_text()) if audit_path.is_file() else []
    audited={str(Path(r['path']).resolve(strict=True)):r for r in audit}
    key=hashlib.sha256((str(input_item.get('id',''))+'\0'+str(channel.get('name',''))).encode()).hexdigest()[:16]
    work=Path(job.dir)/'frame_quality'/key
    work.parent.mkdir(parents=True,exist_ok=True);work.mkdir(exist_ok=False)
    rows=[];cohorts={};objects=set()
    with heavy_stage(cancel_event=job.cancel_event,on_wait=job.waiting_resources,label='Per-exposure quality measurement'):
        for index,path in enumerate(paths,1):
            job.check_cancel();fid=by_path[str(path)];binding=bindings.get(fid,{})
            original_identity=_identity(path)
            if (original_identity['device'],original_identity['inode']) in objects:raise ValueError('Quality sources alias one physical file object')
            objects.add((original_identity['device'],original_identity['inode']))
            if path.suffix.lower() not in ('.fit','.fits','.fts'):raise ValueError('Initial quality measurements require FITS exposures')
            hbefore=bounded_header_identity(path)
            if 'header_identity' in binding and binding['header_identity']!=hbefore:raise ValueError('Source header differs from the audited preflight binding')
            header=image_header(path);record=describe(path)
            if bounded_header_identity(path)!=hbefore:raise ValueError('Source header changed while reading quality metadata')
            if int(header.get('NAXIS',0)) not in (2,3) or int(header.get('NAXIS3',1))!=1 or record.get('bayer'):
                raise ValueError('Initial quality measurements require mono, non-CFA exposures')
            if min(int(header.get('NAXIS1',0)),int(header.get('NAXIS2',0)))<=0:
                raise ValueError('Individual exposure has invalid spatial geometry')
            if int(header.get('BITPIX',0)) not in (8,16,32,64,-32,-64):raise ValueError('Unsupported FITS intensity domain')
            for count in ('STACKCNT','NCOMBINE'):
                if count in header and _finite(header[count],count)>1:raise ValueError('An integrated master is not an individual exposure')
            kind=str(header.get('IMAGETYP',header.get('FRAME',header.get('FRAME-TYP','')))).strip().casefold()
            if any(s in kind for s in ('master','stack','bias','dark','flat')) or re.search(r'rejection|crop.?mask|weight.?map',kind):
                raise ValueError('Known non-light/master/auxiliary header cannot be measured as individual science exposure')
            if header.get('LINEAR') is False or str(header.get('LINEAR','')).casefold() in ('false','f','0'):
                raise ValueError('Known nonlinear header conflicts with an individual raw/calibrated quality stage')
            expected=_digest(audited.get(str(path),{}).get('sha256') or binding.get('sha256') or binding.get('expected_sha256'))
            if binding.get('expected_sha256') and _digest(binding['expected_sha256'])!=expected:
                raise ValueError('Audited source SHA differs from canonical source expectation')
            observed=sha256_file(path)
            if observed!=expected or _identity(path)!=original_identity:raise ValueError('Quality source changed after its full content audit')
            cohort=_cohort(record,header,state,fid,channel.get('name'));cohorts.setdefault(cohort['id'],{**cohort,'frame_ids':[]})['frame_ids'].append(fid)
            reasons=[]
            if state['processing_stage']=='raw':reasons.append('Raw/pre-calibration diagnostic: detector defects, pedestal, amp glow and flat response may affect measurements; no calibration was run.')
            if state.get('signal_linearity','unknown')=='unknown':reasons.append('Signal linearity is unrecorded; no photometric or detector-linearity proof is inferred.')
            if not kind:reasons.append('The primary header does not explicitly identify a light exposure; supplied individual-stage declaration is retained.')
            if cohort['unknown_fields']:reasons.append('Unknown acquisition metadata: '+', '.join(cohort['unknown_fields']))
            if not cohort['comparable']:reasons.append('Essential acquisition identity is incomplete; this frame is not automatically ranked with other frames.')
            exposure=cohort['values']['exposure']
            temperature=_canonical(record.get('temperature'))
            if not isinstance(temperature,(int,float)) or isinstance(temperature,bool):temperature=None
            rows.append({'frame_id':fid,'index':index,'source_path':str(path),'name':path.name,
                'source_sha256':expected,'measurement_source_sha256':expected,'exposure_seconds':exposure,
                'temperature_celsius':temperature,
                'cohort_id':cohort['id'],'measurement_stage':state['processing_stage']+'/pre-registration',
                'status':'unassessed','reasons':reasons,'metrics':{k:None for k in METRIC_UNITS},
                'evidence':{'header_identity':hbefore,'source_before':original_identity,
                    'header_image_type':kind,'declared_state':deepcopy(state)}})
        for cohort in cohorts.values():
            members=[r for r in rows if r['cohort_id']==cohort['id']]
            values=[r['temperature_celsius'] for r in members if r['temperature_celsius'] is not None]
            unknown=len(members)-len(values)
            cohort['temperature_summary']={'known_count':len(values),'unknown_count':unknown,
                'minimum_celsius':min(values) if values else None,'maximum_celsius':max(values) if values else None}
            if unknown or (values and min(values)!=max(values)):
                qualification=('Measured temperatures differ or are unavailable within this quality-only cohort. '
                    'Thermal/background noise may differ; the user chooses that tradeoff. '
                    'This does not establish temperature-equivalent calibration or waive acquisition matching.')
                cohort['temperature_qualification']=qualification
                for row in members:row['reasons'].append(qualification)
        sequence=Path(job.sequence(paths,work/'inputs','quality'))
        converted=[sequence/f'quality_{i:05d}.fit' for i in range(1,len(rows)+1)]
        if sorted(sequence.glob('quality_*.fit'))!=converted:
            raise ValueError('Converted quality sequence has unexpected/missing index members')
        for row,path in zip(rows,converted):
            job.check_cancel();identity=_identity(path);digest=sha256_file(path)
            if digest!=row['source_sha256']:raise ValueError('Quality conversion changed scientific content or native membership order')
            row['evidence'].update(native_path=str(path),member_before=identity,member_before_sha256=digest)
        stats_path=sequence/'statistics.tsv'
        native_dir=Path(job.siril('quality_'+key+'_measure',[
            'cd '+_quote(sequence),
            'setfindstar reset -sigma=3 -radius=8 -roundness=0.05 -gaussian -relax=off',
            'seqfindstar quality -maxstars='+str(max_stars),
            'seqstat quality '+_quote(stats_path)+' main','close'],cwd=work/'measure'))
        console,console_sha=_read_text_evidence(native_dir/'siril.log')
        version=re.search(r'Welcome to siril ([0-9.]+)',console)
        if not version or version.group(1)!='1.4.4':raise ValueError('Unverified native Siril quality-output version')
        seqfile=sequence/'quality_.seq'
        if not seqfile.is_file():raise ValueError('Native quality sequence receipt is missing')
        seq_text,seq_sha=_read_text_evidence(seqfile)
        included=re.findall(r'^I (\d+) (\d+)$',seq_text,re.M)
        if included!=[(str(i),'1') for i in range(1,len(rows)+1)]:
            raise ValueError('Native quality sequence included indices differ from requested membership')
        stats_sha=None
        if stats_path.is_file():
            stats_text,stats_sha=_read_text_evidence(stats_path)
            statistics=parse_statistics(stats_text,set(range(1,len(rows)+1)))
        else:statistics={'columns':[],'rows':{},'errors':{},'global_errors':['Native statistics TSV is missing'],
            'missing_indices':list(range(1,len(rows)+1))}
        known_lists={f'quality_{i:05d}.lst' for i in range(1,len(rows)+1)}
        if any(p.name not in known_lists for p in (sequence/'cache').glob('quality_*.lst')):
            raise ValueError('Unexpected native quality star-list index')
        for row,path in zip(rows,converted):
            job.check_cancel();idx=row['index'];cohort=cohorts[row['cohort_id']];evidence=row['evidence']
            source=Path(row['source_path'])
            if _identity(source)!=evidence['source_before'] or bounded_header_identity(source)!=evidence['header_identity']:
                raise ValueError('Quality source identity/header changed during measurement')
            identity=_identity(path);digest=sha256_file(path)
            if identity!=evidence['member_before'] or digest!=evidence['member_before_sha256']:
                raise ValueError('Native quality member changed during measurement')
            source_after=digest if path.resolve()==source.resolve() else sha256_file(source)
            if source_after!=row['source_sha256']:raise ValueError('Original quality source changed during measurement')
            header_after=bounded_header_identity(source)
            if _identity(source)!=evidence['source_before'] or header_after!=evidence['header_identity'] or _identity(path)!=identity:
                raise ValueError('Quality source/member changed during its final content rebind')
            evidence.update(member_after=identity,member_after_sha256=digest,source_after_sha256=source_after,
                source_header_after=header_after,statistics_path=str(stats_path),statistics_sha256=stats_sha)
            lst=sequence/'cache'/f'quality_{idx:05d}.lst'
            stars=None;star_error=None
            if lst.is_file():
                star_text,star_sha=_read_text_evidence(lst)
                try:stars=parse_starlist(star_text,image_shape=(int(cohort['values']['height']),int(cohort['values']['width'])),max_stars=max_stars)
                except (ValueError,TypeError,OverflowError) as exc:star_error=str(exc)
                if sha256_file(lst)!=star_sha:raise ValueError('Native star list changed while parsing')
                evidence.update(starlist_path=str(lst),starlist_sha256=star_sha)
            else:row['reasons'].append('No native fitted-star list was saved; PSF metrics are unassessed.')
            stat=statistics['rows'].get(idx)
            invalid=statistics['global_errors']+statistics['errors'].get(idx,[])
            if invalid:row['reasons'].extend(invalid)
            elif stat is None:row['reasons'].append('No native statistics row was saved for this exact frame index.')
            if stat is not None and not statistics['global_errors']:
                row['metrics'].update(background_median=stat['median'],background_noise=stat['noise'])
                evidence['native_statistics']=stat
            if star_error:row['reasons'].append('Invalid native star list: '+star_error)
            if stars is not None:
                row['metrics'].update(**stars['metrics'],stars_detected=stars['detected_count'],
                    stars_usable=stars['usable_count'],native_saturation_flags=stars['native_saturation_flag_count'])
                evidence['psf_summary']={k:v for k,v in stars.items() if k!='stars'}
                row['reasons'].append(stars['qualification'])
                if stars['usable_count']==0:row['reasons'].append('No usable nonflagged stellar fits; PSF metrics remain unassessed, not zero.')
                elif stars['usable_count']<MIN_USABLE_STARS:row['reasons'].append('Fewer than '+str(MIN_USABLE_STARS)+' usable fits; PSF summary has limited support (engineering screening policy).')
                if stars['occupied_quadrants']<MIN_OCCUPIED_QUADRANTS:row['reasons'].append('Usable stellar fits cover fewer than '+str(MIN_OCCUPIED_QUADRANTS)+' image quadrants; spatial coverage is limited.')
                if stars['possible_detection_cap']:row['reasons'].append('Detected-star count reaches the requested fitting cap; it is not a complete physical star count.')
                if stars['invalid_fit_count']:row['reasons'].append(str(stars['invalid_fit_count'])+' invalid/nonfinite PSF fits were excluded from geometric summaries.')
            if star_error or invalid:row['status']='failed'
            elif stars is None or stars['usable_count']==0:row['status']='unassessed'
            elif stat is None or state['processing_stage']=='raw' or state.get('signal_linearity','unknown')=='unknown' or cohort['unknown_fields'] or cohort.get('temperature_qualification') or not evidence['header_image_type'] or stars['usable_count']<MIN_USABLE_STARS or stars['occupied_quadrants']<MIN_OCCUPIED_QUADRANTS or stars['possible_detection_cap'] or stars['invalid_fit_count']:
                row['status']='qualified'
            else:row['status']='measured'
        # Output evidence must remain the exact content used above, not a later rewrite.
        if stats_sha is not None and sha256_file(stats_path)!=stats_sha:raise ValueError('Native statistics changed while building quality report')
        if sha256_file(seqfile)!=seq_sha or sha256_file(native_dir/'siril.log')!=console_sha:
            raise ValueError('Native sequence/log changed while building quality report')
        report={'policy':POLICY,'input_id':input_item.get('id'),'channel':channel.get('name'),
            'measurement_stage':state['processing_stage']+'/pre-registration','declared_state':state,
            'state_provenance':deepcopy(input_item.get('provenance',{})),
            'calibration_performed':False,'native_version':version.group(1),
            'detector_parameters':{**DETECTOR_PARAMETERS,'max_stars':max_stars},
            'metric_units':deepcopy(METRIC_UNITS),'frames':rows,'cohorts':list(cohorts.values()),
            'coverage':{'requested_count':len(rows),**{status+'_count':sum(r['status']==status for r in rows) for status in ('measured','qualified','unassessed','failed')}},
            'warnings':['Quality metrics represent different tradeoffs; no universal optimal-SNR score or automatic source rejection is inferred.',
                'The input processing-stage declaration is recorded; this measurement does not establish calibration lineage or detector linearity.',
                'Native saturation flags are not physical detector-clipping evidence.',
                'All intensity statistics use native units; compare within the recorded acquisition/intensity cohort only.'],
            'artifacts':{'sequence':str(seqfile),'sequence_sha256':seq_sha,
                'statistics':str(stats_path) if stats_sha else None,'statistics_sha256':stats_sha,
                'native_log':str(native_dir/'siril.log'),'native_log_sha256':console_sha},
            'scientific_acceptance':False,'selection_applied':False}
        atomic_json(work/'channel-report.json',report,immutable=True)
        report['report_path']=str(work/'channel-report.json')
        return report


def _quote(value):
    # Match the reviewed native whole-token quoting; never build a shell command.
    value=str(value)
    if any(c in value for c in ('"','\n','\r','\x00')):
        raise ValueError('Native quality path contains unsupported quotes/control characters')
    return '"'+value+'"'
