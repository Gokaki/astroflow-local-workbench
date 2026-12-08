"""Versioned scientific intent and UI descriptors; native defaults are explicit.

This module is pure: normalization doesn't launch a tool or infer acquisition
facts. Discovery, user declarations and native validation are separate layers.
"""
from copy import deepcopy
import hashlib
import json
import math
import uuid

VERSION = 2
MODES = {'RGB':['R','G','B'], 'LRGB':['L','R','G','B'], 'HOO':['H','O'],
         'SHO':['S','H','O'], 'OSC':['RGB'], 'Mono':['L']}
ENUMS = {
    'acquisition_mode': ['mono_filters','osc_broadband','osc_dualband_pair','supplied_channels'],
    'workflow':['linear','finishing'], 'composition.mode':list(MODES),
    'processing_family':['scientific','rendered_rgb'],
    'processing_stage':['raw','calibrated','integrated','rendered'],
    'signal_linearity':['unknown','linear','nonlinear'],
    'channel_layout':['mono','CFA','RGB','unknown'],
    'calibration.kind':['master','raw'],
    'dark_convention':['raw_includes_bias','bias_subtracted'],
    'flat_convention':['calibrated_normalized','raw_needs_correction'],
    'background.scope':['group','channel','aligned_channels','composed','finishing'],
    'backend':['siril','pixinsight'],
}


def descriptor(path, label, kind, default=None, **extra):
    return {'path':path,'label':label,'type':kind,'default':default,**extra}


