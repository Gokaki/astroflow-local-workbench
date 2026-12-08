"""Independent star checks on the actually shared support of two panels."""
from pathlib import Path
import numpy as np
from astropy.io import fits
from astropy.wcs import WCS
from mosaic_output import valid_rectangle
from registration_qa import verify_registration
from provenance import atomic_json, sha256_file


def verify_overlap(job, panels, band, grid):
    crop = valid_rectangle([p['mask_path'] for p in panels], job.check_cancel)
    x, y, width, height = crop['array_rectangle']
    work = job.dir / 'mosaic_overlap' / band
    work.mkdir(parents=True, exist_ok=False)
    cropped = []
    for index, panel in enumerate(panels):
        job.check_cancel()
        if sha256_file(panel['image_path']) != panel['image_sha256']:
            raise ValueError('Projected image changed before overlap QA')
        path = work / ('panel' + str(index + 1) + '.fit')
        wcs = WCS(fits.Header(grid['wcs_header']), naxis=2).to_header(relax=True)
        wcs['CRPIX1'] -= x
        wcs['CRPIX2'] -= y
        header = fits.Header({'SIMPLE': True, 'BITPIX': -32, 'NAXIS': 2,
                              'NAXIS1': width, 'NAXIS2': height})
        header.extend(wcs)
        writer = fits.StreamingHDU(str(path), header)
        try:
            with fits.open(panel['image_path'], memmap=True) as source:
                for yy in range(y, y + height, 128):
                    job.check_cancel()
                    block = np.asarray(source[0].section[yy:min(yy + 128, y + height), x:x + width], dtype=np.float32)
                    if not np.isfinite(block).all():
                        raise ValueError('Nonfinite shared-support samples')
                    writer.write(block)
            if not writer.writecomplete:
                raise ValueError('Incomplete overlap QA crop')
        finally:
            writer.close()
        if sha256_file(panel['image_path']) != panel['image_sha256']:
            raise ValueError('Projected image changed across overlap QA')
        cropped.append(path)
    qa = verify_registration(cropped[0], cropped[1], work / 'stellar', cancel_event=job.cancel_event)
    qa['mosaic_overlap'] = {'band': band, 'crop': crop,
                             'grid_sha256': grid['sha256'],
                             'scope': 'Independent stars distributed within a common valid overlap rectangle; not the whole union or absolute astrometric accuracy.'}
    atomic_json(work / 'overlap-qa.json', qa, immutable=True)
    return qa
