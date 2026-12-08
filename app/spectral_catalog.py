"""Validate and copy already-local Siril Gaia XP chunks into fresh directories.

Pinned uncompressed SHA-256 identities and native format checks are retained.
No network transport, catalog acquisition or cache repair is implemented.
"""
from __future__ import annotations
from workbench_config import configured_path
from pathlib import Path
import hashlib
import math
import struct
import numpy as np
from astropy.io import fits
from astropy.wcs import WCS
import astropy.units as u
from astropy_healpix import HEALPix
import astropy_healpix
try:
    from .resources import heavy_stage, require_disk, ResourceCancelled
    from .provenance import atomic_json, utc_now
except ImportError:
    from resources import heavy_stage, require_disk, ResourceCancelled
    from provenance import atomic_json, utc_now

RECORD='14738271'
# A cross-check found a transcription discrepancy for42. Do not accept a
# mirror's own hash as authority or silently bless it; official reread pending.
CHECKSUM_AUTHORITY_PENDING={42}
ARCHIVE=configured_path('ARCHIVE', 'inputs').resolve()
DEFAULT_SOURCE=configured_path('SPECTRAL_CATALOG', 'unconfigured/spectral-catalog')
# Facts transcribed from the official SHA256 file, not hashes guessed from local data.
_SHA_TEXT='''0 c95c09da9f2ba8e2e3a820799832e4c75d21d6c114208e1015b78aa9ca350e9f
1 8c276dacfe24667540f56dbddecdc180e0667c5f8e034c9e07c9e9d0bae64fd0
2 eb6205f484be98640a3056f1eacecae790ed4f82977c25d723e8a6125dd1780f
3 93753865fc0f7661a4be03dae42456397ef85db93d7b962bdb68e667966fac37
4 0ba8b567883ba360ecf0b263166103ea053090ce5ab559748e65d95945c25574
5 b5bd5db8abd391707ca15a1709889a5be3b79534c87eab873eaeecbb50f9cdeb
6 68570232ee557d9735c7d0412bedf82899d792071c387bf9f9f56f772bc56399
7 4136b7a0dae5881247ae4b2c72a408e6830dc2091a8a83539e2f3881160e0ee4
8 a1c362f5f8712c1b23f18957e2bcb7f8babd22e5028ce7398ee3d852572b1f4f
9 82b49ed275b352f9a84ce4e637725d30ea3bb28b556042428140b17f8bfca033
10 808b137a0a7dae1c43cf01a381240f138eb033f40606af9252a90b1d1bea2982
11 b70dd3e321f1b6881233ffa2fca1a1d1b6cacd23bc963ed498eaa28e9142cb4b
12 0c4c8d5094c485d460aa5cf75768f02e93442e70be25bcec255ad39253805a31
13 4257f580e1483f54f2f2c53258a3b9e3d9d20df63e63c5e02175d191b6a25239
14 cf6c92ad249e318b029f3b400c16cfa3034f6767a7e58982e1c3373a1f101e37
15 f84c946a61fb6bf60babdd8c40f8a6d73576cdd346a52857ffdc48ad6a7d3f8a
16 25f1233193436d64b3c731a85ddbfa6dc8fe35dce2bcce602ec22689e9f2be9c
17 caaf7d6fb04e6bedb54e31c17640dc564f9a9a821843cc16ce2f956ef6dc3707
18 2690d55b64980ce177f934de63301bef34562fa21cbdd722515d4a34ec6951b3
19 7f6f4d94087f78eb74e1cc63f281a0ad12a892e54974d52fd69ad41203df191e
20 ee11defd136482bc0bf1c1a60763223e3c8e6d2b17a855009c5da76fe9dbf514
21 e71c76f458af0f777082c7dd7cd27f88bb835ed74e8c0acf68ee928de4f1c8a1
22 0035f5f31132a82a790c475093ba67533e266e7940297e6dfd9bcb1ad20d3f96
23 7110d355ee3942e6121a083886e0a6bc4d04bf111fddbae600b23d408609a9e2
24 592ddca7592d231d2abcc27d56ea4b05390e14eb0b75afdcfd3d0eb3d9a487d7
25 b00498223eef6b9eee601dd766d17e6a58be7511263ef880e1abb671f5f7983f
26 2470c36f4c1c1fb91515bf8e45a3ead82e6c8255d09d38989c1501f770b8d865
27 6ee48709e6719ea3c38c70388cb87ffc753ce1fb4f5345f41eea2353474ec9ab
28 d9376e3f130de1367778286965912e0d9ac1b3ab0a2432fe2011679dc0400128
29 4334be1dc6f8fe1e617075bec1c6d76824c7af345c825fd4e29f7f00b736f480
30 2bca588d20be27f6f3677c053e7039bcf7be4ae1c4fe58ac55609d78bfcd3c5e
31 946880f5793f1a48ebaac8db6990ce96181145da8cd3959316c7d5014833852c
32 d4c1ffbff0e4b0b9d4f2e002527fff9f254df968b5c8e5502fe96f96a807af71
33 1064a7432f0bc67c9903e6d50a7b68a3003932ef3b5bc5091433e787fe99df5f
34 fcd894f7b577df7801985b509848fe7beb2729741a4a1c4ba84647000860c8d1
35 2d1752246058d34f6dbb5be8b114fb3277c7151093bd24943da238bb2835d6a0
36 34eb1b8c7b0531ec41faf512c08c7aef093a075985104cd29e6fc317aebfcd0a
37 2c4dcf68eda17911f57bfc86e8159819a13f62fdbef977c0875992fcffc0de9a
38 9d42a859b322e56e58629bd87438e669e4f67c459130038844d0f83a6b9d26a6
39 798b5a8fb388ae34144ae4f8cdd7f01553853f13cbbc9bf761b27f3c18ae1fe0
40 95d500887b09768348b0745ae03a8506b0f06d1c31d6345612b706dfa5272e88
41 29156410981cb8008159b8af5250d42e2c7e27f532b5effe25c4b49a9d0550e3
42 e2404a9eee98351bed734e1cf034b8f16aece114384bf9b365e222e8f79fa742
43 012a915475a9c72774df0ff23f26d1845fe7fa72948497c5dee0ae4d920854fa
44 434edd6cbf35fb38d5bc0f6400abcbde94d307e2fb23480d155118f40713555e
45 2ddbd58b981e28570827480d3793a61d6e69477663a9fd7743cc461313eed63b
46 ee9737199f95aaaf153f85601c9ac5c7e2021f31f0e88b72ad65197c6a738a1f
47 4cb0c594c01f973c5364fd38b604d6dc1c9628c3e9969e6b35437c65eb6b20b2'''
OFFICIAL_SHA256={int(k):v for k,v in (line.split() for line in _SHA_TEXT.splitlines())}