FIELDS = [
    descriptor('registration.reference','Reference channel','string','H',help='All required channels use one verified sky grid.'),
    descriptor('registration.backend','Registration engine','select','siril',options=['siril','pixinsight']),
    descriptor('registration.method','Channel registration method','select','stellar',options=[{'value':'stellar','label':'Stellar geometric transform'},{'value':'astrometric_sip','label':'Astrometric SIP distortion correction'}],help='For SIP, supply calibrated monochrome images with complete SIP WCS and a matching local registration sequence. Remapping uses the reference grid.'),
    descriptor('registration.sip_order','SIP polynomial order','number',3,min=2,max=5,step=1,applies_when={'registration.method':'astrometric_sip'}),
    descriptor('registration.local_registration_sequence','Local calibrated registration sequence','text','',applies_when={'registration.method':'astrometric_sip'}),
    descriptor('registration.solve_timeout_seconds','Local remap timeout (seconds)','number',900,min=60,max=7200,step=30,applies_when={'registration.method':'astrometric_sip'}),
    descriptor('registration.transform','Geometric model','select','homography',options=['homography','similarity','affine','shift'],applies_when={'registration.method':'stellar'}),
    descriptor('registration.interpolation','Interpolation','select','lanczos4',options=['lanczos4','cubic','linear','nearest']),
    descriptor('registration.star_sigma','Star detection threshold','number',1,min=.05,max=20,step=.05),
    descriptor('integration.backend','Integration engine','select','siril',options=['siril','pixinsight']),
    descriptor('integration.strategy','Integration strategy','select','single',options=['single','groups'],help='Grouped integration is a different estimator; group membership and weights are recorded.'),
    descriptor('integration.group_size','Target frames per group','number',10,min=2,max=200,step=1),
    descriptor('integration.normalization','Light normalization','select','addscale',options=['addscale','add','mulscale','mul','none']),
    descriptor('integration.rejection','Pixel rejection','select','w',options=[{'value':'w','label':'Winsorized sigma'},{'value':'s','label':'Sigma clipping'},{'value':'l','label':'Linear fit'},{'value':'none','label':'None'}]),
    descriptor('integration.sigma_low','Low rejection threshold','number',3,min=.1,max=20,step=.1),
    descriptor('integration.sigma_high','High rejection threshold','number',3,min=.1,max=20,step=.1),
    descriptor('integration.weight','Frame weights','select','none',options=['none','noise','wfwhm','nbstars']),
    descriptor('integration.keep_percent','Keep by FWHM (%)','number',100,min=10,max=100,step=1,help='Default retains usable exposures; a quality cut must be deliberate.'),
    descriptor('crop_policy.margin_px','Additional safe border (px)','number',0,min=0,max=500,step=1),
    descriptor('crop_policy.minimum_retained_fraction','Minimum retained field','number',.5,min=.05,max=1,step=.05),
    descriptor('spcc.enabled','Spectrophotometric color calibration','boolean',False),
    descriptor('spcc.response_basis','Response model evidence','select','unrecorded',options=[{'value':'unrecorded','label':'Evidence not recorded'},{'value':'documented','label':'Documented acquisition response'},{'value':'assumed','label':'Assumed model — diagnostic only'}],help='Covers the sensor and all filters. A known camera with unknown filters is an assumed model.'),
    descriptor('spcc.response_evidence','Response identity source or assumption','text','',help='Identify the camera and filters used for these exposures, or describe the response approximation and any unknown components.'),
    descriptor('spcc.backend','SPCC engine','select','siril',options=['siril','pixinsight']),
    descriptor('spcc.sensor','Exact sensor response','response',None,category='monosensor'),
    descriptor('spcc.white_reference','White reference','response','Average Spiral Galaxy',category='whiteref'),
    descriptor('spcc.responses.red_filter','Red filter response','response',None,category='redfilter'),
    descriptor('spcc.responses.green_filter','Green filter response','response',None,category='greenfilter'),
    descriptor('spcc.responses.blue_filter','Blue filter response','response',None,category='bluefilter'),
    descriptor('spcc.responses.osc_filter','OSC filter response','response',None,category='oscfilter'),
    descriptor('spcc.responses.osc_lpf','DSLR low-pass response','response',None,category='osclpf'),
    descriptor('spcc.coordinates.ra_deg','J2000 RA (degrees)','number',None,min=0,max=360,step=.000001),
    descriptor('spcc.coordinates.dec_deg','J2000 Dec (degrees)','number',None,min=-90,max=90,step=.000001),
    descriptor('spcc.coordinates.focal_mm','Focal length (mm)','number',None,min=1,max=30000,step=1),
    descriptor('spcc.coordinates.pixel_um','Pixel size (µm)','number',None,min=.1,max=100,step=.01),
    descriptor('spcc.narrowband.h_wavelength_nm','Hα center (nm)','number',656.28,min=380,max=700,step=.01),
    descriptor('spcc.narrowband.o_wavelength_nm','OIII center (nm)','number',500.7,min=380,max=700,step=.01),
    descriptor('spcc.narrowband.s_wavelength_nm','SII center (nm)','number',672.4,min=380,max=700,step=.01),
    descriptor('spcc.narrowband.h_bandwidth_nm','Hα bandwidth (nm)','number',None,min=1,max=40,step=.1),
    descriptor('spcc.narrowband.o_bandwidth_nm','OIII bandwidth (nm)','number',None,min=1,max=40,step=.1),
    descriptor('spcc.narrowband.s_bandwidth_nm','SII bandwidth (nm)','number',None,min=1,max=40,step=.1),
    descriptor('spcc.narrowband.assumption','Bandpass evidence / approximation','string','',help='Siril models an ideal rectangular band. Widths are never inferred from an old 6 nm preset.'),
    descriptor('spcc.catalog_policy','Spectral catalog policy','select','verified_local',options=['verified_local']),
    descriptor('spcc.limit_magnitude','Catalog magnitude limit','number',None,min=3,max=20,step=.1),
    descriptor('spcc.timeout_seconds','SPCC time limit (s)','number',900,min=30,max=7200,step=30),
    descriptor('resources.threads','CPU thread ceiling','number',None,min=1,max=64,step=1,help='Use null for automatic selection, or choose a ceiling. The effective stage configuration is recorded.'),
    descriptor('resources.siril_memory_ratio','Siril memory ratio ceiling','number',.5,min=.05,max=.9,step=.05,help='Fraction of free memory available to Siril. Leave room for other applications and image buffers.'),
    descriptor('composition.hoo_green_ha','Hα in HOO green channel','number',0,min=0,max=1,step=.05,help='Pure H/O/O is required for its matching narrowband SPCC model.'),
]


