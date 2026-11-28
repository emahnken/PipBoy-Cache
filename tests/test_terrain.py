"""Offline terrain companion regression tests."""
import struct
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from test_kiwix_catalog import portal


def header(kind=4, tiles=1):
    data = bytearray(127)
    data[:8] = b'PMTiles\x03'
    struct.pack_into('<QQQ', data, 72, tiles, tiles, tiles)
    data[99] = kind
    struct.pack_into('<iiii', data, 102, -1200000000, 300000000, -1100000000, 400000000)
    return data


class TerrainTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        s = self.state = portal.PortalState.__new__(portal.PortalState)
        s.data_dir = s.repo_root = self.root
        s.preppercache_env = self.root / 'env'
        s.map_sync_state_file = self.root / 'job.json'
        s.map_sync_log_file = self.root / 'job.log'
        s.map_sync_log_file.touch()
        s.maps_root = Mock(return_value=self.root / 'maps')
        s.maps_root().mkdir()
        s.preferred_map_install_dir = Mock(side_effect=lambda: s.maps_root())
        s.maps_env = Mock(return_value={})
        s.sync_external_content_links = Mock()
        s.install_destinations = Mock(return_value=[])
        s.regional_map_definitions = Mock(return_value=[])
        s.write_maps_runtime_config = Mock()
        s.validate_install_destination = Mock()
        s.load_apply_state = Mock(return_value={})
        s.apply_lock = threading.Lock()
        s.map_sync_lock = threading.Lock()
        s.map_build_cancel = threading.Event()
        self.addCleanup(patch.stopall)
        patch.object(portal.subprocess, 'run', side_effect=AssertionError('System call forbidden')).start()
        patch.object(portal.subprocess, 'Popen', side_effect=AssertionError('System call forbidden')).start()
        patch.object(portal.request, 'urlopen', side_effect=AssertionError('Network forbidden')).start()

    def base(self, name='test.pmtiles'):
        path = self.state.maps_root() / name
        path.write_bytes(header(1))
        return path

    def terrain(self, name='test.pmtiles'):
        path = self.state.terrain_root() / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(header())
        return path

    def test_bounds(self):
        self.assertEqual(portal.pmtiles_header_bounds(self.base()), [-120, 30, -110, 40])

    def test_bounds_errors(self):
        for data in (None, b'PMTiles\x03', b'x' * 127):
            path = self.root / 'bad'
            if data is not None:
                path.write_bytes(data)
            with self.assertRaises(ValueError):
                portal.pmtiles_header_bounds(path)
        with patch.object(Path, 'open', side_effect=PermissionError()), self.assertRaises(ValueError):
            portal.pmtiles_header_bounds(path)

    def test_webp(self):
        self.assertTrue(portal.inspect_terrain_file(self.terrain())['valid'])

    def test_png(self):
        path = self.terrain()
        path.write_bytes(header(2))
        self.assertTrue(portal.inspect_terrain_file(path)['valid'])

    def test_invalid_terrain(self):
        path = self.terrain()
        for data in (header(1), header(4, 0), b'junk'):
            path.write_bytes(data)
            self.assertFalse(portal.inspect_terrain_file(path)['valid'])
        path.unlink()
        self.assertFalse(portal.inspect_terrain_file(path)['exists'])

    def test_command_bbox(self):
        self.assertEqual(portal.terrain_extract_command('cli', 'src', Path('out'), [1, 2, 3, 4]),
                         ['cli', 'extract', 'src', 'out', '--bbox=1,2,3,4', '--maxzoom=12'])

    def test_command_region(self):
        self.assertEqual(portal.terrain_extract_command('cli', 'src', Path('out'), [], Path('region'))[4],
                         '--region=region')

    def test_files_status(self):
        self.assertEqual(self.state.terrain_files(), {})
        self.terrain()
        self.assertEqual(self.state.terrain_files(), {'test.pmtiles': 127})
        status = self.state.maps_status()
        self.assertEqual(status['terrain_files'], {'test.pmtiles': 127})
        self.assertEqual(status['terrain_source'], portal.MAP_TERRAIN_SOURCE_DEFAULT)

    def test_catalog(self):
        self.base()
        self.terrain()
        self.assertEqual(self.state.terrain_catalog()['maps'], [dict(filename='test.pmtiles', size_bytes=127,
                         terrain_installed=True, terrain_size_bytes=127)])

    def test_selection_errors(self):
        for payload in ({}, {'filenames': []}, {'filenames': [1]}, []):
            with self.assertRaisesRegex(ValueError, 'Select at least one installed map.'):
                self.state.start_terrain_builds(payload)
        for name in ('missing.pmtiles', '../bad.pmtiles'):
            with self.assertRaisesRegex(ValueError, 'A selected map is not installed.'):
                self.state.start_terrain_builds({'filenames': [name]})
        self.base()
        self.terrain()
        with self.assertRaisesRegex(ValueError, 'Terrain is already installed'):
            self.state.start_terrain_builds({'filenames': ['test.pmtiles']})

    def test_source_binary_and_busy_errors(self):
        self.base()
        for source in ('https://user:pass@example.com/a.pmtiles', 'http://example.com/a.pmtiles', '/missing.pmtiles'):
            self.state.maps_env.return_value = {'PREPPERCACHE_MAP_TERRAIN_SOURCE': source}
            with self.assertRaises(RuntimeError):
                self.state.start_terrain_builds({'filenames': ['test.pmtiles']})
        self.state.maps_env.return_value = {}
        with patch.object(portal.shutil, 'which', return_value=None), self.assertRaises(RuntimeError):
            self.state.start_terrain_builds({'filenames': ['test.pmtiles']})
        with patch.object(portal.shutil, 'which', return_value='cli'):
            self.state.load_apply_state.return_value = {'status': 'running', 'action': 'full'}
            with self.assertRaisesRegex(RuntimeError, 'Wait for setup'):
                self.state.start_terrain_builds({'filenames': ['test.pmtiles']})
            self.state.load_apply_state.return_value = {}
            self.state.save_map_sync_state({'status': 'running'})
            with self.assertRaisesRegex(RuntimeError, 'Another map job'):
                self.state.start_terrain_builds({'filenames': ['test.pmtiles']})

    def run_job(self, external=False, fail=False):
        self.base()
        if external:
            self.state.preferred_map_install_dir = Mock(return_value=self.root / 'external')
        def extract(command, **kwargs):
            Path(command[3]).write_bytes(header())
            process = Mock(returncode=1 if fail else 0)
            process.poll.return_value = process.returncode
            process.__enter__ = Mock(return_value=process)
            process.__exit__ = Mock(return_value=False)
            return process
        with patch.object(portal.shutil, 'which', return_value='cli'), \
             patch.object(portal.subprocess, 'Popen', side_effect=extract), \
             patch.object(portal.subprocess, 'run', return_value=Mock(returncode=0)):
            self.state.start_terrain_builds({'filenames': ['test.pmtiles']})
            self.state.map_sync_thread.join(5)
        result = self.state.load_map_sync_state()
        self.assertEqual(result['operation'], 'terrain')
        return result

    def test_job_local(self):
        self.assertEqual(self.run_job()['status'], 'succeeded')
        self.assertTrue(self.state.terrain_files())
        self.assertFalse(self.state.preppercache_env.exists())

    def test_job_external(self):
        self.assertEqual(self.run_job(external=True)['status'], 'succeeded')
        path = self.state.terrain_root() / 'test.pmtiles'
        self.assertTrue(path.is_symlink())
        self.assertEqual(path.resolve(), self.root / 'external/terrain/test.pmtiles')

    def test_job_failure(self):
        self.assertEqual(self.run_job(fail=True)['status'], 'failed')
        self.assertEqual(self.state.terrain_files(), {})
        self.assertEqual(list(self.state.terrain_root().iterdir()), [])

    def test_remove(self):
        path = self.terrain()
        self.state.remove_terrain([path.name])
        self.assertFalse(path.exists())
        target = self.root / 'external/terrain/test.pmtiles'
        target.parent.mkdir(parents=True)
        target.write_bytes(header())
        path.symlink_to(target)
        self.state.remove_terrain([path.name])
        self.assertFalse(target.exists())
        self.assertFalse(path.is_symlink())

    def test_remove_errors(self):
        for names in (None, []):
            with self.assertRaisesRegex(ValueError, 'No terrain files selected'):
                self.state.remove_terrain(names)
        with self.assertRaisesRegex(ValueError, 'Selected terrain files were not found'):
            self.state.remove_terrain(['../test.pmtiles'])

    def test_remove_base_companion(self):
        self.base()
        path = self.terrain()
        self.state.remove_map_packages(['test.pmtiles'])
        self.assertFalse(path.exists())
