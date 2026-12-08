"""Auditable native processing; every job owns a new directory, sources are read-only."""
from workbench_config import configured_path
from pathlib import Path
from datetime import datetime
import hashlib
import configparser
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid

import numpy as np
from astropy.io import fits
from PIL import Image
from scipy.ndimage import binary_fill_holes

from catalog import PROJECT, ARCHIVE, describe, image_header,bounded_header_identity,processing_state_evidence
from resources import heavy_stage, ResourceCancelled, require_disk, process_tree_rss
from provenance import atomic_json, image_statistics, difference_statistics, sha256_file, utc_now, select_image_hdu

SPCC_LOCAL_ROUTE_READY = True
GROUPED_INTEGRATION_READY = True  # First mono family only; reviewed native membership/range/mean fixtures.
SIRIL = configured_path('SIRIL', 'unconfigured/siril-cli')
PI = configured_path('PIXINSIGHT', 'unconfigured/PixInsight')
SIRIL_CONFIG = configured_path('SIRIL_CONFIG', 'unconfigured/siril.ini')
RUNS = PROJECT / 'runs'
MODES = {'RGB': ['R', 'G', 'B'], 'LRGB': ['L', 'R', 'G', 'B'], 'HOO': ['H', 'O'],
         'SHO': ['S', 'H', 'O'], 'OSC': ['RGB'], 'Mono': ['L']}
ROLES = ['bias', 'dark', 'flat', 'darkflat']
JOBS = {}
ACTIVE_LOCK = threading.Lock()


def quote(value):
    s = str(value)
    if any(c in s for c in ['"', '\n', '\r', '\x00']):
        raise ValueError('Path or response name contains unsupported control characters or quotes')
    return '"' + s + '"'


def json_write(path, value):
    atomic_json(path, value)


def number(options, key, default, low, high):
    value = float(options.get(key, default))
    if not np.isfinite(value) or not low <= value <= high:
        raise ValueError(f'{key} must be between {low} and {high}')
    return value


def metadata_match(light, cal, role):
    errors, missing = [], []
    keys = ['width', 'height', 'camera', 'bin_x', 'bin_y', 'gain', 'offset', 'read_mode', 'roi_x', 'roi_y','planes']
    if light.get('bayer') or cal.get('bayer'): keys+=['bayer','cfa_x','cfa_y']
    if role in {'dark', 'darkflat'}:
        keys += ['temperature', 'exposure']
    if role == 'flat':
        keys += ['filter','telescope','focal','pixel_size','rotation']
    for key in keys:
        a, b = light.get(key), cal.get(key)
        if a in ('', None) or b in ('', None):
            missing.append(key)
            continue
        if key in {'focal','pixel_size','rotation'}:
            try:
                av,bv=float(a),float(b)
                if not np.isfinite([av,bv]).all() or (key!='rotation' and min(av,bv)<=0):raise ValueError()
            except (ValueError,TypeError,OverflowError):
                missing.append(key)
                continue
        if key == 'temperature':
            same = abs(float(a) - float(b)) <= 2
        elif key == 'exposure':
            same = abs(float(a) - float(b)) <= max(.01, .001 * float(a))
        elif key=='rotation':
            # Identical orientation may serialize as 0 and 360 degrees. This
            # tolerance is numerical comparison, not an allowed optical drift.
            same=abs((av-bv+180)%360-180)<=1e-7
        elif key in {'width','height','bin_x','bin_y','gain','offset','roi_x','roi_y','planes','cfa_x','cfa_y','focal','pixel_size'}:
            try: same = float(a)==float(b)
            except (ValueError,TypeError): same = str(a).strip().casefold()==str(b).strip().casefold()
        else:
            same = str(a).strip().casefold() == str(b).strip().casefold()
        if not same:
            errors.append(f'{key}: light={a}, calibration={b}')
    if role=='flat' and (light.get('filter_source')!='header' or cal.get('filter_source')!='header'):
        missing.append('filter is inferred rather than header-confirmed')
    return errors, missing

def diagnostic_temperature_reason(channel):
    """Only uncalibrated, explicitly qualified science may span temperatures.

    This never changes detector values or relaxes any calibration match.
    """
    declaration=channel.get('state_provenance',{}).get('available_data_diagnostic',{})
    if channel.get('input_stage')!='raw' or any(channel.get(role,{}).get('files') for role in ROLES):return ''
    if not isinstance(declaration,dict) or declaration.get('scientific_acceptance') is not False:return ''
    reason=declaration.get('reason');policy=declaration.get('temperature_policy')
    return reason if isinstance(reason,str) and reason.strip() and isinstance(policy,str) and policy.strip() else ''


def validate(config, allowed_roots=None, record_overrides=None):
    """Do not mutate config and do not create a job on validation failure."""
    errors, warnings, records = [], [], {}
    allowed_roots = [Path(p).resolve() for p in (allowed_roots or [ARCHIVE, PROJECT])]
    mode, stage = config.get('mode'), config.get('input_stage')
    if mode not in MODES:
        errors.append('Choose a supported output mode')
    if stage not in {'raw', 'calibrated', 'integrated'}:
        errors.append('Choose the input processing stage')
    channels = config.get('channels', [])
    if not isinstance(channels, list) or len(channels) > 7:
        return {'ok': False, 'errors': ['Invalid channel list'], 'warnings': [], 'records': {}}
    if (mode=='Mono' and len(channels)!=1) or (mode!='Mono' and [c.get('name') for c in channels] != MODES.get(mode, [])):
        errors.append('Channel layout does not match the output mode')
    opts = config.get('options', {})
    if not isinstance(opts, dict):
        return {'ok': False, 'errors': ['Invalid options'], 'warnings': [], 'records': {}}
    for key, default, low, high in [('sigma_low', 3, .1, 20), ('sigma_high', 3, .1, 20),
                                   ('star_sigma', 1, .05, 20), ('memory_ratio', .5, .05, .9),
                                   ('crop_margin', 4, 0, 200), ('background_degree', 1, 1, 4),
                                   ('background_samples', 20, 4, 100), ('background_tolerance', 1, .1, 10),
                                   ('focal', 1920, 1, 30000), ('pixel_size', 3.76, .1, 100),
                                   ('bxt_stars', .25, 0, 1), ('bxt_nonstellar', .5, 0, 1),
                                   ('nxt_denoise', .6, 0, 1), ('nxt_detail', .15, 0, 1),
                                   ('sxt_overlap', .2, .1, .5), ('hoo_green_ha', 0, 0, 1),
                                   ('keep_percent', 100, 10, 100), ('background_smoothing', .9, 0, 1),
                                   ('h_bw', 6, 1, 40), ('o_bw', 6, 1, 40), ('s_bw', 6, 1, 40)]:
        if key in {'focal','pixel_size','h_bw','o_bw','s_bw'} and not opts.get('spcc'):continue
        if key in {'h_bw','o_bw','s_bw'} and (mode not in {'SHO','HOO'} or (key=='s_bw' and mode=='HOO')):continue
        try:
            number(opts, key, default, low, high)
        except (ValueError, TypeError) as e:
            errors.append(str(e))
    if opts.get('rejection', 'w') not in {'w', 's', 'l', 'none'}:
        errors.append('Unsupported rejection algorithm')
    if opts.get('normalization', 'addscale') not in {'addscale', 'add', 'mulscale', 'mul', 'none'}:
        errors.append('Unsupported normalization')
    if opts.get('weight', 'none') not in {'none','noise','wfwhm','nbstars'}:
        errors.append('Unsupported integration weight')
    if opts.get('background_engine', 'siril') not in {'graxpert','siril','none'}:
        errors.append('Unsupported background engine')
    if opts.get('graxpert_model','1.0.1') not in {'1.0.1','1.0.0'}:
        errors.append('Unsupported GraXpert background model')
    if opts.get('transform', 'homography') not in {'homography', 'similarity', 'affine', 'shift'}:
        errors.append('Unsupported registration transform')
    if opts.get('interpolation', 'lanczos4') not in {'lanczos4', 'cubic', 'linear', 'nearest'}:
        errors.append('Unsupported interpolation')
    if opts.get('dark_mode', 'contains_bias') not in {'contains_bias', 'bias_subtracted'}:
        errors.append('Unknown dark bias convention')
    if opts.get('spcc') and (mode == 'Mono'):
        errors.append('SPCC needs a color composition')
    if opts.get('spcc'):
        if not opts.get('ra', '').strip() or not opts.get('dec', '').strip():
            errors.append('SPCC requires explicit J2000 RA and Dec, in decimal degrees')
        else:
            try:
                number(opts, 'ra', 0, 0, 360); number(opts, 'dec', 0, -90, 90)
            except (ValueError, TypeError) as e:
                errors.append(str(e))
        if not opts.get('sensor'):
            errors.append('Select an exact sensor response for SPCC')
        if mode == 'OSC' and not opts.get('osc_filter'):
            errors.append('Select an OSC filter response for SPCC')
        lists_path=PROJECT/'docs/spcc-responses.json'
        if lists_path.exists():
            responses=json.loads(lists_path.read_text())
            mappings={'sensor':'oscsensor' if mode=='OSC' else 'monosensor','white_reference':'whiteref'}
            if mode in {'RGB','LRGB'}:mappings.update(red_filter='redfilter',green_filter='greenfilter',blue_filter='bluefilter')
            if mode=='OSC':mappings.update(osc_filter='oscfilter')
            for key,category in mappings.items():
                if opts.get(key) and opts[key] not in responses.get(category,[]):errors.append(f'{key}: choose an installed exact response name')
        if mode=='OSC' and any(s in str(opts.get('sensor','')).lower() for s in ['canon','nikon','fujifilm']):
            if not opts.get('osc_lpf'):errors.append('DSLR SPCC requires the actual low-pass / modification response')
        if mode in {'RGB', 'LRGB'} and not all(opts.get(k) for k in ('red_filter', 'green_filter', 'blue_filter')):
            errors.append('Select all three actual RGB filter responses for SPCC')
        if mode == 'HOO' and float(opts.get('hoo_green_ha', 0)) != 0:
            errors.append('SPCC on HOO requires pure H/O/O; use channel mixing after color calibration')
        warnings.append('SPCC depends on Gaia spectral data and a valid astrometric solution; failure stops the job')
    for key in ['sensor', 'red_filter', 'green_filter', 'blue_filter', 'osc_filter', 'osc_lpf', 'white_reference']:
        try:
            quote(opts.get(key, ''))
        except ValueError as e:
            errors.append(str(e))
    if opts.get('dark_optimize'):
        errors.append('Dark optimization is intentionally unavailable: select an exposure-matched dark')
    plugin_path=PROJECT/'docs/plugin-verification.json'
    if plugin_path.exists():
        plugin_status=json.loads(plugin_path.read_text())
        for key,process in [('bxt_correct','BlurXTerminator'),('bxt','BlurXTerminator'),('nxt','NoiseXTerminator'),('sxt','StarXTerminator')]:
            if opts.get(key) and not plugin_status.get(process,{}).get('verified'):
                errors.append(process+': '+plugin_status.get(process,{}).get('reason','current native execution is not verified')+' Activate in PixInsight, then recheck tools before adding this step.')

    def read_record(path):
        if not isinstance(path, str):
            raise ValueError('File paths must be text')
        p = Path(path).resolve(strict=True)
        if not any(p.is_relative_to(root) for root in allowed_roots):
            raise ValueError('File is outside imported folders')
        if not p.is_file():
            raise ValueError('Input is not a file')
        quote(p)
        if str(p) not in records:
            records[str(p)] = dict((record_overrides or {}).get(str(p)) or describe(p))
            if (record_overrides or {}).get(str(p)):
                current=processing_state_evidence(p)
                records[str(p)]['signal_linearity']=current['signal_linearity']
                records[str(p)]['processing_state_evidence']=current
                records[str(p)]['calibration_convention']=current.get('calibration_convention')
                records[str(p)]['calibration_convention_conflict']=current.get('calibration_convention_conflict',False)
                records[str(p)]['calibration_unit_evidence']=current.get('calibration_unit_evidence',{})
                records[str(p)]['calibration_unit_status']=current.get('calibration_unit_evidence',{}).get('status')
        if records[str(p)].get('processing_family')=='rendered_rgb':
            raise ValueError('Rendered RGB cannot be treated as a scientific light or calibration frame')
        if records[str(p)].get('signal_linearity')=='nonlinear':
            raise ValueError('Current primary header/history records nonlinear pixels; linear science/calibration cannot use this source')
        return records[str(p)]

    accepted_calibration_fields=set()
    public_recipe=config.get('public_recipe',{})
    policy=public_recipe.get('calibration_policy',{}) if isinstance(public_recipe,dict) else {}
    decision_report=config.get('calibration_decisions')
    if isinstance(policy,dict) and policy.get('mode')=='diagnostic':
        try:
            from calibration_decisions import build_report,evaluate_acceptance,accepted_pair_fields,calibration_route
            for channel in channels:
                for path in channel.get('lights',[])+[p for role in ROLES for p in channel.get(role,{}).get('files',[])]:
                    read_record(path)
            fresh_report=build_report(channels,records,config.get('source_bindings',{}),route=calibration_route(public_recipe),matcher=metadata_match)
            decision=evaluate_acceptance(fresh_report,policy)
            errors.extend(w['message'] for w in decision['errors'])
            warnings.extend(w['message'] for w in decision['warnings'])
            if not isinstance(decision_report,dict) or decision_report.get('report_hash')!=fresh_report['report_hash']:
                errors.append('Calibration decision evidence changed or is missing; inspect and validate the current exact differences again')
            elif not decision['errors']:
                accepted_calibration_fields=accepted_pair_fields(fresh_report,decision['accepted_ids'])
        except (ValueError,TypeError,KeyError,OSError) as exc:
            errors.append('Calibration decision could not be verified: '+str(exc))
    elif decision_report is not None:
        errors.append('Calibration decision evidence requires its exact diagnostic policy; it cannot be silently downgraded')

    def calibration_match(target,cal,role,channel):
        bad,unknown=metadata_match(target,cal,role)
        return [m for m in bad if (channel,target['path'],cal['path'],role,m.split(':',1)[0]) not in accepted_calibration_fields],unknown

    for c in channels:
        stage = c.get('input_stage', config.get('input_stage'))
        name = c.get('name', '?')
        paths = c.get('lights', [])
        if not isinstance(paths, list) or not paths or len(paths) > 2000:
            errors.append(f'{name}: select 1–2000 input frames'); continue
        if len(set(paths)) != len(paths):
            errors.append(f'{name}: duplicate input paths')
        if stage == 'integrated' and len(paths) != 1:
            errors.append(f'{name}: integrated input needs exactly one master')
        lights = []
        for path in paths:
            try:
                r = read_record(path); lights.append(r)
                if stage=='raw' and r.get('calibration_unit_status') in {'ambiguous','invalid','unknown'}:
                    errors.append(f'{name}: '+r.get('calibration_unit_evidence',{}).get('reason','Raw source calibration units are not defined'))
                if mode != 'OSC' and r.get('planes', 1) != 1:
                    errors.append(f'{name}: a monochrome channel cannot use a color image')
                if mode == 'OSC' and stage == 'raw' and not r.get('bayer'):
                    errors.append('Raw OSC input must declare a Bayer pattern in its header')
                if mode == 'OSC' and stage == 'raw' and r.get('planes',1)!=1:
                    errors.append('Raw OSC input must be a single-plane CFA image')
                if mode == 'OSC' and stage != 'raw' and r.get('planes',1) != 3:
                    errors.append('Calibrated/integrated OSC input must be a three-channel RGB image; calibrated CFA must be explicitly debayered first')
                if mode != 'OSC' and r.get('bayer') and stage == 'raw':
                    errors.append(f'{name}: raw CFA is not a monochrome filter channel; choose OSC')
                if mode not in {'OSC','Mono'} and r.get('filter') not in {'',name}:
                    errors.append(f'{name}: input header declares filter {r.get("filter")}')
            except Exception as e:
                errors.append(f'{name}: {path}: {e}')
        if not lights:
            continue
        light = lights[0]
        for other in lights[1:]:
            mismatch, missing = metadata_match(light, other, 'dark')
            if diagnostic_temperature_reason(c):
                thermal=[m for m in mismatch if m.startswith('temperature:')]
                mismatch=[m for m in mismatch if not m.startswith('temperature:')]
                if thermal:warnings.append(name+': explicitly uncalibrated diagnostic retains different measured temperatures; no matching dark calibration is claimed')
            if missing and stage=='raw':warnings.append(f'{name} lights: unverified '+', '.join(missing))
            if light.get('filter') and other.get('filter') and light['filter']!=other['filter']:
                mismatch.append('mixed filters')
            if light.get('bayer')!=other.get('bayer') or light.get('planes')!=other.get('planes'):
                mismatch.append('mixed CFA or channel geometry')
            if mismatch:
                errors.append(f'{name}: split different acquisitions into separate jobs: '+ '; '.join(mismatch))
        if stage != 'raw':
            if any(c.get(role, {}).get('files') for role in ROLES):
                errors.append(f'{name}: calibration files must be empty for already calibrated/integrated inputs')
            continue
        if not opts.get('allow_uncalibrated') and (not c.get('flat', {}).get('files') or not (c.get('dark', {}).get('files') or c.get('bias', {}).get('files'))):
            errors.append(f'{name}: raw input requires a flat and dark or bias; enable the explicit uncalibrated override to omit them')
        for role in ROLES:
            setting = c.get(role, {})
            files = setting.get('files', [])
            if not isinstance(files, list) or len(files) > 1000:
                errors.append(f'{name}: invalid {role} selection'); continue
            if not files:
                continue
            if setting.get('kind', 'master') not in {'master', 'raw'}:
                errors.append(f'{name}: unknown {role} type')
            if setting.get('kind', 'master') == 'master' and len(files) != 1:
                errors.append(f'{name}: select one {role} master or change to raw frames')
            refs = []
            for path in files:
                try:
                    r = read_record(path); refs.append(r)
                    from calibration_edges import convention_conflict
                    conflict=convention_conflict(r,role,setting)
                    if conflict:errors.append(f'{name} {role}: '+conflict)
                    if r.get('calibration_unit_status') in {'ambiguous','invalid','unknown'}:
                        errors.append(f'{name} {role}: '+r.get('calibration_unit_evidence',{}).get('reason','Calibration source numerical domain is not defined'))
                    target = light
                    check_role = role
                    if role == 'darkflat':
                        flatfiles = c.get('flat', {}).get('files', [])
                        if not flatfiles or c.get('flat', {}).get('kind', 'master') != 'raw':
                            errors.append(f'{name}: dark-flat is only used to calibrate raw flats'); continue
                        target = read_record(flatfiles[0]); check_role = 'dark'
                    comparisons=[read_record(p) for p in c.get('flat',{}).get('files',[])] if role=='darkflat' else lights
                    mismatch=[];missing=[]
                    for target in comparisons:
                        bad,unknown=calibration_match(target,r,check_role,name);mismatch.extend(bad);missing.extend(unknown)
                    mismatch=list(dict.fromkeys(mismatch));missing=list(dict.fromkeys(missing))
                    if mismatch:
                        errors.append(f'{name} {role} ({Path(path).name}): '+'; '.join(mismatch))
                    if missing:
                        warnings.append(f'{name} {role}: unverified '+', '.join(missing))
                except Exception as e:
                    errors.append(f'{name} {role}: {e}')
            for r in refs[1:]:
                mismatch, _ = metadata_match(refs[0], r, 'dark')
                if mismatch:
                    errors.append(f'{name}: do not mix different {role} acquisitions: '+'; '.join(mismatch))
        if c.get('flat', {}).get('kind') == 'raw' and c.get('flat', {}).get('files'):
            if not c.get('bias', {}).get('files') and not c.get('darkflat', {}).get('files'):
                errors.append(f'{name}: raw flats need a bias or matching dark-flat')
            if (c.get('darkflat',{}).get('kind')=='raw' and c.get('darkflat',{}).get('files')
                    and not c.get('darkflat_mode') and opts.get('dark_mode')=='bias_subtracted'):
                errors.append(f'{name}: declare an explicit darkflat_mode before building bias-subtracted dark-flats; the legacy dark fallback cannot define the separate flat correction')
        from calibration_edges import bias_correction_edges
        dependency_warnings=set()
        for target_role,target_path,bias_path in bias_correction_edges(c,opts.get('dark_mode','contains_bias')):
            try:
                mismatch,missing=calibration_match(read_record(target_path),read_record(bias_path),'bias',name)
                label=f'{name} bias → raw {target_role} ({Path(bias_path).name} → {Path(target_path).name})'
                if mismatch:
                    errors.append(label+': incompatible calibration dependency: '+'; '.join(mismatch));break
                if missing:dependency_warnings.add(label+': unverified '+', '.join(missing))
            except Exception as exc:
                errors.append(f'{name} calibration dependency: {exc}');break
        warnings.extend(sorted(dependency_warnings))
        if opts.get('dark_mode') == 'bias_subtracted' and c.get('dark', {}).get('files') and not c.get('bias', {}).get('files'):
            errors.append(f'{name}: a bias-subtracted dark requires a separate bias')
    warnings = list(dict.fromkeys(warnings))
    if any('unverified' in w for w in warnings) and not opts.get('accept_unknown_metadata'):
        errors.append('Calibration metadata is incomplete; review the details and enable Allow incomplete metadata to accept the recorded uncertainty')
    if opts.get('allow_uncalibrated') and stage == 'raw':
        warnings.append('Calibration may be incomplete by explicit user choice')
    if opts.get('background', True):
        warnings.append('Automatic background sampling can remove real extended nebulosity; inspect channel previews')
    if opts.get('background_engine')=='graxpert' and opts.get('background',True):
        warnings.append('GraXpert runs the installed application in subtraction mode; required local AI models must be available')
    steps = ['Prepare read-only inputs']
    if stage == 'raw': steps += ['Build/select masters', 'Calibrate lights']
    if stage != 'integrated': steps += ['Register and integrate each channel']
    if len(channels) > 1: steps += ['Align all channel masters to one reference', 'Crop common valid area']
    if opts.get('background', True): steps += [('Actual GraXpert AI background extraction (model '+str(opts.get('graxpert_model','1.0.1'))+', smoothing '+str(opts.get('background_smoothing',.9))+')') if opts.get('background_engine')=='graxpert' else 'Siril polynomial background subtraction']
    steps += ['Compose '+str(mode)]
    if opts.get('bxt_correct'): steps += ['PixInsight BlurXTerminator: correct only']
    if opts.get('spcc'): steps += ['Plate solve and SPCC ('+('narrowband' if mode in {'HOO','SHO'} else 'broadband')+')']
    if opts.get('bxt'): steps += ['PixInsight BlurXTerminator: sharpen']
    if opts.get('nxt'): steps += ['PixInsight NoiseXTerminator']
    if opts.get('sxt'): steps += ['PixInsight StarXTerminator: linear star separation']
    steps += ['Save 32-bit linear FITS + provenance + display-only preview']
    return {'ok': not errors, 'errors': list(dict.fromkeys(errors)), 'warnings': warnings, 'records': records, 'steps': steps}


