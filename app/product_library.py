"""Content-bound continuation from a completed scientific product, never a JPEG."""
from pathlib import Path
import json
from catalog import describe,image_header
from provenance import sha256_file
from recovery import parent_run
from schema import default_recipe


def product_source(runs,ident,relative,*,verify_bytes=False):
    run=parent_run(runs,ident)
    if not isinstance(relative,str) or not relative or Path(relative).is_absolute() or '..' in Path(relative).parts:
        raise ValueError('Choose a published scientific product')
    state=json.loads((run/'status.json').read_text())
    if state.get('status') not in {'completed','completed_with_warnings'}:
        raise ValueError('Wait for completed processing and final source checks')
    product=next((p for p in state.get('products',[]) if p.get('relative')==relative),None)
    public_recipe=state.get('public_recipe') or {}
    if (public_recipe.get('processing_family')=='rendered_rgb'
            or product and product.get('processing_family')=='rendered_rgb'):
        raise ValueError('Rendered RGB retains unknown scientific history; it cannot become a scientific finishing input. Use Open in PixInsight with its separate encoding evidence.')
    if not product or product.get('validation_status')!='technical_valid' or product.get('source_integrity')!='all selected original source hashes unchanged':
        raise ValueError('This product has no completed technical/source checks')
    path=(run/relative).resolve()
    if not path.is_relative_to(run) or path.suffix.lower() not in {'.fit','.fits','.fts'} or not path.is_file():
        raise ValueError('Choose a saved FITS product inside its completed run')
    if image_header(path).get('AF_FAM')=='rendered_rgb':
        raise ValueError('The source file retains its rendered family marker; scientific-state overrides are not valid')
    if product.get('signal_linearity') not in {'linear','nonlinear'}:
        raise ValueError('The product has no explicit signal state')
    if product.get('stats',{}).get('bitpix')!=-32:
        raise ValueError('Continue from a derived float32 scientific image')
    if verify_bytes and sha256_file(path)!=product.get('sha256'):
        raise ValueError('Saved product content changed since publication')
    return path,product,state


def parent_qualifications(state):
    qualifications=list(state.get('quality_warnings',[]))
    prior=state.get('public_recipe',{})
    if prior.get('spcc',{}).get('enabled') and prior['spcc'].get('response_basis')=='assumed':
        qualifications.append('Parent SPCC used an assumed sensor/filter model, not verified acquisition responses or validated physical color. Evidence: '+str(prior['spcc'].get('response_evidence','')))
    if prior.get('workflow')=='linear' and prior.get('composition',{}).get('mode') in {'RGB','LRGB','OSC'} and not prior.get('spcc',{}).get('enabled'):
        qualifications.append('Parent workflow did not perform SPCC. PixInsight finishing does not establish photometric color calibration.')
    if prior.get('composition',{}).get('mode') in {'SHO','HOO'}:
        comp=prior['composition']
        qualifications.append('Parent is a '+comp['mode']+' false-color emission-line map, not broadband photometric color. Suppression such as SCNR can remove deliberately mapped signal (including Ha in SHO green). Recorded composition: '+json.dumps(comp,sort_keys=True))
    return qualifications


def bound_product_source(runs,path,supplied_proof=None):
    """Resolve run identity from the actual path, never editable draft metadata.

    A catalog rescan may discard auxiliary fields. The immutable publication is
    still authoritative for every source in the application's runs tree.
    """
    root=Path(runs).resolve();path=Path(path).resolve()
    if path.is_relative_to(root):
        parts=path.relative_to(root).parts
        if len(parts)<2:raise ValueError('Choose a published scientific product')
        ident=parts[0];relative=Path(*parts[1:]).as_posix()
        resolved,product,state=product_source(root,ident,relative)
        proof={'id':ident,'relative':relative,'sha256':product['sha256']}
        if resolved!=path:raise ValueError('Saved product path differs from its published evidence')
        if supplied_proof is not None and supplied_proof!=proof:
            raise ValueError('Saved product identity differs from its published evidence')
        return proof,product,state
    if supplied_proof is not None:
        raise ValueError('Saved product binding does not match a published run path')
    return None


def build_product_workflow(runs,ident,relative):
    path,product,state=product_source(runs,ident,relative,verify_bytes=True)
    shape=product['stats']['shape']
    layout='mono' if len(shape)==2 else 'RGB' if len(shape)==3 and shape[0]==3 else None
    if layout is None:raise ValueError('This continuation requires a mono or three-channel RGB product')
    row=describe(path);row['stage']='integrated';row['role']='light'
    if layout=='RGB':row['filter']='RGB'
    proof={'id':ident,'relative':relative,'sha256':product['sha256']}
    row['saved_run_product']=proof
    reason=f"Completed saved run {ident}, published {relative}, full SHA {product['sha256']}; scientific signal state is recorded by its processing workflow, not inferred from JPEG or filename."
    qualifications=parent_qualifications(state)
    prior=state.get('public_recipe',{})
    recipe=default_recipe();recipe.update(name=(prior.get('target') or state.get('name') or 'Saved image')+' · PixInsight branch',target=prior.get('target',''),workflow='finishing')
    recipe['composition']['mode']='Mono' if layout=='mono' else 'RGB';recipe['registration']['reference']='image'
    recipe['background_passes']=[];recipe['calibration']=[];recipe['finishing']=[]
    recipe['inputs']=[{'id':'science-image','role':'science','channel':'image','frame_ids':[row['id']],
        'declared_state':{'processing_stage':'integrated','signal_linearity':product['signal_linearity'],'channel_layout':layout},
        'provenance':{'processing_stage':reason,'signal_linearity':reason,'saved_run_product':proof,'upstream_qualifications':qualifications}}]
    recipe['output_intent']={'signal_linearity':product['signal_linearity'],'separate_l_rgb':False}
    return {'catalog_row':row,'proposal':recipe,'source_evidence':{'saved_run_product':proof,'state':product['signal_linearity'],'scientific_file':str(path)},
        'warnings':qualifications+['This proposes a new branch only. Choose suitable native operations, validate, then start. No display stretch or process is applied by this action.']}
