"""One mono source grid, native group means, explicit count-weighted merge.

The caller owns calibration and all-N registration. No grouping is inferred
here. Grouped recovery deliberately starts afresh until checkpoint contracts
for the full membership/support/DBE chain have independent acceptance.
"""
from contextlib import ExitStack
from copy import deepcopy
import json
from pathlib import Path

import numpy as np
from astropy.io import fits

from provenance import atomic_json,sha256_file
from integration_coverage import assess_integration_coverage
from grouped_integration import combine_group_means


def group_mean_check(paths,rectangle,*,output=None,cancel=None):
    """Prove the unclipped F32 mean in the retained field; full row streaming.

    Siril 1.4.4 clamps means to [0,1] even with -nonorm/-32b. Refuse a
    retained mean outside that domain instead of clipping or renormalizing.
    All input samples must have nonzero finite observed support. A later mean
    of zero caused by cancellation is valid and is included by the merger.
    """
    x,y,width,height=rectangle;count=len(paths)
    if count<2:raise ValueError('Native group means require at least two exposures')
    low=float('inf');high=-float('inf');cast_error=0.;samples=0
    with ExitStack() as stack:
        opened=[stack.enter_context(fits.open(p,memmap=True)) for p in paths]
        if any(hdus[0].header.get('BITPIX')!=-32 or hdus[0].header.get('NAXIS')!=2 or hdus[0].header.get('BSCALE',1)!=1 or hdus[0].header.get('BZERO',0)!=0 for hdus in opened):
            raise ValueError('Registered group exposures must be unscaled mono float32 FITS')
        actual=stack.enter_context(fits.open(output,memmap=True)) if output is not None else None
        if actual is not None:
            if actual[0].header.get('BITPIX')!=-32 or actual[0].data.shape!=(height,width):
                raise ValueError('Native group output is not the exact cropped mono F32 grid')
        for row in range(0,height,128):
            if cancel:cancel()
            end=min(height,row+128);mean=np.zeros((end-row,width),dtype=np.float64)
            for hdus in opened:
                block=np.asarray(hdus[0].data[y+row:y+end,x:x+width],dtype=np.float64)
                if block.shape!=mean.shape or not np.isfinite(block).all() or np.any(block==0):
                    raise ValueError('A registered group exposure has incomplete finite/nonzero support in the retained field')
                mean+=block
            mean/=count;saved=mean.astype(np.float32)
            if not np.isfinite(saved).all() or np.any(saved<0) or np.any(saved>1):
                raise ValueError('Siril group mean would clip retained scientific values outside [0,1]; this estimator cannot preserve this source range. No clipping or normalization was requested.')
            if actual is not None and not np.array_equal(saved,actual[0].data[row:end]):
                raise ValueError('Native group mean differs from the full retained-field no-rejection/no-normalization reference')
            low=min(low,float(saved.min()));high=max(high,float(saved.max()))
            cast_error=max(cast_error,float(np.max(np.abs(saved.astype(np.float64)-mean))))
            samples+=saved.size
    return {'ok':True,'count':count,'samples':samples,'rectangle':list(rectangle),
        'minimum':low,'maximum':high,'max_abs_group_cast_error':cast_error,
        'native_range_guard':'Unclipped F32 group mean is entirely in [0,1]',
        'native_mean_pixels_verified':output is not None,
        'equation':'F32(sum_i(float64(registered_i))/n_g)',
        'zero_policy':'Each exposure finite/nonzero; a zero mean from cancellation is included'}