def default_recipe():
    return {
        'schema_version':2,'recipe_id':str(uuid.uuid4()),'revision':0,
        'name':'New observation','target':'','workflow':'linear',
        'acquisition_mode':'supplied_channels',
        'inputs':[{'id':'science-'+c,'role':'science','channel':c,'frame_ids':[],
                   'declared_state':{'processing_stage':'integrated','signal_linearity':'unknown','channel_layout':'mono'},
                   'provenance':{}} for c in ['H','O']],
        'calibration':[],'groups':[],
        'selection_policy':{'policy':'retain_usable','excluded':[]},
        'registration':{'reference':'H','backend':'siril','method':'stellar','local_registration_sequence':'','sip_order':3,'solve_timeout_seconds':900,'transform':'homography','interpolation':'lanczos4','star_sigma':1},
        'integration':{'backend':'siril','strategy':'single','group_size':10,'normalization':'addscale','rejection':'w','sigma_low':3,'sigma_high':3,'weight':'none','keep_percent':100},
        'crop_policy':{'mode':'common_valid','margin_px':0,'minimum_retained_fraction':.5,'target_roi':None},
        'background_passes':[{'id':'background-aligned','scope':'aligned_channels','selector':{'channels':['H','O']},'placement':'after_alignment','backend':'graxpert','model':'1.0.1','smoothing':.9,'provider':'cpu'}],
        'composition':{'mode':'HOO','matrix':None,'oxygen_policy':'explicit_selection','hoo_green_ha':0},
        'spcc':{'enabled':False,'response_basis':'unrecorded','response_evidence':'','backend':'siril','sensor':None,'white_reference':'Average Spiral Galaxy','responses':{},'coordinates':None,'narrowband':{'h_wavelength_nm':656.28,'o_wavelength_nm':500.7,'s_wavelength_nm':672.4,'h_bandwidth_nm':None,'o_bandwidth_nm':None,'s_bandwidth_nm':None,'assumption':''},'catalog_policy':'verified_local','limit_magnitude':None,'timeout_seconds':900},
        'finishing':[],'resources':{'heavy_concurrency':1,'threads':None,'siril_memory_ratio':.5},
        'output_intent':{'signal_linearity':'linear','separate_l_rgb':True},
    }


def get_path(obj, path, fallback=None):
    for part in path.split('.'):
        if not isinstance(obj,dict) or part not in obj:
            return fallback
        obj=obj[part]
    return obj


def set_path(obj, path, value):
    parts=path.split('.')
    for part in parts[:-1]:
        if not isinstance(obj.get(part),dict): obj[part]={}
        obj=obj[part]
    obj[parts[-1]]=value


def _merge(base, patch):
    for key,value in patch.items():
        if isinstance(value,dict) and isinstance(base.get(key),dict):
            _merge(base[key],value)
        else: base[key]=deepcopy(value)
    return base


def canonical(recipe):
    return json.dumps(recipe,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)


def recipe_hash(recipe):
    return hashlib.sha256(canonical(recipe).encode('utf-8')).hexdigest()


def issue(code,field,message):
    return {'code':code,'field':field,'message':message}


class RecipeError(ValueError):
    def __init__(self,errors):
        self.errors=errors
        super().__init__('; '.join(e['message'] for e in errors))


def needs_lrgb2(value):
    """Pure feature negotiation for additive paired-state/range behavior."""
    return (value.get('finishing_range_policy',{}).get('mode')=='reversible_power2'
        or any(op.get('enabled',True) and (op.get('target','main')=='L' or op.get('process')=='LRGBCombination')
               for op in value.get('finishing',[])))


