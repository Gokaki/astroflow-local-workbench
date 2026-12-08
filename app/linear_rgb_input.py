"""Source-bound available-array border crop and exact primary RGB or 2D mono representation.

The caller owns normal Job source evidence, heavy permit and publication.
No raw-exposure/kernel support or physical calibration is inferred here.
"""
from pathlib import Path
import math
import re
import numpy as np
from astropy.io import fits
from astropy.wcs import WCS
from image_representation import image_representation
from provenance import atomic_json,sha256_file,select_image_hdu,utc_now
from resources import require_disk

POLICY='linear-rgb-available-array-crop-v1'
MONO_POLICY='linear-mono-available-array-crop-v1'

def _layout(layout):
 if layout not in ('RGB','mono'):raise ValueError('Explicit RGB or mono layout required')
 return layout

QUALIFICATIONS=['Crop validity means finite pixels inside the available master exterior-padding outline; not independent raw-exposure or interpolation-kernel coverage.',
 'Integer crop and primary representation preserve retained F32 samples; no calibration, background subtraction, stretch, clipping or resampling.']


def _shape_header(source,index,*,layout='RGB'):
 _layout(layout)
 image_representation(source,index)
 with fits.open(source,memmap=False,lazy_load_hdus=True) as f:
  h=select_image_hdu(f,index);shape=list(h.shape);header=h.header.copy()
  valid_shape=(len(shape)==3 and shape[0]==3) if layout=='RGB' else len(shape)==2
  if not valid_shape or header.get('BITPIX')!=-32 or header.get('BSCALE',1)!=1 or header.get('BZERO',0)!=0 or header.get('AF_LIN') is not True:
   raise ValueError('An explicitly linear unscaled F32 '+layout+' scientific image is required')
  if layout=='mono' and any(header.get(k) for k in ('BAYERPAT','BAYPAT','CFA')):
   raise ValueError('A CFA sensor mosaic is not an extracted monochrome channel; debayer/extract first')
  return shape,header


def _owned(job,work):
 work=Path(work).resolve();root=Path(job.dir).resolve(strict=True)
 if work==root or not work.is_relative_to(root):raise ValueError('Fresh owned child work directory required')
 work.mkdir(parents=True,exist_ok=False);return work


def _primary_header(header,shape,rect,*,layout='RGB'):
 _layout(layout)
 x,y,w,h=rect;out=header.copy();removed=[]
 for key in list(out):
  if key in {'DATAMIN','DATAMAX','CHECKSUM','DATASUM'} or key.startswith(('NOISE','SNR','PSF')):
   removed.append(key);del out[key]
 if any(k.startswith(('CPDIS','DPDIS','D2IM','DET2IM')) for k in out):
  raise ValueError('Lookup-table distortion requires an explicit supported WCS representation route')
 if x or y:
  before=WCS(out,naxis=2) if out.get('CTYPE1') and out.get('CTYPE2') else None
  if before is not None:
   if 'CRPIX1' not in out or 'CRPIX2' not in out:raise ValueError('WCS crop requires explicit reference pixels')
   out['CRPIX1']-=x;out['CRPIX2']-=y
   after=WCS(out,naxis=2);pts=np.array([[0.,0.],[w-1.,0.],[0.,h-1.],[w-1.,h-1.],[(w-1)/2,(h-1)/2]])
   a=before.all_pix2world(pts+[x,y],0);b=after.all_pix2world(pts,0)
   if not np.isfinite(a).all() or not np.isfinite(b).all() or not np.allclose(a,b,rtol=0,atol=1e-10):raise ValueError('Serialized crop WCS transport changed coordinates')
 if layout=='RGB':structure=fits.Header({'SIMPLE':True,'BITPIX':-32,'NAXIS':3,'NAXIS1':w,'NAXIS2':h,'NAXIS3':3})
 else:
  out.pop('NAXIS3',None)
  structure=fits.Header({'SIMPLE':True,'BITPIX':-32,'NAXIS':2,'NAXIS1':w,'NAXIS2':h})
 structure.extend(out)
 structure.add_history('AstroFlow exact available-array crop/primary representation; no numeric mapping')
 return structure,removed


