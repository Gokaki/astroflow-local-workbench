"""Bounded classic-TIFF inspection and exact RGB16 code-representation import.

This is a rendered encoding family, never evidence of scientific linearity.
Only uncompressed chunky unsigned RGB16 strips with an explicitly recognized
embedded sRGB declaration are supported. No image-decoder/CMS/8-bit path is used.
"""
from __future__ import annotations
from workbench_config import configured_path
from pathlib import Path
import hashlib
import json
import math
import os
import struct
import numpy as np
from astropy.io import fits
try:
    from .resources import heavy_stage, require_disk, ResourceCancelled
    from .provenance import sha256_file, atomic_json, utc_now
except ImportError:
    from resources import heavy_stage, require_disk, ResourceCancelled
    from provenance import sha256_file, atomic_json, utc_now

POLICY = 'rendered-rgb16-code-import-v1'
ARCHIVE = configured_path('ARCHIVE', 'inputs').resolve()
CODE_SCALE = dict(source_bits=16, divisor=65535, representation='float32_normalized_code')
STATE = dict(processing_stage='rendered', signal_linearity='unknown', channel_layout='RGB')
QUALIFICATIONS = [
    'Existing rendered RGB; original calibration and tone history are unverified.',
    'Embedded sRGB is a color-encoding declaration, not verified scientific linearity or physical color calibration.',
    'HDR redistributes recorded contrast and cannot recover clipped detail.',
    'FITS stores normalized encoded RGB values; the bound ICC/XMP sidecars retain their separate color-management context.',
]
# Exact bytes were independently retained as metadata before this implementation.
# Matching this known standard-profile declaration does not authenticate its use.
SUPPORTED_SRGB_PROFILES = {
    '104a72371f25aa04193ea78c15de20b98571e433b23935c49e610272485eba00':
        'sRGB IEC61966-2.1',
}
_MAX_METADATA = 16 * 1024 * 1024
_MAX_PAYLOAD = 4 * 1024 * 1024
_TYPE_BYTES = {1:1,2:1,3:2,4:4,5:8,6:1,7:1,8:2,9:4,10:8,11:4,12:8,13:4}


class RenderedInputError(ValueError):
    pass


def _identity(path):
    s=Path(path).stat()
    return dict(device=s.st_dev,inode=s.st_ino,bytes=s.st_size,mtime_ns=s.st_mtime_ns,ctime_ns=s.st_ctime_ns)


def _same_file(a,b):
    # macOS metadata agents can change ctime without changing content. Exact
    # fresh header and full before/after SHA bind bytes independently below.
    return all(a.get(k)==b.get(k) for k in ('device','inode','bytes','mtime_ns'))


def _icc_profile(payload):
    sha=hashlib.sha256(payload).hexdigest()
    out=dict(sha256=sha,bytes=len(payload),description=None,declared_encoding=None,supported=False,
             validation_scope='Exact supported embedded-profile bytes and ICC header declaration; no CMS transform or calibration proof')
    if len(payload)<132 or struct.unpack('>I',payload[:4])[0]!=len(payload):
        return out
    if payload[36:40]!=b'acsp' or payload[16:20]!=b'RGB ' or payload[20:24]!=b'XYZ ':
        return out
    n=struct.unpack('>I',payload[128:132])[0]
    if n>4096 or 132+12*n>len(payload):return out
    for i in range(n):
        signature,offset,length=struct.unpack('>4sII',payload[132+12*i:144+12*i])
        if offset+length>len(payload):return out
        if signature==b'desc':
            data=payload[offset:offset+length]
            if len(data)>=12 and data[:4]==b'desc':
                count=struct.unpack('>I',data[8:12])[0]
                if count and 12+count<=len(data):out['description']=data[12:12+count].rstrip(b'\0').decode('ascii',errors='replace')
    if sha in SUPPORTED_SRGB_PROFILES and out['description']==SUPPORTED_SRGB_PROFILES[sha]:
        out.update(supported=True,declared_encoding='sRGB')
    return out


