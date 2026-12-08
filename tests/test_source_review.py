"""Focused regressions for the path-conversion source review."""
import copy
from contextlib import nullcontext
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
import workbench_config as config
import catalog
import engine
import native_ownership
import pixinsight_adapter as pi
import provenance
import resources
import server
from shared_geometry_resume import _geometry_dependencies, GEOMETRY_APP


class SourceReviewContracts(unittest.TestCase):
    def test_empty_paths_cannot_expand_to_checkout(self):
        for raw in ['', ' ', 'inputs\nextra']:
            with self.subTest(value=repr(raw)), patch.dict(os.environ, {'ASTROFLOW_ARCHIVE': raw}):
                with self.assertRaises(ValueError):
                    config.configured_path('ARCHIVE', 'inputs')

    def test_vendor_include_roots_reject_code_delimiters(self):
        for raw in ['vendor"directory', 'vendor\\directory']:
            with self.subTest(value=raw), patch.dict(os.environ, {'ASTROFLOW_PI_ADP': raw}):
                with self.assertRaises(ValueError):
                    config.configured_path('PI_ADP', 'unconfigured/pi-adp')

    def test_relative_registries_ignore_current_directory(self):
        with patch.dict(os.environ, {'ASTROFLOW_RETAINED_REGISTRIES': 'tests/fixtures'}):
            self.assertEqual(config.configured_registries(), (ROOT / 'tests/fixtures',))
        for raw in ['tests/fixtures' + os.pathsep, 'tests/fixtures' + os.pathsep + 'tests/fixtures']:
            with patch.dict(os.environ, {'ASTROFLOW_RETAINED_REGISTRIES': raw}):
                with self.assertRaises(ValueError):
                    config.configured_registries()

    def test_native_admission_missing_config_records_failure_before_inspection(self):
        saved = []
        with patch.object(resources._DEPTH, 'value', 1, create=True), patch.object(resources, 'RETAINED_NATIVE_REGISTRIES', ()), patch.object(provenance, 'atomic_json', lambda path, value, **kw: saved.append(copy.deepcopy(value))), patch.object(native_ownership, 'unresolved_native_records') as inspect:
            with self.assertRaisesRegex(RuntimeError, 'configuration is required'):
                resources.retained_native_admission(ROOT / '.local/not-written.json')
            inspect.assert_not_called()
        self.assertEqual(saved[0]['status'], 'failed')

    def test_native_admission_keeps_unknown_process_blocking(self):
        folder = ROOT / 'tests/fixtures'
        with patch.object(resources._DEPTH, 'value', 1, create=True), patch.object(resources, 'RETAINED_NATIVE_REGISTRIES', (folder,)), patch.object(Path, 'is_dir', return_value=True), patch.object(provenance, 'atomic_json'), patch.object(native_ownership, 'unresolved_native_records', return_value=[{'job_id': 'synthetic-unknown'}]):
            with self.assertRaisesRegex(RuntimeError, 'live or unknown'):
                resources.retained_native_admission(ROOT / '.local/not-written.json')

    def test_archive_preparation_uses_the_same_missing_config_guard(self):
        with patch.object(resources, 'RETAINED_NATIVE_REGISTRIES', ()), patch.object(resources, 'heavy_stage', return_value=nullcontext()), patch.object(native_ownership, 'unresolved_native_records') as inspect:
            with self.assertRaisesRegex(RuntimeError, 'configuration is required'):
                with server.archive_resource_context('synthetic', None, None):
                    self.fail('Archive payload must remain blocked')
            inspect.assert_not_called()

    def test_symlink_input_and_output_cannot_escape_roots(self):
        scratch = ROOT / '.local/source-review' / uuid.uuid4().hex
        allowed = scratch / 'allowed'
        outside = scratch / 'outside'
        allowed.mkdir(parents=True)
        outside.mkdir()
        source = outside / 'not-an-image.fit'
        source.write_bytes(b'synthetic path admission only')
        alias = allowed / 'input.fit'
        alias.symlink_to(source)
        request = {'mode': 'Mono', 'input_stage': 'integrated', 'channels': [{'name': 'L', 'lights': [str(alias)]}], 'options': {'background': False}}
        with patch.object(engine, 'describe') as decode:
            result = engine.validate(request, allowed_roots=[allowed])
            decode.assert_not_called()
        self.assertTrue(any('outside imported folders' in error for error in result['errors']))
        output_alias = scratch / 'archive-link'
        output_alias.symlink_to(outside, target_is_directory=True)
        with patch.object(pi, 'ARCHIVE', outside.resolve()):
            with self.assertRaisesRegex(ValueError, 'original astronomy archive'):
                pi._safe_output(output_alias / 'new.fit')

    def test_discovery_default_and_explicit_override(self):
        with patch.object(catalog, 'DISCOVERY_ROOT', ROOT / 'tests/fixtures'):
            self.assertEqual(catalog.scan()['roots'], [str(ROOT / 'tests/fixtures')])
            self.assertEqual(catalog.scan([ROOT / 'tests'])['roots'], [str(ROOT / 'tests')])

    def test_geometry_filter_uses_source_directory_not_runtime_workspace(self):
        mapping = {str(ROOT / 'app' / name): 'a' * 64 for name in GEOMETRY_APP}
        mapping[str(ROOT / 'app/non-geometry-module.py')] = 'b' * 64
        result = _geometry_dependencies(mapping, ROOT / '.local')
        self.assertNotIn(str(ROOT / 'app/non-geometry-module.py'), result)
        self.assertEqual(len(result), len(GEOMETRY_APP))

    def test_mismatched_profile_is_rejected_before_reading_settings(self):
        with patch.object(pi, 'RC_PROFILE', ROOT / 'tests/fixtures/unrelated.settings'), patch.object(pi.ET, 'parse') as parse:
            with self.assertRaisesRegex(ValueError, 'instance001'):
                pi.profile_readiness('BlurXTerminator')
            parse.assert_not_called()


if __name__ == '__main__':
    unittest.main()