class CatalogError(RuntimeError):
    def __init__(self,message,manifest=None):super().__init__(message);self.manifest=manifest or {}

def _cancel(event):
    if event is not None and event.is_set():raise ResourceCancelled('Catalog operation cancelled; partial evidence retained')

def _max_pixrad_deg(nside=256):
    # HEALPix C++ max_pixrad formula, not a hand-written sky projection.
    z1=2/3;z2=1-(1-1/nside)**2/3;phi=math.pi/(4*nside)
    a=np.array([math.sqrt(1-z1*z1)*math.cos(phi),math.sqrt(1-z1*z1)*math.sin(phi),z1])
    b=np.array([math.sqrt(1-z2*z2),0,z2])
    return math.degrees(math.atan2(float(np.linalg.norm(np.cross(a,b))),float(a@b)))

def required_chunks(ra_deg,dec_deg,radius_deg):
    vals=[ra_deg,dec_deg,radius_deg]
    if any(type(x) not in (float,int) or not math.isfinite(x) for x in vals):raise ValueError('Catalog cone must have finite numeric degrees')
    if not -90<=dec_deg<=90 or not 0<radius_deg<=90:raise ValueError('Catalog cone is outside supported range')
    # Native NEST fact=1 may return centers up to R+max_pixrad(index8).
    # Astropy returns every overlapping pixel at that expanded radius, a
    # conservative superset. An extra boundary chunk is explicit, never missing.
    safety=_max_pixrad_deg();r=min(180.,float(radius_deg)+safety+1e-9)
    pix=HEALPix(nside=256,order='nested').cone_search_lonlat((float(ra_deg)%360)*u.deg,float(dec_deg)*u.deg,r*u.deg)
    ids=sorted(set((pix>>14).tolist()))
    return {'ra_deg':float(ra_deg)%360,'dec_deg':float(dec_deg),'radius_deg':float(radius_deg),'required_chunks':ids,
            'index_level':8,'chunk_level':1,'order':'NEST','native_inclusive_fact':1,
            'safety_padding_deg':safety+1e-9,'effective_search_radius_deg':r,
            'coverage':'conservative superset of native inclusive cells; extra boundary chunks possible',
            'library':'astropy-healpix '+astropy_healpix.__version__}