def normalize_recipe(value):
    """Return a deterministic normalized v2 snapshot or structured errors."""
    errors=[]
    if not isinstance(value,dict): raise RecipeError([issue('schema','recipe','Recipe must be a JSON object')])
    if value.get('schema_version')!=2:
        raise RecipeError([issue('migration_required','schema_version','This recipe needs v2 migration. Declare acquisition, processing stage and linearity before running it.')])
    if not isinstance(value.get('recipe_id'),str) or not value['recipe_id'].strip():
        errors.append(issue('required','recipe_id','Recipe identity is required'))
    rev=value.get('revision')
    if isinstance(rev,bool) or not isinstance(rev,int) or rev<0:
        errors.append(issue('type','revision','Recipe revision must be a nonnegative integer'))
    base=default_recipe()
    # A normalizer never assigns a new identity to submitted intent.
    base['recipe_id']=value.get('recipe_id','')
    base=_merge(base,value)
    # Optional: absence remains strict without changing historical hashes.
    # Permission is checked against a fresh server report, never this shape alone.
    if 'calibration_policy' in value:
        policy=value['calibration_policy']
        field='calibration_policy'
        if not isinstance(policy,dict):
            errors.append(issue('type',field,'Calibration policy must be an object'))
        else:
            if set(policy)-{'mode','version','accepted_difference_ids'}:
                errors.append(issue('choice',field,'Calibration policy contains unsupported fields'))
            if policy.get('mode') not in ('strict','diagnostic') or policy.get('version')!='mono-v1':
                errors.append(issue('choice',field,'Choose strict or diagnostic calibration using policy mono-v1'))
            accepted=policy.get('accepted_difference_ids')
            valid=(isinstance(accepted,list) and len(accepted)<=10000
                   and all(isinstance(x,str) and len(x)==64 and all(c in '0123456789abcdef' for c in x) for x in accepted))
            if not valid:
                errors.append(issue('type',field+'.accepted_difference_ids','Accepted differences must be a list of exact report identities'))
            elif len(set(accepted))!=len(accepted):
                errors.append(issue('duplicate',field+'.accepted_difference_ids','A calibration difference was accepted twice'))
            elif policy.get('mode')=='strict' and accepted:
                errors.append(issue('choice',field,'Strict matching cannot contain approximate-calibration permissions'))
    if 'finishing_range_policy' in value:
        policy=value['finishing_range_policy']
        if (not isinstance(policy,dict) or set(policy)!={'mode','version'}
                or policy.get('mode') not in ('strict','reversible_power2') or policy.get('version')!='f32-v1'):
            errors.append(issue('choice','finishing_range_policy','Choose strict or reversible_power2 using f32-v1, with no extra fields.'))
        if base.get('workflow')!='finishing' or base.get('processing_family','scientific')!='scientific':
            errors.append(issue('finishing_range','finishing_range_policy','Range preparation applies only to an explicit scientific finishing branch.'))
    for section in ['registration','integration','crop_policy','spcc','composition','resources','selection_policy','output_intent']:
        if not isinstance(base.get(section),dict):
            errors.append(issue('type',section,section+' must be an object'))
    if errors:raise RecipeError(errors)
    # Validate nested containers before descriptors can replace a malformed
    # object with defaults. A supplied null/list is never a hidden reset.
    for section,keys in [('spcc',['responses','narrowband']),('selection_policy',[])]:
        for key in keys:
            if not isinstance(base[section].get(key),dict):
                errors.append(issue('type',section+'.'+key,key+' must be an object'))
    if base['spcc'].get('coordinates') is not None and not isinstance(base['spcc']['coordinates'],dict):
        errors.append(issue('type','spcc.coordinates','Coordinates must be an object or null'))
    for key in ['name','target']:
        if not isinstance(base.get(key),str):errors.append(issue('type',key,key+' must be text'))
    if errors:raise RecipeError(errors)
    for path,options in ENUMS.items():
        if '.' not in path and path in base and base[path] not in options:
            errors.append(issue('choice',path,'Unsupported '+path.replace('_',' ')))
    if not isinstance(base.get('composition'),dict) or not isinstance(base['composition'].get('mode'),str) or base['composition'].get('mode') not in MODES:
        errors.append(issue('choice','composition.mode','Choose a supported output composition'))
    for field in FIELDS:
        path=field['path']; item=get_path(base,path,field['default'])
        kind=field['type']
        if item is None:
            if field['default'] is not None:
                errors.append(issue('required',path,field['label']+' cannot be empty'))
            else:
                set_path(base,path,None)
            continue
        if kind=='number':
            try:
                if isinstance(item,bool) or (isinstance(item,str) and not item.strip()): raise ValueError()
                item=float(item)
                if not math.isfinite(item) or item<field.get('min',-math.inf) or item>field.get('max',math.inf): raise ValueError()
                if path in {'integration.group_size','crop_policy.margin_px','resources.threads','spcc.timeout_seconds','registration.sip_order','registration.solve_timeout_seconds'}:
                    if not item.is_integer():raise ValueError()
                    item=int(item)
                set_path(base,path,item)
            except (TypeError,ValueError):
                errors.append(issue('range',path,field['label']+' is outside its supported range'))
        elif kind=='boolean':
            if not isinstance(item,bool):errors.append(issue('type',path,field['label']+' must be true or false'))
        elif kind=='select':
            allowed=[x['value'] if isinstance(x,dict) else x for x in field['options']]
            if item not in allowed:errors.append(issue('choice',path,'Unsupported '+field['label'].lower()))
        elif not isinstance(item,str):
            errors.append(issue('type',path,field['label']+' must be text'))
    for key in ['inputs','calibration','groups','background_passes','finishing']:
        if not isinstance(base.get(key),list):errors.append(issue('type',key,key+' must be a list'))
    if errors:raise RecipeError(errors)
    if len(base['inputs'])>8 or len(base['background_passes'])>30 or len(base['finishing'])>30:
        raise RecipeError([issue('limit','recipe','Too many inputs or processing stages')])
    ids=set()
    for i,item in enumerate(base['inputs']):
        field=f'inputs.{i}'
        if not isinstance(item,dict):errors.append(issue('type',field,'Input must be an object'));continue
        item.setdefault('id','science-'+str(item.get('channel',i)))
        if not isinstance(item['id'],str) or not isinstance(item.get('channel'),str):
            errors.append(issue('type',field,'Input identity and channel must be text'));continue
        if item['id'] in ids:errors.append(issue('duplicate',field+'.id','Input identities must be unique'))
        ids.add(item['id'])
        frames=item.get('frame_ids')
        if not isinstance(frames,list) or len(frames)>2000 or any(not isinstance(x,str) for x in frames):
            errors.append(issue('type',field+'.frame_ids','Choose a list of catalog frame IDs'))
        elif len(set(frames))!=len(frames):errors.append(issue('duplicate',field+'.frame_ids','The same input file was selected twice'))
        state=item.get('declared_state',{})
        if not isinstance(state,dict):errors.append(issue('type',field+'.declared_state','Input state must be an object'));continue
        for k in ['processing_stage','signal_linearity','channel_layout']:
            if state.get(k) not in ENUMS[k]:errors.append(issue('choice',field+'.declared_state.'+k,'Declare '+k.replace('_',' ')))
        if not isinstance(item.get('provenance',{}),dict):errors.append(issue('type',field+'.provenance','State evidence must be an object'))
    if base['resources'].get('heavy_concurrency')!=1:
        errors.append(issue('resource_policy','resources.heavy_concurrency','Only one shared heavy stage is currently verified'))
    for i,cal in enumerate(base['calibration']):
        field=f'calibration.{i}'
        if not isinstance(cal,dict):errors.append(issue('type',field,'Calibration entry must be an object'));continue
        if not isinstance(cal.get('scope'),str):errors.append(issue('type',field+'.scope','Calibration scope must name an input channel or group'))
        if not isinstance(cal.get('overrides',[]),list):errors.append(issue('type',field+'.overrides','Metadata overrides must be a list'))
        for role in ['bias','dark','flat','darkflat']:
            setting=cal.get(role,{})
            if not isinstance(setting,dict):errors.append(issue('type',field+'.'+role,'Calibration role must be an object'));continue
            frames=setting.get('frame_ids',[])
            if not isinstance(frames,list) or len(frames)>1000 or any(not isinstance(x,str) for x in frames):
                errors.append(issue('type',field+'.'+role+'.frame_ids','Calibration frame IDs must be a list of text IDs'))
            elif len(set(frames))!=len(frames):errors.append(issue('duplicate',field+'.'+role,'The same calibration frame was selected twice'))
            if setting.get('kind','master') not in ['master','raw']:errors.append(issue('choice',field+'.'+role+'.kind','Choose raw frames or one master'))
    scopes=[x.get('scope') for x in base['calibration'] if isinstance(x,dict)]
    if len(set(map(str,scopes)))!=len(scopes):errors.append(issue('duplicate','calibration','Each calibration scope must occur once'))
    roi=base['crop_policy'].get('target_roi')
    if roi is not None:
        if not isinstance(roi,dict):errors.append(issue('type','crop_policy.target_roi','Target ROI must be a complete rectangle or null'))
        else:
            for key in ['x','y','width','height']:
                v=roi.get(key)
                if isinstance(v,bool) or not isinstance(v,(float,int)) or not math.isfinite(v) or int(v)!=v or v<(0 if key in ['x','y'] else 1):
                    errors.append(issue('range','crop_policy.target_roi.'+key,'Target ROI needs four integer source-array coordinates; width and height must be positive'))
                else:roi[key]=int(v)
    pass_ids=set()
    for i,bg in enumerate(base['background_passes']):
        field=f'background_passes.{i}'
        if not isinstance(bg,dict):errors.append(issue('type',field,'Background pass must be an object'));continue
        ident=bg.get('id')
        if not isinstance(ident,str) or not ident or ident in pass_ids:errors.append(issue('identity',field+'.id','Background passes need unique text identities'))
        else:pass_ids.add(ident)
        if bg.get('scope') not in ENUMS['background.scope']:errors.append(issue('choice',field+'.scope','Choose a supported background scope'))
        if not isinstance(bg.get('selector'),dict):errors.append(issue('type',field+'.selector','Background selector must be an object'))
        if bg.get('backend') not in ['siril','graxpert']:errors.append(issue('choice',field+'.backend','Choose actual GraXpert or Siril'))
        for key,lo,hi,default in [('smoothing',0,1,.9),('degree',1,4,1),('samples',4,100,20),('tolerance',.1,10,1)]:
            v=bg.get(key,default)
            try:
                if isinstance(v,bool):raise ValueError()
                v=float(v)
                if not math.isfinite(v) or not lo<=v<=hi or (key in ['degree','samples'] and int(v)!=v):raise ValueError()
                bg[key]=int(v) if key in ['degree','samples'] else v
            except (TypeError,ValueError):errors.append(issue('range',field+'.'+key,'Background '+key+' is outside its supported range'))
        if not isinstance(bg.get('model','1.0.1'),str):errors.append(issue('type',field+'.model','Model version must be text'))
    for i,operation in enumerate(base['finishing']):
        if not isinstance(operation,dict):errors.append(issue('type',f'finishing.{i}','Finishing operation must be an object'));continue
        if not isinstance(operation.get('parameters',{}),dict):errors.append(issue('type',f'finishing.{i}.parameters','Process parameters must be an object'))
        if not isinstance(operation.get('enabled',True),bool):errors.append(issue('type',f'finishing.{i}.enabled','Enabled must be true or false'))
        target=operation.get('target','main')
        if target not in ('main','L'):
            errors.append(issue('choice',f'finishing.{i}.target','Choose main or L as the processing target.'))
        elif target=='L' and (operation.get('process')!='AutoSTFHistogramTransformation' or base['workflow']!='finishing'
                or base['composition']['mode']!='LRGB' or base.get('processing_family','scientific')!='scientific'):
            errors.append(issue('finishing_target',f'finishing.{i}.target','Only automatic STF stretch may target the separate L in a scientific LRGB finishing branch.'))
    operation_ids=[op.get('id') for op in base['finishing'] if isinstance(op,dict) and op.get('id') is not None]
    if any(not isinstance(ident,str) or not ident.strip() for ident in operation_ids) or len(set(map(str,operation_ids)))!=len(operation_ids):
        errors.append(issue('identity','finishing','Provided operation identities must be unique nonempty text.'))

    for i,group in enumerate(base['groups']):
        field=f'groups.{i}'
        if not isinstance(group,dict):errors.append(issue('type',field,'Group must be an object'));continue
        if set(group)!={'id','input_id','frame_ids'}:errors.append(issue('group_membership',field,'Group fields must be exactly id, input_id and frame_ids'))
        for key in ['id','input_id']:
            if not isinstance(group.get(key),str) or not group[key].strip() or len(group[key])>200:
                errors.append(issue('group_membership',field+'.'+key,'Group and input identities must be nonempty text of at most 200 characters'))
        frames=group.get('frame_ids')
        if not isinstance(frames,list) or len(frames)<2 or any(not isinstance(fid,str) or not fid for fid in frames) or len(set(frames))!=len(frames):
            errors.append(issue('group_membership',field+'.frame_ids','A group needs at least two unique frame IDs'))
    matrix=base['composition'].get('matrix')
    n=len(MODES.get(base['composition'].get('mode'),[]))
    if matrix is not None:
        if not isinstance(matrix,list) or len(matrix)!=3 or any(not isinstance(row,list) or len(row)!=n or any(isinstance(x,bool) or not isinstance(x,(int,float)) or not math.isfinite(x) for x in row) for row in matrix):
            errors.append(issue('shape','composition.matrix',f'Custom mapping must contain three rows of {n} finite coefficients, ordered by the declared science channels'))
    if base['composition'].get('oxygen_policy') not in ['explicit_selection','equal','inverse_variance']:
        errors.append(issue('choice','composition.oxygen_policy','Choose a supported OIII contribution policy'))
    if base['crop_policy'].get('mode')!='common_valid':errors.append(issue('choice','crop_policy.mode','Only common valid coverage cropping is supported'))
    if errors:raise RecipeError(errors)
    # Absence is the canonical scientific default, preserving old v2 hashes
    # and persistent request identities when adding a distinct rendered family.
    family=base.get('processing_family','scientific')
    if family=='scientific':
        if base.get('processing_intent') not in (None,'') or base.get('required_features',[])!=[]:
            errors.append(issue('processing_family','processing_family','Rendered intent and required features apply only to the explicit rendered RGB family.'))
        else:
            for key in ('processing_family','processing_intent','required_features'):base.pop(key,None)
        if any(i.get('declared_state',{}).get('processing_stage')=='rendered' for i in base['inputs']):
            errors.append(issue('processing_family','inputs','Rendered images cannot be declared as ordinary scientific inputs.'))
    elif family=='rendered_rgb':
        _validate_rendered_shape(base,errors)
    else:
        errors.append(issue('processing_family','processing_family','Choose a supported processing family.'))
    if errors:raise RecipeError(errors)
    # Reject non-JSON/nonfinite objects anywhere, including optional provenance.
    try:canonical(base)
    except (ValueError,TypeError):raise RecipeError([issue('json','recipe','Recipe contains invalid or nonfinite JSON values')])
    return base


