"""Metadata continuity only for native finishing with no coordinate transform.

Never recovers a missing solution or accepts geometry. Exact raw keyword capture
and same-size typed-card normalization precede the immutable output seal.
"""
import re,hashlib,warnings,os
from pathlib import Path
import numpy as np
from astropy.io import fits
from astropy.wcs import WCS,FITSFixedWarning
PAT=re.compile(r'^(?:(?:WCSAXES|WCSNAME|CTYPE[1-3]|CUNIT[1-3]|CRPIX[1-3]|CRVAL[1-3]|CDELT[1-3]|CROTA[1-3]|CD[1-3]_[1-3]|PC[1-3]_[1-3]|PV[1-3]_\d+|PS[1-3]_\d+|RADESYS|EQUINOX|LONPOLE|LATPOLE)[A-Z]?|(?:A|B|AP|BP)_ORDER|(?:A|B|AP|BP)_\d+_\d+|ROWORDER)$')
JS_LIBRARY=r'''
function afCoordinateKeyword(n){return /^(?:(?:WCSAXES|WCSNAME|CTYPE[1-3]|CUNIT[1-3]|CRPIX[1-3]|CRVAL[1-3]|CDELT[1-3]|CROTA[1-3]|CD[1-3]_[1-3]|PC[1-3]_[1-3]|PV[1-3]_\d+|PS[1-3]_\d+|RADESYS|EQUINOX|LONPOLE|LATPOLE)[A-Z]?|(?:A|B|AP|BP)_ORDER|(?:A|B|AP|BP)_\d+_\d+|ROWORDER)$/.test(n);}
function afCaptureFileKeywords(source){var f=new FileFormatInstance(new FileFormat('.fit',true,false));try{var images=f.open(source,'');if(!(images instanceof Array)||images.length!==1)throw new Error('Expected one source FITS image');return f.keywords;}finally{f.close();}}
function afOutputKeywords(windowKeywords,sourceKeywords,nonlinear){var seen={},retained=[];for(var i=0;i<sourceKeywords.length;++i){var k=sourceKeywords[i];if(afCoordinateKeyword(k.name)){if(seen[k.name])throw new Error('Duplicate source coordinate keyword: '+k.name);seen[k.name]=true;retained.push(k);}}var result=windowKeywords.filter(function(k){return !afCoordinateKeyword(k.name)&&k.name!=='CHECKSUM'&&k.name!=='DATASUM'&&!(nonlinear&&(k.name==='LINEAR'||k.name==='AF_LIN'||k.name==='AFSTATE'));}).concat(retained);if(nonlinear){result.push(new FITSKeyword('LINEAR','F','Scientific signal is nonlinear'));result.push(new FITSKeyword('AF_LIN',"'nonlinear'",'Scientific signal state'));result.push(new FITSKeyword('AFSTATE',"'nonlinear'",'Current state; upstream linear baseline retained'));}return result;}
'''
def _payload_hash(path,offset,size,cancel_event=None):
 h=hashlib.sha256()
 with Path(path).open('rb')as f:
  f.seek(offset)
  while size:
   if cancel_event is not None and cancel_event.is_set():
    try:from .resources import ResourceCancelled
    except ImportError:from resources import ResourceCancelled
    raise ResourceCancelled('Metadata payload verification cancelled')
   block=f.read(min(size,4*1024**2))
   if not block:raise ValueError('Truncated native payload')
   size-=len(block);h.update(block)
 return h.hexdigest()
