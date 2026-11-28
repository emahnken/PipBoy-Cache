"""Offline power lines companion regression tests."""
import io
import json
import unittest
from urllib.parse import urlparse, parse_qs
from unittest.mock import Mock, patch
import test_obstacles
from test_kiwix_catalog import portal

BOUNDS = [-120, 30, -110, 40]
FEATURE = {"type": "Feature", "geometry": {"type": "LineString", "coordinates": [[-115.123456,35,7],[-114,36]]},
           "properties": {"ID": " 123 ", "TYPE": " AC; OVERHEAD ", "VOLTAGE": 69, "OWNER": " not available "}}

class PowerlineTests(unittest.TestCase):
    setUp = test_obstacles.ObstacleTests.setUp
    base = test_obstacles.ObstacleTests.base
    handler = test_obstacles.ObstacleTests.handler
    builds = test_obstacles.ObstacleTests.builds
    assert_clean = test_obstacles.ObstacleTests.assert_clean

    def companion(self, name='test.pmtiles', data=None):
        path = self.state.obstacles_root() / (name[:-8] + '.powerlines.geojson')
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(data if data is not None else {'type':'FeatureCollection','features':[FEATURE]}))
        return path

    def extract(self, pages=None, opener=None):
        self.base()
        pages = iter(pages or [{'type':'FeatureCollection','features':[FEATURE]}])
        return self.state.extract_powerlines('https://example.com/layer', self.builds(),
            opener=opener or (lambda url: io.BytesIO(json.dumps(next(pages)).encode())))

    def test_url(self):
        url = portal.powerlines_query_url('https://example.com/0/', BOUNDS, 17, 1000)
        self.assertTrue(url.startswith('https://example.com/0/query?'))
        params = parse_qs(urlparse(url).query)
        self.assertEqual(params, {k:[str(v)] for k,v in dict(where='1=1', geometry='-120,30,-110,40',
            geometryType='esriGeometryEnvelope', inSR=4326, spatialRel='esriSpatialRelIntersects',
            outFields='ID,TYPE,STATUS,OWNER,VOLTAGE,VOLT_CLASS,SUB_1,SUB_2',outSR=4326,
            geometryPrecision=5,orderByFields='OBJECTID',resultOffset=17,resultRecordCount=1000,f='geojson').items()})

    def test_normalizer_properties(self):
        f = portal.powerlines_from_features([FEATURE])[0]
        self.assertEqual(f['properties'], dict(id='123',kind='AC; OVERHEAD',status='',owner='',
            voltage_kv=69,volt_class='',sub_1='',sub_2=''))
        self.assertEqual(f['geometry']['coordinates'][0], [-115.12346,35])

    def test_voltages(self):
        for value, expected in [(None,None),('bad',None),(-999999,None),(0,None),(float('nan'),None),(12.5,12.5),('230',230)]:
            feature = dict(FEATURE, properties={'VOLTAGE':value})
            self.assertEqual(portal.powerlines_from_features([feature])[0]['properties']['voltage_kv'], expected)

    def test_bad_geometry(self):
        for geometry in (None,{}, {'type':'Point','coordinates':[1,2]},
                {'type':'LineString','coordinates':[[1,2]]},
                {'type':'LineString','coordinates':[[1,2],[float('inf'),3]]},
                {'type':'LineString','coordinates':[[1,2],['3',4]]}):
            self.assertEqual(portal.powerlines_from_features([None,3,dict(FEATURE,geometry=geometry)]), [])

    def test_multiline(self):
        geometry = {'type':'MultiLineString','coordinates':[FEATURE['geometry']['coordinates']]*2}
        result = portal.powerlines_from_features([dict(FEATURE,geometry=geometry),FEATURE])
        self.assertEqual([f['geometry']['type'] for f in result], ['MultiLineString','LineString'])

    def test_pagination(self):
        pages = iter([{'type':'FeatureCollection','properties':{'exceededTransferLimit':True},'features':[FEATURE]},
                      {'type':'FeatureCollection','features':[FEATURE]}])
        urls = []
        def opener(url):
            urls.append(url)
            return io.BytesIO(json.dumps(next(pages)).encode())
        self.assertIsNone(self.extract(opener=opener))
        self.assertEqual([parse_qs(urlparse(u).query)['resultOffset'] for u in urls], [['0'],['1']])
        path = self.state.obstacles_root() / 'test.powerlines.geojson'
        self.assertEqual(portal.inspect_powerlines_file(path)['count'], 2)
        self.assertEqual(path.stat().st_mode & 0o777, 0o644)
        self.assertNotIn(': ',path.read_text())
        self.assert_clean()

    def test_server_error(self):
        self.assertIn('bad bounds', self.extract([{'error':{'code':400,'message':'bad bounds'}}]))
        self.assertEqual(self.state.powerline_files(), {})
        self.assert_clean()

    def test_invalid_response(self):
        self.assertIn('FeatureCollection', self.extract([{'type':'Point'}]))
        self.assert_clean()

    def test_feature_limit(self):
        with patch.object(portal,'MAP_POWERLINES_MAX_FEATURES',0):
            self.assertIn('feature limit', self.extract())
        self.assert_clean()

    def test_cancel(self):
        def opener(url):
            self.state.map_build_cancel.set()
            return io.BytesIO(json.dumps({'type':'FeatureCollection','features':[FEATURE]}).encode())
        self.assertIsNone(self.extract(opener=opener))
        self.assertEqual(self.state.powerline_files(), {})
        self.assert_clean()

    def test_source_rejected(self):
        for source in ('http://example.com','https://u:p@example.com/0'):
            opener = Mock()
            self.assertIn('HTTPS',self.state.extract_powerlines(source,self.builds(),opener=opener))
            opener.assert_not_called()

    def test_file_isolation(self):
        self.base()
        power = self.companion()
        obstacle = self.state.obstacles_root() / 'test.obstacles.geojson'
        obstacle.write_text(json.dumps({'type':'FeatureCollection','features':[]}))
        self.assertEqual(self.state.powerline_files(), {'test.pmtiles':power.stat().st_size})
        self.assertEqual(self.state.obstacle_files(), {'test.pmtiles':obstacle.stat().st_size})
        self.state.obstacles_root().joinpath('bad.powerlines.geojson').write_text('bad')
        entry = self.state.powerlines_catalog()['maps'][0]
        self.assertEqual(entry['powerlines_count'],1)
        self.assertTrue(entry['powerlines_installed'])
        self.assertEqual(self.state.maps_status()['powerline_files'],self.state.powerline_files())
        self.assertEqual(self.state.maps_status()['powerlines_source'],portal.MAP_POWERLINES_SOURCE_DEFAULT)

    def test_inspector(self):
        path = self.companion()
        self.assertEqual(portal.inspect_powerlines_file(path)['count'], 1)
        for data in ('bad', '[]', '{"type":"FeatureCollection","features":{}}'):
            path.write_text(data)
            self.assertFalse(portal.inspect_powerlines_file(path)['valid'])
        path.unlink()
        self.assertFalse(portal.inspect_powerlines_file(path)['valid'])
        self.assertTrue(portal.inspect_powerlines_file(self.companion(data={'type':'FeatureCollection','features':[]}))['valid'])

    def test_start_selection_errors(self):
        for payload in ({}, [], {'filenames':[]}, {'filenames':[3]}):
            with self.assertRaisesRegex(ValueError, 'Select at least one installed map.'):
                self.state.start_powerline_builds(payload)
        for name in ('missing.pmtiles', '../test.pmtiles'):
            with self.assertRaisesRegex(ValueError, 'A selected map is not installed.'):
                self.state.start_powerline_builds({'filenames':[name]})
        self.base()
        self.companion()
        with self.assertRaisesRegex(ValueError, 'Power lines are already installed'):
            self.state.start_powerline_builds({'filenames':['test.pmtiles']})

    def test_start_source_and_busy(self):
        self.base()
        for source in ('http://example.com/a.zip', '/tmp/a.zip', 'https://u:p@example.com/a.zip'):
            self.state.maps_env.return_value = {'PREPPERCACHE_MAP_POWERLINES_SOURCE':source}
            with self.assertRaises(RuntimeError):
                self.state.start_powerline_builds({'filenames':['test.pmtiles']})
        self.state.maps_env.return_value = {}
        self.state.load_apply_state.return_value = {'status':'running','action':'full'}
        with self.assertRaisesRegex(RuntimeError, 'Wait for setup'):
            self.state.start_powerline_builds({'filenames':['test.pmtiles']})
        self.state.load_apply_state.return_value = {}
        self.state.save_map_sync_state({'status':'running'})
        with self.assertRaisesRegex(RuntimeError, 'Another map job'):
            self.state.start_powerline_builds({'filenames':['test.pmtiles']})

    def test_job_and_recovery(self):
        self.base()
        with patch.object(portal.request, 'urlopen', side_effect=lambda *a, **k: io.BytesIO(json.dumps({'type':'FeatureCollection','features':[FEATURE]}).encode())):
            self.state.start_powerline_builds({'filenames':['test.pmtiles','test.pmtiles']})
            self.state.map_sync_thread.join(5)
        job = self.state.load_map_sync_state()
        self.assertEqual(job['operation'], 'powerlines')
        self.assertEqual(job['status'], 'succeeded')
        self.assertEqual(job['completed_files'], ['test.pmtiles'])
        self.assertEqual(job['progress_percent'], 100)
        self.state.save_map_sync_state({'status':'running','operation':'powerlines'})
        self.state.cancel_map_build()
        self.assertTrue(self.state.map_build_cancel.is_set())
        self.state.recover_interrupted_map_sync()
        self.assertEqual(self.state.load_map_sync_state()['status'], 'failed')

    def test_remove_and_errors(self):
        for value in (None, []):
            with self.assertRaisesRegex(ValueError, 'No power line files selected'):
                self.state.remove_powerlines(value)
        path = self.companion()
        with self.assertRaisesRegex(ValueError, 'Selected power line files were not found'):
            self.state.remove_powerlines(['../test.pmtiles'])
        self.state.remove_powerlines(['test.pmtiles'])
        self.assertFalse(path.exists())

    def test_remove_base_companion(self):
        self.base()
        path = self.companion()
        self.state.remove_map_packages(['test.pmtiles'])
        self.assertFalse(path.exists())

    def test_routes(self):
        self.base()
        handler = self.handler('/api/maps/powerlines')
        handler.do_GET()
        handler.send_json.assert_called_once_with(self.state.powerlines_catalog())
        for failure, code in [(None,202),(ValueError('bad'),400),(RuntimeError('busy'),409)]:
            self.state.start_powerline_builds = Mock(return_value={'status':'running'}, side_effect=failure)
            handler = self.handler('/api/maps/powerlines', {'filenames':['test.pmtiles']})
            handler.do_POST()
            self.assertEqual(handler.send_json.call_args.kwargs['status'], code)
        self.state.remove_powerlines = Mock(return_value={})
        handler = self.handler('/api/maps/powerlines/remove', {'filenames':['test.pmtiles']})
        handler.do_POST()
        self.state.remove_powerlines.assert_called_once_with(['test.pmtiles'])
        self.assertIn('/api/maps/powerlines/remove', portal.RISKY_POST_PATHS)
        self.assertNotIn('/api/maps/powerlines', portal.RISKY_POST_PATHS)

    def test_runtime_state_json(self):
        self.base()
        self.companion()
        self.state.maps_web_root = Mock(return_value=self.root / 'web')
        portal.PortalState.write_maps_runtime_config(self.state)
        status = json.loads((self.root / 'web/state.json').read_text())
        self.assertEqual(status['powerline_files'], self.state.powerline_files())
        self.assertEqual(status['powerlines_source'], self.state.powerlines_source())
