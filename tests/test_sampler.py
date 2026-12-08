"""Compiled analytic sampler checks on synthetic arrays."""
from pathlib import Path
import sys
import unittest
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
from analytic_sampler import AnalyticSampler, SamplingError
LIBRARY = ROOT / '.local/native' / ('libanalytic_lanczos4.dylib' if sys.platform == 'darwin' else 'libanalytic_lanczos4.so')


@unittest.skipUnless(LIBRARY.is_file(), 'Run python3 scripts/build_sampler.py first')
class SamplerContracts(unittest.TestCase):
    def setUp(self):
        self.sampler = AnalyticSampler(LIBRARY)
        self.image = np.full((16, 16), -0.25, dtype=np.float32)
        self.mask = np.ones((16, 16), dtype=np.uint8)
        self.x = np.array([7., 7.5], dtype=np.float64)
        self.y = np.array([7., 7.5], dtype=np.float64)

    def test_signed_values_and_endian_orders(self):
        for dtype in ['<f4', '>f4']:
            output, valid = self.sampler.sample(self.image.astype(dtype), self.mask, self.x, self.y, output_rows=1)
            np.testing.assert_array_equal(valid, [1, 1])
            np.testing.assert_allclose(output, [-0.25, -0.25], rtol=0, atol=1e-7)

    def test_partial_kernel_has_no_valid_output(self):
        self.mask[4, 4] = 0
        _, valid = self.sampler.sample(self.image, self.mask, self.x, self.y, output_rows=1)
        np.testing.assert_array_equal(valid, [0, 0])

    def test_nonbinary_mask_rejected(self):
        self.mask[4, 4] = 2
        with self.assertRaises(SamplingError):
            self.sampler.sample(self.image, self.mask, self.x, self.y, output_rows=1)

    def test_nonfinite_supported_science_rejected(self):
        self.image[4, 4] = np.nan
        with self.assertRaises(SamplingError):
            self.sampler.sample(self.image, self.mask, self.x, self.y, output_rows=1)


if __name__ == '__main__':
    unittest.main()