class _TIFF:
    def __init__(self,path):
        self.path=Path(path);self.size=self.path.stat().st_size
        self.stream=self.path.open('rb');self.ranges={};self.total=0;self.endian='<';self.tags={};self.aux=[]
    def close(self):self.stream.close()
    def read(self,offset,length):
        if type(offset) is not int or type(length) is not int or offset<0 or length<0 or offset+length>self.size:
            raise RenderedInputError('TIFF metadata offset/length is outside the source')
        if length>_MAX_PAYLOAD:raise RenderedInputError('TIFF metadata payload exceeds the bounded reader limit')
        key=(offset,length)
        if key not in self.ranges:
            if self.total+length>_MAX_METADATA:raise RenderedInputError('TIFF metadata exceeds the bounded reader budget')
            self.stream.seek(offset);data=self.stream.read(length)
            if len(data)!=length:raise RenderedInputError('TIFF metadata is truncated')
            self.ranges[key]=data;self.total+=length
        return self.ranges[key]
    def values(self,typ,count,payload):
        if typ in (3,4,8,9,13):
            code={3:'H',4:'I',8:'h',9:'i',13:'I'}[typ]
            return list(struct.unpack(self.endian+str(count)+code,payload))
        if typ in (1,6):return list(payload)
        return payload
    def ifd(self,offset,*,image):
        if offset<8:raise RenderedInputError('Invalid TIFF IFD offset')
        n=struct.unpack(self.endian+'H',self.read(offset,2))[0]
        if n>4096:raise RenderedInputError('Too many TIFF metadata entries')
        data=self.read(offset+2,12*n+4);tags={}
        for i in range(n):
            entry=data[i*12:i*12+12]
            tag,typ,count=struct.unpack(self.endian+'HHI',entry[:8])
            if tag in tags:raise RenderedInputError('Duplicate TIFF tag '+str(tag))
            if typ not in _TYPE_BYTES:raise RenderedInputError('Unsupported TIFF field type '+str(typ))
            length=_TYPE_BYTES[typ]*count
            if not count or length>_MAX_PAYLOAD:raise RenderedInputError('Invalid/oversized TIFF tag '+str(tag))
            payload=entry[8:8+length] if length<=4 else self.read(struct.unpack(self.endian+'I',entry[8:12])[0],length)
            tags[tag]=dict(type=typ,count=count,value=self.values(typ,count,payload),payload=payload)
        nxt=struct.unpack(self.endian+'I',data[12*n:12*n+4])[0]
        if not image and any(t in tags for t in (256,257,273,279,322,323,324,325,330)):
            raise RenderedInputError('Extra image data in a metadata IFD is unsupported')
        return tags,nxt
    def parse(self):
        head=self.read(0,8)
        if head[:2] not in (b'II',b'MM'):raise RenderedInputError('TIFF byte-order marker is invalid')
        self.endian='<' if head[:2]==b'II' else '>'
        magic,offset=struct.unpack(self.endian+'HI',head[2:])
        if magic!=42:raise RenderedInputError('Only classic TIFF version42 is supported; BigTIFF is not supported')
        self.tags,nxt=self.ifd(offset,image=True)
        if nxt:raise RenderedInputError('Multiple image IFDs/pages are unsupported')
        # EXIF/GPS/interoperability IFDs may hold metadata, never another image.
        visited={offset};queue=[]
        for tag in (34665,34853):
            if tag in self.tags:queue+=self.integer_values(self.tags[tag],tag)
        while queue:
            pos=queue.pop(0)
            if not pos:continue
            if pos in visited or len(visited)>=8:raise RenderedInputError('Cyclic/excess TIFF metadata IFDs')
            visited.add(pos);tags,following=self.ifd(pos,image=False)
            self.aux.append(pos)
            if following:raise RenderedInputError('Extra chained metadata/image IFD is unsupported')
            if 40965 in tags:queue+=self.integer_values(tags[40965],40965)
        return self.tags
    @staticmethod
    def integer_values(entry,tag):
        if entry['type'] not in (3,4,13) or not isinstance(entry['value'],list):
            raise RenderedInputError('TIFF tag '+str(tag)+' must be unsigned integer data')
        return entry['value']
    def ints(self,tag,default=None):
        if tag not in self.tags:return default
        return self.integer_values(self.tags[tag],tag)
    def scalar(self,tag,default=None):
        v=self.ints(tag,None)
        if v is None:return default
        if len(v)!=1:raise RenderedInputError('TIFF tag '+str(tag)+' must be scalar')
        return v[0]
    def header_identity(self):
        digest=hashlib.sha256()
        for (offset,length),data in sorted(self.ranges.items()):
            digest.update(struct.pack('>QQ',offset,length));digest.update(data)
        return dict(algorithm='sha256',sha256=digest.hexdigest(),bytes_read=self.total,
                    scope='Bounded TIFF structure and all referenced supported metadata; excludes pixel strips')


