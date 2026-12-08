"""One stock Siril L-only translation fit; no SCI resampling or QA-residual fit."""
from pathlib import Path
import numpy as np
from native_affine_roi import (_begin,_rectangle,_track,_metadata,_scan,_quote,_runner,_finish,
                              parse_affine_sequence,lift_array_correction)

def fit_native_shift(job,proxy_paths,proxy_rectangle,work):
 work,record,tracked,started=_begin(job,work,'native_shared_L_shift_fit');record['policy']='native-siril144-L-only-shift-fit-v1'
 record['qualifications']=['Native estimated translation from two same-band L proxies; no QA residual fit.','One shift is intended for all second-panel bands only after separate caller review; no SCI pixels transformed here.','Actual SEQ reference normalized before full-array transport; no assumed reference or integer rounding.']
 failure=None;result=None
 try:
  rect=_rectangle(proxy_rectangle)
  if len(proxy_paths)!=2 or Path(proxy_paths[0]).resolve()==Path(proxy_paths[1]).resolve():raise ValueError('Two distinct L proxies required')
  for i,p in enumerate(proxy_paths,1):
   ident=_track(job,record,tracked,f'proxy{i}',p);meta=_metadata(p)
   if meta['shape']!=[rect[3],rect[2]]:raise ValueError('Proxy geometry differs')
   _scan(job,p,meta['shape']);(work/f'fit_{i:05d}.fit').symlink_to(ident['resolved_path'])
  seq=work/'fit_.seq';seq.write_text("S 'fit_' 1 2 2 5 0 6 0 0 0\nL 1\nI 1 1\nI 2 1\n")
  record['input_sequence']=seq.read_text();commands=['cd '+_quote(work),'setref fit 1','setfindstar reset','register fit -2pass -transf=shift -minpairs=20 -maxstars=2000 -layer=0','close'];record['commands']=commands
  job.siril('native_shared_L_shift_fit',commands,cwd=work);record['native_runner']=_runner(work)
  parsed=parse_affine_sequence(seq.read_text(),'fit');a=lift_array_correction(parsed,rect)
  if not np.array_equal(a[:2,:2],np.eye(2)) or not np.array_equal(a[2],[0.,0.,1.]):raise ValueError('Native fit is not a pure translation')
  result=dict(array_correction=a.tolist(),proxy_rectangle=rect,native_sequence=str(seq),reference_index=parsed['reference_index']);record.update(parsed=parsed,**result)
 except BaseException as e:failure=e
 digest=_finish(job,work,record,tracked,failure,started)
 return dict(**result,receipt=str(work/'receipt.json'),receipt_sha256=digest)