class Cancelled(Exception):
    pass


class Job:
    def __init__(self, config, evidence):
        self.id = datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6]
        self.dir = RUNS / self.id
        RUNS.mkdir(parents=True, exist_ok=True)
        self.dir.mkdir(exist_ok=False)
        self.config = json.loads(json.dumps(config))
        self.state_lock=threading.RLock()
        self.options = self.config.get('options', {})
        self.events, self.products = [], []
        self.sequence_number = 0
        self.native_receipts = []
        self.quality_warnings = list(dict.fromkeys(str(w.get('message',w)) for w in self.config.get('scientific_qualifications',[])))
        for channel in self.config.get('channels',[]):
            reason=diagnostic_temperature_reason(channel)
            if reason:self.quality_warnings.append(channel['name']+' · Uncalibrated available-data diagnostic: '+reason)
        self.status, self.step, self.error = 'queued', 'Waiting', None
        self.owner_pid=os.getpid()
        self.owner_started=subprocess.check_output(['/bin/ps','-p',str(self.owner_pid),'-o','lstart='],text=True).strip()
        from native_ownership import process_identity
        self.owner_identity=process_identity(self.owner_pid)
        self.native_process=None
        self.geometry_offset=[0,0]
        self.geometry_qa=[]
        self.recovery=({'parent_id':self.config['restart_from'],'policy':'fresh_run','reused':[],
                        'reason':'Previous service interruption was verified. This new run performs the full workflow and fresh source audit; no unsealed interrupted checkpoint is reused.'}
                       if self.config.get('restart_from') else None)
        self.mixing_sources={}
        self.integration_coverage={}
        self.integration_registered_inputs={}
        self.group_coverage={}
        self.frame_quality_report=None
        self.poststack_quality_report=None
        self.mosaic_report=None
        self.poststack_stage_timings=[]
        self._quality_created_ns=time.perf_counter_ns()
        self.channel_offsets={}
        self.cancel_event = threading.Event()
        self.process = None
        self.created = datetime.now().isoformat()
        self.evidence = evidence
        json_write(self.dir / 'recipe.json', self.config.get('public_recipe',self.config))
        json_write(self.dir / 'execution.json', self.config)
        json_write(self.dir / 'preflight.json', evidence)
        json_write(self.dir / 'sources.json', [{'path': p, 'bytes': Path(p).stat().st_size, 'mtime_ns': Path(p).stat().st_mtime_ns} for p in evidence['records']])
        self.write_state()

    def state(self):
        with self.state_lock:
            return json.loads(json.dumps(self._state()))

    def _state(self):
        return {'id': self.id, 'name': self.config.get('name') or self.config['mode'],
                'status': self.status, 'step': self.step, 'created': self.created,
                'error': self.error, 'events': self.events[-300:], 'products': self.products,
                'directory': str(self.dir), 'sequence': self.sequence_number,
                'recipe_hash': self.config.get('recipe_hash'),
                'requested_outputs': self.config.get('public_recipe',{}).get('output_intent',{}),
                'public_recipe':self.config.get('public_recipe'),
                'quality_warnings':self.quality_warnings,
                'owner':self.owner_identity,
                'native_process':self.native_process,
                'geometry_qa':self.geometry_qa,
                'recovery':self.recovery,
                'mixing_sources':self.mixing_sources,
                'integration_coverage':self.integration_coverage,
                'native_receipts': self.native_receipts,
                'job_kind':self.config.get('job_kind','processing'),
                **({'scientific_primary_copy_request':self.config.get('scientific_primary_copy_request'),
                    'scientific_primary_copy_request_id':self.config.get('scientific_primary_copy_request_id'),
                    'scientific_primary_copy_report':getattr(self,'scientific_primary_copy_report',None),
                    'retry_policy':'fresh_task_review','retry_available':False}
                   if self.config.get('job_kind')=='scientific_primary_copy' else {}),
                **({'operation_class':'representation_only',
                    'source_inspection_request':self.config.get('source_inspection_request'),
                    'output_signal_linearity':self.config.get('output_signal_linearity'),
                    'source_inspection_report':getattr(self,'source_inspection_report',None)}
                   if self.config.get('job_kind')=='source_inspection' else {}),
                **({'processing_family':'rendered_rgb','retry_policy':'fresh_run'} if self.config.get('processing_family')=='rendered_rgb' else {}),
                'frame_quality_report':self.frame_quality_report,
                **({'linear_postprocess_request':self.config.get('linear_postprocess_request'),
                    'linear_postprocess_request_id':self.config.get('linear_postprocess_request_id'),
                    'linear_postprocess_report':getattr(self,'linear_postprocess_report',None),'retry_policy':'fresh_task_review'}
                   if self.config.get('job_kind')=='linear_postprocess' else {}),
                **({'mosaic_report':self.mosaic_report,
                    **({'aperture_recovery':self.aperture_recovery}
                       if getattr(self,'aperture_recovery',None) is not None else {}),
                    'mosaic_purpose':('quality_review_copy' if self.config.get('retained_shared_policy') or self.config.get('mosaic_inspection_projection') or self.config.get('native_star_settings',{}).get('purpose')=='inspection' or self.config.get('shared_mosaic_settings',{}).get('purpose')=='inspection' else 'strict_mosaic'),
                    'mosaic_request':self.config.get('mosaic_request'),
                    'mosaic_request_id':self.config.get('mosaic_request_id')}
                   if self.config.get('job_kind')=='mosaic' else {}),
                **({'poststack_quality_report':self.poststack_quality_report,
                    'poststack_request':self.config.get('poststack_request'),
                    'poststack_request_id':self.config.get('poststack_request_id')}
                   if self.config.get('job_kind')=='poststack_quality' else {})}

    def write_state(self):
        with self.state_lock:
            self.sequence_number += 1
            json_write(self.dir / 'status.json', self._state())

    def request_cancel(self):
        with self.state_lock:
            if self.status in {'completed','completed_with_warnings','failed','cancelled','interrupted'}:
                return {'id':self.id,'status':self.status,'cancellation_outcome':'already_terminal'}
            self.cancel_event.set();self.status='cancel_requested'
            self.log('Cancellation requested; waiting for owned processing to stop','Stopping')
            return {'id':self.id,'status':self.status}

    def log(self, text, stage=None):
        if stage: self.step = stage
        self.events.append({'time': datetime.now().strftime('%H:%M:%S'), 'message': str(text)})
        self.write_state()

    def audit_sources(self):
        sources=json.loads((self.dir/'sources.json').read_text())
        self.step='Verifying source content'
        for index,source in enumerate(sources,1):
            self.check_cancel()
            stat=Path(source['path']).stat()
            if (stat.st_size,stat.st_mtime_ns)!=(source['bytes'],source['mtime_ns']):
                raise RuntimeError('Source changed after preflight: '+source['path'])
            bindings=[binding for binding in self.config.get('source_bindings',{}).values() if binding.get('path')==source['path']]
            header_bindings=[binding for binding in bindings if 'header_identity' in binding]
            header_before=bounded_header_identity(source['path']) if header_bindings else None
            if any(binding['header_identity']!=header_before for binding in header_bindings):
                raise RuntimeError('Source header changed after preflight; validate the current acquisition and processing metadata again: '+source['path'])
            self.log(f'Content identity {index}/{len(sources)}: '+Path(source['path']).name)
            source['sha256']=sha256_file(source['path'])
            if header_bindings and bounded_header_identity(source['path'])!=header_before:
                raise RuntimeError('Source header changed during the content audit: '+source['path'])
            if header_bindings:source['header_identity']=header_before
            for binding in bindings:
                if binding.get('expected_sha256') and binding['expected_sha256']!=source['sha256']:
                    if binding.get('quality_report'):
                        raise RuntimeError('Source pixels changed since frame-quality analysis; analyze the current exposures again: '+source['path'])
                    raise RuntimeError('Saved product changed since its verified source state: '+source['path'])
            source['device']=stat.st_dev;source['inode']=stat.st_ino
        atomic_json(self.dir/'source-content-before.json',sources,immutable=True)
        by_path={s['path']:s for s in sources};duplicates=[]
        for channel in self.config['channels']:
            for role,paths in [('science',channel['lights'])]+[(r,channel.get(r,{}).get('files',[])) for r in ROLES]:
                seen={}
                for path in paths:
                    source=by_path[path];digest=source['sha256']
                    if digest in seen:
                        duplicates.append({'channel':channel['name'],'role':role,'first':seen[digest],'other':path,'sha256':digest,
                            'interpretation':'Identical full file content; independent acquisition is not established. No extra exposure/weight may be inferred.'})
                    else:seen[digest]=path
        atomic_json(self.dir/'acquisition-duplicate-audit.json',{'byte_identical_groups':duplicates,'scope':'within each selected science/calibration family; shared calibration across channels is allowed'},immutable=True)
        if duplicates:raise RuntimeError('Byte-identical selected frames cannot establish independent exposures. Select one copy per family or supply independently identifiable originals; see acquisition duplicate audit.')
        if self.config.get('calibration_decisions') is not None:
            atomic_json(self.dir/'calibration-decisions.json',{
                'report':self.config['calibration_decisions'],
                'policy':self.config['public_recipe']['calibration_policy'],
                'initial_source_content_manifest':sources,
                'scope':'Exact reviewed metadata facts plus execution-sealed content; no calibration scaling added. Final source comparison is separate.'},immutable=True)

    def verify_sources(self,cancellable=True):
        sources=json.loads((self.dir/'source-content-before.json').read_text())
        after=[]
        for source in sources:
            if cancellable:self.check_cancel()
            digest=sha256_file(source['path'])
            after.append({'path':source['path'],'sha256':digest,'unchanged':digest==source['sha256']})
            if digest!=source['sha256']:
                for product in self.products:product['source_integrity']='failed source content comparison'
                atomic_json(self.dir/'source-content-after-failure.json',after)
                raise RuntimeError('Source content changed during processing: '+source['path'])
        atomic_json(self.dir/'source-content-after.json',after,immutable=True)
        for product in self.products:product['source_integrity']='all selected original source hashes unchanged'

    def finish_operations(self,current,state,luminance=None,luminance_state=None,alignment_verified=False):
        from pixinsight_adapter import run_pixinsight
        for index,operation in enumerate(self.config.get('finishing',[])):
            if not operation.get('enabled',True):continue
            process=operation['process'];branch=operation.get('target','main')
            if branch not in {'main','L'}:raise ValueError('Unsupported finishing target')
            if branch=='L' and (process!='AutoSTFHistogramTransformation' or self.config.get('workflow')!='finishing'
                    or self.config.get('mode')!='LRGB' or luminance is None
                    or not luminance_state or luminance_state.get('channel_layout')!='mono'):
                raise ValueError('Only automatic STF may target the separate mono L in LRGB finishing')
            selected=luminance if branch=='L' else current
            selected_state=luminance_state if branch=='L' else state
            label=f'{index+1:02d}_{process}'+('_L' if branch=='L' else '')
            target=self.dir/'products'/('processed_'+label+'.fit')
            self.log('PixInsight '+process+' · '+branch,process)
            result=run_pixinsight(selected,target,self.dir/('PI_'+label),process=process,
                parameters=operation.get('parameters',{}),input_state=selected_state,
                luminance_path=luminance if process=='LRGBCombination' else None,
                luminance_state=luminance_state if process=='LRGBCombination' else None,
                alignment_verified=alignment_verified,run_command=self.command,cancel_event=self.cancel_event,on_wait=self.waiting_resources)
            if result['receipt'].get('applied') is False:
                for warning in result['receipt'].get('warnings',[]):self.quality_warnings.append(process+' · '+branch+': '+warning)
                self.log(process+' · '+branch+' was not applied; unchanged baseline and native diagnostics retained','No pixel effect')
                continue
            previous_product=next((p for p in self.products if p.get('relative')==str(Path(selected).relative_to(self.dir))),None)
            output=Path(result['output']);output_state=result['receipt']['output_state']
            for warning in result['receipt'].get('warnings',[]):self.quality_warnings.append(process+' · '+branch+': '+warning)
            if branch=='L':luminance=output;luminance_state=output_state
            else:
                current=output;state=output_state
                self.config['output_signal_linearity']=state['signal_linearity']
            display=({'policy':'linear_range','low':0.,'high':1.,'display_only':True,
                      'linked_channels':True,'scope':'Direct normalized nonlinear samples; no extra MTF, gamma or color conversion'}
                     if process=='AutoSTFHistogramTransformation' else
                     previous_product.get('display_transform') if previous_product else None)
            self.add_product(output,process+' · '+branch+' derived '+output_state['signal_linearity']+' branch',stage='pixinsight_'+process,
                             display_transform=display,signal_linearity=output_state['signal_linearity'])
            for artifact in result.get('artifacts',[]):
                artifact_path=Path(artifact['path'])
                if artifact_path!=output:
                    artifact_state=artifact.get('state',output_state)
                    self.add_product(artifact_path,process+' '+artifact['role'],stage='pixinsight_'+process,
                        display_transform=previous_product.get('display_transform') if previous_product else None,
                        signal_linearity=artifact_state.get('signal_linearity',output_state['signal_linearity']))
        return current

    def run_finishing(self):
        source_map={};state_map={}
        policy=self.config.get('finishing_range_policy',{}).get('mode','strict')
        from schema import needs_lrgb2
        uses_lrgb2=needs_lrgb2(self.config)
        # Retain imports, range copies, two STF diagnostics/results, RGBWS
        # before/after and native fusion/scratch. This is a conservative payload
        # budget, not a measured memory/throughput assertion.
        if uses_lrgb2:
            from resources import finishing_lrgb_capacity
            capacity=finishing_lrgb_capacity(self.config,path=self.dir)
            if capacity is None:raise RuntimeError('Paired finishing lacks its capacity calculation')
            require_disk(capacity['next_stage_bytes'],path=self.dir,reserve_bytes=capacity['reserve_bytes'])
        for c in self.config['channels']:
            if len(c['lights'])!=1:raise RuntimeError('Finishing requires one image per declared input')
            path=self.dir/'products'/('input_'+c['name']+'.fit')
            self.convert_one(c['lights'][0],path,'finishing_import_'+c['name'])
            source_map[c['name']]=path;state_map[c['name']]=c['input_state']
        current=source_map.get('image',source_map.get('RGB'))
        if current is None:raise RuntimeError('Choose a processed RGB/image input')
        state=state_map.get('image',state_map.get('RGB'))
        self.config['output_signal_linearity']=state['signal_linearity']
        main_product=self.add_product(current,'Preserved finishing baseline',signal_linearity=state['signal_linearity'])
        baseline_products={current:{key:main_product.get(key) for key in ('relative','sha256')}}
        baseline=current
        if 'L' in source_map:
            l_product=self.add_product(source_map['L'],'Preserved independent L baseline',signal_linearity=state_map['L']['signal_linearity'])
            baseline_products[source_map['L']]={key:l_product.get(key) for key in ('relative','sha256')}
        alignment_verified=False
        if 'L' in source_map:
            from registration_qa import verify_registration
            qa=verify_registration(current,source_map['L'],self.dir/'finishing_geometry_qa',cancel_event=self.cancel_event)
            self.geometry_qa.append(qa)
            if not qa['acceptable']:
                raise RuntimeError('Luminance/RGB fusion requires verified common geometry: '+qa.get('reason','independent star screening did not pass'))
            alignment_verified=True
        if policy=='reversible_power2':
            from finishing_range import prepare_range_copy
            from owned_identity_copy import copy_owned_identity
            def identity_copy(source,output,sealed_sha):
                try:return copy_owned_identity(self,source,output,sealed_sha)
                except Cancelled as exc:
                    raise ResourceCancelled(str(exc)) from exc
            for name,path in list(source_map.items()):
                self.check_cancel()
                input_state=state_map[name]
                if input_state['signal_linearity']!='linear':
                    # No opt-in can rescale nonlinear science. The unmodified
                    # native range gate remains authoritative for this branch.
                    continue
                sealed=baseline_products.get(path,{})
                expected_sha=sealed.get('sha256')
                if (sealed.get('relative')!=str(path.relative_to(self.dir))
                        or not isinstance(expected_sha,str)
                        or re.fullmatch('[0-9a-f]{64}',expected_sha) is None):
                    raise RuntimeError('Range preparation requires the exact published baseline content seal: '+name)
                target=self.dir/'products'/('range_'+name+'.fit')
                result=prepare_range_copy(path,target,self.dir/('range_'+name),input_state=input_state,
                    cancel_event=self.cancel_event,expected_source_sha256=expected_sha,identity_copy=identity_copy)
                source_map[name]=Path(result['output'])
                product=self.add_product(source_map[name],'Reversible power-of-two working copy · '+name,
                    stage='range_preparation',signal_linearity=input_state['signal_linearity'])
                product['range_preparation']=result['receipt']
                self.write_state()
            current=source_map.get('image',source_map.get('RGB'))
        elif policy!='strict':raise ValueError('Unsupported finishing range policy')
        current=self.finish_operations(current,state,luminance=source_map.get('L'),luminance_state=state_map.get('L'),alignment_verified=alignment_verified)
        current=self.apply_background_passes({'finishing':current},'finishing','after_finishing',shared_grid=True)['finishing']
        if current!=baseline:self.add_product(current,'Completed requested finishing branch')

    def check_cancel(self):
        if self.cancel_event.is_set(): raise Cancelled('Cancelled by user; all source and partial files preserved')

    def waiting_resources(self, label):
        self.status='waiting_resources'
        self.log('Waiting for the shared processing permit: '+label,'Waiting for resources')

    def command(self, argv, cwd, logpath, timeout=7200, *, env_overrides=None):
        # Internal native-wire locale only. Never accept browser environment
        # mappings, mutate the parent's environment, or log inherited secrets.
        child_environment=None
        if env_overrides is not None:
            if (not isinstance(env_overrides,dict) or not env_overrides
                    or set(env_overrides)-{'LC_ALL','LANG'}
                    or any(value!='C' for value in env_overrides.values())):
                raise ValueError('Only explicit private LC_ALL/LANG=C overrides are supported')
            child_environment=os.environ.copy()
            child_environment.update(env_overrides)
        self.check_cancel()
        with heavy_stage(cancel_event=self.cancel_event,on_wait=self.waiting_resources,label=Path(str(argv[0])).name) as permit:
            self.status='running'
            self.write_state()
            require_disk(64*1024**2,path=self.dir)
            start=time.monotonic();samples=[];peak=0;last_sample=0
            receipt={'argv':[str(x) for x in argv],'cwd':str(cwd),'log':str(logpath),
                     'start':utc_now(),'permit':permit,'timeout_seconds':timeout}
            if env_overrides is not None:receipt['env_overrides']=dict(env_overrides)
            logpath=Path(logpath)
            if logpath.exists():raise FileExistsError('Native log already exists: '+str(logpath))
            with logpath.open('x') as f:
                self.process=subprocess.Popen([str(x) for x in argv],cwd=cwd,stdout=f,stderr=subprocess.STDOUT,start_new_session=True,
                                              **({'env':child_environment} if child_environment is not None else {}))
                receipt['owned_pid']=self.process.pid
                from native_ownership import process_identity,drain_owned_group
                self.native_process={'status':'running','owner_pid':self.owner_pid,'owner':self.owner_identity,
                    'identity':process_identity(self.process.pid),'pgid':self.process.pid,'argv_executable':str(argv[0]),'log':str(logpath),'started':utc_now()}
                atomic_json(self.dir/'active-native.json',self.native_process)
                self.write_state()
                try:
                    while self.process.poll() is None:
                        now=time.monotonic()
                        if now-last_sample>=2:
                            sample=process_tree_rss(self.process.pid)
                            sample['elapsed_seconds']=now-start
                            samples.append(sample)
                            peak=max(peak,sample.get('rss_sum_bytes') or 0)
                            last_sample=now
                        if self.cancel_event.wait(.2) or now-start>timeout:
                            self.status='cancel_requested' if self.cancel_event.is_set() else 'running'
                            self.write_state()
                            if self.process.poll() is None:
                                try:os.killpg(self.process.pid,signal.SIGTERM)
                                except ProcessLookupError:pass
                                try:self.process.wait(timeout=10)
                                except subprocess.TimeoutExpired:
                                    if self.process.poll() is None:
                                        try:os.killpg(self.process.pid,signal.SIGKILL)
                                        except ProcessLookupError:pass
                                    self.process.wait()
                            self.check_cancel()
                            raise RuntimeError('Processing timeout; preserved log '+str(logpath))
                    receipt['returncode']=self.process.returncode
                finally:
                    receipt['descendant_drain']=drain_owned_group(self.process.pid,cancel_event=self.cancel_event)
                    receipt.update(end=utc_now(),wall_seconds=time.monotonic()-start,
                                   peak_sampled_descendant_rss_bytes=peak,
                                   memory_measurement='2s ps descendant RSS sum; shared pages may double count; device allocation unknown',
                                   memory_samples=samples)
                    receipt['returncode']=self.process.returncode if self.process else None
                    receipt_path=logpath.with_suffix(logpath.suffix+'.runner.json')
                    atomic_json(receipt_path,receipt,immutable=True)
                    self.native_receipts.append(str(receipt_path.relative_to(self.dir)))
                    remaining=receipt['descendant_drain']['remaining_members']
                    inspection_failed=receipt['descendant_drain']['inspection_status']!='verified'
                    self.native_process.update(status='inspection_failed' if inspection_failed else 'running_descendants' if remaining else 'stopped',remaining_members=remaining,
                                               returncode=receipt['returncode'],ended=utc_now())
                    atomic_json(self.dir/'active-native.json',self.native_process)
                    self.process=None
            if self.native_process.get('status')=='running_descendants':
                raise RuntimeError('Owned native descendants remain after the host exited. Further heavy work is blocked until those exact processes stop; all evidence was preserved.')
            if self.native_process.get('status')=='inspection_failed':
                raise RuntimeError('Owned native teardown could not be verified; processing stopped and evidence was preserved. A successful process-group inspection is required before further heavy work.')
            self.check_cancel()
            if receipt['returncode']:
                raise RuntimeError(f"Native process exited {receipt['returncode']}: "+logpath.read_text(errors='replace')[-2000:])

    def siril(self, label, commands, cwd=None, *, timeout=7200, env_overrides=None):
        cwd = Path(cwd or self.dir / label)
        cwd.mkdir(parents=True, exist_ok=True)
        script = cwd / (label + '.ssf')
        script.write_text('requires 1.4.0\nset32bits\nsetext fit\nsetmem '+str(self.options.get('memory_ratio', .5))+'\n'+'\n'.join(commands)+'\n')
        init = cwd / 'siril.ini'
        if SIRIL_CONFIG.exists(): shutil.copyfile(SIRIL_CONFIG, init)
        if self.options.get('threads'):
            script.write_text(script.read_text().replace('set32bits\n','set32bits\nsetcpu '+str(int(self.options['threads']))+'\n',1))
        private=configparser.ConfigParser(interpolation=None,strict=False)
        if init.exists():private.read(init)
        if not private.has_section('photometry'):private.add_section('photometry')
        osc=self.config['mode']=='OSC'
        private['photometry']['is_mono']='false' if osc else 'true'
        private['photometry']['is_dslr']='true' if osc and any(x in str(self.options.get('sensor','')).lower() for x in ['canon','nikon','fujifilm']) else 'false'
        private['photometry']['nb_mode']='true' if self.config['mode'] in {'SHO','HOO'} else 'false'
        if getattr(self,'spcc_catalog_directory',None):
            if not private.has_section('core'):private.add_section('core')
            private['core']['catalogue_gaia_photo']=str(self.spcc_catalog_directory)
        with init.open('w') as stream:private.write(stream)
        self.log(label.replace('_', ' '), label)
        args = [SIRIL, '-d', cwd, '-s', script]
        if init.exists(): args += ['-i', init]
        logpath = cwd / 'siril.log'
        if env_overrides is None:
            self.command(args, cwd, logpath,timeout=timeout)
        else:
            self.command(args, cwd, logpath,timeout=timeout,env_overrides=env_overrides)
        text = logpath.read_text(errors='replace')
        if 'Script execution failed' in text or 'Exiting batch processing' in text:
            raise RuntimeError('Siril script failed: '+text[-2500:])
        return cwd

    def convert_one(self, source, destination, label, allow_constant=False):
        destination.parent.mkdir(parents=True, exist_ok=True)
        self.siril(label, ['load '+quote(source), 'save '+quote(destination)+' -chksum', 'close'])
        verify_image(destination,allow_constant=allow_constant)
        return destination

    def sequence(self, files, directory, name):
        directory.mkdir(parents=True, exist_ok=False)
        (directory / 'seq').mkdir()
        for i, source in enumerate(files, 1):
            path = Path(source)
            os.symlink(path.resolve(), directory / (f'input_{i:05d}'+path.suffix.lower()))
        self.siril(name+'_convert', ['cd '+quote(directory), 'convert '+name+' '+quote('-out='+str(directory / 'seq')), 'close'], cwd=directory.parent / (name+'_conversion'))
        return directory / 'seq'

    def master(self, channel, role, setting, bias=None, darkflat=None, dark_mode=None,darkflat_mode=None):
        files = setting.get('files', [])
        if not files: return None
        label = channel+'_'+role
        dest = self.dir / 'masters' / (label+'.fit')
        dest.parent.mkdir(exist_ok=True)
        if setting.get('kind', 'master') == 'master':
            return self.convert_one(files[0], dest, label+'_load',allow_constant=True)
        corrections = []
        if role in {'dark','darkflat'} and (dark_mode or self.options.get('dark_mode')) == 'bias_subtracted' and bias:
            corrections = ['-bias='+str(bias)]
        if role == 'flat':
            if darkflat:
                corrections = ['-dark='+str(darkflat)]
                if darkflat_mode=='bias_subtracted':
                    if not bias:raise ValueError('A bias-subtracted dark-flat also requires bias for the raw flat')
                    corrections+=['-bias='+str(bias)]
            elif bias: corrections = ['-bias='+str(bias)]
        if len(files)==1:
            single=self.dir/(label+'_single');single.mkdir()
            src=self.convert_one(files[0],single/'input.fit',label+'_single_import',allow_constant=True)
            commands=['cd '+quote(single)]
            if corrections:commands+=['calibrate_single input.fit '+' '.join(quote(a) for a in corrections)]
            commands+=['load '+('pp_input.fit' if corrections else 'input.fit'),'save '+quote(dest)+' -chksum']
            self.siril(label+'_single_calibration',commands)
            verify_image(dest,allow_constant=True)
            return dest
        seqdir = self.sequence(files, self.dir / label / 'inputs', 'frames')
        commands, seq = ['cd '+quote(seqdir)], 'frames'
        if corrections:
            commands += ['calibrate '+seq+' '+' '.join(quote(s) for s in corrections)]
            seq = 'pp_'+seq
        norm = '-norm=mul' if role == 'flat' else '-nonorm'
        commands += ['stack '+seq+' med '+norm+' -32b '+quote('-out='+str(dest))]
        self.siril(label+'_build', commands)
        verify_image(dest,allow_constant=True)
        if role=='flat':
            data=fits.getdata(dest)
            if float(np.mean(data))<=0 or float(np.mean(data<=0))>.01:
                raise RuntimeError('Master flat has a nonpositive mean or more than 1% nonpositive pixels')
        return dest

    def channel(self, c):
        name, stage = c['name'], c.get('input_stage',self.config['input_stage'])
        dest = self.dir / 'channels' / (name+'_integrated.fit')
        dest.parent.mkdir(exist_ok=True)
        if self.config.get('group_contract'):
            header=image_header(c['lights'][0]);pixels=int(header['NAXIS1'])*int(header['NAXIS2'])
            n=len(c['lights']);k=len(self.config['group_contract']['groups'])
            cal_count=sum(len(c.get(role,{}).get('files',[])) for role in ROLES)
            dbe_count=sum(len(bg['selector'].get('groups',[])) for bg in self.config.get('background_passes',[]) if bg['scope']=='group')
            # Conservative retained intermediates: import/calibration/register,
            # native/cropped group means and six maps/copies per group DBE.
            estimate=pixels*4*(3*n+3*cal_count+2*k+6*dbe_count+8)+pixels*2
            atomic_json(self.dir/(name+'_group_disk_estimate.json'),{**require_disk(estimate,path=self.dir),
                'pixel_count':pixels,'active_exposures':n,'groups':k,'group_background_operations':dbe_count,
                'scope':'Conservative next-workflow retained-file estimate; not measured peak memory or a disk guarantee'},immutable=True)
        if stage == 'integrated':
            self.convert_one(c['lights'][0], dest, name+'_import')
            self.add_product(dest,name+' supplied integrated master — preserved input',stage='input')
            return dest
        masters = {}
        if stage == 'raw':
            for role in ['bias', 'dark', 'darkflat', 'flat']:
                dark_mode=c.get('darkflat_mode') if role=='darkflat' else c.get('dark_mode')
                masters[role] = self.master(name, role, c.get(role, {}), masters.get('bias'), masters.get('darkflat'),dark_mode,c.get('darkflat_mode'))
        args=[]
        if stage=='raw':
            if masters.get('dark'): args += ['-dark='+str(masters['dark'])]
            if masters.get('flat'): args += ['-flat='+str(masters['flat'])]
            if masters.get('bias') and (not masters.get('dark') or c.get('dark_mode',self.options.get('dark_mode')) == 'bias_subtracted'):
                args += ['-bias='+str(masters['bias'])]
            if self.config['mode'] == 'OSC': args += ['-cfa', '-debayer', '-equalize_cfa']
        if len(c['lights'])==1:
            single=self.dir/(name+'_single');single.mkdir()
            self.convert_one(c['lights'][0],single/'input.fit',name+'_single_import')
            self.add_product(single/'input.fit',name+' single input frame; no multi-frame stack',stage='input')
            commands=['cd '+quote(single)]
            if args:commands+=['calibrate_single input.fit '+' '.join(quote(a) for a in args)]
            commands+=['load '+('pp_input.fit' if args else 'input.fit'),'save '+quote(dest)+' -chksum']
            self.siril(name+'_single_calibration',commands)
            verify_image(dest)
            self.add_product(dest,name+(' single calibrated frame' if args else ' single frame prepared; no multi-frame integration'),stage='calibration' if args else 'single_frame_prepared')
            return dest
        seqdir = self.sequence(c['lights'], self.dir / (name+'_lights') / 'inputs', 'lights')
        self.add_product(seqdir/'lights_00001.fit',name+' representative input frame',stage='input')
        commands, seq = ['cd '+quote(seqdir)], 'lights'
        if stage == 'raw':
            if args:
                commands += ['calibrate lights '+' '.join(quote(a) for a in args)]
                seq = 'pp_lights'
                self.siril(name+'_light_calibration',commands)
                self.add_product(seqdir/'pp_lights_00001.fit',name+' representative calibrated frame',stage='calibration')
                commands=['cd '+quote(seqdir)]
        if len(c['lights']) == 1:
            # Conversion emits zero-padded FITS sequence files in the dedicated directory.
            commands += ['load '+seq+'_00001.fit', 'save '+quote(dest)+' -chksum']
        else:
            commands += ['setref '+seq+' 1', self.star_options(), 'register '+seq+' -transf='+self.options.get('transform', 'homography')+' -maxstars=2000 -minpairs=8 -interp='+self.options.get('interpolation', 'lanczos4')]
            if self.config.get('group_contract'):
                self.siril(name+'_register_all_groups',commands)
                return self.grouped_channel(c,seqdir,'r_'+seq,dest)
            rejection = self.options.get('rejection', 'w')
            rejection_args = 'none' if rejection == 'none' else f"{rejection} {float(self.options.get('sigma_low', 3))} {float(self.options.get('sigma_high', 3))}"
            norm = self.options.get('normalization', 'addscale')
            filtering=''
            if float(self.options.get('keep_percent',100))<100:
                filtering+=' -filter-wfwhm='+str(float(self.options['keep_percent']))+'%'
            if self.options.get('weight','none')!='none': filtering+=' -weight='+self.options['weight']
            commands += ['stack r_'+seq+' rej '+rejection_args+' '+('-nonorm' if norm == 'none' else '-norm='+norm)+' -32b -rejmaps '+quote('-out='+str(dest))+filtering]
        self.siril(name+'_calibrate_integrate', commands)
        verify_image(dest)
        self.add_product(dest,name+' newly integrated master',stage='integration')
        return dest

    def star_options(self):
        return f"setfindstar reset -sigma={float(self.options.get('star_sigma',1))} -roundness=0.15 -relax=on -radius=8"

    def grouped_channel(self,channel,seqdir,sequence,destination):
        from group_execution import execute_grouped_channel
        return execute_grouped_channel(self,channel,seqdir,sequence,destination)

    def guard_integrated_coverage(self,channel,path):
        """Crop a raw/calibrated integration using every registered input's support."""
        name=channel['name'];stage=channel.get('input_stage',self.config['input_stage'])
        if self.config.get('group_contract'):
            receipt=self.integration_coverage.get(name)
            if not receipt or receipt.get('cropped_sha256')!=sha256_file(path):
                raise ValueError('Grouped output lacks its fresh all-N crop and merge binding')
            return path
        if stage=='integrated' or len(channel['lights'])<2:return path
        from integration_coverage import assess_integration_coverage
        registered=self.integration_registered_inputs.get(name)
        if registered is None:
            seqdir=self.dir/(name+'_lights')/'inputs'/'seq'
            prefix='r_pp_lights_' if any(seqdir.glob('r_pp_lights_*.fit')) else 'r_lights_'
            registered=[seqdir/(prefix+f'{i:05d}.fit') for i in range(1,len(channel['lights'])+1)]
        if not all(p.is_file() for p in registered):
            raise ValueError(name+' has incomplete registered-frame coverage evidence; inspect rejected frames before DBE')
        ref=self.options.get('reference')
        names=[c['name'] for c in self.config['channels']]
        if ref not in names:ref='G' if 'G' in names else 'H' if 'H' in names else names[0]
        self.log('Checking all registered exposures: '+name,'Verifying exposure coverage')
        receipt=assess_integration_coverage(registered,self.dir/(name+'_integration_coverage'),cancel_event=self.cancel_event,
            minimum_retained_fraction=self.options.get('minimum_retained_fraction',.5),
            target_roi=self.options.get('target_roi') if name==ref else None)
        header=fits.getheader(path);shape=[int(header['NAXIS2']),int(header['NAXIS1'])]
        fullshape=([int(header['NAXIS3'])] if int(header.get('NAXIS',2))==3 else [])+shape
        if fullshape!=receipt['input_shape']:raise ValueError('Integration and registered support do not share a grid/layout')
        crop=receipt['native_crop'];destination=self.dir/'channels'/(name+'_coverage_cropped.fit')
        self.siril(name+'_exposure_coverage_crop',['load '+quote(path),'crop '+' '.join(map(str,crop)),
            'save '+quote(destination)+' -chksum','close'])
        verify_image(destination)
        x,y,w,h=receipt['array_crop']
        with fits.open(path,memmap=True) as src,fits.open(destination,memmap=True) as dst:
            if dst[0].data.shape[-2:]!=(h,w):raise ValueError('Native coverage crop shape mismatch')
            for row in range(0,h,128):
                self.check_cancel();end=min(h,row+128)
                if not np.array_equal(src[0].data[...,y+row:y+end,x:x+w],dst[0].data[...,row:end,:]):
                    raise ValueError('Native coverage crop pixels differ from the verified array rectangle')
        self.integration_coverage[name]={**receipt,'integrated_input':str(path),'integrated_sha256':sha256_file(path),
            'cropped_output':str(destination),'cropped_sha256':sha256_file(destination)}
        self.channel_offsets[name]=list(receipt['array_offset'])
        atomic_json(self.dir/(name+'_integration_crop.json'),self.integration_coverage[name],immutable=True)
        self.add_product(destination,name+' all-exposure common-field crop',stage='exposure_coverage_crop')
        return destination

    def pair_channels(self):
        parents={c['name']:self.guard_integrated_coverage(c,self.channel(c)) for c in self.config['channels']}
        parents=self.align(parents)
        reference=parents['HO'];header=fits.getheader(reference).copy();h,w=int(header['NAXIS2']),int(header['NAXIS1'])
        mapping={'H':[{'parent':'HO','plane':'R','weight':1.}],
                 'S':[{'parent':'SO','plane':'R','weight':1.}],
                 'O':self.config['pair_contributions']}
        opened={name:fits.open(path,memmap=False,lazy_load_hdus=True) for name,path in parents.items()}
        out={};receipt={'parents':{n:{'path':str(p),'sha256':sha256_file(p)} for n,p in parents.items()},'mapping':mapping,
            'interpretation':'Approximate line map from existing RGB parents. Correlated G/B pixels do not add independent exposure. Original parent relative scales preserved.',
            'evidence':self.config['public_recipe']['composition'].get('oxygen_evidence')}
        try:
            for name in MODES[self.config['mode']]:
                self.check_cancel();backing=self.dir/'channels'/(name+'_extraction.npy')
                require_disk(h*w*8,path=self.dir)
                data=np.lib.format.open_memmap(backing,mode='w+',dtype=np.float32,shape=(h,w))
                for y in range(0,h,128):
                    self.check_cancel();end=min(h,y+128);block=np.zeros((end-y,w),dtype=np.float64)
                    for item in mapping[name]:
                        plane='RGB'.index(item['plane'])
                        block+=item['weight']*np.asarray(opened[item['parent']][0].section[plane,y:end,:],dtype=np.float64)
                    data[y:end]=block
                data.flush();hdr=header.copy();hdr['FILTER']=name
                hdr.add_history('AstroFlow derived OSC pair '+name+': '+json.dumps(mapping[name],separators=(',',':')))
                dest=self.dir/'channels'/(name+'_extracted_linear.fit')
                fits.writeto(dest,data,hdr,overwrite=False,checksum=True);del data
                verify_image(dest);out[name]=dest
        finally:
            for f in opened.values():f.close()
        receipt['outputs']={n:{'path':str(p),'sha256':sha256_file(p)} for n,p in out.items()}
        atomic_json(self.dir/'osc-pair-extraction.json',receipt,immutable=True)
        return out

    def align(self, channels):
        refname = self.options.get('reference')
        if refname not in channels: refname = 'G' if 'G' in channels else ('H' if 'H' in channels else next(iter(channels)))
        reference = channels[refname]
        if self.options.get('registration_method','stellar')=='astrometric_sip':
            from astrometric_registration import align_channels
            aligned=align_channels(self,channels,refname)
            reference=aligned[refname]
        else:
            aligned = {refname: reference}
            for name, path in channels.items():
                if name == refname: continue
                seqdir = self.sequence([reference, path], self.dir / ('align_'+name) / 'inputs', 'pair')
                self.siril('align_'+name+'_to_'+refname, ['cd '+quote(seqdir), 'setref pair 1', self.star_options(), 'register pair -transf='+self.options.get('transform', 'homography')+' -minpairs=8 -maxstars=2000 -interp='+self.options.get('interpolation', 'lanczos4')])
                aligned[name] = seqdir / 'r_pair_00002.fit'
                verify_image(aligned[name])
        self.log('Finding the common valid field', 'Common crop')
        sip_canvas=self.options.get('registration_method','stellar')=='astrometric_sip'
        base_offset=[0,0] if sip_canvas else self.channel_offsets.get(refname,self.integration_coverage.get(refname,{}).get('array_offset',[0,0]))
        roi=self.options.get('target_roi')
        current_roi={**roi,'x':roi['x']-base_offset[0],'y':roi['y']-base_offset[1]} if roi else None
        crop = common_crop(list(aligned.values()), int(self.options.get('crop_margin', 0)),
                           minimum_retained_fraction=self.options.get('minimum_retained_fraction',.5),target_roi=current_roi)
        shape=image_header(reference);h=int(shape['NAXIS2']);w=int(shape['NAXIS1'])
        self.geometry_offset=[base_offset[0]+crop[0],base_offset[1]+h-crop[1]-crop[3]]
        json_write(self.dir / 'common-crop.json', {'reference': refname, 'crop': crop,'coordinates':'Siril display top-left; y = FITS height - array_y - crop_height',
            'reference_canvas':'linearized SIP reference; offsets are not a mapping from original distorted photosites' if sip_canvas else 'stellar registered reference',
            'array_offset':self.geometry_offset,'retained_fraction':crop[2]*crop[3]/(w*h),'protected_target_roi':self.options.get('target_roi'),
            'coverage_method':'full resolution exterior zero inference; native transformed support not yet supplied'})
        out = {}
        commands = []
        for name in channels:
            dest = self.dir / 'channels' / (name+'_aligned.fit')
            out[name] = dest
            commands += ['load '+quote(aligned[name]), 'crop '+' '.join(map(str, crop)), 'save '+quote(dest)+' -chksum', 'close']
        self.siril('crop_all_channels', commands)
        for path in out.values():verify_image(path)
        from registration_qa import verify_registration
        for name,path in out.items():
            if name==refname:continue
            self.log('Independent stellar geometry check: '+name+' relative to '+refname,'Verifying registration')
            qa=verify_registration(out[refname],path,self.dir/('registration_qa_'+name),cancel_event=self.cancel_event)
            self.geometry_qa.append(qa)
            if qa['status']=='failed':raise RuntimeError('Registration rejected for '+name+': '+qa['reason'])
            if not qa['acceptable']:
                self.quality_warnings.append(name+' registration is qualified: '+qa.get('reason','insufficient independent evidence'))
        for name,path in out.items():self.add_product(path,name+' registered common-field crop',stage='registration_crop')
        return out

    def ensure_crop_guard(self,path,label,*,target_roi=None,group_support=None):
        """A fresh receipt bound to the exact input of this DBE operation."""
        path=Path(path);before=verify_image(path)
        crop=common_crop([path],0,minimum_retained_fraction=self.options.get('minimum_retained_fraction',.5),target_roi=target_roi);height,width=before['shape'][-2:]
        if group_support is not None and crop!=[0,0,width,height]:
            raise ValueError('A group DBE would require a divergent extra crop; the shared all-N grid must remain unchanged')
        output=path
        if crop!=[0,0,width,height]:
            output=self.dir/'channels'/(label+'_guarded.fit')
            self.siril(label+'_guard_crop',['load '+quote(path),'crop '+' '.join(map(str,crop)),'save '+quote(output)+' -chksum','close'])
        stats=verify_image(output)
        # The rectangle is checked on the full-resolution mask, not its display
        # thumbnail. Native footprint support remains an explicit QA limitation.
        recheck=common_crop([output],0)
        if recheck!=[0,0,stats['shape'][-1],stats['shape'][-2]]:
            raise RuntimeError('Invalid border remained after the DBE crop guard')
        receipt={'status':'validated_inferred_coverage','input':str(path),'input_sha256':sha256_file(path),
                 'output':str(output),'output_sha256':sha256_file(output),'native_crop':crop,
                 'input_shape':before['shape'],'output_shape':stats['shape'],
                 'retained_fraction':crop[2]*crop[3]/(width*height),
                 'identity_crop':output==path,'coverage_method':'full-resolution finite + exterior-connected zero inference',
                 'limitations':['Native transformed photosite-support masks require separate geometry verification; internal scientific zeros are not missing coverage.'],
                 'upstream_exposure_coverage':{name:{'receipt':item['receipt'],'frame_count':item['frame_count'],
                    'minimum_support_in_crop':item['minimum_support_in_crop'],'cropped_sha256':item['cropped_sha256']}
                    for name,item in self.integration_coverage.items()},
                 'before_every_dbe':True}
        if group_support is not None:receipt['upstream_group_coverage']=json.loads(json.dumps(group_support))
        atomic_json(self.dir/(label+'_crop_guard.json'),receipt,immutable=True)
        return output

    def background(self, channels):
        if not self.options.get('background', True) or self.options.get('background_engine')=='none': return channels
        channels={name:self.ensure_crop_guard(path,'DBE_'+name) for name,path in channels.items()}
        if self.options.get('background_engine')=='graxpert':
            from graxpert_adapter import run_graxpert
            out={}
            for name,path in channels.items():
                dest=self.dir/'channels'/(name+'_graxpert.fit')
                self.log('GraXpert background extraction: '+name,'GraXpert '+name)
                result=run_graxpert(path,dest,self.dir/('graxpert_'+name),smoothing=float(self.options.get('background_smoothing',.9)),model=self.options.get('graxpert_model','1.0.1'),run_command=self.command)
                out[name]=dest
            return out
        out, commands = {}, []
        for name, path in channels.items():
            dest = self.dir / 'channels' / (name+'_background.fit'); out[name] = dest
            commands += ['load '+quote(path), f"subsky {int(self.options.get('background_degree',1))} -samples={int(self.options.get('background_samples',20))} -tolerance={float(self.options.get('background_tolerance',1))}", 'save '+quote(dest)+' -chksum', 'close']
        self.siril('background_subtraction', commands)
        return out

    def background_pass(self,channels,background,index,*,shared_grid=False):
        """Execute one addressed pass; each native DBE has its exact own guard."""
        label=f'background_{index+1:02d}'
        if background['scope']=='group':
            # Internal ordinal names, never unchecked user text in file paths.
            label+='_'+next(iter(channels))
        selected=background['selector'].get('channels',list(channels))
        if background['scope'] in {'composed','finishing'}:selected=[background['selector']['artifact_id']]
        result=dict(channels)
        # On a shared geometry, crop every companion by the same rectangle so
        # a subset correction cannot silently break the L/RGB or color grid.
        if shared_grid:
            crop=common_crop(list(channels.values()),0,minimum_retained_fraction=self.options.get('minimum_retained_fraction',.5),target_roi=self.current_target_roi())
            header=image_header(next(iter(channels.values())))
            if crop!=[0,0,int(header['NAXIS1']),int(header['NAXIS2'])]:
                for name,path in channels.items():
                    dest=self.dir/'channels'/(label+'_'+name+'_shared_crop.fit')
                    self.siril(label+'_'+name+'_shared_crop',['load '+quote(path),'crop '+' '.join(map(str,crop)),'save '+quote(dest)+' -chksum','close'])
                    result[name]=dest
                self.geometry_offset[0]+=crop[0];self.geometry_offset[1]+=int(header['NAXIS2'])-crop[1]-crop[3]
                atomic_json(self.dir/(label+'_shared_crop.json'),{'native_crop':crop,'input_hashes':{k:sha256_file(v) for k,v in channels.items()},'array_offset':self.geometry_offset},immutable=True)
        native=[]
        for name in selected:
            if background['scope']=='group' and name not in self.group_coverage:
                raise ValueError('Group background extraction requires its exact registered membership and all-N coverage evidence')
            roi=None
            if not shared_grid and self.options.get('target_roi'):
                names=list(channels);ref=self.options.get('reference')
                if ref not in names:ref='G' if 'G' in names else 'H' if 'H' in names else names[0]
                if name==ref:
                    origin=self.channel_offsets.get(name,[0,0]);raw_roi=self.options['target_roi']
                    roi={**raw_roi,'x':raw_roi['x']-origin[0],'y':raw_roi['y']-origin[1]}
            path=self.ensure_crop_guard(result[name],label+'_'+name,target_roi=roi,
                group_support=self.group_coverage.get(name) if background['scope']=='group' else None)
            if not shared_grid:
                guard=json.loads((self.dir/(label+'_'+name+'_crop_guard.json')).read_text())
                x,y,w,h=guard['native_crop'];height=guard['input_shape'][-2]
                origin=self.channel_offsets.get(name,[0,0])
                self.channel_offsets[name]=[origin[0]+x,origin[1]+height-y-h]
            dest=self.dir/'channels'/(label+'_'+name+'_corrected.fit')
            from recovery import reuse_background
            recovered=reuse_background(self,path,dest,background,index,name)
            if recovered:
                native.append(recovered)
            elif background['backend']=='graxpert':
                from graxpert_adapter import run_graxpert
                self.log('GraXpert '+name+' · '+label,'Background extraction')
                receipt=run_graxpert(path,dest,self.dir/(label+'_'+name+'_graxpert'),
                    smoothing=background['smoothing'],model=background.get('model','1.0.1'),run_command=self.command,
                    resume_native_work=(self.dir.parent/self.config['resume_from']/(label+'_'+name+'_graxpert')) if self.recovery and self.config.get('resume_from') else None)
                native.append(receipt['diagnostics'])
            else:
                folder=self.siril(label+'_'+name+'_siril',['load '+quote(path),f"subsky {background['degree']} -samples={background['samples']} -tolerance={background['tolerance']}",'save '+quote(dest)+' -chksum','close'])
                native.append({'native_log':str(folder/'siril.log'),'operation':'additive polynomial background subtraction'})
            verify_image(dest);result[name]=dest
            before_product=next((p for p in self.products if p.get('relative')==str(Path(path).relative_to(self.dir))),None)
            self.add_product(dest,name+' '+background['backend']+' corrected · '+background['id'],stage='background',
                             display_transform=before_product.get('display_transform') if before_product else None)
        atomic_json(self.dir/(label+'_receipt.json'),{'pass':background,'selected_channels':selected,'output_hashes':{k:sha256_file(v) for k,v in result.items()},'native':native,'every_dbe_guarded':True},immutable=True)
        return result

    def current_target_roi(self):
        roi=self.options.get('target_roi')
        if not roi:return None
        return {**roi,'x':roi['x']-self.geometry_offset[0],'y':roi['y']-self.geometry_offset[1]}

    def apply_background_passes(self,channels,scope,placement,*,shared_grid=False):
        for index,bg in enumerate(self.config.get('background_passes',[])):
            if bg['scope']==scope and bg['placement']==placement:
                channels=self.background_pass(channels,bg,index,shared_grid=shared_grid)
        return channels

    def compose(self, channels):
        mode = self.config['mode']
        dest = self.dir / 'products' / (('RGB' if mode=='LRGB' else mode)+'_linear.fit')
        dest.parent.mkdir(exist_ok=True)
        matrix=self.config.get('public_recipe',{}).get('composition',{}).get('matrix')
        if matrix is not None:
            ordered=MODES[mode]
            header=fits.getheader(channels[ordered[0]]).copy()
            shape=(3,int(header['NAXIS2']),int(header['NAXIS1']))
            require_disk(np.prod(shape)*8,path=self.dir)
            backing=self.dir/'products'/'custom_linear_mapping.npy'
            data=np.lib.format.open_memmap(backing,mode='w+',dtype=np.float32,shape=shape)
            opened=[fits.open(channels[c],memmap=False,lazy_load_hdus=True) for c in ordered]
            try:
                for y in range(0,shape[1],128):
                    self.check_cancel();end=min(shape[1],y+128)
                    arrays=[np.asarray(f[0].section[y:end,:],dtype=np.float64) for f in opened]
                    for plane,coefficients in enumerate(matrix):
                        block=np.zeros((end-y,shape[2]),dtype=np.float64)
                        for coefficient,array in zip(coefficients,arrays):block+=coefficient*array
                        data[plane,y:end]=block
                data.flush()
                header.add_history('AstroFlow explicit linear matrix in channel order '+','.join(ordered))
                header.add_history(json.dumps(matrix,separators=(',',':')))
                if header.get('FILTER') is not None:header['AFORIGFL']=(str(header['FILTER']),'First source filter; not output response')
                header['FILTER']=(mode,'Derived channel mapping; not a single physical filter')
                header['AFMODE']=(mode,'Explicit linear source mixing')
                header['AFEXPSCP']=('first source; not total','Inherited exposure is not summed RGB exposure')
                fits.writeto(dest,data,header,overwrite=False,checksum=True)
            finally:
                for f in opened:f.close()
                del data
            atomic_json(self.dir/'composition-matrix.json',{'channel_order':ordered,'matrix':matrix,'output_sha256':sha256_file(dest),'preserved_negative_values':True,
                'input_channels':{c:{'path':str(channels[c]),'sha256':sha256_file(channels[c])} for c in ordered},
                'exposure_scope':'Inherited first-source header is not total independent RGB exposure; source identities and coefficients define the output.'},immutable=True)
            verify_image(dest)
            return dest
        if mode in {'Mono', 'OSC'}:
            return self.convert_one(next(iter(channels.values())), dest, 'single_channel_output')
        order = {'RGB': ['R','G','B'], 'LRGB': ['R','G','B'], 'HOO': ['H','O','O'], 'SHO': ['S','H','O']}[mode]
        self.siril('compose_'+mode, ['rgbcomp '+' '.join(quote(channels[c]) for c in order)+' '+quote('-out='+str(dest))+' -nosum'])
        if mode == 'HOO' and float(self.options.get('hoo_green_ha', 0)):
            data, hdr = fits.getdata(dest, header=True)
            fraction = float(self.options['hoo_green_ha'])
            data[1] = fraction*data[0] + (1-fraction)*data[1]
            mixed = dest.with_name('HOO_mixed_linear.fit')
            hdr.add_history(f'AstroFlow linear G={fraction}*Ha+{1-fraction}*OIII; artistic palette')
            fits.writeto(mixed, data.astype(np.float32), hdr, overwrite=False)
            dest = mixed
        return dest

    @staticmethod
    def spectral_sources():
        """Candidate locations only: ensure_catalog revalidates official hashes."""
        from spectral_catalog import DEFAULT_SOURCE
        index=PROJECT/'diagnostics'/'spectral-source-directories.json'
        values=[]
        if index.is_file():
            if index.stat().st_size>512*1024:raise ValueError('Spectral source index is unexpectedly large')
            values=json.loads(index.read_text())
            if not isinstance(values,list) or len(values)>1024 or any(not isinstance(v,str) for v in values):
                raise ValueError('Spectral source index must contain candidate directory paths')
        return list(dict.fromkeys(p.resolve() for p in [DEFAULT_SOURCE]+[Path(v) for v in values] if p.is_dir()))

    @staticmethod
    def remember_spectral_source(directory):
        # This updates project bookkeeping, not Siril's installed/global cache.
        # An index entry never replaces official snapshot/chunk validation.
        values=Job.spectral_sources();directory=Path(directory).resolve()
        if directory not in values:values.append(directory)
        atomic_json(PROJECT/'diagnostics'/'spectral-source-directories.json',[str(p) for p in values])

    def spcc(self, source):
        from spectral_catalog import ensure_catalog,catalog_cone_from_fits
        opts,mode=self.options,self.config['mode']
        solved=Path(source).resolve()
        try:
            if not solved.is_file():raise ValueError('Local FITS file is missing')
            cone=catalog_cone_from_fits(solved)
            from astropy.wcs import WCS
            header=fits.getheader(solved)
            if not all(key in header for key in ('CTYPE1','CTYPE2','CRVAL1','CRVAL2','CRPIX1','CRPIX2')) or not (
                all(key in header for key in ('CD1_1','CD1_2','CD2_1','CD2_2')) or all(key in header for key in ('CDELT1','CDELT2'))):
                raise ValueError('Complete celestial WCS reference and scale keywords are required')
            w=WCS(header,naxis=2).celestial
            matrix=np.asarray(w.pixel_scale_matrix,dtype=float)
            if not np.isfinite(matrix).all() or abs(float(np.linalg.det(matrix)))<=1e-20:
                raise ValueError('Celestial WCS is singular or nonfinite')
            points=np.array([[0,0],[cone['width']-1,0],[0,cone['height']-1],[cone['width']-1,cone['height']-1]],dtype=float)
            if not np.isfinite(w.all_pix2world(points,0)).all():raise ValueError('Celestial WCS does not map the full image finitely')
            if not -90<=cone['dec_deg']<=90:raise ValueError('Celestial WCS declination is invalid')
            verify_image(solved)
        except (OSError,ValueError,TypeError,KeyError) as exc:
            raise ValueError('SPCC requires an already-solved local FITS image with valid celestial WCS; supply that local input before running SPCC: '+str(exc)) from exc
        atomic_json(self.dir/'spcc-catalog-cone.json',cone,immutable=True)
        self.status='waiting_catalog';self.log('Preparing verified local Gaia XP coverage; no existing cache repair is used.','Waiting for catalog')
        def progress(value):
            self.check_cancel()
            self.log('Spectral catalog: '+str(value),'Waiting for catalog')
        catalog=ensure_catalog(cone['ra_deg'],cone['dec_deg'],cone['radius_deg'],self.dir/'spectral-catalog',
            source_directories=self.spectral_sources(),
            cancel_event=self.cancel_event,on_progress=progress)
        self.spcc_catalog_directory=Path(catalog['directory'])
        self.remember_spectral_source(self.spcc_catalog_directory)
        self.config['catalog_ready_receipt']=str(catalog['manifest_path'])
        self.status='running';self.log('Verified required local Gaia XP chunks: '+', '.join(map(str,catalog['required_chunks'])),'SPCC')
        args=[('-oscsensor=' if mode=='OSC' else '-monosensor=')+opts['sensor'],'-whiteref='+opts.get('white_reference','Average Spiral Galaxy')]
        effective={'model':'broadband','sensor':opts['sensor'],'catalog_manifest':str(catalog['manifest_path']),'cone':cone,
            'response_basis':opts.get('response_basis','unrecorded'),'response_evidence':opts.get('response_evidence',''),
            'physical_color_validation':'not established by native fit alone'}
        if mode in {'HOO','SHO'}:
            waves=(opts['h_wl'],opts['o_wl'],opts['o_wl']) if mode=='HOO' else (opts['s_wl'],opts['h_wl'],opts['o_wl'])
            widths=(opts['h_bw'],opts['o_bw'],opts['o_bw']) if mode=='HOO' else (opts['s_bw'],opts['h_bw'],opts['o_bw'])
            args+=['-narrowband']
            for channel,wl,bw in zip('rgb',waves,widths):args += [f'-{channel}wl={wl}',f'-{channel}bw={bw}']
            # 1.4.4 validates unused RGB indices even in NB mode. Select explicit
            # constructor-only curves; the actual predictor ignores them.
            responses=json.loads((PROJECT/'docs/spcc-responses.json').read_text())
            ignored={k:responses[category][0] for k,category in [('rfilter','redfilter'),('gfilter','greenfilter'),('bfilter','bluefilter')]}
            args += ['-'+key+'='+value for key,value in ignored.items()]
            effective.update(model='ideal rectangular narrowband × sensor QE',wavelengths_nm=list(waves),bandwidths_nm=list(widths),ignored_constructor_curves=ignored,ignored_in_narrowband=True)
        elif mode=='OSC':
            args+=['-oscfilter='+opts['osc_filter']]
            if opts.get('osc_lpf'):args+=['-osclpf='+opts['osc_lpf']]
            effective['responses']={'osc_filter':opts['osc_filter'],'osc_lpf':opts.get('osc_lpf')}
        else:
            args += ['-rfilter='+opts['red_filter'],'-gfilter='+opts['green_filter'],'-bfilter='+opts['blue_filter']]
            effective['responses']={key:opts[key] for key in ['red_filter','green_filter','blue_filter']}
        if opts.get('limit_magnitude') is not None:args+=['-limitmag='+str(opts['limit_magnitude'])]
        dest=self.dir/'products'/(('RGB' if mode=='LRGB' else mode)+'_SPCC_linear.fit')
        # 1.4.4 resolves CLI names before lazily loading its response lists.
        # This public command loads ALL categories in this same native process.
        folder=self.siril('SPCC_local',['spcc_list monosensor','load '+quote(solved),'spcc '+' '.join(quote(x) for x in args)+' -catalog=localgaia','save '+quote(dest)+' -chksum'])
        text=(folder/'siril.log').read_text(errors='replace')
        match=re.search(r'Found a solution for color calibration using (\d+) stars',text)
        if not match or 'After renormalization, the following coefficients are applied' not in text:
            raise RuntimeError('SPCC did not provide fitted-star and applied-coefficient evidence')
        stars=int(match.group(1));applied=text.split('White balance factors:')[-1]
        factors={str(i):float(re.findall(r'K'+str(i)+r':\s*([+\-0-9.eE]+)',applied)[0]) for i in range(3)}
        if any(not np.isfinite(x) or x<=0 for x in factors.values()):raise RuntimeError('SPCC fitted invalid correction factors')
        stats=verify_image(dest);header=image_header(dest)
        if not all(k in header for k in ['CTYPE1','CTYPE2','CRVAL1','CRVAL2']):raise RuntimeError('SPCC output has no valid WCS')
        receipt={'status':'validated' if stars>=20 else 'qualified_low_star_count','fit_stars':stars,'applied_factors':factors,
                 'response_selection_preparation':'spcc_list monosensor loads all metadata before CLI name resolution in the same native process; requested names are not an independent response-content audit',
                 'effective_response':effective,'output':str(dest),'output_sha256':sha256_file(dest),'stats':stats,
                 'native_log':str(folder/'siril.log'),'source_hash':sha256_file(source),
                 'quality_warning':None if stars>=20 else 'Fewer than 20 photometric stars; native fit is limited and needs review.'}
        fits_info=re.findall(r'Image ([RB])/G = ([+\-0-9.eE]+) \+ ([+\-0-9.eE]+) \* Catalog [RB]/G \(sigma: ([+\-0-9.eE]+)\)',text)
        receipt['native_fits']=[{'ratio':row[0]+'/G','intercept':float(row[1]),'slope':float(row[2]),'scatter':float(row[3])} for row in fits_info]
        receipt['coefficient_precision']='Native K logs rounded to three decimals; not exact internal float coefficients'
        if stars<20:self.quality_warnings.append(receipt['quality_warning'])
        if any(row['scatter']>.1 for row in receipt['native_fits']):
            self.quality_warnings.append('SPCC ratio scatter exceeds 0.1; inspect response, background and stellar fit before trusting calibrated colors.')
            receipt['status']='qualified_fit_scatter'
        if mode=='HOO':
            receipt['redundant_channels']={'B/G':'Both output channels contain the same OIII samples. A constant catalog ratio yields intercept=1/slope=0; this is not an independent spectral fit.'}
            self.quality_warnings.append('HOO blue and green repeat OIII; their B/G fit contains no independent color information.')
        atomic_json(self.dir/'spcc-receipt.json',receipt,immutable=True)
        atomic_json(self.dir/'spcc-quality.json',receipt,immutable=True)
        for warning in self.quality_warnings:self.log(warning,'SPCC completed with quality warnings')
        return dest

    def pixinsight(self, source, process, properties, label):
        dest = source.with_name(source.stem+'_'+label+'.fit')
        folder = self.dir / ('PI_'+label); folder.mkdir()
        result = folder / 'result.json'
        script = folder / 'process.js'
        text = 'var result={ok:false};\ntry{\nconsole.beginLog('+json.dumps(str(folder/'console.txt'))+');\nvar w=ImageWindow.open('+json.dumps(str(source))+')[0];\nw.show();\nvar P=new '+process+';\n'
        text += '\n'.join('P.'+key+'='+json.dumps(value)+';' for key,value in properties.items())
        text += '\nP.launchInterface();processEvents();\nif(!P.executeOn(w.mainView))throw new Error("Native process returned false");\n'
        text += 'if(!w.saveAs('+json.dumps(str(dest))+',false,false,false,false))throw new Error("Save failed");\nresult.ok=true;\n'
        if process == 'StarXTerminator':
            text += 'var ws=ImageWindow.windows; result.extra=[]; for(var i=0;i<ws.length;++i){if(ws[i].mainView.id!=w.mainView.id){var f='+json.dumps(str(dest.parent))+'+"/stars_"+ws[i].mainView.id+".fit";ws[i].saveAs(f,false,false,false,false);result.extra.push(f);}}\n'
        text += '}catch(e){result.error=String(e);}\nFile.writeTextFile('+json.dumps(str(result))+',JSON.stringify(result));\nconsole.endLog();\n'
        script.write_text(text)
        self.log('Running '+process, label)
        self.command([PI, '--new=211', '--automation-mode', '--run='+str(script), '--force-exit'], folder, folder/'stdout.log', timeout=3600)
        if not result.exists(): raise RuntimeError(process+' did not produce a completion receipt')
        receipt = json.loads(result.read_text())
        if not receipt.get('ok'): raise RuntimeError(process+': '+receipt.get('error','execution failed')+'; native log retained')
        before, after = fits.getdata(source), fits.getdata(dest)
        difference = float(np.max(np.abs(after-before)))
        if before.shape != after.shape or not np.isfinite(after).all() or difference == 0:
            raise RuntimeError(process+' produced an invalid or pixel-identical result; refusing a false success')
        receipt['max_abs_difference'] = difference
        json_write(result, receipt)
        for extra in receipt.get('extra',[]): self.add_product(Path(extra), 'Linear stars')
        return dest

    def add_product(self, path, label,*,stage=None,display_transform=None,allow_constant=False,publish=True,signal_linearity=None,image_hdu=0):
        from image_representation import image_representation
        representation=image_representation(path,image_hdu)
        source_view = self.config.get('job_kind') == 'source_inspection'
        signal_linearity=self.config.get('output_signal_linearity','linear') if signal_linearity is None else signal_linearity
        if signal_linearity not in {'linear','nonlinear','unknown'}:raise ValueError('Product requires an explicit valid signal state')
        if source_view and self.config.get('output_signal_linearity') not in {'linear','nonlinear','unknown'}:
            raise ValueError('A source inspection must preserve an explicit scientific signal state')
        for product in (self.products if publish else []):
            if product.get('relative')==str(path.relative_to(self.dir)):
                if product.get('image_hdu_index',0)!=image_hdu:raise ValueError('Published representation cannot change')
                product['label']=label
                if stage and stage not in product.setdefault('stages',[]):product['stages'].append(stage)
                self.write_state()
                return product
        timings = {} if self.config.get('job_kind') == 'linear_postprocess' else None
        preview_capture = {}
        stats_clock = (time.monotonic(),time.process_time()) if timings is not None else None
        stats = verify_image(path,allow_constant=allow_constant,image_hdu=image_hdu,preview_capture=preview_capture)
        if timings is not None:
            timings['full_statistics'] = {'wall_seconds':time.monotonic()-stats_clock[0],
                'process_cpu_seconds':time.process_time()-stats_clock[1],
                'scope':'Unchanged full statistics plus optional independent preview-grid capture'}
        preview = path.with_suffix('.preview.jpg')
        if display_transform is None and signal_linearity=='nonlinear':
            display_transform={'policy':'linear_range','low':0.,'high':1.,'display_only':True,
                               'linked_channels':True,'scope':'Direct normalized nonlinear samples; no extra MTF, gamma or color conversion'}
        display_transform=render_preview(path, preview,display_transform,image_hdu=image_hdu,stage_timings=timings,preview_capture=preview_capture)
        preview_capture.clear()
        product = {**representation,'name': path.name, 'label': label, 'relative': str(path.relative_to(self.dir)),
                              'preview': str(preview.relative_to(self.dir)), 'stats': stats,
                              'display_transform':display_transform,'sha256':sha256_file(path),
                              'qa_tiles':render_qa_tiles(path,self.dir/'qa'/path.relative_to(self.dir).parent/(path.name+'.regions'),display_transform,run_root=self.dir,image_hdu=image_hdu),
                              'validation_status':'technical_valid',
                              'source_integrity':'pending final source comparison','stages':[stage] if stage else [],
                              'scientific_qualifications':self.config.get('scientific_qualifications',[]),
                              'signal_linearity':signal_linearity,
                              **({'publication_timings':timings} if timings is not None else {}),
                              **({'purpose':'quality_review_copy','geometry_acceptance':'not_accepted',
                                  'accepted_mosaic':False,
                                  'inspection_origin':self.config['mosaic_request']['inspection_of']}
                                 if self.config.get('mosaic_inspection_projection') else {}),
                              **({'operation_class':'representation_only',
                                  'source_inspection_request':self.config.get('source_inspection_request'),
                                  'source_identity':self.config.get('source_bindings',{})}
                                 if source_view else {})}
        if publish:
            self.products.append(product)
            self.write_state()
        return product

    def run(self):
        try:
            from native_ownership import matches
            if not self.owner_identity or not matches(self.owner_identity):
                raise RuntimeError('Service ownership could not be verified; no scientific processing was started. The recipe and files are preserved.')
            with heavy_stage(cancel_event=self.cancel_event,on_wait=self.waiting_resources,label='Scientific pipeline'):
                quality_task=self.config.get('job_kind')=='poststack_quality'
                if quality_task:
                    self.poststack_stage_timings.append({'stage':'creation_to_heavy_permit',
                        'wall_seconds':(time.perf_counter_ns()-self._quality_created_ns)/1e9,
                        'scope':'Job initialization tail, dispatch, owner inspection and permit wait'})
                self.check_cancel(); self.status='running'; self.log('Sources will be read only; all generated files stay in this new run')
                if self.config.get('restart_from'):
                    self.log('Restarting preserved recipe from '+self.config['restart_from']+'; full workflow and source audit, no interrupted checkpoint reuse','Restarting preserved recipe')
                # One task-entry admission covers all retained private registries.
                # heavy_stage already holds the shared permit; nested native calls
                # do not repeat this task-level inspection.
                admission_name='native-admission.json'
                if self.config.get('job_kind')=='source_inspection':
                    admission_name='source-inspection-admission.json'
                elif self.config.get('workflow')=='finishing':
                    from schema import needs_lrgb2
                    if needs_lrgb2(self.config):admission_name='lrgb2-admission.json'
                from resources import retained_native_admission
                quality_admission_start=time.perf_counter_ns() if quality_task else None
                retained_native_admission(self.dir/admission_name,project=PROJECT)
                if quality_task:
                    self.poststack_stage_timings.append({'stage':'task_native_ownership_admission',
                        'wall_seconds':(time.perf_counter_ns()-quality_admission_start)/1e9})
                quality_audit_start=time.perf_counter_ns() if quality_task else None
                self.audit_sources()
                if quality_task:
                    self.poststack_stage_timings.append({'stage':'initial_source_integrity',
                        'wall_seconds':(time.perf_counter_ns()-quality_audit_start)/1e9})
                if self.config.get('job_kind')=='scientific_primary_copy':
                    from scientific_primary_copy import run_scientific_primary_copy
                    run_scientific_primary_copy(self)
                    return
                if self.config.get('job_kind')=='linear_postprocess':
                    from linear_postprocess_jobs import run_linear_postprocess
                    (self.dir/'products').mkdir(exist_ok=False)
                    task_error=None
                    try:run_linear_postprocess(self)
                    except BaseException as exc:task_error=exc;raise
                    finally:
                        try:retained_native_admission(self.dir/'linear-postprocess-admission-after.json',project=PROJECT)
                        except BaseException as exc:
                            if task_error is None:raise
                            task_error.add_note('Postprocess after-admission also failed: '+str(exc))
                    return
                if self.config.get('job_kind')=='mosaic':
                    from mosaic_jobs import run_mosaic
                    run_mosaic(self)
                    return
                if self.config.get('job_kind')=='poststack_quality':
                    from poststack_jobs import run_poststack_quality
                    run_poststack_quality(self)
                    return
                if self.config.get('job_kind')=='source_inspection':
                    from source_inspection import run_source_inspection
                    run_source_inspection(self)
                    return
                if self.config.get('job_kind')=='frame_quality':
                    from quality_jobs import run_quality
                    run_quality(self)
                    return
                if self.config.get('job_kind')=='rendered_hdr':
                    from rendered_jobs import run_rendered
                    run_rendered(self)
                    return
                if self.config.get('workflow')=='finishing':
                    self.run_finishing()
                    self.verify_sources()
                    with self.state_lock:
                        self.check_cancel()
                        self.status='completed_with_warnings' if self.quality_warnings else 'completed'
                        self.log('Requested native finishing completed; baseline preserved. Inspect inherited and native quality evidence.','Completed with warnings' if self.quality_warnings else 'Completed')
                    return
                from recovery import restore_registration,restore_integrated_channels,restore_mixing_sources
                if self.config.get('recompose_from'):
                    channels=restore_mixing_sources(self)
                else:
                    channels=restore_registration(self)
                    if channels is None:
                        if self.config.get('pair_inputs'):channels=self.pair_channels()
                        else:
                            cached=restore_integrated_channels(self)
                            channels={}
                            for c in self.config['channels']:
                                path=cached[c['name']] if c['name'] in cached else self.channel(c)
                                channels[c['name']]=self.guard_integrated_coverage(c,path)
                        channels=self.apply_background_passes(channels,'channel','after_integration',shared_grid=bool(self.config.get('pair_inputs')))
                        if not self.config.get('pair_inputs'):channels=self.align(channels)
                    channels=self.apply_background_passes(channels,'aligned_channels','after_alignment',shared_grid=True)
                for name,path in channels.items(): self.add_product(path, name+' linear channel')
                self.mixing_sources={name:{'relative':str(path.relative_to(self.dir)),'sha256':sha256_file(path)} for name,path in channels.items()}
                self.write_state()
                current=self.compose(channels)
                self.add_product(current, 'Linear RGB — separate L retained' if self.config['mode']=='LRGB' else 'Linear '+self.config['mode']+' composition',stage='composition')
                companions={'composition':current}
                if self.config['mode']=='LRGB':companions['L']=channels['L']
                companions=self.apply_background_passes(companions,'composed','after_composition',shared_grid=True)
                current=companions['composition']
                if self.options.get('bxt_correct'):
                    current=self.pixinsight(current,'BlurXTerminator',{'correct_only':True},'BXT_correct')
                if self.options.get('spcc'):
                    current=self.spcc(current); self.add_product(current,'SPCC linear color',stage='spcc')
                    companions={'spcc':current,**({'L':companions['L']} if 'L' in companions else {})}
                    companions=self.apply_background_passes(companions,'composed','after_spcc',shared_grid=True)
                    current=companions['spcc']
                if self.options.get('bxt'):
                    current=self.pixinsight(current,'BlurXTerminator',{'correct_only':False,'sharpen_stars':float(self.options.get('bxt_stars',.25)),'sharpen_nonstellar':float(self.options.get('bxt_nonstellar',.5))},'BXT')
                if self.config['mode']=='LRGB':
                    self.log('Linear L and RGB are saved separately for later luminance blending')
                    self.add_product(companions['L'],'Separate linear L — retained for its own stretch')
                if self.options.get('nxt'):
                    current=self.pixinsight(current,'NoiseXTerminator',{'denoise':float(self.options.get('nxt_denoise',.6)),'detail':float(self.options.get('nxt_detail',.15))},'NXT')
                if self.options.get('sxt'):
                    current=self.pixinsight(current,'StarXTerminator',{'stars':True,'unscreen':False,'overlap':float(self.options.get('sxt_overlap',.2))},'SXT')
                if self.config.get('finishing'):
                    current=self.finish_operations(current,{'signal_linearity':'linear','processing_stage':'composed','channel_layout':'RGB' if self.config['mode']!='Mono' else 'mono'})
                current=self.apply_background_passes({'finishing':current},'finishing','after_finishing',shared_grid=True)['finishing']
                self.add_product(current,'Final linear RGB — separate L retained' if self.config['mode']=='LRGB' else 'Final linear master — before stretch')
                self.verify_sources()
                with self.state_lock:
                    self.check_cancel()
                    self.status='completed_with_warnings' if self.quality_warnings else 'completed'; self.log('Requested processing completed. Inspect quality evidence; JPEG previews use a display-only stretch.','Completed with warnings' if self.quality_warnings else 'Completed')
        except (Cancelled,ResourceCancelled) as e:
            self.status='cancelled'; self.error=str(e); self.log(str(e),'Cancelled')
        except Exception as e:
            self.status='failed'; self.error=str(e); self.log(str(e),'Failed')
        finally:
            if (self.dir/'source-content-before.json').exists() and not (self.dir/'source-content-after.json').exists():
                try:self.verify_sources(cancellable=False)
                except Exception as integrity_error:
                    self.error=(self.error or '')+'; source integrity: '+str(integrity_error)
                    if self.status in {'completed','completed_with_warnings'}:self.status='failed'
            self.write_state()


