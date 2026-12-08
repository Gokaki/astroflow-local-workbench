"""Standard-library-only contracts from the retained implementation."""
import ast
import copy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
import calibration_units
import schema
import workbench_config


class CoreContracts(unittest.TestCase):
    def test_unit_evidence_distinguishes_encoding_from_physical_units(self):
        cases = json.loads((ROOT / 'tests/fixtures/calibration_headers.json').read_text())
        for case in cases:
            with self.subTest(case=case['name']):
                observed = calibration_units.native_unit_evidence(case['header'], '.fits')
                self.assertEqual(observed['status'], case['expected'])

    def test_recipe_normalization_preserves_identity_and_rejects_bad_revision(self):
        recipe = schema.default_recipe()
        recipe['recipe_id'] = 'synthetic-hoo-contract'
        normalized = schema.normalize_recipe(recipe)
        self.assertEqual(normalized['recipe_id'], recipe['recipe_id'])
        self.assertEqual(schema.normalize_recipe(normalized), normalized)
        bad = copy.deepcopy(recipe)
        bad['revision'] = True
        with self.assertRaises(schema.RecipeError):
            schema.normalize_recipe(bad)

    def test_recipe_hash_tracks_scientific_intent(self):
        recipe = schema.default_recipe()
        changed = copy.deepcopy(recipe)
        changed['registration']['interpolation'] = 'linear'
        self.assertNotEqual(schema.recipe_hash(recipe), schema.recipe_hash(changed))

    def test_configurable_paths_require_no_filesystem_changes(self):
        with patch.dict(os.environ, {'ASTROFLOW_ARCHIVE': 'tests/fixtures'}):
            self.assertEqual(workbench_config.configured_path('ARCHIVE', 'inputs'), ROOT / 'tests/fixtures')

    def test_all_python_sources_compile_without_importing(self):
        for path in (ROOT / 'app').rglob('*.py'):
            with self.subTest(module=path.name):
                ast.parse(path.read_text(), filename=path.name)

    def test_legacy_service_main_is_disabled_before_any_operation(self):
        for filename in ['server.py', 'launcher.py']:
            tree = ast.parse((ROOT / 'app' / filename).read_text())
            main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
            self.assertIsInstance(main.body[0], ast.Raise)


if __name__ == '__main__':
    unittest.main()
