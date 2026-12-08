"""Conservative original-exposure kernel domains. No import-time source IO.

Caller owns canonical parent/source/native-command admission and heavy permit.
First route: mono regular stellar, original reference canvas, scale1, Lanczos4,
no distortion. This is geometry conditional on full valid source rectangles;
it is neither a finite/nonzero pixel mask nor an exact native footprint.
"""
from decimal import Decimal, InvalidOperation
from fractions import Fraction as Q
from pathlib import Path
import hashlib
import json
import math
import os
import re
import shlex
import numpy as np

POLICY='selected-exposure-serialized-homography-domain-v1'
_HEX=re.compile(r'[0-9a-f]{64}\Z')
_NUM=re.compile(r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?\Z')

class DomainError(ValueError): pass
class DomainCancelled(DomainError): pass

def _cancel(event):
    if event is not None and event.is_set(): raise DomainCancelled('Cancelled; domain artifacts retained')

def _integer(v,name,minimum=0):
    if type(v) is not int or v<minimum: raise DomainError(name+' must be an integer >= '+str(minimum))
    return v

def _sha(v):
    if not isinstance(v,str) or not _HEX.fullmatch(v): raise DomainError('Expected full SHA256 required')
    return v

def _shape(value):
    if not isinstance(value,(list,tuple)) or len(value)!=2: raise DomainError('Bound height/width required')
    h,w=(_integer(v,'shape',1) for v in value)
    if max(h,w)>1000000: raise DomainError('Domain dimensions exceed supported capacity')
    return h,w

# Exact interval primitives. Fractions prevent intermediate arithmetic rounding.
def add(a,b): return a[0]+b[0],a[1]+b[1]
def neg(a): return -a[1],-a[0]
def sub(a,b): return add(a,neg(b))
def mul(a,b):
    p=[x*y for x in a for y in b]
    return min(p),max(p)

def decimal_interval(token):
    if not isinstance(token,str) or len(token)>64 or not _NUM.fullmatch(token): raise DomainError('Invalid serialized coefficient')
    try: d=Decimal(token)
    except InvalidOperation as e: raise DomainError('Invalid decimal coefficient') from e
    if not d.is_finite() or abs(d.adjusted())>400: raise DomainError('Unsupported coefficient magnitude')
    v=Q(d)
    f=float(token)
    if not math.isfinite(f): raise DomainError('Nonfinite binary64 coefficient')
    if not v: return Q(0),Q(0)
    digits=d.normalize().as_tuple().digits
    if len(digits)>6: raise DomainError('Coefficient is not the reviewed six-significant-digit wire')
    quantum=Q(Decimal(1).scaleb(d.adjusted()-5))/2
    # Include the C reader's binary64 result in addition to the decimal envelope.
    return min(v-quantum,Q(f)),max(v+quantum,Q(f))

def adjugate_interval(tokens):
    h=[decimal_interval(t) for t in tokens]
    if len(h)!=9: raise DomainError('Nine matrix coefficients required')
    a,b,c,d,e,f,g,i,j=h
    adj=[sub(mul(e,j),mul(f,i)),sub(mul(c,i),mul(b,j)),sub(mul(b,f),mul(c,e)),
         sub(mul(f,g),mul(d,j)),sub(mul(a,j),mul(c,g)),sub(mul(c,d),mul(a,f)),
         sub(mul(d,i),mul(e,g)),sub(mul(b,g),mul(a,i)),sub(mul(a,e),mul(b,d))]
    det=add(add(mul(a,adj[0]),mul(b,adj[3])),mul(c,adj[6]))
    if det[0]<=0<=det[1]: raise DomainError('Serialized matrix interval includes singular transformations')
    return adj,det

def parse_sequence(text,members):
    if not isinstance(text,str) or len(text.encode())>4*1024*1024: raise DomainError('Bounded sequence text required')
    try: lines=[shlex.split(l) for l in text.splitlines() if l.strip() and not l.lstrip().startswith('#')]
    except ValueError as e: raise DomainError('Malformed sequence text') from e
    ss=[r for r in lines if r[0]=='S']; ls=[r for r in lines if r[0]=='L']
    if len(ss)!=1 or len(ss[0])!=11 or ss[0][1] not in {'lights_','pp_lights_'}: raise DomainError('Original lights_/pp_lights_ sequence required, never registered-output identity')
    try: start,n,selected,fixed,ref,version,variable,fz,drizzle=map(int,ss[0][2:])
    except ValueError as e: raise DomainError('Invalid sequence summary') from e
    if not 1<=n<=10000 or not 1<=selected<=n or start<0 or fixed<1 or (ref,version,variable,fz,drizzle)!=(0,6,0,0,0) or ls!=[['L','1']]: raise DomainError('Only regular mono v6 fixed reference0/no-drizzle sequences supported')
    if any(r[0].startswith(('D','T')) for r in lines): raise DomainError('Distortion/container sequence is unsupported')
    ii=[r for r in lines if r[0]=='I']; rr=[r for r in lines if r[0]=='R0']
    if len(ii)!=n or len(rr)!=n or any(len(r)!=3 for r in ii): raise DomainError('Sequence membership/registration is incomplete')
    try: ids=[int(r[1]) for r in ii]; flags=[int(r[2]) for r in ii]
    except ValueError as e: raise DomainError('Invalid image index') from e
    if flags[0]!=1 or len(set(ids))!=n or min(ids)<0 or any(v not in {0,1} for v in flags) or sum(flags)!=selected: raise DomainError('Invalid selected membership')
    if not isinstance(members,list) or len(members)!=selected: raise DomainError('Exact selected canonical source list required')
    bynum={}; frameids=set()
    for m in members:
        if not isinstance(m,dict): raise DomainError('Source binding required')
        no=_integer(m.get('filenum'),'filenum'); fid=m.get('frame_id')
        if not isinstance(fid,str) or not fid or no in bynum or fid in frameids: raise DomainError('Duplicate/missing source identity')
        _shape(m.get('shape'));_sha(m.get('source_sha256')); bynum[no]=m;frameids.add(fid)
    if set(bynum)!={no for no,flag in zip(ids,flags) if flag}: raise DomainError('Selected I indices differ from canonical actual members')
    if any(len(r)!=17 or r[7]!='H' for r in rr):raise DomainError('Malformed R0 matrix row')
    for token in rr[0][8:]:decimal_interval(token)
    if [Q(Decimal(t)) for t in rr[0][8:]]!=[1,0,0,0,1,0,0,0,1]: raise DomainError('Original reference transform must be identity')
    result=[]
    for no,flag,row in zip(ids,flags,rr):
        if len(row)!=17 or row[7]!='H': raise DomainError('Unknown registration representation')
        if flag:
            # Each selected row is mapped by the exact positional I/R0 contract.
            result.append({'member':bynum[no], 'tokens':row[8:]})
    return result,{'name':ss[0][1],'count':n,'selected_count':selected,'reference_index':ref,'version':version}

def _value(p,x,y): return p[0]*x+p[1]*y+p[2]

def clip(poly,plane):
    if not poly:return []
    out=[];a=poly[-1];fa=_value(plane,*a)
    for b in poly:
        fb=_value(plane,*b)
        if (fa>=0)!=(fb>=0):
            t=fa/(fa-fb);out.append((a[0]+t*(b[0]-a[0]),a[1]+t*(b[1]-a[1])))
        if fb>=0:out.append(b)
        a,fa=b,fb
    clean=[]
    for p in out:
        if not clean or p!=clean[-1]:clean.append(p)
    if len(clean)>1 and clean[0]==clean[-1]:clean.pop()
    return clean

def _area(poly): return sum(a[0]*b[1]-a[1]*b[0] for a,b in zip(poly,poly[1:]+poly[:1]))

def derive_domain(sequence_text,members,reference_shape,array_crop,*,kernel_guard=5):
    if type(kernel_guard) is not int or kernel_guard!=5: raise DomainError('Reviewed Lanczos4+1 guard is fixed at five source pixels')
    rh,rw=_shape(reference_shape)
    if not isinstance(array_crop,(list,tuple)) or len(array_crop)!=4: raise DomainError('Canonical array crop required')
    x,y,w,h=[_integer(v,'array_crop',1 if i>1 else 0) for i,v in enumerate(array_crop)]
    if x+w>rw or y+h>rh: raise DomainError('Crop escapes original reference canvas')
    selected,seq=parse_sequence(sequence_text,members)
    if _shape(selected[0]['member']['shape'])!=(rh,rw):raise DomainError('Reference source dimensions differ from reference canvas')
    # Work in native reference coordinates (nonnegative), then map exact polygon
    # into local array coordinates. This is NOT the source's H already applied.
    poly=[(Q(x),Q(rh-y-h)),(Q(x+w-1),Q(rh-y-h)),(Q(x+w-1),Q(rh-1-y)),(Q(x),Q(rh-1-y))]
    summaries=[]
    for r in selected:
        member=r['member'];sh,sw=_shape(member['shape'])
        if min(sh,sw)<=2*kernel_guard+1: raise DomainError('Source has no guarded interpolation interior')
        adj,det=adjugate_interval(r['tokens'])
        mid=[((lo+hi)/2) for lo,hi in adj]
        if _value(mid[6:],Q(rw-1,2),Q(rh-1,2))<0:adj=[neg(a) for a in adj]
        nxlo=[a[0] for a in adj[:3]];nxhi=[a[1] for a in adj[:3]]
        nylo=[a[0] for a in adj[3:6]];nyhi=[a[1] for a in adj[3:6]]
        dlo=[a[0] for a in adj[6:]];dhi=[a[1] for a in adj[6:]]
        if not any(dlo): raise DomainError('Projective denominator lower bound has no positive interior')
        planes=[dlo,
            [a-kernel_guard*b for a,b in zip(nxlo,dhi)],
            [(sw-1-kernel_guard)*b-a for a,b in zip(nxhi,dlo)],
            [a-kernel_guard*b for a,b in zip(nylo,dhi)],
            [(sh-1-kernel_guard)*b-a for a,b in zip(nyhi,dlo)]]
        for plane in planes:poly=clip(poly,plane)
        if len(poly)<3 or not _area(poly): raise DomainError('Selected guarded footprints have empty common domain')
        summaries.append({'frame_id':member['frame_id'],'filenum':member['filenum'],'shape':list(member['shape']),
            'source_sha256':member['source_sha256'],'serialized_H':r['tokens'],
            'determinant_interval':[str(v) for v in det]})
    local=[(px-x,Q(rh-1-y)-py) for px,py in poly]
    if _area(local)<0:local.reverse()
    return {'policy':POLICY,'shape':[h,w],'reference_shape':[rh,rw],'array_crop':[x,y,w,h],
        'kernel_guard_source_pixels':kernel_guard,'sequence':seq,'selected_members':summaries,
        'polygon_fraction':[[str(px),str(py)] for px,py in local],
        'scope':'Conditional conservative support of every selected original exposure rectangle and serialized-H interval; no science-value validity inference',
        'limitations':['Assumes reviewed stellar reference-canvas/scale1/Lanczos4/no-distortion command semantics.',
            'Original source rectangles are assumed geometrically valid; detector defects/interior holes need separate evidence.',
            'Six-significant-digit nearest-rounding envelope includes reader float64 but is not recovery of original native H.',
            'Strict polygon boundary and downward-rounded raster may conservatively omit additional boundary pixels.']}

def mask_blocks(domain,*,rows=128,cancel_event=None):
    if type(rows) is not int or not 1<=rows<=128: raise DomainError('Rows must be 1..128')
    h,w=_shape(domain['shape']);poly=[tuple(Q(t) for t in p) for p in domain['polygon_fraction']]
    if len(poly)<3 or _area(poly)<=0: raise DomainError('Positive oriented polygon required')
    planes=[]
    for a,b in zip(poly,poly[1:]+poly[:1]):
        dx,dy=b[0]-a[0],b[1]-a[1]
        p=[-dy,dx,dy*a[0]-dx*a[1]];scale=max(abs(q) for q in p)
        if not scale:continue
        p=[q/scale for q in p]
        # One nextafter lower than rounded conversion bounds exact coefficient.
        planes.append([np.nextafter(float(q),-np.inf) for q in p])
    xx=np.arange(w,dtype=np.float64)[None,:]
    for yy in range(0,h,rows):
        _cancel(cancel_event);ys=np.arange(yy,min(h,yy+rows),dtype=np.float64)[:,None]
        good=np.ones((len(ys),w),bool)
        for a,b,c in planes:
            ax=np.nextafter(a*xx,-np.inf);by=np.nextafter(b*ys,-np.inf)
            lower=np.nextafter(np.nextafter(ax+by,-np.inf)+c,-np.inf)
            good &= lower>0
        yield good.astype(np.uint8)

def _identity(path):
    st=Path(path).stat();return [st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns]

def _read_bound(path,expected):
    _sha(expected);path=Path(path);before=_identity(path)
    if before[2]>4*1024*1024:raise DomainError('Metadata artifact exceeds capacity')
    raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=expected or _identity(path)!=before:raise DomainError('Metadata artifact changed or differs from expected SHA')
    return raw,before

def build_exposure_domain(sequence_path,crop_receipt_path,destination,receipt_path,*,members,reference_shape,
                          expected_sequence_sha256,expected_crop_sha256,expected_cropped_sha256,cancel_event=None,rows=128):
    from astropy.io import fits
    _cancel(cancel_event);_sha(expected_cropped_sha256)
    seq,sid=_read_bound(sequence_path,expected_sequence_sha256)
    raw,cid=_read_bound(crop_receipt_path,expected_crop_sha256);crop=json.loads(raw)
    if crop.get('cropped_sha256')!=expected_cropped_sha256 or crop.get('input_shape')!=list(reference_shape):raise DomainError('Canonical cropped image/reference grid binding differs')
    domain=derive_domain(seq.decode('utf-8'),members,reference_shape,crop.get('array_crop'))
    if crop.get('output_shape')!=domain['shape']:raise DomainError('Crop output shape differs')
    destination=Path(destination);receipt_path=Path(receipt_path)
    if destination.exists() or receipt_path.exists():raise DomainError('Fresh artifact paths required')
    if destination.resolve() in {Path(sequence_path).resolve(),Path(crop_receipt_path).resolve()} or destination.resolve()==receipt_path.resolve():raise DomainError('Artifact aliases an input')
    destination.parent.mkdir(parents=True,exist_ok=True);receipt_path.parent.mkdir(parents=True,exist_ok=True)
    h,w=domain['shape'];header=fits.Header({'SIMPLE':True,'BITPIX':8,'NAXIS':2,'NAXIS1':w,'NAXIS2':h})
    header['AF_DPOL']=POLICY;header['HISTORY']='Independent all-selected exposure geometric kernel support; science zeros not consulted.'
    # Reserve exclusively, then hand its existing file object to StreamingHDU.
    count=0
    with open(destination,'ab+',opener=lambda path,flags:os.open(path,flags|os.O_EXCL)) as out:
        writer=fits.StreamingHDU(out,header)
        try:
            for block in mask_blocks(domain,rows=rows,cancel_event=cancel_event):count+=int(np.count_nonzero(block));writer.write(block)
            if not writer.writecomplete:raise DomainError('Domain output is incomplete')
        finally:writer.close()
    if count==0:raise DomainError('No conservatively supported output pixels; partial mask retained')
    _cancel(cancel_event)
    _read_bound(sequence_path,expected_sequence_sha256);_read_bound(crop_receipt_path,expected_crop_sha256)
    if _identity(sequence_path)!=sid or _identity(crop_receipt_path)!=cid:raise DomainError('Metadata identities changed while deriving domain')
    hasher=hashlib.sha256()
    with destination.open('rb') as source:
        while block:=source.read(1024*1024):_cancel(cancel_event);hasher.update(block)
    digest=hasher.hexdigest()
    receipt={**domain,'domain_path':str(destination),'domain_sha256':digest,'supported_pixels':str(count),
        'sequence_path':str(sequence_path),'sequence_sha256':expected_sequence_sha256,
        'crop_receipt_path':str(crop_receipt_path),'crop_receipt_sha256':expected_crop_sha256,
        'cropped_image_sha256':expected_cropped_sha256,
        'source_identity_scope':'Caller canonical audited source SHA/header dimensions and native command admission; no original source pixels decoded here.'}
    with receipt_path.open('x') as out:json.dump(receipt,out,ensure_ascii=False,indent=2,allow_nan=False);out.write('\n')
    return {'path':str(destination),'sha256':digest,'shape':domain['shape'],'evidence':{'path':str(receipt_path),'sha256':hashlib.sha256(receipt_path.read_bytes()).hexdigest()},'supported_pixels':str(count),'kind':'binary_mask','convention':'binary_mask'}