def verify_image(path,allow_constant=False,*,image_hdu=0,preview_capture=None):
    with heavy_stage(label='Full scientific integrity check'):
        return image_statistics(path,allow_constant=allow_constant,image_hdu=image_hdu,preview_capture=preview_capture)


def common_crop(paths, margin=0, *, minimum_retained_fraction=.5, target_roi=None, image_hdus=None,array_rect=None,check_cancel=None):
    """Full-resolution finite/exterior-padding test, with a conservative search.

    Zero-only exterior connectivity is inferred support, never a claim of native
    exposure coverage. Interior NaNs remain invalid even inside a filled outline.
    Coordinates in target_roi use the reference FITS array grid.
    """
    if image_hdus is not None:
        paths=tuple(paths)
        if type(image_hdus) not in (list,tuple) or len(image_hdus)!=len(paths):raise ValueError('One explicit image HDU for each crop source required')
    mask=None
    for ordinal,p in enumerate(paths):
        with fits.open(p,memmap=False,lazy_load_hdus=True) as hdus:
            hdu=hdus[0] if image_hdus is None else select_image_hdu(hdus,image_hdus[ordinal])
            hdr=hdu.header;h,w=int(hdr['NAXIS2']),int(hdr['NAXIS1'])
            finite=np.empty((h,w),dtype=bool);nonzero=np.empty((h,w),dtype=bool)
            rgb=int(hdr.get('NAXIS',2))==3
            for y in range(0,h,128):
                key=(slice(y,min(h,y+128)),slice(None))
                if rgb:key=(slice(None),)+key
                if check_cancel:check_cancel()
                block=np.asarray(hdu.section[key])
                finite[y:y+128]=np.isfinite(block).all(axis=0) if rgb else np.isfinite(block)
                nonzero[y:y+128]=(block!=0).any(axis=0) if rgb else block!=0
        valid=finite & binary_fill_holes(nonzero)
        if mask is not None and valid.shape!=mask.shape:raise ValueError('Aligned masters have different geometry')
        mask=valid if mask is None else mask&valid
    if mask is None:raise ValueError('No images were supplied for coverage validation')
    h,w=mask.shape
    if array_rect is not None:
        if margin!=0 or type(array_rect) not in (list,tuple) or len(array_rect)!=4 or any(type(v) is not int for v in array_rect):raise ValueError('Explicit integer crop requires zero margin')
        x,y,cw,ch=array_rect
        if min(x,y)<0 or min(cw,ch)<16 or x+cw>w or y+ch>h or cw*ch<float(minimum_retained_fraction)*h*w or not mask[y:y+ch,x:x+cw].all():raise ValueError('Explicit crop is outside the verified valid field or retained-area limit')
        return [x,h-y-ch,cw,ch]
    if target_roi:
        tx,ty,tw,th=[int(target_roi[k]) for k in ['x','y','width','height']]
        if tx<0 or ty<0 or tx+tw>w or ty+th>h or not mask[ty:ty+th,tx:tx+tw].all():
            raise ValueError('Protected target ROI is outside the common field or includes invalid coverage')
    if mask.all() and margin==0:return [0,0,int(w),int(h)]
    step=8 if min(mask.shape)>1024 else 2
    hh,ww=h//step,w//step
    if hh==0 or ww==0:raise ValueError('Image is too small for valid-field crop')
    grid=mask[:hh*step,:ww*step].reshape(hh,step,ww,step).all(axis=(1,3))
    heights=np.zeros(ww,dtype=int);best=(0,0,0,0,0)
    for y,row in enumerate(grid):
        heights=np.where(row,heights+1,0);stack=[]
        for x in range(ww+1):
            value=int(heights[x]) if x<ww else 0;start=x
            while stack and stack[-1][1]>value:
                sx,sh=stack.pop();area=sh*(x-sx)
                ax,ay,aw,ah=sx*step+margin,(y-sh+1)*step+margin,(x-sx)*step-2*margin,sh*step-2*margin
                contains=not target_roi or (ax<=tx and ay<=ty and ax+aw>=tx+tw and ay+ah>=ty+th)
                if area>best[0] and contains:best=(area,sx,y-sh+1,x-sx,sh)
                start=sx
            if not stack or stack[-1][1]<value:stack.append((start,value))
    _,x,y,cw,ch=best
    ax,ay,cw,ch=x*step+margin,y*step+margin,cw*step-2*margin,ch*step-2*margin
    if min(cw,ch)<16 or cw*ch<float(minimum_retained_fraction)*h*w:
        raise ValueError('Common field loses more area than the selected crop limit, or cannot preserve the protected target ROI')
    if not mask[ay:ay+ch,ax:ax+cw].all():raise ValueError('Full-resolution crop includes invalid coverage')
    return [int(ax),int(h-ay-ch),int(cw),int(ch)]


