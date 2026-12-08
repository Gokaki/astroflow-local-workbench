"""Local catalog checks with synthetic bytes; no native application execution."""
import contextlib
import hashlib
import json
from pathlib import Path
import socket
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
import numpy as np
import spectral_catalog as spectral
import shared_panel_astrometry as shared

class LocalCatalogContracts(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)

    def chunk(self):
        source=self.root/'source';source.mkdir()
        header=bytearray(128);header[48:53]=bytes((3,8,2,1,1))
        struct.pack_into('<III',header,53,0,0,16383)
        body=bytes(header)+np.zeros(16384,dtype='<u4').tobytes()
        path=source/spectral.chunk_name(0);path.write_bytes(body)
        return source,path,hashlib.sha256(body).hexdigest()

    def cone(self):
        return patch.object(spectral,'required_chunks',return_value={'required_chunks':[0]})

    def test_missing_directory_creates_no_output(self):
        with self.cone(),patch.object(socket.socket,'connect',side_effect=AssertionError('network')):
            with self.assertRaisesRegex(spectral.CatalogError,'Existing local catalog directories'):
                spectral.ensure_catalog(0.,0.,1.,self.root/'out',source_directories=[])
        self.assertFalse((self.root/'out').exists())

    def test_legacy_option_cannot_enable_acquisition(self):
        source=self.root/'empty';source.mkdir()
        with self.cone(),patch.object(socket.socket,'connect',side_effect=AssertionError('network')):
            with self.assertRaisesRegex(spectral.CatalogError,'already-local'):
                spectral.ensure_catalog(0.,0.,1.,self.root/'out',source_directories=[source],allow_download=True)
        self.assertFalse((self.root/'out').exists())

    def test_copy_preserves_original_and_existing_output(self):
        source,path,sha=self.chunk()
        with self.cone(),patch.dict(spectral.OFFICIAL_SHA256,{0:sha}),patch.object(spectral,'heavy_stage',side_effect=lambda **kw:contextlib.nullcontext()),patch.object(spectral,'require_disk'),patch.object(socket.socket,'connect',side_effect=AssertionError('network')):
            result=spectral.ensure_catalog(0.,0.,1.,self.root/'out',source_directories=[source])
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),sha)
            self.assertEqual((result['directory']/path.name).read_bytes(),path.read_bytes())
            self.assertTrue(json.loads(result['manifest_path'].read_text())['local_inputs_only'])
            with self.assertRaises(FileExistsError):
                spectral.ensure_catalog(0.,0.,1.,self.root/'out',source_directories=[source])

    def test_format_and_digest_rejection(self):
        _,path,sha=self.chunk()
        with patch.dict(spectral.OFFICIAL_SHA256,{0:sha}):
            self.assertEqual(spectral.validate_chunk(path,0)['records'],0)
            data=bytearray(path.read_bytes());data[48]=4;path.write_bytes(data)
            with self.assertRaisesRegex(spectral.CatalogError,'identity is incompatible'):spectral.validate_chunk(path,0)
            data[48]=3;data[0]=1;path.write_bytes(data)
            with self.assertRaisesRegex(spectral.CatalogError,'SHA256'):spectral.validate_chunk(path,0)

    def test_coverage_periodicity_and_invalid_cones(self):
        a=spectral.required_chunks(10.,20.,.1);b=spectral.required_chunks(370.,20.,.1)
        self.assertEqual(a['required_chunks'],b['required_chunks'])
        self.assertTrue(a['required_chunks']);self.assertTrue(all(0<=k<48 for k in a['required_chunks']))
        for values in [(0.,91.,1.),(0.,0.,0.),(float('nan'),0.,1.)]:
            with self.assertRaises(ValueError):spectral.required_chunks(*values)

    def packet(self):
        catalog=self.root/'reference.csv';catalog.write_text('id,alpha,delta,magnitude\nsynthetic,10,20,12\n')
        sha=hashlib.sha256(catalog.read_bytes()).hexdigest()
        return dict(items=[dict(key=k,path=str(self.root/(k+'.xisf')),sha256='0'*64,width=64,height=64) for k in shared.KEYS],
                    same_grid_evidence=dict(path=str(self.root/'evidence.json'),sha256='0'*64,acknowledged=True),
                    solver_hints={p:dict(ra=10.,dec=20.,resolution_deg_per_pixel=.001,epoch_jd=2451545.,xpixsz_um=3.) for p in ('panel1','panel2')},
                    local_catalogs={p:dict(path=str(catalog),sha256=sha) for p in ('panel1','panel2')},
                    output_dir=str(self.root/'out'),receipt=str(self.root/'out'/'receipt.json'),max_output_pixels=100000,qualifications=[],purpose='quality_review')

    def test_solver_missing_or_changed_local_catalog(self):
        packet=self.packet();shared.normalize_spec(packet)
        catalog=Path(packet['local_catalogs']['panel1']['path']);catalog.write_text(catalog.read_text()+'changed\n')
        with self.assertRaisesRegex(ValueError,'SHA256 mismatch'):shared.normalize_spec(packet)
        catalog.unlink()
        with self.assertRaisesRegex(ValueError,'catalog is missing'):shared.normalize_spec(packet)

    def test_solver_rejects_invalid_header(self):
        packet=self.packet();catalog=Path(packet['local_catalogs']['panel1']['path']);catalog.write_text('x,y\n1,2\n')
        for row in packet['local_catalogs'].values():row['sha256']=hashlib.sha256(catalog.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError,'id, alpha, delta'):shared.normalize_spec(packet)

    def test_renderer_selects_local_text_and_keeps_interpolation(self):
        packet=self.packet();vendor=self.root/'vendor';vendor.mkdir()
        (vendor/'ImageSolver.js').write_text('#define SOLVERVERSION "6.3.1"')
        with patch.object(shared,'VENDOR',vendor),patch.object(shared,'vendor_sources',return_value=shared.PINNED_VENDOR_SOURCES),patch.object(shared,'_engine_text',return_value=('vendor notice','// engine',{})),patch.object(shared,'_dependencies',return_value={}),patch.object(socket.socket,'connect',side_effect=AssertionError('network')):
            rendered=shared.render_shared_panel_astrometry(packet)
        script=rendered['script']
        for required in ('CatalogMode.prototype.LocalText','databasePath=spec.local_catalogs[panel].path','WarpImage(Interpolation_Lanczos3,.3','WarpImage(Interpolation_NearestNeighbor,.3'):
            self.assertIn(required,script)
        for excluded in ('https://','UrlBuilder','AFRetainedGaia2','catalog_urls','CatalogDownloader.js'):self.assertNotIn(excluded,script)
        self.assertEqual(rendered['config']['solver']['catalogMode'],0)
        self.assertTrue(rendered['manifest']['no_native_execution'])

if __name__=='__main__':unittest.main()
