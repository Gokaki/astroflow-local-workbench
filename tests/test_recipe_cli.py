"""Recipe edits through the same CLI a reader uses; no processing backend."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
SOURCE=ROOT/'tests/fixtures/synthetic_hoo_recipe.json'


class RecipeCliChecks(unittest.TestCase):
    def run_cli(self,*args):
        return subprocess.run([sys.executable,'-B',str(ROOT/'scripts/inspect_recipe.py'),str(SOURCE),*map(str,args)],capture_output=True,text=True)

    def test_edit_save_and_plan_keep_original(self):
        before=hashlib.sha256(SOURCE.read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory() as temp:
            output=Path(temp)/'edited.json'
            result=self.run_cli('--summary','--set','resources.threads=2','--set','registration.interpolation="linear"','--plan','--output',output)
            self.assertEqual(result.returncode,0,result.stderr)
            response=json.loads(result.stdout);saved=json.loads(output.read_text())
            original=json.loads(SOURCE.read_text())
            self.assertEqual(saved['recipe_id'],original['recipe_id'])
            self.assertEqual(saved['revision'],original['revision']+1)
            self.assertEqual(saved['resources']['threads'],2)
            self.assertEqual(saved['registration']['interpolation'],'linear')
            self.assertEqual(len(response['changes']),2)
            self.assertFalse(response['summary']['processing_started'])
            self.assertIn('nodes',response['plan'])
            again=self.run_cli('--output',output)
            self.assertEqual(again.returncode,2)
            self.assertEqual(json.loads(output.read_text()),saved)
        self.assertEqual(hashlib.sha256(SOURCE.read_bytes()).hexdigest(),before)

    def test_filtered_fields_explain_resource_bounds(self):
        result=self.run_cli('--summary','--fields','resources')
        self.assertEqual(result.returncode,0,result.stderr)
        fields=json.loads(result.stdout)['fields']
        self.assertEqual({field['path'] for field in fields},{'resources.threads','resources.siril_memory_ratio'})
        self.assertTrue(all('min' in field and 'max' in field for field in fields))

    def test_unknown_path_and_invalid_value_do_not_save(self):
        with tempfile.TemporaryDirectory() as temp:
            output=Path(temp)/'new-folder'/'bad.json'
            for value in ['resources.threds=2','resources.threads=1000','resources.threads=NaN','registration.interpolation=linear']:
                with self.subTest(value=value):
                    result=self.run_cli('--set',value,'--output',output)
                    self.assertEqual(result.returncode,2)
                    self.assertNotIn('Traceback',result.stderr)
                    self.assertFalse(output.parent.exists())

    def test_same_value_keeps_revision_and_reports_no_change(self):
        original=json.loads(SOURCE.read_text())
        result=self.run_cli('--set','resources.threads=null')
        self.assertEqual(result.returncode,0,result.stderr)
        response=json.loads(result.stdout)
        self.assertEqual(response['recipe']['revision'],original['revision'])
        self.assertEqual(response['changes'],[])
        self.assertTrue(response['summary']['warnings'])

    def test_duplicate_assignment_is_explicit(self):
        result=self.run_cli('--set','resources.threads=2','--set','resources.threads=4')
        self.assertEqual(result.returncode,2)
        self.assertIn('assigned more than once',result.stderr)


if __name__=='__main__':unittest.main()