def _inspect(path,*,payloads=False):
    path=Path(path).resolve(strict=True);before=_identity(path)
    result=dict(path=str(path),supported=False,reasons=[],processing_family='rendered_rgb',state=dict(STATE),
                shape=None,dtype=None,byte_order=None,compression=None,orientation=None,
                planar_configuration=None,main_image_count=None,extra_image_ifds=None,
                profile=None,xmp=None,header_identity=None,file_identity=before,
                code_scale=dict(CODE_SCALE),qualifications=list(QUALIFICATIONS),inspection_policy=POLICY)
    reader=_TIFF(path)
    try:
        tags=reader.parse();w=reader.scalar(256);h=reader.scalar(257)
        if not w or not h or w>100000 or h>100000 or w*h*3>2**31:
            raise RenderedInputError('TIFF image dimensions are missing or exceed the supported budget')
        result.update(shape=[h,w,reader.scalar(277,1)],byte_order='little' if reader.endian=='<' else 'big',
                      compression=reader.scalar(259,1),orientation=reader.scalar(274,1),
                      planar_configuration=reader.scalar(284,1),main_image_count=1,extra_image_ifds=False,
                      metadata_ifd_count=len(reader.aux))
        reasons=result['reasons'];bits=reader.ints(258,[1]);sample=reader.ints(339,[1])
        if bits!=[16,16,16]:reasons.append('Exactly three 16-bit channels are required')
        else:result['dtype']='uint16' if all(x==1 for x in sample) else 'unsupported sample format'
        if result['shape'][2]!=3 or reader.scalar(262)!=2:reasons.append('Photometric RGB with exactly three samples is required')
        if sample not in ([1],[1,1,1]):reasons.append('Unsigned integer samples are required')
        if result['compression']!=1:reasons.append('Only uncompressed TIFF is supported')
        if result['orientation']!=1:reasons.append('Only TIFF Orientation1 top-left is supported; no implicit rotation')
        if result['planar_configuration']!=1:reasons.append('Only chunky/interleaved TIFF RGB is supported')
        if reader.scalar(266,1)!=1:reasons.append('Only TIFF FillOrder1 is supported')
        if reader.scalar(317,1)!=1:reasons.append('TIFF predictor encoding is unsupported')
        if reader.scalar(254,0)!=0 or reader.scalar(255,1)!=1:reasons.append('Reduced/mask/page image subfile types are unsupported')
        if reader.scalar(32997,1)!=1:reasons.append('Volumetric TIFF images are unsupported')
        if any(t in tags for t in (322,323,324,325)):reasons.append('Tiled TIFF is unsupported')
        if 338 in tags:reasons.append('Extra/alpha samples are unsupported')
        if 330 in tags:reasons.append('Image SubIFDs are unsupported')
        if 37724 in tags:reasons.append('Photoshop image-layer data are unsupported')
        profile_bytes=tags.get(34675,{}).get('payload')
        if profile_bytes:
            result['profile']=_icc_profile(profile_bytes)
        if not result['profile'] or not result['profile']['supported']:
            reasons.append('An exact supported embedded sRGB profile declaration is required')
        xmp=tags.get(700,{}).get('payload')
        if xmp is not None:result['xmp']=dict(bytes=len(xmp),sha256=hashlib.sha256(xmp).hexdigest())
        rows=reader.scalar(278,h);offsets=reader.ints(273,[]);counts=reader.ints(279,[])
        if not rows or rows>2**32-1:raise RenderedInputError('Invalid TIFF RowsPerStrip')
        expected=(h+rows-1)//rows
        if expected>100000:raise RenderedInputError('TIFF strip count exceeds the supported metadata budget')
        if len(offsets)!=expected or len(counts)!=expected:reasons.append('Strip count does not match RowsPerStrip/image height')
        elif result['compression']==1 and result['shape'][2]==3 and bits==[16,16,16]:
            intervals=[]
            for i,(offset,count) in enumerate(zip(offsets,counts)):
                needed=min(rows,h-i*rows)*w*6
                if count!=needed or offset<8 or offset+count>reader.size:
                    reasons.append('Strip byte counts/ranges do not exactly represent the RGB16 rows');break
                intervals.append((offset,offset+count))
            if len(intervals)==expected:
                ordered=sorted(intervals)
                if any(a[1]>b[0] for a,b in zip(ordered,ordered[1:])):reasons.append('Overlapping pixel strips are unsupported')
                # Pixel bytes cannot be simultaneously interpreted as structural metadata.
                metadata_ranges=sorted((o,o+n) for o,n in reader.ranges if n)
                mi=0
                for a,b in ordered:
                    while mi<len(metadata_ranges) and metadata_ranges[mi][1]<=a:mi+=1
                    if mi<len(metadata_ranges) and metadata_ranges[mi][0]<b:
                        reasons.append('TIFF pixel strips overlap structural metadata');break
        result['header_identity']=reader.header_identity()
        result['supported']=not reasons
        if payloads:result['_payloads']=dict(profile=profile_bytes,xmp=xmp,offsets=offsets,counts=counts,rows_per_strip=rows)
    except (RenderedInputError,struct.error,OverflowError) as exc:
        result['reasons'].append(str(exc));result['header_identity']=reader.header_identity()
    finally:reader.close()
    if not _same_file(_identity(path),before):raise RenderedInputError('Source changed during bounded TIFF inspection')
    return result


