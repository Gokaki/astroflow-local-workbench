"""Explicit owned FITS publication profiles, never first-nonempty-HDU guessing."""
from pathlib import Path
from astropy.io import fits
from provenance import select_image_hdu


def image_representation(path, image_hdu=0):
    path=Path(path)
    if type(image_hdu) is not int or image_hdu not in (0,1):
        raise ValueError('Published image requires explicit HDU 0 or known lossless HDU 1')
    compressed=path.name.lower().endswith(('.fit.fz','.fits.fz','.fts.fz'))
    if image_hdu==0:
        if compressed or path.suffix.lower() not in {'.fit','.fits','.fts'}:
            raise ValueError('Primary FITS publication requires the primary storage profile')
        return {'image_hdu_index':0,'storage_profile':'primary_fits'}
    if not compressed:
        raise ValueError('HDU 1 publication requires the known lossless compressed FITS profile')
    with fits.open(path,mode='readonly',disable_image_compression=True,lazy_load_hdus=True) as hdus:
        if len(hdus)!=2 or not isinstance(hdus[1],fits.BinTableHDU) or hdus[0].header.get('NAXIS')!=0:
            raise ValueError('Expected empty primary plus one compressed image')
        h=hdus[1].header
        if h.get('ZIMAGE') is not True or h.get('ZBITPIX')!=-32 or h.get('ZCMPTYPE')!='GZIP_2':
            raise ValueError('Expected explicit GZIP2 Float32 compressed image')
        if any(k in hdus[1].columns.names for k in ('ZSCALE','ZZERO')):
            raise ValueError('Quantized floating images are outside the lossless publication profile')
    with fits.open(path,mode='readonly',memmap=False,lazy_load_hdus=True) as hdus:
        h=select_image_hdu(hdus,1).header
        if h.get('BSCALE',1)!=1 or h.get('BZERO',0)!=0:
            raise ValueError('Scaled compressed floating image is outside this profile')
    return {'image_hdu_index':1,'storage_profile':'gzip2_q0_f32'}