def catalog_cone_from_fits(path):
    """Native actual query radius is half diagonal; its log prints diameter."""
    hdr=fits.getheader(path);width=int(hdr.get('NAXIS1',0));height=int(hdr.get('NAXIS2',0))
    if width<1 or height<1:raise ValueError('FITS dimensions are missing')
    if not str(hdr.get('CTYPE1','')).startswith('RA') or not str(hdr.get('CTYPE2','')).startswith('DEC'):raise ValueError('Verified equatorial WCS is required for spectral catalog planning')
    w=WCS(hdr,naxis=2).celestial
    if not w.has_celestial:raise ValueError('A solved celestial WCS is required')
    ra,dec=w.all_pix2world([[width*.5+.5,height*.5+.5]],1)[0]
    cd=np.asarray(w.pixel_scale_matrix,dtype=float)
    # Siril decomposes rows of CD/PC, then averages absolute CDELTs.
    resolution=float(np.mean(np.linalg.norm(cd,axis=1)))
    radius=resolution*math.sqrt((width*width+height*height)//4)
    if not all(math.isfinite(x) for x in [ra,dec,resolution,radius]) or resolution<=0:raise ValueError('Invalid solved WCS scale/center')
    return {'ra_deg':float(ra)%360,'dec_deg':float(dec),'radius_deg':radius,
            'native_query_radius_deg':radius,'native_log_diameter_deg':2*radius,
            'scale_deg_per_pixel':resolution,'width':width,'height':height,
            'center_fits_1based':[width*.5+.5,height*.5+.5],
            'source':'Siril1.4.4 siril_catalog_fill_from_fit/get_radius_deg/center2wcs; SIP included in center'}

def chunk_name(chunk):
    if type(chunk) is not int or not 0<=chunk<48:raise ValueError('Chunk ID must be0..47')
    return 'siril_cat1_healpix8_xpsamp_'+str(chunk)+'.dat'

def validate_chunk(path,chunk,*,expected_sha256=None,cancel_event=None):
    if chunk in CHECKSUM_AUTHORITY_PENDING:
        raise CatalogError('Official checksum transcription requires authoritative recheck for chunk '+str(chunk))
    path=Path(path);size=path.stat().st_size
    with path.open('rb') as f:
        hdr=f.read(128)
        if len(hdr)!=128:raise CatalogError('Truncated catalog header: '+str(path))
        ver,level,typ,chunked,chunk_level=hdr[48:53]
        cid,first,last=struct.unpack_from('<III',hdr,53)
        if (ver,level,typ,chunked,chunk_level,cid,first,last)!=(3,8,2,1,1,chunk,chunk*16384,(chunk+1)*16384-1):raise CatalogError('Catalog release/type/level/chunk identity is incompatible: '+str(path))
        ib=f.read(65536)
        if len(ib)!=65536:raise CatalogError('Truncated catalog index')
        index=np.frombuffer(ib,dtype='<u4')
        if np.any(index[1:]<index[:-1]):raise CatalogError('Catalog index is not monotonic')
        records=int(index[-1]);expected_size=128+65536+records*701
        if size!=expected_size:raise CatalogError('Catalog record length/total size mismatch')
    digest=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda:f.read(4*1024*1024),b''):_cancel(cancel_event);digest.update(b)
    sha=digest.hexdigest()
    if expected_sha256 is None:expected_sha256=OFFICIAL_SHA256[chunk]
    if expected_sha256!=OFFICIAL_SHA256[chunk]:raise CatalogError('Checksum must belong to the pinned official snapshot')
    if len(expected_sha256)!=64 or sha!=expected_sha256:raise CatalogError('Catalog SHA256 does not match official snapshot '+RECORD)
    return {'path':str(path.resolve()),'chunk':chunk,'bytes':size,'records':records,'sha256':sha,'index_monotonic':True,
            'header':{'title':hdr[:48].rstrip(b'\0').decode('ascii','replace'),'release':'Gaia DR3','type':'XP sampled','index_level':8,'chunk_level':1,'chunk_id':cid,'first':first,'last':last},
            'source_record':RECORD,'checksum_identity':'pinned local validation table','status':'verified_complete_chunk'}