def inspect_rendered_tiff(path):
    """Fresh bounded structure only. No pixel reading, caching, decoding or CMS."""
    return _inspect(path)


def _cancel(job):
    if job is not None and hasattr(job,'check_cancel'):job.check_cancel()


def _fresh_work(work):
    work=Path(work).resolve()
    if work==ARCHIVE or ARCHIVE in work.parents:raise RenderedInputError('Derived work cannot be stored in the original archive')
    if work.exists():raise FileExistsError('A new exclusive rendered-import work directory is required')
    work.mkdir(parents=True)
    return work


def import_rendered_tiff(job,source_path,work_dir,*,expected_metadata,expected_source_sha256):
    """Row-stream exact uint16/65535 representation, full code-roundtrip proof."""
    source=Path(source_path).resolve(strict=True)
    if not isinstance(expected_metadata,dict) or not expected_metadata.get('supported'):
        raise RenderedInputError('A supported bounded inspection is required before import')
    if not isinstance(expected_source_sha256,str) or len(expected_source_sha256)!=64:
        raise RenderedInputError('The audited original source SHA256 is required')
    work=_fresh_work(work_dir)
    receipt=dict(policy=POLICY,status='running',start=utc_now(),source=str(source),
                 processing_family='rendered_rgb',state=dict(STATE),code_scale=dict(CODE_SCALE),
                 qualifications=list(QUALIFICATIONS),transforms='Representation only: F32(n/65535); no gamma/CMS/stretch/orientation/channel change')
    try:
        with heavy_stage(cancel_event=getattr(job,'cancel_event',None),on_wait=getattr(job,'waiting_resources',None),label='Rendered RGB16 exact code import'):
            _cancel(job);metadata=_inspect(source,payloads=True)
            public={k:v for k,v in metadata.items() if k!='_payloads'}
            if not metadata['supported']:raise RenderedInputError('; '.join(metadata['reasons']))
            for key in ('path','header_identity','shape','dtype','profile','xmp','code_scale'):
                if public.get(key)!=expected_metadata.get(key):raise RenderedInputError('TIFF inspection identity changed before import: '+key)
            if not _same_file(public['file_identity'],expected_metadata.get('file_identity',{})):
                raise RenderedInputError('TIFF source file identity changed before import')
            before=_identity(source);source_sha=sha256_file(source)
            if source_sha!=expected_source_sha256:raise RenderedInputError('TIFF source differs from its audited SHA256')
            h,w,_=metadata['shape'];total=h*w*3;require_disk(total*4+16*1024*1024,path=work)
            raw=metadata['_payloads'];profile_path=work/'embedded.icc'
            with profile_path.open('xb') as stream:stream.write(raw['profile'])
            profile=dict(metadata['profile'],path=str(profile_path))
            xmp=None
            if raw['xmp'] is not None:
                xp=work/'embedded.xmp'
                with xp.open('xb') as stream:stream.write(raw['xmp'])
                xmp=dict(metadata['xmp'],path=str(xp))
            baseline=work/'rendered_rgb_baseline.fit'
            header=fits.Header();header['SIMPLE']=True;header['BITPIX']=-32;header['NAXIS']=3
            header['NAXIS1']=w;header['NAXIS2']=h;header['NAXIS3']=3;header['EXTEND']=True
            header['ROWORDER']='TOP-DOWN';header['AF_FAM']='rendered_rgb';header['AF_LIN']='unknown'
            header['HISTORY']='AstroFlow exact encoded RGB16 representation: float32(code/65535), no CMS or stretch'
            encoded=header.tostring().encode('ascii');data_bytes=total*4
            with baseline.open('xb') as stream:
                stream.write(encoded);stream.truncate(len(encoded)+((data_bytes+2879)//2880)*2880)
            target=np.memmap(baseline,mode='r+',dtype='>f4',offset=len(encoded),shape=(3,h,w))
            minimum=1.;maximum=0.;zero=ones=seen=0
            rows_at_once=max(1,min(128,(16*1024*1024)//max(1,w*3*24)))
            dtype=np.dtype('<u2' if metadata['byte_order']=='little' else '>u2')
            with source.open('rb') as stream:
                for si,offset in enumerate(raw['offsets']):
                    start=si*raw['rows_per_strip'];strip_h=min(raw['rows_per_strip'],h-start)
                    for row in range(0,strip_h,rows_at_once):
                        _cancel(job);nr=min(rows_at_once,strip_h-row)
                        stream.seek(offset+row*w*6);payload=stream.read(nr*w*6)
                        if len(payload)!=nr*w*6:raise RenderedInputError('TIFF pixel strip was truncated')
                        codes=np.frombuffer(payload,dtype=dtype).reshape(nr,w,3)
                        block=(codes.astype(np.float64)/65535.).astype(np.float32)
                        recovered=np.rint(block.astype(np.float64)*65535.).astype(np.uint16)
                        if not np.array_equal(recovered,codes):raise RenderedInputError('Full RGB16 code roundtrip failed')
                        if not np.isfinite(block).all():raise RenderedInputError('Imported codes contain nonfinite samples')
                        target[:,start+row:start+row+nr,:]=block.transpose(2,0,1)
                        written=np.asarray(target[:,start+row:start+row+nr,:]).transpose(1,2,0)
                        if not np.array_equal(written,block) or not np.array_equal(np.rint(written.astype(np.float64)*65535.).astype(np.uint16),codes):
                            raise RenderedInputError('Written FITS samples failed full code recovery')
                        seen+=block.size;minimum=min(minimum,float(block.min()));maximum=max(maximum,float(block.max()))
                        zero+=int(np.count_nonzero(codes==0));ones+=int(np.count_nonzero(codes==65535))
            target.flush();del target
            if seen!=total:raise RenderedInputError('Imported sample count does not match source geometry')
            baseline_sha=sha256_file(baseline)
            if sha256_file(source)!=source_sha or not _same_file(_identity(source),before):
                raise RenderedInputError('Original TIFF changed during import')
            after_metadata=inspect_rendered_tiff(source)
            if after_metadata['header_identity']!=metadata['header_identity']:
                raise RenderedInputError('Original TIFF metadata changed during import')
            receipt.update(status='validated',end=utc_now(),source_sha256=source_sha,source_identity=before,
                           source_metadata=public,source_preserved=True,baseline_path=str(baseline),baseline_sha256=baseline_sha,
                           profile=profile,xmp=xmp,source_shape=metadata['shape'],declared_encoding='sRGB',
                           scientific_signal_linearity='unknown',pixel_validation=dict(scope='Every source sample',
                           sample_count=seen,reconstructed_code_mismatches=0,minimum=minimum,maximum=maximum,
                           zero_count=zero,maximum_code_count=ones,finite=True,bitpix=-32,shape=[3,h,w],
                           array_row_mapping='TIFF top-left row0 maps to FITS array row0; native orientation validation pending'))
            rp=work/'import-receipt.json';atomic_json(rp,receipt,immutable=True)
            return dict(baseline_path=str(baseline),baseline_sha256=baseline_sha,receipt_path=str(rp),receipt_sha256=sha256_file(rp),
                        profile=profile,xmp=xmp,processing_family='rendered_rgb',state=dict(STATE),
                        qualifications=list(QUALIFICATIONS),source_shape=metadata['shape'],code_scale=dict(CODE_SCALE),
                        declared_encoding='sRGB',scientific_signal_linearity='unknown')
    except BaseException as exc:
        receipt.update(status='failed',end=utc_now(),error=str(exc),exception_type=type(exc).__name__)
        atomic_json(work/'import-failure.json',receipt,immutable=True)
        raise


def validate_import_receipt(baseline_path,receipt_path,receipt_sha256):
    """Verify a caller-bound import seal; caller owns canonical run authority.

    Full source/baseline/sidecar hashes are reread under the caller's heavy permit.
    This is not an API allowing arbitrary JSON to establish scientific state.
    """
    rp=Path(receipt_path).resolve(strict=True);baseline=Path(baseline_path).resolve(strict=True)
    if rp.stat().st_size>2*1024*1024:raise RenderedInputError('Rendered import receipt exceeds bounded JSON size')
    if sha256_file(rp)!=receipt_sha256:raise RenderedInputError('Rendered import receipt seal changed')
    r=json.loads(rp.read_text())
    if (r.get('policy')!=POLICY or r.get('status')!='validated' or r.get('processing_family')!='rendered_rgb'
            or r.get('state')!=STATE or r.get('code_scale')!=CODE_SCALE or r.get('qualifications')!=QUALIFICATIONS
            or r.get('scientific_signal_linearity')!='unknown' or r.get('declared_encoding')!='sRGB'
            or Path(r.get('baseline_path','')).resolve()!=baseline):
        raise RenderedInputError('Rendered import receipt has incompatible family/state/identity')
    source=Path(r['source']).resolve(strict=True)
    metadata=inspect_rendered_tiff(source)
    if not metadata['supported'] or metadata['header_identity']!=r['source_metadata']['header_identity']:
        raise RenderedInputError('Rendered source metadata changed after import')
    for path,expected in [(source,r['source_sha256']),(baseline,r['baseline_sha256']),
                          (Path(r['profile']['path']),r['profile']['sha256'])]+([] if not r.get('xmp') else [(Path(r['xmp']['path']),r['xmp']['sha256'])]):
        if sha256_file(path)!=expected:raise RenderedInputError('Rendered import artifact/source content changed: '+str(path))
    if r['profile']['sha256'] not in SUPPORTED_SRGB_PROFILES:raise RenderedInputError('Rendered profile is unsupported')
    return r


def _endpoint_fits_header(path):
    """Bounded fresh primary header, including actual padding in its identity."""
    chunks=[];header_bytes=0
    with Path(path).open('rb') as stream:
        while header_bytes+2880<=4*1024*1024:
            block=stream.read(2880)
            if len(block)!=2880:raise RenderedInputError('Rendered comparison FITS header is truncated')
            chunks.append(block);header_bytes+=len(block)
            if any(block[i:i+8]==b'END     ' for i in range(0,2880,80)):
                raw=b''.join(chunks)
                try:header=fits.Header.fromstring(raw.decode('ascii'),sep='')
                except (UnicodeError,ValueError) as exc:raise RenderedInputError('Rendered comparison FITS header is invalid') from exc
                if header.get('SIMPLE') is not True or header.get('NAXIS')!=3 or header.get('NAXIS3')!=3 or header.get('BITPIX')!=-32:
                    raise RenderedInputError('Rendered comparison requires a primary RGB32 floating FITS image')
                for key,default in [('BSCALE',1),('BZERO',0)]:
                    value=header.get(key,default)
                    if type(value) not in (int,float) or not math.isfinite(value) or value!=default:
                        raise RenderedInputError('Rendered comparison requires unscaled FITS samples')
                width,height=header.get('NAXIS1'),header.get('NAXIS2')
                if any(type(n) is not int or n<=0 for n in (width,height)):
                    raise RenderedInputError('Rendered comparison has invalid spatial dimensions')
                # A row and its temporary masks must fit the documented bound.
                if width*32>16*1024*1024:raise RenderedInputError('Rendered comparison row exceeds the bounded workspace')
                return header,dict(algorithm='sha256',sha256=hashlib.sha256(raw).hexdigest(),bytes_read=len(raw),scope='Fresh primary FITS header blocks including padding; excludes pixels')
    raise RenderedInputError('Rendered comparison FITS header exceeds4MiB')


def compare_rendered_endpoints(baseline_path,output_path,*,cancel_event=None):
    """Full exact endpoint transitions in bounded, read-only row streams.

    Caller MUST hold resources.heavy_stage for real images and bind full source/
    product SHA separately. This helper starts no native process, writes nothing,
    applies no tolerance/normalization, and does not authenticate processing
    family from arbitrary files. Equal paths, symlinks or hardlink aliases are
    valid read-only identity comparisons, not evidence of a native HDR effect.
    Nonfinite inputs fail with a full-count report attached as exception.report.
    Stat + fresh bounded headers are checked before/after; whole-file content
    hashes are deliberately the caller's audit rather than another full pass.
    """
    paths=[Path(baseline_path).resolve(strict=True),Path(output_path).resolve(strict=True)]
    identities=[_identity(p) for p in paths]
    checked=[_endpoint_fits_header(p) for p in paths]
    headers=[c[0] for c in checked];header_ids=[c[1] for c in checked]
    shapes=[[3,h['NAXIS2'],h['NAXIS1']] for h in headers]
    if shapes[0]!=shapes[1]:raise RenderedInputError('Rendered comparison baseline/output RGB geometry differs')
    shape=shapes[0];_,height,width=shape;n=height*width
    rows=max(1,min(128,(16*1024*1024)//(width*32)))
    report=dict(policy='rendered-endpoint-full-stream-v1',processing_family='rendered_rgb',
                scientific_signal_linearity='unknown',shape=shape,sample_count=3*n,pixels_per_channel=n,
                channels={},totals={'before':{'zero_count':0,'one_count':0},'after':{'zero_count':0,'one_count':0},
                                    'new_zero_count':0,'new_one_count':0},warnings=[],
                validation_scope='Full primary RGB32 samples; exact0/1 equality, no epsilon or pixel changes',
                rows_per_block=rows,workspace_policy='At most128rows and16MiB conservative row workspace; no full-image float64 arrays',
                identity_scope='Stable stat and fresh bounded header before/after; caller binds full content hashes',
                source_read_only_verified=False,identities={})
    def cancelled():
        if cancel_event is not None and cancel_event.is_set():raise ResourceCancelled('Rendered endpoint comparison cancelled')
    cancelled()
    with fits.open(paths[0],mode='readonly',memmap=False,lazy_load_hdus=True,do_not_scale_image_data=True,uint=False) as aa, \
            fits.open(paths[1],mode='readonly',memmap=False,lazy_load_hdus=True,do_not_scale_image_data=True,uint=False) as bb:
        for c,label in enumerate('RGB'):
            metrics=[dict(zero_count=0,one_count=0,minimum=float('inf'),maximum=-float('inf'),mean=None,
                          nonfinite_count=0,below_zero_count=0,above_one_count=0) for _ in range(2)]
            sums=[0.,0.];corrections=[0.,0.];new_zero=new_one=0
            for y in range(0,height,rows):
                cancelled()
                blocks=[np.asarray(h[0].section[c,y:min(y+rows,height),:]) for h in (aa,bb)]
                finite=[np.isfinite(v) for v in blocks]
                for index,(block,valid) in enumerate(zip(blocks,finite)):
                    m=metrics[index];m['nonfinite_count']+=int(block.size-np.count_nonzero(valid))
                    m['zero_count']+=int(np.count_nonzero(block==0));m['one_count']+=int(np.count_nonzero(block==1))
                    m['below_zero_count']+=int(np.count_nonzero((block<0)&valid));m['above_one_count']+=int(np.count_nonzero((block>1)&valid))
                    m['minimum']=min(m['minimum'],float(np.min(block,where=valid,initial=np.inf)))
                    m['maximum']=max(m['maximum'],float(np.max(block,where=valid,initial=-np.inf)))
                    # Compensated F64 sum of bounded F32 row reductions.
                    delta=float(np.sum(block,where=valid,dtype=np.float64,initial=0))-corrections[index]
                    total=sums[index]+delta;corrections[index]=(total-sums[index])-delta;sums[index]=total
                pair=finite[0]&finite[1]
                new_zero+=int(np.count_nonzero(pair&(blocks[0]!=0)&(blocks[1]==0)))
                new_one+=int(np.count_nonzero(pair&(blocks[0]!=1)&(blocks[1]==1)))
            for index,m in enumerate(metrics):
                finite_n=n-m['nonfinite_count']
                m['mean']=sums[index]/finite_n if finite_n else None
                if not finite_n:m['minimum']=m['maximum']=None
                m['in_supported_range']=(not m['nonfinite_count'] and not m['below_zero_count'] and not m['above_one_count'])
            row=dict(sample_count=n,before=metrics[0],after=metrics[1],new_zero_count=new_zero,new_one_count=new_one,
                     zero_count_delta=metrics[1]['zero_count']-metrics[0]['zero_count'],one_count_delta=metrics[1]['one_count']-metrics[0]['one_count'])
            report['channels'][label]=row
            for side,m in zip(('before','after'),metrics):
                for k in ('zero_count','one_count'):report['totals'][side][k]+=m[k]
            report['totals']['new_zero_count']+=new_zero;report['totals']['new_one_count']+=new_one
            if new_zero:report['warnings'].append(f'{label}: new exact zero values at {new_zero} locations; total zeros {metrics[0]["zero_count"]} to {metrics[1]["zero_count"]}. This measurement does not establish the clipping or gamut cause.')
            if new_one:report['warnings'].append(f'{label}: new exact one values at {new_one} locations; total ones {metrics[0]["one_count"]} to {metrics[1]["one_count"]}. This measurement does not establish the clipping or gamut cause.')
            if any(m['below_zero_count'] or m['above_one_count'] for m in metrics):
                report['warnings'].append(label+': values outside encoded [0,1] were measured; no clipping or rescaling was applied. Existing native/publication range guards remain mandatory.')
    cancelled()
    for name,path,identity,header_id in zip(('baseline','output'),paths,identities,header_ids):
        after_identity=_identity(path);after_header=_endpoint_fits_header(path)[1]
        if not _same_file(identity,after_identity) or header_id!=after_header:
            raise RenderedInputError('Rendered comparison source/header changed while reading: '+str(path))
        report['identities'][name]=dict(path=str(path),before=identity,after=after_identity,header_before=header_id,header_after=after_header)
    report['source_read_only_verified']=True
    nonfinite=sum(m[side]['nonfinite_count'] for m in report['channels'].values() for side in ('before','after'))
    if nonfinite:
        exc=RenderedInputError('Rendered comparison contains '+str(nonfinite)+' nonfinite samples; full-count report retained on exception.report')
        exc.report=report
        raise exc
    report['limitations']=['Endpoint transitions are measurements, not a diagnosis of clipping/gamut behavior or recovered detail.',
                           'F32, finite values and preserveHue/lightness options do not prove mean, hue, photometric flux or image quality preservation.',
                           'This report does not authenticate source scientific linearity or substitute for canonical family and full-content identity audits.']
    return report