def _write_primary(job,source,index,shape,header,rect,dest,*,layout='RGB'):
 _layout(layout)
 x,y,w,h=rect;dest=Path(dest)
 if dest.exists() or not dest.parent.resolve(strict=True).is_relative_to(Path(job.dir).resolve()):raise ValueError('Fresh owned primary output required')
 out,removed=_primary_header(header,shape,rect,layout=layout)
 channels=3 if layout=='RGB' else 1
 capacity=require_disk(channels*w*h*4+128*1024**2,path=dest.parent,reserve_bytes=6*1024**3)
 with fits.open(source,memmap=False,lazy_load_hdus=True) as f:
  src=select_image_hdu(f,index);writer=fits.StreamingHDU(str(dest),out);failure=None
  try:
   for c in range(channels):
    for row in range(0,h,128):
     job.check_cancel();key=(c,slice(y+row,y+min(row+128,h)),slice(x,x+w)) if layout=='RGB' else (slice(y+row,y+min(row+128,h)),slice(x,x+w))
     a=np.asarray(src.section[key],dtype=np.float32)
     if not np.isfinite(a).all():raise ValueError('Crop contains nonfinite science')
     writer.write(a)
   if not writer.writecomplete:raise ValueError('Incomplete primary output')
  except BaseException as e:failure=e;raise
  finally:
   try:writer.close()
   except BaseException as e:
    if failure is None:raise
    failure.add_note('Primary close also failed: '+str(e))
 count=0
 with fits.open(source,memmap=False) as aa,fits.open(dest,memmap=True) as bb:
  src=select_image_hdu(aa,index)
  expected_shape=[3,h,w] if layout=='RGB' else [h,w]
  if list(bb[0].shape)!=expected_shape:raise ValueError('Serialized '+layout+' shape changed')
  for c in range(channels):
   for row in range(0,h,128):
    job.check_cancel();key=(c,slice(y+row,y+min(row+128,h)),slice(x,x+w)) if layout=='RGB' else (slice(y+row,y+min(row+128,h)),slice(x,x+w))
    out_key=(c,slice(row,min(row+128,h)),slice(None)) if layout=='RGB' else (slice(row,min(row+128,h)),slice(None))
    a=np.asarray(src.section[key],dtype=np.float32);b=np.asarray(bb[0].section[out_key],dtype=np.float32)
    if not np.array_equal(a.view(np.uint32),b.view(np.uint32)):raise ValueError('Serialized primary changed F32 bits')
    count+=a.size
 return {'path':str(dest),'sha256':sha256_file(dest),'image_hdu_index':0,'sample_count':count,'bit_mismatches':0,'removed_stale_cards':removed,'capacity':capacity}


def _prepare_linear_input(job,source,image_hdu,expected_sha256,work,*,array_rect=None,margin_px=0,minimum_retained_fraction=.5,layout='RGB'):
 _layout(layout);role='RGB' if layout=='RGB' else 'Mono'
 source=Path(source).resolve(strict=True);work=_owned(job,work)
 if type(margin_px) is not int or margin_px<0:raise ValueError('Nonnegative integer crop margin required')
 if type(minimum_retained_fraction) not in (int,float) or not math.isfinite(minimum_retained_fraction) or not 0<minimum_retained_fraction<=1:raise ValueError('Retained fraction must be in (0,1]')
 record={'policy':POLICY if layout=='RGB' else MONO_POLICY,'status':'failed','started':utc_now(),'source':str(source),'source_sha256':expected_sha256,'source_image_hdu':image_hdu,'qualifications':QUALIFICATIONS,'requested_array_rect':array_rect,'margin_px':margin_px,'minimum_retained_fraction':minimum_retained_fraction};failure=None;result=None
 try:
  if sha256_file(source)!=expected_sha256:raise ValueError('Crop source content changed')
  shape,header=_shape_header(source,image_hdu,layout=layout);record['source_header_cards']=[list(c) for c in header.cards]
  from engine import common_crop
  bottom=common_crop([source],margin_px,minimum_retained_fraction=minimum_retained_fraction,image_hdus=[image_hdu],array_rect=array_rect,check_cancel=job.check_cancel)
  x,b,w,h=bottom;rect=[x,shape[-2]-b-h,w,h];identity=rect==[0,0,shape[-1],shape[-2]]
  if identity:
   dest=work/('cropped_linear_'+role+('.fit.fz' if image_hdu==1 else '.fit'))
   from owned_identity_copy import copy_owned_identity
   copied=copy_owned_identity(job,source,dest,expected_sha256)
   output=dict(copied,image_hdu_index=image_hdu,representation_reused=False,identity_file_copy=True)
  else:output=_write_primary(job,source,image_hdu,shape,header,rect,work/('cropped_linear_'+role+'.fit'),layout=layout)
  record.update(source_shape=shape,array_crop=rect,native_crop=bottom,available_array_crop_verified=True,black_border_crop_verified=True,support_scope='available_master_array_finite_exterior_outline_not_raw_kernel',outputs={role:output},status='completed_with_qualifications')
  result=dict(output,crop=rect,qualifications=list(QUALIFICATIONS),crop_receipt=str(work/'own-crop-receipt.json'))
 except BaseException as e:failure=e;record.update(error=str(e),error_type=type(e).__name__)
 finally:
  try:
   if sha256_file(source)!=expected_sha256:raise ValueError('Crop source changed during processing')
   record['source_unchanged']=True
   if failure is None:job.check_cancel()
  except BaseException as e:
   record['after_error']=str(e)
   if failure is None:failure=e
  record.update(finished=utc_now(),ok=failure is None)
  if failure is not None:record['status']='failed'
  try:atomic_json(work/'own-crop-receipt.json',record,immutable=True)
  except BaseException as e:
   if failure is None:failure=e
   else:failure.add_note('Crop receipt retention also failed: '+str(e))
 if failure:raise failure
 result['crop_receipt_sha256']=sha256_file(work/'own-crop-receipt.json');return result