def ensure_catalog(ra_deg,dec_deg,radius_deg,directory,*,source_directories=None,
                   cancel_event=None,on_progress=None,**legacy_options):
    """Copy verified complete chunks from explicit local directories only.

    The configured SPECTRAL_CATALOG directory is the default local input.
    Legacy caller options are accepted for compatibility but never enable
    acquisition. Missing or invalid local chunks stop preparation before copying.
    Existing sources and existing output directories are never changed.
    """
    if set(legacy_options)-{'allow_download','total_timeout','max_attempts'}:
        raise TypeError('Unsupported catalog options: '+', '.join(sorted(set(legacy_options)-{'allow_download','total_timeout','max_attempts'})))
    cone=required_chunks(ra_deg,dec_deg,radius_deg);dest=Path(directory).resolve()
    if dest==ARCHIVE or ARCHIVE in dest.parents:raise ValueError('Catalog output cannot be in original astronomy archive')
    if dest.exists():raise FileExistsError('Catalog requires a fresh directory; existing files are never repaired/deleted')
    sources=[Path(p).resolve() for p in (source_directories if source_directories is not None else [DEFAULT_SOURCE])]
    if not sources or any(not p.is_dir() for p in sources):
        raise CatalogError('Existing local catalog directories are required; supply source_directories or configure SPECTRAL_CATALOG')
    manifest={'schema_version':3,'snapshot':RECORD,'checksum_identity':'pinned local validation table',
              'cone':cone,'required_chunks':cone['required_chunks'],'directory':str(dest),
              'chunks':[],'rejected_local_inputs':[],'start':utc_now(),'status':'checking_local_inputs','local_inputs_only':True}
    selected=[]
    for cid in cone['required_chunks']:
        _cancel(cancel_event)
        accepted=None
        for source in sources:
            candidate=source/chunk_name(cid)
            if not candidate.is_file():continue
            try:
                with heavy_stage(cancel_event=cancel_event,label='Verify local spectral catalog chunk'):
                    validate_chunk(candidate,cid,cancel_event=cancel_event)
                accepted=candidate;break
            except (CatalogError,OSError) as e:
                manifest['rejected_local_inputs'].append({'path':str(candidate),'reason':str(e)})
        if accepted is None:
            raise CatalogError('Required verified local catalog chunk is missing or invalid: '+str(cid)+'; supply an already-local compatible catalog',manifest)
        selected.append((cid,accepted))
    dest.mkdir(parents=True)
    try:
        for cid,source in selected:
            published=dest/chunk_name(cid)
            with heavy_stage(cancel_event=cancel_event,label='Copy verified local catalog to isolated directory'):
                require_disk(source.stat().st_size,path=dest)
                with source.open('rb') as r,published.open('xb') as w:
                    for block in iter(lambda:r.read(4*1024*1024),b''):_cancel(cancel_event);w.write(block)
                info=validate_chunk(published,cid,cancel_event=cancel_event)
                info['source_sha256_after']=validate_chunk(source,cid,cancel_event=cancel_event)['sha256']
            info['copied_from']=str(source);manifest['chunks'].append(info)
            if on_progress:on_progress({'phase':'verified','chunk':cid,'completed_chunks':len(manifest['chunks']),'required_chunks':len(selected)})
        manifest.update(status='ready',end=utc_now(),native_catalog_option='localgaia',
                        ini_setting={'section':'core','key':'catalogue_gaia_photo','value':str(dest)})
        atomic_json(dest/'manifest.json',manifest,immutable=True)
        return {'directory':dest,'required_chunks':cone['required_chunks'],'manifest':manifest,'manifest_path':dest/'manifest.json'}
    except BaseException as e:
        manifest.update(status='cancelled' if isinstance(e,ResourceCancelled) else 'failed',end=utc_now(),error=str(e))
        atomic_json(dest/'failure-manifest.json',manifest,immutable=True)
        if isinstance(e,(ResourceCancelled,KeyboardInterrupt,SystemExit)):raise
        raise CatalogError(str(e),manifest) from e

def catalog_readiness(ra_deg,dec_deg,radius_deg,*,source_directories=None,cancel_event=None):
    """Read-only target coverage with actual full checksum verification."""
    cone=required_chunks(ra_deg,dec_deg,radius_deg)
    sources=[Path(p) for p in (source_directories if source_directories is not None else [DEFAULT_SOURCE])]
    found=[];missing=[];rejected=[]
    for cid in cone['required_chunks']:
        accepted=None
        for root in sources:
            p=root/chunk_name(cid)
            if not p.is_file():continue
            try:
                with heavy_stage(cancel_event=cancel_event,label='Check spectral coverage'):
                    accepted=validate_chunk(p,cid,cancel_event=cancel_event)
                break
            except CatalogError as e:rejected.append({'path':str(p),'reason':str(e)})
        if accepted:found.append(accepted)
        else:missing.append(cid)
    return {'ready':not missing,'snapshot':RECORD,'cone':cone,'required_chunks':cone['required_chunks'],
            'verified_chunks':found,'missing_chunks':missing,'rejected':rejected,
            'scope':'complete checksum/format/target coverage; photometric fit not yet executed'}
