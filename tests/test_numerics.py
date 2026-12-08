"""Small synthetic numeric and FITS cases; no native hosts or real images."""
import json
import hashlib
import os
from pathlib import Path
import sys
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
import schema
import numpy as np
from astropy.io import fits
from mosaic_affine_geometry import affine
from mosaic_anchor_geometry import projective, projective_bounds
from provenance import image_statistics, sha256_file
from catalog import image_header, describe


class NumericalContracts(unittest.TestCase):
    def test_schema_api_serializes_without_backend(self):
        result = schema.ui_schema()
        self.assertEqual(result['schema_version'], 2)
        json.dumps(result, allow_nan=False)

    def test_affine_requires_invertible_orientation_preserving_mapping(self):
        matrix = np.array([[2., 0., 4.], [0., 2., 6.], [0., 0., 2.]])
        np.testing.assert_array_equal(affine(matrix), matrix / 2)
        for bad in [np.diag([-1., 1., 1.]), np.diag([0., 1., 1.]), np.full((3, 3), np.nan)]:
            with self.assertRaises(ValueError):
                affine(bad)

    def test_projective_bounds_enclose_translation_and_reject_pole(self):
        transform = np.array([[1., 0., 2.], [0., 1., -3.], [0., 0., 1.]])
        points = np.array([[0., 0.], [4., 5.], [2., 3.]])
        np.testing.assert_allclose(projective(transform, points), points + [2, -3])
        bounds = projective_bounds(transform, ((0., 4.), (0., 5.)), positive_denominator=True)
        self.assertLessEqual(bounds[0][0], 2.)
        self.assertGreaterEqual(bounds[0][1], 6.)
        pole = np.array([[1., 0., 0.], [0., 1., 0.], [1., 0., -2.]])
        with self.assertRaises(ValueError):
            projective_bounds(pole, ((0., 4.), (0., 5.)))

    def test_synthetic_fits_signed_range_metadata_and_original_digest(self):
        folder = ROOT / '.local/test-artifacts' / uuid.uuid4().hex
        folder.mkdir(parents=True)
        path = folder / 'synthetic-signed.fits'
        pixels = np.array([[-0.25, 0., 0.25], [0.5, 1., 1.5]], dtype=np.float32)
        hdu = fits.PrimaryHDU(pixels)
        hdu.header['IMAGETYP'] = 'Flat Frame'
        hdu.header['FILTER'] = 'H'
        hdu.writeto(path)
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        stats = image_statistics(path, rows=1)
        self.assertEqual(stats['minimum'], -0.25)
        self.assertEqual(stats['maximum'], 1.5)
        self.assertAlmostEqual(stats['mean'], float(pixels.astype(np.float64).mean()))
        self.assertEqual(describe(path)['role'], 'flat')
        self.assertEqual(image_header(path)['FILTER'], 'H')
        self.assertEqual(sha256_file(path), before)


if __name__ == '__main__':
    unittest.main()