def execute_grouped_channel(job,channel,seqdir,sequence,destination):
    from engine import quote,verify_image
    contract=job.config.get('group_contract')
    if not contract or channel['name']!=contract['channel']:
        raise ValueError('Grouped execution requires its freshly resolved exact channel contract')
    name=channel['name'];ids=contract['frame_ids']
    expected=[Path(seqdir)/(sequence+f'_{i:05d}.fit') for i in range(1,len(ids)+1)]
    found=sorted(Path(seqdir).glob(sequence+'_*.fit'))
    if found!=expected or len(channel['lights'])!=len(ids):
        raise ValueError('Registered exposures do not equal every selected grouped source exactly once')
    bindings=job.config['source_bindings']
    if [str(Path(bindings[fid]['path']).resolve()) for fid in ids]!=[str(Path(p).resolve()) for p in channel['lights']]:
        raise ValueError('Original frame IDs no longer map to the registered sequence indices')
    job.log('Verifying all-N support before group stacks','Grouped exposure coverage')
    support=assess_integration_coverage(expected,job.dir/(name+'_group_all_coverage'),
        cancel_event=job.cancel_event,minimum_retained_fraction=job.options.get('minimum_retained_fraction',.5),
        target_roi=job.options.get('target_roi'))
    mapping={fid:{'source':bindings[fid]['path'],'registered':str(path),
        'registered_sha256':entry['sha256'],'registered_stat':entry['stat_after'],'index':i} for i,(fid,path,entry) in
        enumerate(zip(ids,expected,support['sources']),1)}
    def assert_member(fid):
        job.check_cancel();binding=mapping[fid];path=Path(binding['registered'])
        st=path.stat();observed={'device':st.st_dev,'inode':st.st_ino,'bytes':st.st_size,'mtime_ns':st.st_mtime_ns}
        if any(observed[k]!=binding['registered_stat'][k] for k in observed) or sha256_file(path)!=binding['registered_sha256']:
            raise ValueError('Registered group exposure changed after its all-N support audit')
    rectangle=support['array_crop'];native_crop=support['native_crop']
    job.channel_offsets[name]=list(support['array_offset'])
    groups=[];means=[];counts=[];hashes=[]
    for gi,group in enumerate(contract['groups'],1):
        job.check_cancel();key='group_'+str(gi).zfill(3)
        members=[Path(mapping[fid]['registered']) for fid in group['frame_ids']]
        precheck=group_mean_check(members,rectangle,cancel=job.check_cancel)
        # Existing FITS conversion uses native symbolic links where supported;
        # verify every exact member identity, including the fallback copy case.
        groupdir=job.sequence(members,job.dir/(name+'_'+key)/'inputs','members')
        converted=[groupdir/('members_'+f'{i:05d}.fit') for i in range(1,len(members)+1)]
        if sorted(groupdir.glob('members_*.fit'))!=converted:
            raise ValueError('Native group sequence contains unexpected or missing members')
        native_members=[]
        for fid,path in zip(group['frame_ids'],converted):
            if sha256_file(path)!=mapping[fid]['registered_sha256']:
                raise ValueError('Native group member content/order differs from the explicit registered exposure')
            st=path.stat()
            native_members.append({'frame_id':fid,'native_path':str(path),'resolved_path':str(path.resolve()),
                'sha256':mapping[fid]['registered_sha256'],
                'stat':{'device':st.st_dev,'inode':st.st_ino,'bytes':st.st_size,'mtime_ns':st.st_mtime_ns}})
        raw=job.dir/'channels'/(name+'_'+key+'_native_mean.fit')
        folder=job.siril(name+'_'+key+'_mean',['cd '+quote(groupdir),
            'stack members rej none -nonorm -32b '+quote('-out='+str(raw))])
        text=(folder/'siril.log').read_text(errors='replace')
        import re
        reported=re.findall(r'(\d+) images have been stacked\.',text)
        if not reported or int(reported[-1])!=group['count']:
            raise ValueError('Native group stack did not confirm the exact selected frame count')
        cropped=job.dir/'channels'/(name+'_'+key+'_cropped.fit')
        job.siril(name+'_'+key+'_common_crop',['load '+quote(raw),'crop '+' '.join(map(str,native_crop)),
            'save '+quote(cropped)+' -chksum','close'])
        check=group_mean_check(members,rectangle,output=cropped,cancel=job.check_cancel)
        for fid in group['frame_ids']:assert_member(fid)
        for binding in native_members:
            path=Path(binding['native_path']);st=path.stat()
            observed={'device':st.st_dev,'inode':st.st_ino,'bytes':st.st_size,'mtime_ns':st.st_mtime_ns}
            if str(path.resolve())!=binding['resolved_path'] or observed!=binding['stat']:
                raise ValueError('Native group sequence member identity changed during stacking')
            # A link is already rebound by assert_member; separately check a
            # native conversion fallback copy without rehashing linked pixels.
            original=Path(mapping[binding['frame_id']]['registered']).resolve()
            if path.resolve()!=original and sha256_file(path)!=binding['sha256']:
                raise ValueError('Native group conversion copy changed during stacking')
            binding['after_identity_and_sha_verified']=True
        job.add_product(cropped,group['id']+' native mean · '+str(group['count'])+' exposures',stage='group_integration')
        group_support={'group_id':group['id'],'count':group['count'],
            'minimum_support_in_crop':group['count'],'frame_ids':group['frame_ids'],
            'registered_sources':{fid:mapping[fid] for fid in group['frame_ids']},
            'global_receipt':support['receipt'],'global_frame_count':support['frame_count'],
            'native_crop':native_crop,'array_offset':support['array_offset'],
            'source_grid':'All exposures registered once to the same source reference; no group-master resampling'}
        job.group_coverage[key]=group_support
        job.channel_offsets[key]=list(support['array_offset'])
        current=cropped
        for bi,bg in enumerate(job.config.get('background_passes',[])):
            if bg['scope']=='group' and group['id'] in bg['selector'].get('groups',[]):
                current=job.background_pass({key:current},bg,bi)[key]
                if job.channel_offsets[key]!=support['array_offset']:
                    raise ValueError('Group DBE changed the common reference-grid offset')
        verify_image(current,allow_constant=True)
        digest=sha256_file(current)
        sequence_file=groupdir/'members_.seq'
        if not sequence_file.is_file():raise ValueError('Native group sequence receipt is missing')
        groups.append({**deepcopy(group),'native_sequence':str(sequence_file),
            'native_members':native_members,
            'source_mapping':group_support,'pre_native_range_guard':precheck,'full_native_mean_qa':check,
            'native_mean':str(raw),'cropped_mean':str(cropped),'final_group_mean':str(current),'sha256':digest})
        means.append(current);counts.append(group['count']);hashes.append(digest)
    # Registered outputs were read after the support snapshot. Rebind them
    # before publication; the native group links must not hide later mutation.
    for fid in ids:
        assert_member(fid)
    merged=job.dir/'channels'/(name+'_group_count_merged.fit')
    merge_receipt=job.dir/(name+'_group_merge.json')
    receipt=combine_group_means(means,counts,merged,merge_receipt,expected_hashes=hashes,
        cancel_event=job.cancel_event,source_exposure_seconds=contract['source_exposure_seconds'])
    # The immutable merge is the channel endpoint; do not mutate its header or
    # use it as an old single-stack checkpoint with a different coverage chain.
    job.integration_coverage[name]={**support,'integrated_input':str(merged),
        'integrated_sha256':receipt['sha256'],'cropped_output':str(merged),'cropped_sha256':receipt['sha256'],
        'groups':groups,'group_merge_receipt':str(merge_receipt),
        'registered_source_mapping':mapping,'estimator':contract['policy']}
    atomic_json(job.dir/(name+'_integration_crop.json'),job.integration_coverage[name],immutable=True)
    atomic_json(job.dir/(name+'_group_execution.json'),{'contract':contract,'groups':groups,
        'all_N_coverage':support['receipt'],'merge':receipt,'no_second_resampling':True},immutable=True)
    job.add_product(merged,name+' count-weighted group mean · '+str(sum(counts))+' exposures',stage='group_merge')
    return merged