def _validate_rendered_shape(recipe,errors):
    """Typed intent only; positive TIFF/profile/native proof is separate."""
    def require(ok,field,message):
        if not ok:errors.append(issue('rendered_family',field,message))
    require(recipe['workflow']=='finishing','workflow','Rendered RGB uses its explicit finishing branch.')
    require(recipe.get('processing_intent')=='rendered_tone_compression','processing_intent','Declare the rendered tone-compression intent.')
    require(recipe.get('required_features')==['rendered_rgb_hdr_v1'],'required_features','This branch requires rendered_rgb_hdr_v1 support.')
    require(recipe['acquisition_mode']=='supplied_channels','acquisition_mode','Rendered RGB is an existing supplied image, not a detector acquisition mode.')
    inputs=recipe['inputs']
    require(len(inputs)==1,'inputs','Rendered HDR uses exactly one RGB image.')
    if len(inputs)==1:
        item=inputs[0]
        require(item.get('channel')=='image' and len(item.get('frame_ids',[]))<=1,'inputs','Rendered drafts allow one RGB source; validation requires a selected source.')
        require(item.get('role')=='rendered','inputs.0.role','Use the explicit rendered-image role.')
        require(item.get('declared_state')=={'processing_stage':'rendered','signal_linearity':'unknown','channel_layout':'RGB'},'inputs.0.declared_state','Keep rendered RGB and unknown scientific signal history; do not manufacture a nonlinear science declaration.')
    require(recipe['output_intent']=={'signal_linearity':'unknown','separate_l_rgb':False},'output_intent','Rendered output retains unknown scientific signal history.')
    for key in ('calibration','groups','background_passes'):
        require(recipe[key]==[],key,'Rendered HDR does not execute '+key.replace('_',' ')+'.')
    require(recipe['selection_policy']=={'policy':'retain_usable','excluded':[]},'selection_policy','Rendered HDR does not filter an exposure sequence.')
    # Compare canonical inert defaults. Descriptor normalization supplies the
    # explicit nullable response keys absent from the historical constructor.
    defaults=normalize_recipe(default_recipe());reg=defaults['registration'];reg['reference']='image'
    integration=defaults['integration'];integration.update(normalization='none',rejection='none')
    require(recipe['registration']==reg,'registration','Registration settings must remain inert in rendered HDR.')
    require(recipe['integration']==integration,'integration','Integration settings must remain inert in rendered HDR.')
    require(recipe['crop_policy']==defaults['crop_policy'],'crop_policy','Rendered HDR uses the full existing image without a crop or ROI.')
    require(recipe['spcc']==defaults['spcc'],'spcc','Rendered HDR does not perform or reinterpret photometric color calibration.')
    require(recipe['composition']=={**defaults['composition'],'mode':'RGB'},'composition','Rendered HDR does not remap scientific channels.')
    operations=recipe['finishing']
    require(len(operations)==1 and operations[0].get('process')=='HDRMultiscaleTransform' and operations[0].get('enabled',True) is True,'finishing','Select exactly one enabled HDRMultiscaleTransform experiment.')
    if len(operations)==1 and operations[0].get('process')=='HDRMultiscaleTransform':
        from pixinsight_adapter import normalize_parameters
        try:operations[0]['parameters']=normalize_parameters('HDRMultiscaleTransform',operations[0].get('parameters',{}))
        except (TypeError,ValueError) as exc:errors.append(issue('parameters','finishing.0.parameters',str(exc)))
    require(recipe['resources']==defaults['resources'],'resources','Only automatic native resources and one shared heavy stage are verified for this rendered family.')


