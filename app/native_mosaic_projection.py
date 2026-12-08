"""Offline renderer: installed MBC geometry + unmodified native WarpImage.
No native launch, source-image read, settings read/write or application mutation.
"""
from workbench_config import configured_path
from pathlib import Path
import hashlib,json,re

ROOT=configured_path('PI_ADP', 'unconfigured/pi-adp')
KEYS=tuple('panel%d_%s'%(p,b) for p in (1,2) for b in ('L','R','G','B'))
PINNED_VENDOR_SOURCES={str(ROOT / 'MosaicByCoordinates.js'): '2084958e24c44115ecc856e4ab3bf159b5b13eafcf5ad38a9ca6d83bb4e7d249', str(ROOT / 'WCSmetadata.jsh'): 'bf8515e0c2f3c6883c311dba3ba34ff34004d8ebb4f5959837da15c83eb43c26', str(ROOT / 'WarpImage.js'): 'fce98a982e10c98f2959044fef9c55d772c811e3663ac61fe19d85316d9f83f0', str(ROOT / 'Projections.js'): 'c814da3de47e55563dee8fc5715b668da528f3db80886c872700e77be7a9c476'}

def _digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()

def vendor_sources():
    names=('MosaicByCoordinates.js','WCSmetadata.jsh','WarpImage.js','Projections.js')
    return {str(ROOT/n):_digest(ROOT/n) for n in names}

def _engine_text():
    path=ROOT/'MosaicByCoordinates.js';source=path.read_text()
    start=source.index('function MosaicByCoordinatesEngine()')
    end=source.index('MosaicByCoordinatesEngine.prototype = new ObjectWithSettings;',start)
    end+=len('MosaicByCoordinatesEngine.prototype = new ObjectWithSettings;')
    license_end=source.index('*/')+2
    engine=source[start:end]
    # Admit exactly this installed 1.3.3 API. Never silently strip/eval main().
    if '#define VERSION "1.3.3"' not in source or source.count('function MosaicByCoordinatesEngine()')!=1:
        raise ValueError('Unsupported MBC source/API')
    return source[:license_end],engine,{'path':str(path),'sha256':_digest(path),
        'first_line':source[:start].count('\n')+1,'last_line':source[:end].count('\n')+1,
        'extracted_sha256':hashlib.sha256(engine.encode()).hexdigest(),
        'adaptation':'Exact BSD-licensed engine constructor/prototype excerpt with full upstream license; no GUI/main included; no mathematical edits.'}

def render_native_mbc(config):
    """Return JS text + source manifest. Caller writes and invokes via Job.command.

    config: output_dir absolute/fresh, items exact KEYS each {key,path,source_sha256,
    width,height}; optional max_output_pixels (default250M). No image stat/open here.
    Root caller owns source authority/wholeSHA/admission/cancel/disk/publication.
    """
    if not isinstance(config,dict) or set(config)-{'items','output_dir','max_output_pixels'}:
        raise ValueError('Unknown MBC config fields')
    items=config.get('items')
    if not isinstance(items,list) or len(items)!=8:raise ValueError('Exactly eight inputs required')
    seen=set();paths=set();normal=[]
    for item in items:
        if not isinstance(item,dict) or set(item)!={'key','path','source_sha256','width','height'}:
            raise ValueError('Exact typed source descriptor required')
        k=item['key'];p=item['path']
        if k not in KEYS or k in seen:raise ValueError('Unique panel1/2 LRGB keys required')
        if not isinstance(p,str) or not Path(p).is_absolute() or Path(p).suffix.lower()!='.xisf' or p in paths:
            raise ValueError('Distinct canonical absolute original-XISF paths required')
        if not isinstance(item['source_sha256'],str) or not re.fullmatch('[0-9a-f]{64}',item['source_sha256']):
            raise ValueError('Caller canonical source seal required')
        if any(type(item[d]) is not int or item[d]<=8 for d in ('width','height')):
            raise ValueError('Source geometry larger than erosion margin required')
        seen.add(k);paths.add(p);normal.append(dict(item))
    normal.sort(key=lambda x:KEYS.index(x['key']))
    output=config.get('output_dir')
    if not isinstance(output,str) or not Path(output).is_absolute() or output=='/':raise ValueError('Absolute owned fresh output dir required')
    cap=config.get('max_output_pixels',250_000_000)
    if type(cap) is not int or not 0<cap<=250_000_000:raise ValueError('Positive bounded output-pixel limit required')
    observed=vendor_sources()
    if observed!=PINNED_VENDOR_SOURCES:raise ValueError('Installed vendor source changed; review before rendering')
    license_text,engine,extraction=_engine_text();manifest={'vendor_sources':vendor_sources(),'engine_excerpt':extraction,
        'science_interpolation':'PJSR Interpolation_Lanczos3 (4), deringing threshold0.3',
        'mask_interpolation':'PJSR Interpolation_NearestNeighbor (0)',
        'mask_scope':'available integrated-master array eroded4source pixels, independently reprojected NN; not all-original-exposure or native full-kernel certification',
        'source_preparation_only':True}
    c={'items':normal,'output_dir':output,'max_output_pixels':cap,'source_manifest':manifest}
    prefix='''// Generated wrapper; vendor application files remain unchanged.
// This product is based on software from the PixInsight project, developed
// by Pleiades Astrophoto and its contributors (https://pixinsight.com/).
#define SETTINGS_MODULE "MosaicByCoordinates"
#include <pjsr/DataType.jsh>
#include <pjsr/Interpolation.jsh>
#include <pjsr/UndoFlag.jsh>
#include "__ASTROFLOW_PI_ADP__/WCSmetadata.jsh"
#include "__ASTROFLOW_PI_ADP__/WarpImage.js"
function ErrorPolicy(){}
ErrorPolicy.prototype.Continue=0;ErrorPolicy.prototype.Abort=1;ErrorPolicy.prototype.Ask=2;
'''
    body=(Path(__file__).parent/'native_mbc_body.js').read_text()
    prefix=prefix.replace('__ASTROFLOW_PI_ADP__', str(ROOT))
    script=prefix+'\n'+license_text+'\n// Upstream engine excerpt is byte-exact below.\n'+engine+'\n'+body+'\nrunMBC('+json.dumps(c,ensure_ascii=True,allow_nan=False,separators=(',',':'))+');\n'
    return {'script':script,'manifest':manifest,'config':c}