def _preview_sample(hdu, height, width, stride, rows=128):
    """Same global sample grid, read contiguous source-row bands.

    Section applies FITS scaling exactly as before. Only sampled values are
    promoted to F64; no whole-image array, memmap policy or display math changes.
    """
    rgb=int(hdu.header.get('NAXIS',2))==3
    channels=min(3,int(hdu.header['NAXIS3'])) if rgb else None
    sampled_height=(height+stride-1)//stride
    sampled_width=(width+stride-1)//stride
    shape=((channels,) if rgb else ())+(sampled_height,sampled_width)
    sampled=np.empty(shape,dtype=np.float64)
    out_y=0
    for y0 in range(0,height,rows):
        y1=min(y0+rows,height)
        first=(-y0)%stride
        if first>=y1-y0:continue
        key=(slice(y0,y1),slice(None))
        if rgb:key=(slice(0,3),)+key
        band=hdu.section[key]
        selected=band[...,first::stride,::stride]
        count=selected.shape[-2]
        sampled[...,out_y:out_y+count,:]=selected
        out_y+=count
    if out_y!=sampled_height:raise RuntimeError('Preview sample row coverage differs')
    return sampled


def render_preview(path, destination, display_transform=None,*,image_hdu=0,stage_timings=None,preview_capture=None):
    """Read a bounded sample directly; never allocate a whole RGB master."""
    with heavy_stage(label='Display-only preview'):
        sample_clock = (time.monotonic(),time.process_time()) if stage_timings is not None else None
        if preview_capture:
            from provenance import preview_source_stamp
            c=preview_capture;header=c['header'];shape=tuple(c['shape']);data=c['sample']
            height,width=shape[-2:];stride=max(1,int(np.ceil(max(height,width)/1400)))
            expected=shape[:-2]+((height+stride-1)//stride,(width+stride-1)//stride)
            if (c['policy']!='fresh-full-statistics-preview-grid-v1' or c['path']!=str(Path(path).resolve())
                or c['image_hdu']!=image_hdu or c['source_stamp']!=preview_source_stamp(path)
                or shape!=tuple(int(header['NAXIS'+str(i)]) for i in range(int(header['NAXIS']),0,-1))
                or header.get('BITPIX')!=-32 or header.get('BSCALE',1)!=1 or header.get('BZERO',0)!=0
                or c['sample_stride']!=stride or not isinstance(data,np.ndarray)
                or data.dtype!=np.dtype(np.float64) or data.shape!=expected or not np.isfinite(data).all()):
                raise ValueError('Fresh preview handoff differs from its verified source/grid')
            sample_source='fresh_statistics_pass'
        else:
            with fits.open(path,mode='readonly',memmap=False,lazy_load_hdus=True) as hdus:
                hdu=select_image_hdu(hdus,image_hdu);header=hdu.header
                height,width=int(header['NAXIS2']),int(header['NAXIS1'])
                stride=max(1,int(np.ceil(max(height,width)/1400)))
                data=_preview_sample(hdu,height,width,stride)
            sample_source='separate_reader'
        if stage_timings is not None:
            stage_timings['preview_handoff_check' if preview_capture else 'preview_open_and_sample'] = {'wall_seconds':time.monotonic()-sample_clock[0],
                'process_cpu_seconds':time.process_time()-sample_clock[1],
                'scope':'Fresh in-process handoff validation only' if preview_capture else 'Image open, section sample requests and close; library decoding is not separated'}
            stage_timings['preview_sample_source']=sample_source
        render_clock = (time.monotonic(),time.process_time()) if stage_timings is not None else None
        if data.ndim==3:data=data[0] if data.shape[0]==1 else np.moveaxis(data[:3],0,-1)
        if display_transform is None:
            from display_preview import _derive
            bitpix=int(header['BITPIX'])
            high=1. if bitpix<0 else (255. if bitpix==8 else 2.**(bitpix-1)-1)*float(header.get('BSCALE',1))+float(header.get('BZERO',0))
            planes=np.moveaxis(data,-1,0) if data.ndim==3 else data[None,:,:]
            try:display_transform=_derive(planes,.2,high)
            except ValueError as exc:
                display_transform={'policy':'linear_range','low':float(data.min()),'high':float(data.max()),
                    'display_only':True,'linked_channels':True,'warning':'Target-median display unavailable: '+str(exc),
                    'scope':'Linear sampled extrema display fallback; no scientific pixel changes'}
        mapped=apply_display_transform(data,display_transform)
        destination=Path(destination)
        if destination.exists():raise FileExistsError('Preview already exists: '+str(destination))
        Image.fromarray((mapped*255).astype('uint8')).save(destination,quality=91)
        if stage_timings is not None:
            stage_timings['preview_transform_and_jpeg'] = {'wall_seconds':time.monotonic()-render_clock[0],
                'process_cpu_seconds':time.process_time()-render_clock[1]}
        return {**display_transform,'sample_stride':stride,'source_shape':[height,width]}

def apply_display_transform(data,transform):
    """Display only; supports saved legacy asinh and the new linked MTF policy."""
    low=transform['low'];high=transform['high']
    mapped=np.clip((data-low)/max(high-low,1e-12),0,1)
    if transform.get('policy')=='linear_range':return mapped
    if transform.get('policy')=='linked_target_median_mtf':
        from display_preview import _mtf
        return _mtf(mapped,transform['midtones'])
    strength=transform.get('asinh_strength',100)
    return np.arcsinh(mapped*strength)/np.arcsinh(strength)


def render_qa_tiles(path,directory,display_transform,size=512,*,run_root=None,image_hdu=0):
    """Five original-pixel inspection regions; linked transform matches preview."""
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=False)
    run_root=Path(run_root) if run_root is not None else directory.parents[1]
    result=[]
    with heavy_stage(label='Original-pixel quality regions'):
        with fits.open(path,memmap=False,lazy_load_hdus=True) as hdus:
            hdu=select_image_hdu(hdus,image_hdu);header=hdu.header;h,w=int(header['NAXIS2']),int(header['NAXIS1'])
            tw,th=min(size,w),min(size,h)
            positions=[(0,0),(w-tw,0),(0,h-th),(w-tw,h-th),((w-tw)//2,(h-th)//2)]
            for i,(x,y) in enumerate(positions,1):
                key=(slice(y,y+th),slice(x,x+tw))
                if int(header.get('NAXIS',2))==3:key=(slice(0,3),)+key
                data=np.asarray(hdu.section[key],dtype=np.float64)
                if data.ndim==3:data=data[0] if data.shape[0]==1 else np.moveaxis(data,0,-1)
                a=apply_display_transform(data,display_transform)
                target=directory/(f'region_{i:02d}.jpg');Image.fromarray((a*255).astype('uint8')).save(target,quality=96)
                result.append({'relative':str(target.relative_to(run_root)),
                               'x':x,'y':y,'width':tw,'height':th,'sampling':'one source pixel per preview pixel',
                               'coordinate_system':'FITS array [y,x]; no assumed north-up display','display_only':True})
    return result


def start_job(config, evidence, before_start=None):
    job=Job(config,evidence); JOBS[job.id]=job
    try:
        if before_start:before_start(job)
        threading.Thread(target=job.run,daemon=True).start()
    except BaseException as exc:
        job.status='failed';job.error='Job dispatch did not start: '+str(exc)
        job.log(job.error,'Dispatch failed; no native processing started')
        raise
    return job
