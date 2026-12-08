"""First grouped estimator: explicit membership and count-weighted F32 means.

This module never calibrates/registers/stacks exposures or infers their support.
The caller must prove one all-N grid/crop, unchanged calibration and identity
DBE crops. Rejection/normalization and per-pixel missing weights are unsupported.
"""
from contextlib import ExitStack
from copy import deepcopy
import math
import os
from pathlib import Path
import re

import numpy as np
from astropy.io import fits

from provenance import atomic_json, sha256_file, utc_now
from resources import heavy_stage, require_disk, ResourceCancelled
from schema import RecipeError, issue, normalize_recipe

POLICY = 'group-count-mean-v1'
ROWS = 128


def _fail(code, field, message):
    raise RecipeError([issue(code, field, message)])


def propose_groups(input_item, records_by_id, target_size):
    """Return balanced explicit memberships, never mutate the input recipe."""
    if isinstance(target_size, bool) or not isinstance(target_size, (int, float)) or not math.isfinite(target_size) or target_size < 2 or int(target_size) != target_size:
        _fail('group_size', 'integration.group_size', 'Target group size must be an integer of at least two')
    identity = input_item.get('id')
    frames = input_item.get('frame_ids')
    if not isinstance(identity, str) or not identity.strip() or not isinstance(frames, list) or any(not isinstance(f, str) or not f for f in frames) or len(set(frames)) != len(frames):
        _fail('group_membership', 'inputs', 'A science input needs a text identity and unique frame IDs')
    if any(f not in records_by_id for f in frames):
        _fail('missing_source', 'inputs', 'Every selected frame must resolve before proposing groups')
    if len(frames) < 4:
        _fail('group_count', 'groups', 'At least four exposures are needed for two groups of at least two; use single integration')
    ordered = sorted(frames, key=lambda f: (str(records_by_id[f].get('date') or ''), f))
    k = min(len(frames)//2, max(2, math.floor(len(frames)/target_size + .5)))
    base, remainder = divmod(len(frames), k)
    result, offset = [], 0
    for i in range(k):
        count = base + (i < remainder)
        result.append({'id': identity+'-group-'+str(i+1).zfill(3),
                       'input_id': identity, 'frame_ids': ordered[offset:offset+count]})
        offset += count
    return result


def resolve_group_contract(recipe, records_by_id):
    """Resolve the first supported family or raise structured RecipeError.

    Metadata records must be freshly read by the caller, as in domain.resolve.
    Full source hashes, authoritative state and calibration remain domain/Job
    responsibilities; missing metadata is explicitly reported, never invented.
    """
    r = normalize_recipe(recipe)
    errors, qualifications = [], []
    def reject(field, message, code='group_unsupported'):
        errors.append(issue(code, field, message))
    integration = r['integration']
    if integration['strategy'] != 'groups':
        reject('integration.strategy', 'This contract requires explicit grouped integration')
    for key, expected in [('backend','siril'),('normalization','none'),('rejection','none'),('weight','none'),('keep_percent',100)]:
        if integration[key] != expected:
            reject('integration.'+key, 'Grouped integration currently requires '+key+'='+str(expected))
    if r['workflow'] != 'linear' or r['composition']['mode'] != 'Mono' or r['acquisition_mode'] not in {'supplied_channels','mono_filters'}:
        reject('inputs', 'First grouped integration supports one linear monochrome science sequence only')
    if r['registration']['backend'] != 'siril' or r['registration']['method'] != 'stellar':
        reject('registration.method', 'Grouped integration currently requires the single Siril stellar-registration grid')
    if any(op.get('enabled', True) for op in r['finishing']):
        reject('finishing', 'Native finishing must be a separate saved-product branch')
    if r['spcc']['enabled']:
        reject('spcc.enabled', 'First single-mono grouped integration has no color SPCC endpoint')
    inputs = r['inputs']
    if len(inputs) != 1:
        reject('inputs', 'First grouped integration requires exactly one science input')
    if errors:
        raise RecipeError(errors)
    source = inputs[0]; identity = source['id']; channel = source['channel']
    state = source['declared_state']
    if state['processing_stage'] not in {'raw','calibrated'} or state['signal_linearity'] != 'linear' or state['channel_layout'] != 'mono':
        reject('inputs.0.declared_state', 'Groups require linear raw or calibrated single monochrome exposures; not integrated masters')
    selected = source['frame_ids']
    excluded = r['selection_policy'].get('excluded', [])
    excluded_ids = []
    for item in excluded:
        if not isinstance(item, dict) or item.get('frame_id') not in selected or not isinstance(item.get('reason'),str) or not item['reason'].strip():
            reject('selection_policy.excluded', 'Each exclusion needs a selected frame ID and explicit reason', 'group_membership')
        else:
            excluded_ids.append(item['frame_id'])
    if len(set(excluded_ids)) != len(excluded_ids):
        reject('selection_policy.excluded', 'Repeated exclusions are ambiguous', 'group_membership')
    active = [fid for fid in selected if fid not in set(excluded_ids)]
    if len(active) < 4:
        reject('groups', 'At least four active exposures are needed', 'group_count')
    groups = r['groups']
    if len(groups) < 2:
        reject('groups', 'Supply explicit reviewed membership for at least two groups; no hidden automatic grouping', 'group_count')
    seen_groups, seen_frames, resolved = set(), set(), []
    for i, g in enumerate(groups):
        field = 'groups.'+str(i)
        if set(g) != {'id','input_id','frame_ids'}:
            reject(field, 'Group fields must be exactly id, input_id and frame_ids', 'group_membership')
        gid, frames = g.get('id'), g.get('frame_ids')
        if not isinstance(gid,str) or not gid.strip() or gid in seen_groups:
            reject(field+'.id', 'Group identities must be nonempty unique text', 'group_membership')
        elif gid:
            seen_groups.add(gid)
        if g.get('input_id') != identity:
            reject(field+'.input_id', 'Each group must reference the selected science input identity', 'group_membership')
        if not isinstance(frames,list) or len(frames) < 2 or any(not isinstance(f,str) for f in frames):
            reject(field+'.frame_ids', 'Each group needs at least two explicit frame IDs', 'group_membership')
            continue
        if len(set(frames)) != len(frames) or seen_frames.intersection(frames) or any(f not in active for f in frames):
            reject(field+'.frame_ids', 'Groups must be disjoint subsets of the active selected IDs', 'group_membership')
        seen_frames.update(frames)
        resolved.append({'id':gid,'input_id':identity,'frame_ids':list(frames),'count':len(frames),
                         'weight':len(frames)/len(active) if active else 0})
    if seen_frames != set(active):
        reject('groups', 'Group union must equal every active selected ID exactly once', 'group_membership')
    rows, row_ids = [], []
    paths, inodes = set(), set()
    for fid in active:
        row = records_by_id.get(fid)
        if not isinstance(row,dict):
            reject('inputs.0.frame_ids', 'A selected frame is unresolved: '+fid, 'missing_source');continue
        try:
            path = Path(row['path']).resolve(strict=True)
            st = path.stat(); inode = (st.st_dev, st.st_ino)
            if not path.is_file():raise ValueError('not a regular file')
            if str(path) in paths or inode in inodes:
                reject('inputs.0.frame_ids','Distinct IDs must not alias the same original exposure','duplicate_source')
            paths.add(str(path));inodes.add(inode)
        except (OSError,KeyError,TypeError,ValueError) as exc:
            reject('inputs.0.frame_ids', 'Cannot establish source identity for '+fid+': '+str(exc),'missing_source')
        rows.append(row);row_ids.append(fid)
    # Temperature diversity is not a calibration-matching exemption. Keep only
    # the established explicitly uncalibrated available-data diagnostic route.
    scopes=[c['scope'] for c in r['calibration']]
    if len(set(scopes))!=len(scopes):
        reject('calibration','Calibration scopes must be unique; first/last entry interpretation must not diverge')
    cal = next((c for c in r['calibration'] if c['scope']==channel), {})
    has_cal = any(c.get(role,{}).get('frame_ids') for c in r['calibration'] for role in ['bias','dark','flat','darkflat'])
    if state['processing_stage']=='calibrated' and has_cal:
        reject('calibration','Already calibrated science must not be calibrated again')
    if cal.get('incomplete_calibration_reason'):
        qualifications.append('Incomplete calibration diagnostic: '+str(cal['incomplete_calibration_reason']))
    diagnostic = source.get('provenance',{}).get('available_data_diagnostic',{})
    temperature_exception = (state['processing_stage']=='raw' and not has_cal and isinstance(diagnostic,dict)
        and diagnostic.get('scientific_acceptance') is False and isinstance(diagnostic.get('reason'),str)
        and bool(diagnostic['reason'].strip()) and isinstance(diagnostic.get('temperature_policy'),str)
        and bool(diagnostic['temperature_policy'].strip()))
    from engine import metadata_match
    metadata_unknowns = {}
    if rows:
        # Compare each field to its first known value; a missing value on the
        # first exposure must not hide disagreement between later exposures.
        reference = deepcopy(rows[0])
        def known(row,key):
            value=row.get(key)
            if value in ('',None):return False
            if key in {'focal','pixel_size','rotation'}:
                try:return not isinstance(value,bool) and math.isfinite(float(value)) and (key=='rotation' or float(value)>0)
                except (TypeError,ValueError,OverflowError):return False
            return True
        for key in ['width','height','camera','bin_x','bin_y','gain','offset','read_mode',
                    'roi_x','roi_y','planes','bayer','cfa_x','cfa_y','filter','telescope',
                    'focal','pixel_size','rotation','temperature','exposure']:
            reference[key]=next((row.get(key) for row in rows if known(row,key)),None)
        known_objects={re.sub(r'\s+','',str(x.get('object')).casefold()) for x in rows if x.get('object') not in ('',None)}
        if len(known_objects)>1:
            reject('inputs.0','Grouped exposures must describe one astronomical target','group_metadata')
        for fid,row in zip(row_ids,rows):
            if row.get('planes') != 1 or row.get('bayer'):
                reject('inputs.0', 'Grouped inputs must be genuine single-plane monochrome exposures','group_layout')
            if row.get('role') not in {'light',None,''}:
                reject('inputs.0','Grouped sources must be science light exposures','group_role')
            if row.get('metadata_evidence',{}).get('stack_count',{}).get('origin')=='header':
                try:
                    if float(row.get('stack_count'))>1:
                        reject('inputs.0','A header-declared integrated master cannot be split into independent exposures','group_state')
                except (TypeError,ValueError,OverflowError):
                    pass
            bad, missing = metadata_match(reference,row,'flat')
            # Flat matching supplies optics/detector checks; groups additionally
            # require exposure and temperature behavior of their original singles.
            thermal, thermal_missing = metadata_match(reference,row,'dark')
            if temperature_exception:
                removed = [x for x in thermal if x.startswith('temperature:')]
                thermal = [x for x in thermal if not x.startswith('temperature:')]
                if removed:qualifications.append('Uncalibrated diagnostic retains measured temperature differences; no matched calibration or noise-optimal weighting is claimed.')
            bad += thermal;missing += thermal_missing
            # Unknowns belong to the actual requested source, not to missing
            # values on a synthetic comparison reference or a canonical alias.
            _, own_flat_missing = metadata_match(row,row,'flat')
            _, own_dark_missing = metadata_match(row,row,'dark')
            missing=sorted(set('filter' if key.startswith('filter ') else key
                               for key in own_flat_missing+own_dark_missing))
            metadata_unknowns[fid]=missing
            try:
                if float(row.get('exposure')) != float(reference.get('exposure')):
                    bad.append('exposure: grouped first family requires identical exposure, not dark-match tolerance')
            except (TypeError,ValueError,OverflowError):
                pass  # Positive exposure validation below emits the error.
            if bad:reject('inputs.0','Grouped exposures must have homogeneous acquisition metadata: '+'; '.join(dict.fromkeys(bad)),'group_metadata')
            for key in ['width','height','exposure']:
                try:
                    v=row.get(key)
                    if isinstance(v,bool) or not math.isfinite(float(v)) or float(v)<=0:raise ValueError()
                except (TypeError,ValueError,OverflowError):
                    reject('inputs.0','Grouped exposures require known positive '+key,'group_metadata')
            if missing:
                qualifications.append('Unknown acquisition metadata retained for '+str(row.get('id','source'))+': '+', '.join(sorted(set(missing)))+'. Domain-scoped evidence is still required; equality is not proved.')
    allowed_scopes = {channel}
    if any(c['scope'] not in allowed_scopes for c in r['calibration']):
        reject('calibration','Per-group or foreign calibration scopes are not supported')
    for bg in r['background_passes']:
        if bg.get('scope')=='group':
            qualifications.append('Per-group background models define a different estimator from one full-stack model; count weighting is explicit, not inverse-variance optimality or a line-flux proof.')
    if errors:
        raise RecipeError(errors)
    qualifications.append('Float32 group means introduce intermediate rounding; no bitwise equivalence with a one-pass mean is claimed.')
    return {'policy':POLICY,'input_id':identity,'channel':channel,'frame_ids':active,
            'source_exposure_seconds':float(rows[0]['exposure']),
            'excluded_frame_ids':excluded_ids,'total_count':len(active),'groups':resolved,
            'metadata_unknowns':metadata_unknowns,
            'qualifications':list(dict.fromkeys(qualifications)),
            'requirements':['All active exposures registered once on one reference grid',
                'Every retained pixel has all-N observed finite/nonzero support before any group stack',
                'Every group DBE has its own identity crop and source-bound validation',
                'No second resampling, no normalization, no rejection, equal per-frame weights',
                'Original source SHA and unchanged calibration proven by the caller']}


def _cancel(event):
    if event is not None and event.is_set():
        raise ResourceCancelled('Grouped merge cancelled; all intermediate files retained')


def combine_group_means(group_paths, counts, destination, receipt_path, *, expected_hashes, cancel_event=None, source_exposure_seconds=None):
    """Full finite 128-row F64 sum(n_g*M_g)/sum(n_g), saved once as F32.

    ``expected_hashes`` is an aligned sequence or exact resolved-path mapping.
    Caller supplies counts from the validated membership, not image headers.
    Zero/negative samples are included; input means share an already-proven grid.
    A failed/cancelled partial destination is retained, never a published receipt.
    """
    paths = [Path(p).resolve(strict=True) for p in group_paths]
    if len(paths)<2 or len(paths)!=len(counts) or len(set(paths))!=len(paths):
        raise ValueError('Provide at least two distinct group mean paths with aligned counts')
    if any(isinstance(n,bool) or not isinstance(n,(int,np.integer)) or n<1 for n in counts):
        raise ValueError('Every group count must be a positive integer; production membership requires at least two')
    counts = [int(n) for n in counts];total = sum(counts)
    if source_exposure_seconds is not None:
        if isinstance(source_exposure_seconds,bool) or not isinstance(source_exposure_seconds,(int,float)) or not math.isfinite(source_exposure_seconds) or source_exposure_seconds<=0 or not math.isfinite(total*source_exposure_seconds):
            raise ValueError('Source exposure must be a known positive finite duration in seconds')
    if isinstance(expected_hashes,dict):
        hashes = [expected_hashes.get(str(p)) for p in paths]
    else:
        hashes = list(expected_hashes)
    if len(hashes)!=len(paths) or any(not isinstance(h,str) or re.fullmatch('[0-9a-fA-F]{64}',h) is None for h in hashes):
        raise ValueError('Every group mean requires its expected full SHA256')
    destination, receipt_path = Path(destination), Path(receipt_path)
    if destination.resolve()==receipt_path.resolve() or destination.resolve() in paths or receipt_path.resolve() in paths:
        raise ValueError('Output and receipt must be independent fresh paths')
    if destination.exists() or destination.is_symlink() or receipt_path.exists() or receipt_path.is_symlink():
        raise FileExistsError('Grouped outputs and receipts must be new; no overwrite')
    with heavy_stage(cancel_event=cancel_event,label='Count-weighted grouped integration'):
        _cancel(cancel_event)
        identities = []
        for path, expected in zip(paths,hashes):
            digest=sha256_file(path)
            if digest.lower()!=expected.lower():raise ValueError('Group mean content differs from expected SHA: '+str(path))
            st=path.stat();identities.append((st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,digest))
        if len({x[:2] for x in identities})!=len(paths):raise ValueError('Group means must not be hard-link aliases')
        with ExitStack() as stack:
            opened=[stack.enter_context(fits.open(p,memmap=True,do_not_scale_image_data=True)) for p in paths]
            shape=None
            for hdus in opened:
                h=hdus[0].header
                if h.get('BITPIX')!=-32 or h.get('NAXIS')!=2 or h.get('BSCALE',1)!=1 or h.get('BZERO',0)!=0:
                    raise ValueError('Group means must be unscaled two-dimensional float32 FITS')
                current=(int(h['NAXIS2']),int(h['NAXIS1']))
                if min(current)<=0 or (shape is not None and shape!=current):raise ValueError('Group means must share the same positive image shape')
                shape=current
            destination.parent.mkdir(parents=True,exist_ok=True)
            require_disk(int(np.prod(shape))*4+2880*4,path=destination.parent)
            header=opened[0][0].header.copy()
            for key in ['CHECKSUM','DATASUM','BSCALE','BZERO','BLANK','DATAMIN','DATAMAX']:
                if key in header:del header[key]
            header['STACKCNT']=total;header['NCOMBINE']=total
            if source_exposure_seconds is not None:
                header['EXPTIME']=float(source_exposure_seconds)
                header['LIVETIME']=float(source_exposure_seconds)*total
            header.add_history('AstroFlow '+POLICY+': F64 sum(n_g*F32_group_mean)/sum(n_g), saved F32.')
            header.add_history('No resampling, normalization, clipping or rejection in this merge. Caller proves all-N common support.')
            encoded=header.tostring(endcard=True,padding=True).encode('ascii')
            data_bytes=int(np.prod(shape))*4;padded=((data_bytes+2879)//2880)*2880
            with destination.open('xb') as stream:
                stream.write(encoded);stream.seek(len(encoded)+padded-1);stream.write(b'\0');stream.flush();os.fsync(stream.fileno())
            out=np.memmap(destination,dtype='>f4',mode='r+',offset=len(encoded),shape=shape)
            low=math.inf;high=-math.inf;negative=zero=samples=0;cast_error=0.
            try:
                for y in range(0,shape[0],ROWS):
                    _cancel(cancel_event)
                    end=min(y+ROWS,shape[0]);acc=np.zeros((end-y,shape[1]),dtype=np.float64)
                    for hdus,n in zip(opened,counts):
                        block=np.asarray(hdus[0].data[y:end],dtype=np.float64)
                        if not np.isfinite(block).all():raise ValueError('Group mean contains nonfinite samples')
                        acc+=block*n
                    acc/=total
                    saved=acc.astype(np.float32)
                    if not np.isfinite(saved).all():raise ValueError('Grouped result cannot be represented as finite float32')
                    cast_error=max(cast_error,float(np.max(np.abs(saved.astype(np.float64)-acc))))
                    out[y:end]=saved
                    low=min(low,float(saved.min()));high=max(high,float(saved.max()))
                    negative+=int(np.count_nonzero(saved<0));zero+=int(np.count_nonzero(saved==0));samples+=saved.size
                out.flush()
            finally:
                del out
            with destination.open('rb') as stream:os.fsync(stream.fileno())
        _cancel(cancel_event)
        bindings=[]
        for path,n,before in zip(paths,counts,identities):
            st=path.stat();after=(st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,sha256_file(path))
            if before!=after:raise ValueError('Group mean changed during merging: '+str(path))
            bindings.append({'path':str(path),'sha256':before[4],'count':n,'weight':n/total})
        receipt={'ok':True,'policy':POLICY,'created_at':utc_now(),'output':str(destination.resolve()),
            'sha256':sha256_file(destination),'groups':bindings,'total_count':total,
            'shape':list(shape),'bitpix':-32,'finite_count':samples,'nonfinite_count':0,
            'source_exposure_seconds':source_exposure_seconds,
            'total_exposure_seconds':source_exposure_seconds*total if source_exposure_seconds is not None else None,
            'minimum':low,'maximum':high,'negative_count':negative,'zero_count':zero,
            'max_abs_final_cast_error':cast_error,
            'equation':'F32(sum_g(float64(M_g)*n_g)/sum_g(n_g))',
            'validation':'All group pixels streamed; complete group SHA before and after',
            'rows':ROWS,'zero_policy':'Zero and negative finite group pixels are included',
            'roundoff_scope':'Intermediate F32 group means may differ from a single global mean; no bitwise equivalence claim',
            'sum_order':'Explicit group_paths order; final cast error compares F64 accumulator only, not original unrounded exposures',
            'caller_requirements':['Common all-N support/grid and exact memberships','Per-group DBE identity crop and scientific QA','Source-aware EXPTIME/LIVETIME update']}
        atomic_json(receipt_path,receipt,immutable=True)
        return receipt