def rendered_recipe(frame_id=None,*,name='',target='',parameters=None):
    """Explicit proposal constructor; no format/state inference or execution."""
    recipe=default_recipe()
    recipe.update(name=name or 'Rendered RGB · HDR experiment',target=target,workflow='finishing',
        processing_family='rendered_rgb',processing_intent='rendered_tone_compression',required_features=['rendered_rgb_hdr_v1'])
    recipe['inputs']=[{'id':'rendered-image','role':'rendered','channel':'image','frame_ids':[] if frame_id is None else [frame_id],
        'declared_state':{'processing_stage':'rendered','signal_linearity':'unknown','channel_layout':'RGB'},'provenance':{}}]
    recipe['background_passes']=[];recipe['registration']['reference']='image'
    recipe['integration'].update(normalization='none',rejection='none')
    recipe['composition']['mode']='RGB';recipe['output_intent']={'signal_linearity':'unknown','separate_l_rgb':False}
    recipe['finishing']=[{'id':'rendered-hdr','process':'HDRMultiscaleTransform','enabled':True,'parameters':deepcopy({} if parameters is None else parameters)}]
    return normalize_recipe(recipe)


def ui_schema(finishing_operations=None):
    return {'schema_version':VERSION,'default_recipe':default_recipe(),
            'rendered_default_recipe':rendered_recipe(),
            'enums':deepcopy(ENUMS),'modes':deepcopy(MODES),'fields':deepcopy(FIELDS),
            'finishing_operations':deepcopy(finishing_operations or []),
            'background_fields':[
                descriptor('smoothing','GraXpert smoothing','number',.9,min=0,max=1,step=.05),
                descriptor('model','Installed AI model','select','1.0.1',options=['1.0.1','1.0.0']),
                descriptor('provider','Execution provider','select','cpu',options=['cpu','coreml']),
                descriptor('degree','Siril polynomial degree','number',1,min=1,max=4,step=1),
                descriptor('samples','Background samples per line','number',20,min=4,max=100,step=1),
                descriptor('tolerance','Background sample tolerance','number',1,min=.1,max=10,step=.1)],
            'calibration_roles':['bias','dark','flat','darkflat'],
            'state_provenance_required':True}
