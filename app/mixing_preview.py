"""Bounded, genuine linear channel samples for interactive color mixing.

Sampling never modifies scientific files. A JPEG is never inverted or blended
to stand in for the linear data. The browser receives explicit little-endian
float32 samples and the saved linked display transform separately.
"""
from pathlib import Path
import base64,json,shlex,math,threading
import numpy as np
from astropy.io import fits
from provenance import sha256_file
from schema import normalize_recipe
_VERIFIED={}
_VERIFY_LOCK=threading.Lock()

def _literal_composition_command(run,mode):
    script=run/('compose_'+mode)/('compose_'+mode+'.ssf')
    lines=[shlex.split(line) for line in script.read_text().splitlines() if line.strip().startswith('rgbcomp ')]
    if len(lines)!=1 or len(lines[0])<4:
        raise ValueError('No unambiguous native channel composition receipt is available')
    return lines[0]

def _verify_content(path,expected):
    before=path.stat();key=(str(path),expected,before.st_size,before.st_mtime_ns,before.st_ctime_ns)
    with _VERIFY_LOCK:
        if key not in _VERIFIED:
            if sha256_file(path)!=expected:raise ValueError('Published preview source content changed')
            after=path.stat()
            if (before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(after.st_size,after.st_mtime_ns,after.st_ctime_ns):
                raise ValueError('Preview source changed while verifying content')
            if len(_VERIFIED)>=64:_VERIFIED.clear()
            _VERIFIED[key]=True
    return key

def build_mixing_preview(run,state,max_side=512):
    run=Path(run).resolve()
    if state.get('status') not in {'completed','completed_with_warnings'}:
        raise ValueError('Linear mixing previews require a completed run and final source-preservation verification')
    config=json.loads((run/'execution.json').read_text())
    basis_recipe=normalize_recipe(config.get('public_recipe'))
    mode=config.get('mode')
    channels={'HOO':['H','O'],'SHO':['S','H','O']}.get(mode)
    if not channels:raise ValueError('Choose a completed HOO or SHO run with preserved channel sources')
    products={p['relative']:p for p in state.get('products',[]) if p.get('validation_status')=='technical_valid'}
    sources=state.get('mixing_sources') or {}
    source_origin='saved pre-composition channel bindings'
    if not sources:
        # Earlier literal palette runs predate explicit bindings. Their actual
        # native rgbcomp command supplies the three source identities. Custom
        # matrix intermediates are not guessed from product names.
        if basis_recipe['composition']['matrix'] is not None:
            raise ValueError('This older custom-matrix run has no recorded source-channel preview bindings')
        paths=_literal_composition_command(run,mode)[1:4]
        names=['H','O','O'] if mode=='HOO' else ['S','H','O']
        for name,path in zip(names,paths):
            # HOO's middle channel may be an optional derived green blend.
            if mode=='HOO' and name=='O' and path==paths[1] and path!=paths[2]:continue
            p=Path(path).resolve()
            if not p.is_relative_to(run):raise ValueError('Native composition source is outside this run')
            relative=str(p.relative_to(run))
            product=products.get(relative)
            if not product:raise ValueError('Native composition source was not published as a verified channel')
            sources[name]={'relative':relative,'sha256':product['sha256']}
        source_origin='actual saved Siril rgbcomp command and published channel identities'
    if set(sources)!=set(channels):raise ValueError('The complete HOO/SHO source-channel set is unavailable')
    shapes=[];resolved={}
    for name in channels:
        binding=sources[name];relative=binding['relative'];p=(run/relative).resolve()
        product=products.get(relative)
        if not p.is_relative_to(run) or not product or product['sha256']!=binding['sha256']:
            raise ValueError('Preview source differs from its published channel identity')
        _verify_content(p,product['sha256'])
        header=fits.getheader(p)
        if header.get('BITPIX')!=-32 or header.get('NAXIS')!=2:
            raise ValueError('Mixing preview requires preserved float32 monochrome channels')
        if header.get('BSCALE',1)!=1 or header.get('BZERO',0)!=0:
            raise ValueError('Scaled FITS storage requires explicit numeric conversion before channel mixing')
        shape=(int(header['NAXIS2']),int(header['NAXIS1']))
        if list(shape)!=product['stats']['shape']:raise ValueError('Preview source geometry changed')
        shapes.append(shape);resolved[name]=(p,product)
    if len(set(shapes))!=1:raise ValueError('Preview channels do not share a registered grid')
    h,w=shapes[0];stride=max(1,math.ceil(max(h,w)/max_side));planes={}
    for name,(p,product) in resolved.items():
        before=p.stat()
        _verify_content(p,product['sha256'])
        with fits.open(p,memmap=True,do_not_scale_image_data=True) as hdus:
            # A memmap view plus bounded conversion avoids reading a full image
            # into a heap array just to produce a small interactive preview.
            data=np.array(hdus[0].data[::stride,::stride],dtype='<f4',order='C',copy=True)
        after=p.stat()
        if (before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(after.st_size,after.st_mtime_ns,after.st_ctime_ns):raise ValueError('Preview source changed while sampling')
        if not np.isfinite(data).all():raise ValueError('Preview channel contains nonfinite sampled data')
        planes[name]={'data_base64':base64.b64encode(data.tobytes()).decode('ascii'),'sha256':product['sha256'],
                      'relative':product['relative'],'encoding':'float32 little-endian, row-major',
                      'identity_scope':'Full SHA verified on first access/current stat change; current geometry/stat stable during bounded sampling'}
    composed=next((p for p in reversed(state['products']) if 'composition' in p.get('stages',[])),None)
    display_origin='published composition-stage display transform'
    if not composed:
        # Legacy literal runs published a valid RGB output and display metadata,
        # but predate per-product stages. Bind the actual command's output;
        # never guess a composition from a filename or alter old publications.
        if basis_recipe['composition']['matrix'] is not None:
            raise ValueError('This older custom-matrix run has no recorded composition display binding')
        outputs=[arg[5:] for arg in _literal_composition_command(run,mode)[4:] if arg.startswith('-out=')]
        if len(outputs)!=1:raise ValueError('The saved native composition has no unique output identity')
        output=Path(outputs[0]).resolve()
        if not output.is_relative_to(run):raise ValueError('Native composition output is outside this run')
        composed=products.get(str(output.relative_to(run)))
        if not composed or not isinstance(composed.get('display_transform'),dict):
            raise ValueError('The saved native composition output lacks a verified published display transform')
        _verify_content(output,composed['sha256'])
        header=fits.getheader(output)
        if (header.get('BITPIX')!=-32 or header.get('NAXIS')!=3 or header.get('NAXIS3')!=3
                or (header.get('NAXIS2'),header.get('NAXIS1'))!=(h,w)
                or composed.get('stats',{}).get('shape')!=[3,h,w]
                or header.get('BSCALE',1)!=1 or header.get('BZERO',0)!=0):
            raise ValueError('Saved composition display output does not match the verified RGB source grid')
        display_origin='legacy actual rgbcomp output identity and its existing published display transform'
    return {'job_id':state['id'],'target':basis_recipe.get('target',''),'channels':channels,
            'width':data.shape[1],'height':data.shape[0],'stride':stride,'source_shape':[h,w],
            'planes':planes,'source_origin':source_origin,'basis_recipe':basis_recipe,
            'display_transform':composed['display_transform'],'display_transform_origin':display_origin,'geometry_qa_status':[q.get('status') for q in state.get('geometry_qa',[])],
            'warnings':['Sampled linear channels; not a new full-resolution scientific product.',
                        'Pre-composition sources come from the named saved run. Other recipe edits require a new run.',
                        'The linked display transform clips only the canvas display, never scientific FITS pixels.']}