def validate_metadata(source,output,*,nonlinear,cancel_event=None):
 """Normalize already-present coordinate cards in-place, without header growth.

 Source/new output must be separately sealed by caller. This function validates
 primary coordinates when valid, otherwise explicitly retains unknown status.
 It never performs science pixel correction, registration, WCS inference, or
 whole-image relocation. Only use before the new output's final receipt/hash.
 """
 source,output=Path(source),Path(output)
 if source.resolve()==output.resolve() or output.is_symlink():raise ValueError('Requires separate owned output')
 with fits.open(source,memmap=True,do_not_scale_image_data=True)as s,fits.open(output,memmap=True,do_not_scale_image_data=True)as d:
  if len(s)!=1 or len(d)!=1:raise ValueError('Requires primary-only FITS')
  a,b=s[0].header.copy(),d[0].header.copy();shape=s[0].shape
  if shape!=d[0].shape or a.get('BITPIX')!=-32 or b.get('BITPIX')!=-32:raise ValueError('Native grid/F32 type changed')
  if any(h.get('BSCALE',1)!=1 or h.get('BZERO',0)!=0 for h in [a,b]):raise ValueError('Native scaling changed')
  if nonlinear and (b.get('LINEAR')is not False or b.get('AF_LIN')!='nonlinear' or b.get('AFSTATE')!='nonlinear'):raise ValueError('Inconsistent native nonlinear metadata')
  selected=[c for c in a.cards if PAT.fullmatch(c.keyword)]
  if len({c.keyword for c in selected})!=len(selected):raise ValueError('Ambiguous duplicate source coordinates')
  output_keys=[k for k in b if PAT.fullmatch(k)]
  if set(output_keys)!={c.keyword for c in selected} or len(output_keys)!=len(set(output_keys)):raise ValueError('Native coordinate keyword set changed')
  for c in selected:
   if b[c.keyword]!=c.value:raise ValueError('Native coordinate value changed: '+c.keyword)
  offset=d[0].fileinfo()['datLoc'];size=int(np.prod(shape))*4;original_block=b.tostring(endcard=True,padding=True).encode('ascii')
  if len(original_block)!=offset:raise ValueError('Unexpected native primary header layout')
  for c in selected:b[c.keyword]=(c.value,c.comment)
  # Never reuse an upstream checksum or relocate data to add checksum cards.
  for k in ['CHECKSUM','DATASUM']:
   if k in b:del b[k]
  replacement=b.tostring(endcard=True,padding=True).encode('ascii')
  if len(replacement)>offset:raise ValueError('Metadata normalization would relocate payload')
  replacement=replacement.ljust(offset,b' ')
  source_wcs=None;state='unknown';warnings_seen=[]
  if str(a.get('CTYPE1','')).startswith('RA') and str(a.get('CTYPE2','')).startswith('DEC'):
   try:
    with warnings.catch_warnings(record=True)as caught:
     warnings.simplefilter('always',FITSFixedWarning);source_wcs=WCS(a,naxis=2)
    warnings_seen=[str(v.message)for v in caught]
    if not source_wcs.has_celestial:source_wcs=None
    else:state='preserved_primary_celestial'
   except Exception as e:warnings_seen.append(str(e));source_wcs=None
  before=_payload_hash(output,offset,size,cancel_event)
 # Same-size descriptor write, no FITS library update that might relocate data.
 stat=output.stat();fd=os.open(output,os.O_RDWR|os.O_NOFOLLOW)
 try:
  now=os.fstat(fd)
  if (now.st_dev,now.st_ino,now.st_size,now.st_mtime_ns)!=(stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns):raise ValueError('Owned output changed before header write')
  if os.pread(fd,offset,0)!=original_block:raise ValueError('Owned native header changed before normalization')
  written=os.pwrite(fd,replacement,0)
  if written!=offset:raise OSError('Incomplete metadata header write')
 finally:os.close(fd)
 with fits.open(output,memmap=True,do_not_scale_image_data=True)as f:
  if f[0].fileinfo()['datLoc']!=offset or f[0].shape!=shape or output.stat().st_size!=stat.st_size:raise ValueError('Metadata normalization moved native payload')
  for c in selected:
   if f[0].header[c.keyword]!=c.value or type(f[0].header[c.keyword])is not type(c.value):raise ValueError('Source coordinate card type not preserved')
  delta=None
  if source_wcs is not None:
   points=np.array([(x,y)for y in np.linspace(0,shape[-2]-1,5)for x in np.linspace(0,shape[-1]-1,7)])
   with warnings.catch_warnings(record=True)as caught:
    warnings.simplefilter('always',FITSFixedWarning);output_wcs=WCS(f[0].header,naxis=2)
   if caught:raise ValueError('Normalized output WCS warns: '+str(caught[0].message))
   delta=float(np.max(np.abs(output_wcs.all_pix2world(points,0)-source_wcs.all_pix2world(points,0))))
   if delta!=0:raise ValueError('Native output celestial mapping changed')
 after=_payload_hash(output,offset,size,cancel_event)
 if before!=after:raise ValueError('Metadata normalization changed native payload')
 return dict(policy='source-file-coordinate-keywords-v1',state=state,primary_WCS35_maxabs_degree=delta,source_WCS_warnings=warnings_seen,coordinate_card_count=len(selected),full_F32_components=int(np.prod(shape)),payload_sha256_before=before,payload_sha256_after=after,payload_bit_changes=0,extra_full_image_files=0,header_bytes_written=offset,signal_state='nonlinear'if nonlinear else 'source_state_preserved',scope='Coordinate continuity through unchanged-grid native finishing, not geometry acceptance or new astrometry')
