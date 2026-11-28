"""Offline FAA obstacle companion regression tests."""
import io
import json
import zipfile
import unittest
from email.message import Message
from unittest.mock import Mock, patch

import test_terrain
from test_kiwix_catalog import portal

CSV = ('OAS,LATDEC,LONDEC,TYPE,AGL,AMSL,QUANTITY,LIGHTING,VERIFIED STATUS,ACTION\n'
       ' one ,35,-115, TOWER ,00420,03110,, R ,O,C\n'
       'two,45,-105,POLE,20,40,2,,U,C\n')
BOUNDS = [-120, 30, -110, 40]


class ObstacleTests(unittest.TestCase):
    setUp = test_terrain.TerrainTests.setUp
    base = test_terrain.TerrainTests.base

    def companion(self, name='test.pmtiles', data=None):
        path = self.state.obstacles_root() / (name[:-8] + '.obstacles.geojson')
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(data if data is not None else portal.obstacles_from_csv(io.StringIO(CSV), BOUNDS)))
        return path

    def builds(self):
        return [portal.MapBuild('test.pmtiles', 'Test', BOUNDS, 0, None)]

    def archive(self, text=CSV, member='nested/dof.csv'):
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as archive:
            archive.writestr(member, text.encode('latin-1'))
        return data.getvalue()

    def extract(self, data=None, builds=None, opener=None):
        return self.state.extract_obstacles('https://example.com/dof.zip', builds or self.builds(),
            opener=opener or (lambda url: io.BytesIO(self.archive() if data is None else data)))

    def assert_clean(self):
        self.assertFalse(any(p.name.startswith('.preppercache') for p in self.state.obstacles_root().iterdir()))

    def test_converter_properties(self):
        feature = portal.obstacles_from_csv(iter(CSV.splitlines()), BOUNDS)['features'][0]
        self.assertEqual(feature, {'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [-115.0, 35.0]},
            'properties': {'id': 'one', 'kind': 'TOWER', 'agl_ft': 420, 'amsl_ft': 3110,
                           'quantity': 1, 'lighting': 'R', 'verified': True}})

    def test_converter_edges_and_order(self):
        features = portal.obstacles_from_csv(io.StringIO(CSV), [-115, 35, -105, 45])['features']
        self.assertEqual([f['properties']['id'] for f in features], ['one', 'two'])
        self.assertFalse(features[1]['properties']['verified'])

    def test_converter_skipped_rows(self):
        for row in ('a,35,-115,TOWER,x,40', 'a,nan,-115,TOWER,20,40',
                    'a,35,-115,TOWER,20,inf', 'a,80,-115,TOWER,20,40',
                    'a,35,-115,TOWER,20,40,,,,D'):
            with self.subTest(row=row):
                self.assertEqual(portal.obstacles_from_csv(io.StringIO(CSV.splitlines()[0]+'\n'+row), BOUNDS)['features'], [])

    def test_converter_reordered_columns(self):
        text = ' AMSL ,TYPE,LONDEC,OAS,AGL,LATDEC\n40, POLE ,-115,x,20,35\n'
        properties = portal.obstacles_from_csv(io.StringIO(text), BOUNDS)['features'][0]['properties']
        self.assertEqual(properties['quantity'], 1)
        self.assertEqual(properties['lighting'], '')
        self.assertFalse(properties['verified'])

    def test_converter_required_columns(self):
        for text in ('', 'OAS,LATDEC\nx,35', 'OAS,LATDEC,LONDEC,TYPE,AGL\n'):
            with self.assertRaisesRegex(ValueError, 'columns'):
                portal.obstacles_from_csv(io.StringIO(text), BOUNDS)

    def test_inspector(self):
        path = self.companion()
        self.assertEqual(portal.inspect_obstacles_file(path)['count'], 1)
        for data in ('bad', '[]', '{"type":"FeatureCollection","features":{}}'):
            path.write_text(data)
            self.assertFalse(portal.inspect_obstacles_file(path)['valid'])
        path.unlink()
        self.assertFalse(portal.inspect_obstacles_file(path)['valid'])
        self.assertTrue(portal.inspect_obstacles_file(self.companion(data={'type':'FeatureCollection','features':[]}))['valid'])

    def test_files_catalog_status(self):
        self.base()
        self.assertEqual(self.state.obstacle_files(), {})
        path = self.companion()
        self.state.obstacles_root().joinpath('bad.obstacles.geojson').write_text('bad')
        files = {'test.pmtiles': path.stat().st_size}
        self.assertEqual(self.state.obstacle_files(), files)
        entry = self.state.obstacles_catalog()['maps'][0]
        self.assertEqual(entry, dict(filename='test.pmtiles', size_bytes=127, obstacles_installed=True,
                                     obstacles_size_bytes=path.stat().st_size, obstacles_count=1))
        self.assertEqual(self.state.maps_status()['obstacle_files'], files)
        self.assertEqual(self.state.maps_status()['obstacles_source'], portal.MAP_OBSTACLES_SOURCE_DEFAULT)

    def test_start_selection_errors(self):
        for payload in ({}, [], {'filenames':[]}, {'filenames':[3]}):
            with self.assertRaisesRegex(ValueError, 'Select at least one installed map.'):
                self.state.start_obstacle_builds(payload)
        for name in ('missing.pmtiles', '../test.pmtiles'):
            with self.assertRaisesRegex(ValueError, 'A selected map is not installed.'):
                self.state.start_obstacle_builds({'filenames':[name]})
        self.base()
        self.companion()
        with self.assertRaisesRegex(ValueError, 'Towers and obstacles are already installed'):
            self.state.start_obstacle_builds({'filenames':['test.pmtiles']})

    def test_start_source_and_busy(self):
        self.base()
        for source in ('http://example.com/a.zip', '/tmp/a.zip', 'https://u:p@example.com/a.zip'):
            self.state.maps_env.return_value = {'PREPPERCACHE_MAP_OBSTACLES_SOURCE':source}
            with self.assertRaises(RuntimeError):
                self.state.start_obstacle_builds({'filenames':['test.pmtiles']})
        self.state.maps_env.return_value = {}
        self.state.load_apply_state.return_value = {'status':'running','action':'full'}
        with self.assertRaisesRegex(RuntimeError, 'Wait for setup'):
            self.state.start_obstacle_builds({'filenames':['test.pmtiles']})
        self.state.load_apply_state.return_value = {}
        self.state.save_map_sync_state({'status':'running'})
        with self.assertRaisesRegex(RuntimeError, 'Another map job'):
            self.state.start_obstacle_builds({'filenames':['test.pmtiles']})

    def test_extract_two_maps(self):
        builds = self.builds() + [portal.MapBuild('other.pmtiles','Other',[-110,40,-100,50],0,None)]
        opener = Mock(side_effect=lambda url: io.BytesIO(self.archive()))
        self.assertIsNone(self.extract(builds=builds, opener=opener))
        opener.assert_called_once()
        for name, expected in [('test','one'),('other','two')]:
            path = self.state.obstacles_root() / (name+'.obstacles.geojson')
            self.assertEqual(json.loads(path.read_text())['features'][0]['properties']['id'], expected)
            self.assertNotIn(': ', path.read_text())
        self.assert_clean()

    def test_extract_missing_member(self):
        self.assertIn('DOF.CSV', self.extract(self.archive(member='wrong.csv')))
        self.assertEqual(self.state.obstacle_files(), {})
        self.assert_clean()

    def test_extract_download_cap(self):
        with patch.object(portal, 'MAP_OBSTACLES_MAX_DOWNLOAD_BYTES', 10):
            self.assertIn('size limit', self.extract())
        self.assert_clean()

    def test_extract_csv_cap(self):
        original = portal.zipfile.ZipFile.infolist
        def oversized(archive):
            items = original(archive)
            items[0].file_size = 1024**3 + 1
            return items
        with patch.object(portal.zipfile.ZipFile, 'infolist', oversized):
            self.assertIn('1 GiB', self.extract())
        self.assert_clean()

    def test_cancel_during_download(self):
        state = self.state
        class Response(io.BytesIO):
            def read(self, size):
                result = super().read(size)
                state.map_build_cancel.set()
                return result
        self.assertIsNone(self.extract(opener=lambda url: Response(self.archive())))
        self.assertEqual(self.state.obstacle_files(), {})
        self.assert_clean()

    def test_job_and_recovery(self):
        self.base()
        with patch.object(portal.request, 'urlopen', side_effect=lambda *a, **k: io.BytesIO(self.archive())):
            self.state.start_obstacle_builds({'filenames':['test.pmtiles','test.pmtiles']})
            self.state.map_sync_thread.join(5)
        job = self.state.load_map_sync_state()
        self.assertEqual(job['operation'], 'obstacles')
        self.assertEqual(job['status'], 'succeeded')
        self.assertEqual(job['completed_files'], ['test.pmtiles'])
        self.assertEqual(job['progress_percent'], 100)
        self.state.save_map_sync_state({'status':'running','operation':'obstacles'})
        self.state.cancel_map_build()
        self.assertTrue(self.state.map_build_cancel.is_set())
        self.state.recover_interrupted_map_sync()
        self.assertEqual(self.state.load_map_sync_state()['status'], 'failed')

    def test_remove_and_errors(self):
        for value in (None, []):
            with self.assertRaisesRegex(ValueError, 'No obstacle files selected'):
                self.state.remove_obstacles(value)
        path = self.companion()
        with self.assertRaisesRegex(ValueError, 'Selected obstacle files were not found'):
            self.state.remove_obstacles(['../test.pmtiles'])
        self.state.remove_obstacles(['test.pmtiles'])
        self.assertFalse(path.exists())

    def test_remove_base_companion(self):
        self.base()
        path = self.companion()
        self.state.remove_map_packages(['test.pmtiles'])
        self.assertFalse(path.exists())

    def handler(self, path, payload=None):
        handler = portal.PortalHandler.__new__(portal.PortalHandler)
        handler.path = path
        handler.portal_state = self.state
        handler.admin_token = Mock(return_value='')
        handler.send_json = Mock()
        handler.headers = Message()
        raw = json.dumps(payload or {}).encode()
        handler.headers['Content-Length'] = str(len(raw))
        handler.rfile = io.BytesIO(raw)
        self.state.admin_access = Mock()
        self.state.admin_access.status.return_value = {'authenticated':True, 'enabled':True}
        return handler

    def test_routes(self):
        self.base()
        handler = self.handler('/api/maps/obstacles')
        handler.do_GET()
        handler.send_json.assert_called_once_with(self.state.obstacles_catalog())
        for failure, code in [(None,202),(ValueError('bad'),400),(RuntimeError('busy'),409)]:
            self.state.start_obstacle_builds = Mock(return_value={'status':'running'}, side_effect=failure)
            handler = self.handler('/api/maps/obstacles', {'filenames':['test.pmtiles']})
            handler.do_POST()
            self.assertEqual(handler.send_json.call_args.kwargs['status'], code)
        self.state.remove_obstacles = Mock(return_value={})
        handler = self.handler('/api/maps/obstacles/remove', {'filenames':['test.pmtiles']})
        handler.do_POST()
        self.state.remove_obstacles.assert_called_once_with(['test.pmtiles'])
        self.assertIn('/api/maps/obstacles/remove', portal.RISKY_POST_PATHS)
        self.assertNotIn('/api/maps/obstacles', portal.RISKY_POST_PATHS)

    def test_runtime_state_json(self):
        self.base()
        self.companion()
        self.state.maps_web_root = Mock(return_value=self.root / 'web')
        portal.PortalState.write_maps_runtime_config(self.state)
        status = json.loads((self.root / 'web/state.json').read_text())
        self.assertEqual(status['obstacle_files'], self.state.obstacle_files())
        self.assertEqual(status['obstacles_source'], self.state.obstacles_source())