def _ensure_primary(job,source,image_hdu,expected_sha256,destination,*,lineage,layout='RGB'):
 _layout(layout)
 source=Path(source).resolve(strict=True);dest=Path(destination);receipt=dest.with_suffix('.bridge.json');failure=None;record={'policy':'source-bound-primary-rgb-f32-v1' if layout=='RGB' else 'source-bound-primary-mono-f32-v1','source':str(source),'source_sha256':expected_sha256,'source_image_hdu':image_hdu,'lineage':lineage,'ok':False};result=None
 if not dest.parent.resolve(strict=True).is_relative_to(Path(job.dir).resolve(strict=True)) or receipt.exists():raise ValueError('Fresh owned primary receipt required')
 if type(lineage) is not dict or not lineage:raise ValueError('Server-owned sealed lineage is required')
 seals={str(Path(p).resolve(strict=True)):d for p,d in lineage.items()}
 if any(type(d) is not str or re.fullmatch('[0-9a-f]{64}',d) is None for d in seals.values()):raise ValueError('Complete lineage seals required')
 try:
  if sha256_file(source)!=expected_sha256 or any(sha256_file(Path(p))!=d for p,d in seals.items()):raise ValueError('Primary bridge source/lineage changed')
  shape,header=_shape_header(source,image_hdu,layout=layout)
  result={'path':str(source),'sha256':expected_sha256,'image_hdu_index':0,'representation_reused':True} if image_hdu==0 and source.is_relative_to(Path(job.dir).resolve(strict=True)) else _write_primary(job,source,image_hdu,shape,header,[0,0,shape[-1],shape[-2]],dest,layout=layout)
  record.update(result=result,ok=True)
 except BaseException as e:failure=e;record.update(error=str(e),error_type=type(e).__name__)
 finally:
  try:
   if sha256_file(source)!=expected_sha256 or any(sha256_file(Path(p))!=d for p,d in seals.items()):raise ValueError('Primary bridge source/lineage changed after processing')
   record['sources_unchanged']=True
   if failure is None:job.check_cancel()
  except BaseException as e:
   record['after_error']=str(e)
   if failure is None:failure=e
  record.update(finished=utc_now(),ok=failure is None)
  try:atomic_json(receipt,record,immutable=True)
  except BaseException as e:
   if failure is None:failure=e
   else:failure.add_note('Primary bridge receipt retention failed: '+str(e))
 if failure:raise failure
 return dict(result,receipt=str(receipt))


def prepare_linear_rgb_input(job,source,image_hdu,expected_sha256,work,*,array_rect=None,margin_px=0,minimum_retained_fraction=.5):
 return _prepare_linear_input(job,source,image_hdu,expected_sha256,work,array_rect=array_rect,margin_px=margin_px,minimum_retained_fraction=minimum_retained_fraction)

def prepare_linear_mono_input(job,source,image_hdu,expected_sha256,work,*,array_rect=None,margin_px=0,minimum_retained_fraction=.5):
 return _prepare_linear_input(job,source,image_hdu,expected_sha256,work,array_rect=array_rect,margin_px=margin_px,minimum_retained_fraction=minimum_retained_fraction,layout='mono')

def ensure_primary_rgb(job,source,image_hdu,expected_sha256,destination,*,lineage):
 return _ensure_primary(job,source,image_hdu,expected_sha256,destination,lineage=lineage)

def ensure_primary_mono(job,source,image_hdu,expected_sha256,destination,*,lineage):
 return _ensure_primary(job,source,image_hdu,expected_sha256,destination,lineage=lineage,layout='mono')
