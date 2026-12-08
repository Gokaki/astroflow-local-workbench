"""Local WCS route checks; native commands are captured, never executed."""
import ast
import contextlib
import hashlib
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import numpy as np
from astropy.io import fits
from astropy.wcs import WCS
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
import engine
import schema
import astrometric_registration as registration
import mosaic_anchor_projection as anchors
import mosaic_projection as mosaic

class LocalWcsRoutes(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)

    def image(self,name='source.fit',sip=False,wcs=True):
        h=fits.Header()
        if wcs:
            w=WCS(naxis=2);w.wcs.ctype=['RA---TAN','DEC--TAN'];w.wcs.crval=[10.,20.];w.wcs.crpix=[4.,4.];w.wcs.cdelt=[-.001,.001]
            h=w.to_header()
            if sip:
                h['CTYPE1']='RA---TAN-SIP';h['CTYPE2']='DEC--TAN-SIP';h['A_ORDER']=2;h['B_ORDER']=2;h['A_2_0']=0.;h['B_0_2']=0.
        h['FOCALLEN']=500.;h['XPIXSZ']=3.;h['YPIXSZ']=3.
        path=self.root/name;fits.writeto(path,np.arange(64,dtype=np.float32).reshape(8,8),h)
        return path

    def job(self):
        return SimpleNamespace(dir=self.root,config={'mode':'RGB'},options={'sensor':'local sensor','red_filter':'R','green_filter':'G','blue_filter':'B'},cancel_event=None,quality_warnings=[],
            spectral_sources=lambda:[self.root],remember_spectral_source=Mock(),log=Mock(),check_cancel=Mock())

    def test_spcc_missing_wcs_fails_before_native_or_catalog(self):
        source=self.image(wcs=False);job=self.job();job.siril=Mock(side_effect=AssertionError('native call'))
        with patch('spectral_catalog.ensure_catalog',side_effect=AssertionError('catalog call')):
            with self.assertRaisesRegex(ValueError,'already-solved local FITS'):engine.Job.spcc(job,source)
        job.siril.assert_not_called()

    def test_spcc_valid_wcs_uses_local_catalog_and_preserves_fit_route(self):
        source=self.image();before=hashlib.sha256(source.read_bytes()).hexdigest();job=self.job();calls=[]
        def native(label,commands):
            calls.append((label,commands));folder=self.root/'captured';folder.mkdir()
            (self.root/'products').mkdir()
            shutil.copyfile(source,self.root/'products'/'RGB_SPCC_linear.fit')
            (folder/'siril.log').write_text('Found a solution for color calibration using 25 stars\nAfter renormalization, the following coefficients are applied\nWhite balance factors:\nK0: 1.1 K1: 1.0 K2: 0.9\n')
            return folder
        job.siril=native
        catalog={'directory':self.root/'catalog','required_chunks':[0],'manifest_path':self.root/'catalog'/'manifest.json'}
        with patch('spectral_catalog.ensure_catalog',return_value=catalog) as prepare,patch.object(engine,'verify_image',return_value={'finite':True}):
            output=engine.Job.spcc(job,source)
        self.assertTrue(output.is_file());self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),before)
        self.assertEqual([label for label,_ in calls],['SPCC_local'])
        commands='\n'.join(calls[0][1]);self.assertIn('-catalog=localgaia',commands);self.assertIn(str(source),commands)
        self.assertNotIn('platesolve',commands);self.assertNotIn('online',commands)
        self.assertNotIn('allow_download',prepare.call_args.kwargs)

    def test_registration_missing_local_records_stops_before_native(self):
        job=self.job();job.siril=Mock(side_effect=AssertionError('native call'))
        with self.assertRaisesRegex(ValueError,'local_registration_sequence'):
            registration.align_channels(job,{'R':self.image('R.fit',sip=True),'G':self.image('G.fit',sip=True)},'R')
        job.siril.assert_not_called()

    def test_registration_local_wcs_remaps_without_solving(self):
        channels={'R':self.image('R.fit',sip=True),'G':self.image('G.fit',sip=True)}
        sequence=self.root/'local.seq';sequence.write_text("S 'colors_' 1 2 2 5 0 0\nI 1 1\nI 2 1\nR0 1\nR0 2\n")
        job=self.job();job.options.update(local_registration_sequence=str(sequence),sip_order=2);calls=[]
        def native(label,commands,**kw):
            calls.append((label,commands));working=self.root/'astrometric_alignment'/'working_sequence'
            for i in (1,2):
                with fits.open(working/f'colors_{i:05d}.fit') as hdus:
                    h=hdus[0].header.copy();h['CTYPE1']='RA---TAN';h['CTYPE2']='DEC--TAN'
                    for key in list(h):
                        if key.startswith(('A_','B_')):del h[key]
                    fits.writeto(working/f'r_colors_{i:05d}.fit',hdus[0].data,h)
            folder=self.root/'native-log';folder.mkdir();(folder/'siril.log').write_text('undistortion will be applied')
            return folder
        job.siril=native
        with patch.object(registration,'heavy_stage',side_effect=lambda **kw:contextlib.nullcontext()),patch.object(registration,'require_disk'):
            result=registration.align_channels(job,channels,'R')
        self.assertEqual(set(result),set(channels));self.assertEqual([x[0] for x in calls],['sip_apply'])
        self.assertNotIn('platesolve',str(calls));self.assertNotIn('online',str(calls))

    def test_mosaic_missing_local_sequence_fails_before_admission_or_native(self):
        job=self.job();job.siril=Mock(side_effect=AssertionError('native call'))
        images={'p1':self.image('p1.fit',sip=True),'p2':self.image('p2.fit',sip=True)}
        with self.assertRaisesRegex(ValueError,'local_mosaic_registration_sequence'):
            mosaic.project_union(job,images,reference='p1',source_domains={key:{} for key in images})
        job.siril.assert_not_called()

    def test_local_anchor_reads_existing_sip_without_native_call(self):
        job=self.job();job.siril=Mock(side_effect=AssertionError('native call'))
        result=anchors.solve_new_l_basis(job,{'panel1_L':self.image('L1.fit',sip=True),'panel2_L':self.image('L2.fit',sip=True)})
        self.assertEqual(set(result['anchors']),{'panel1','panel2'});job.siril.assert_not_called()
        self.assertEqual(result['status'],'local_wcs_validated_pending_geometry')

    def test_policy_defaults_and_entire_source_have_no_acquisition_command(self):
        self.assertEqual(schema.default_recipe()['spcc']['catalog_policy'],'verified_local')
        field=next(x for x in schema.FIELDS if x['path']=='spcc.catalog_policy')
        self.assertEqual(field['options'],['verified_local'])
        for source in (ROOT/'app').glob('*.py'):
            tree=ast.parse(source.read_text())
            for node in ast.walk(tree):
                if isinstance(node,ast.Constant) and isinstance(node.value,str):
                    value=node.value.strip().lower()
                    self.assertNotEqual(value,'online',str(source))
                    self.assertFalse(value.startswith(('seqplatesolve ','platesolve ')),str(source))

if __name__=='__main__':unittest.main()
