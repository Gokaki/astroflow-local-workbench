"""Discovery hints stay configurable and cannot override acquisition metadata."""
import json
import os
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
import catalog


class DiscoveryAliases(unittest.TestCase):
    def infer(self, path, config=None):
        with patch.dict(os.environ, {'ASTROFLOW_DISCOVERY_ALIASES': json.dumps(config or {})}):
            return catalog.discovery_role(path)

    def test_english_filename_precedes_parent_hint(self):
        self.assertEqual(self.infer('/observations/bias/frame_flat.fits'), 'flat')
        self.assertEqual(self.infer('/observations/light/master_dark_flat.fits'), 'darkflat')

    def test_explicit_alias_matches_a_parent(self):
        config = {'roles': {'bias': ['zero-counts']}}
        self.assertEqual(self.infer('/observations/zero-counts/session/frame.fits', config), 'bias')
        self.assertIsNone(self.infer('/observations/zero-counts/session/frame.fits'))

    def test_broad_archive_category_can_be_excluded(self):
        config = {'ignored_parent_names': ['calibration-dark-flat-bias']}
        self.assertIsNone(self.infer('/calibration-dark-flat-bias/session/frame.fits', config))
        self.assertEqual(self.infer('/calibration-dark-flat-bias/flat/frame.fits', config), 'flat')

    def test_aliases_cannot_ambiguously_assign_roles(self):
        for config in [{'roles': {'bias': ['zeros'], 'dark': ['ZEROS']}},
                       {'roles': {'bias': ['zeros'], 'dark': ['covered']}}]:
            with self.assertRaises(ValueError):
                self.infer('/observations/zeros/covered/frame.fits', config)

    def test_invalid_configuration_fails(self):
        for config in [[], {'roles': {'unknown': ['x']}}, {'roles': {'bias': 'zeros'}},
                       {'ignored_parent_names': [42]}, {'other': []}]:
            with self.assertRaises(ValueError):
                with patch.dict(os.environ, {'ASTROFLOW_DISCOVERY_ALIASES': json.dumps(config)}):
                    catalog.discovery_role('/frame.fits')
        with patch.dict(os.environ, {'ASTROFLOW_DISCOVERY_ALIASES': '{'}):
            with self.assertRaises(json.JSONDecodeError):
                catalog.discovery_role('/frame.fits')

    def test_english_hints_precede_aliases_within_the_same_level(self):
        self.assertEqual(self.infer('/images/frame_flat.fits', {'roles': {'bias': ['frame_flat.fits']}}), 'flat')
        self.assertEqual(self.infer('/darkflat/zeros/frame.fits', {'roles': {'bias': ['zeros']}}), 'darkflat')

    def test_raw_json_duplicate_keys_are_rejected(self):
        for raw in ['{"roles":{"bias":["zeros"]},"roles":{"dark":["zeros"]}}',
                    '{"roles":{"bias":["zeros"],"bias":["covered"]}}']:
            with patch.dict(os.environ, {'ASTROFLOW_DISCOVERY_ALIASES': raw}):
                with self.assertRaisesRegex(ValueError, 'Duplicate'):
                    catalog.discovery_role('/zeros/frame.fits')

    def test_acquisition_header_wins_over_names(self):
        state = {'signal_linearity': 'unknown', 'scope': 'synthetic header-only test',
                 'calibration_unit_evidence': {'status': 'unknown'}}
        with patch.dict(os.environ, {'ASTROFLOW_DISCOVERY_ALIASES': json.dumps({'roles': {'bias': ['zeros']}})}):
            record = catalog.describe('/zeros/flat.fits', primary_header={'IMAGETYP': 'Dark Frame'},
                                      state_evidence=state, source_stat=SimpleNamespace(st_size=0))
        self.assertEqual(record['role'], 'dark')
        self.assertEqual(record['metadata_evidence']['role']['origin'], 'header')


if __name__ == '__main__':
    unittest.main()
