"""Offline flood zones companion regression tests."""
import io
import json
import unittest
from urllib.parse import urlparse, parse_qs
from unittest.mock import Mock, patch
import test_obstacles
from test_kiwix_catalog import portal

BOUNDS = [-120, 30, -110, 40]
RING = [[-115.123456,35,7],[-114,35],[-114,36],[-115.123456,35,7]]
FEATURE = {"type":"Feature", "geometry":{"type":"Polygon", "coordinates":[RING]},
           "properties":{"FLD_ZONE":" AE ","ZONE_SUBTY":"FLOODWAY","SFHA_TF":"T","STATIC_BFE":1105.5,"DEPTH":2.0}}

class FloodzoneTests(unittest.TestCase):
    setUp = test_obstacles.ObstacleTests.setUp
    base = test_obstacles.ObstacleTests.base
    handler = test_obstacles.ObstacleTests.handler
    builds = test_obstacles.ObstacleTests.builds
    assert_clean = test_obstacles.ObstacleTests.assert_clean

    def companion(self, name='test.pmtiles', data=None):
        path = self.state.obstacles_root() / (name[:-8] + '.floodzones.geojson')
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(data if data is not None else {'type':'FeatureCollection','features':[FEATURE], 'count':1}, separators=(',', ':')))
        return path

    def extract(self, pages=None, opener=None):
        self.base()
        pages = iter([{'count':2}] + (pages or [{'type':'FeatureCollection','features':[FEATURE]}]))
        return self.state.extract_floodzones('https://example.com/layer', self.builds(),
            opener=opener or (lambda url: io.BytesIO(json.dumps(next(pages)).encode())))

    def test_url(self):
        params = parse_qs(urlparse(portal.floodzones_query_url('https://example.com/28/', BOUNDS, 17, 1000)).query)
        self.assertEqual(params['where'], ["SFHA_TF='T' OR ZONE_SUBTY LIKE '0.2 PCT%'"])
        self.assertEqual(params['geometry'], ['-120,30,-110,40'])
        self.assertEqual(params['maxAllowableOffset'], ['0.0003'])
        self.assertEqual(params['resultOffset'], ['17'])
        self.assertEqual(params['outFields'], ['FLD_ZONE,ZONE_SUBTY,SFHA_TF,STATIC_BFE,DEPTH'])

    def test_count_url(self):
        url = portal.floodzones_count_url('https://example.com/28/', BOUNDS)
        self.assertTrue(url.startswith('https://example.com/28/query?'))
        params = parse_qs(urlparse(url).query)
        self.assertEqual(params['returnCountOnly'], ['true'])
        self.assertEqual(params['f'], ['json'])
        self.assertNotIn('resultOffset', params)

    def test_normalizer_properties(self):
        f = portal.floodzones_from_features([FEATURE])[0]
        self.assertEqual(f['properties'], dict(zone='AE',kind='floodway',bfe_ft=1105.5,depth_ft=2))
        self.assertEqual(f['geometry']['coordinates'][0][0], [-115.12346,35])
        for props, kind in [({'SFHA_TF':'T'},'high'), ({},'moderate'), ({'ZONE_SUBTY':None},'moderate')]:
            self.assertEqual(portal.floodzones_from_features([dict(FEATURE,properties=props)])[0]['properties']['kind'],kind)

    def test_numeric_rules(self):
        for value in (None,'2',True,-9999,-9000,float('nan'),float('inf')):
            f = dict(FEATURE,properties={'DEPTH':value,'STATIC_BFE':value})
            self.assertEqual(portal.floodzones_from_features([f])[0]['properties'],dict(zone='',kind='moderate'))

    def test_bad_geometry(self):
        self.assertEqual(portal.floodzones_from_features(None), [])
        for geometry in (None,{}, {'type':'Point','coordinates':[1,2]},
                {'type':'Polygon','coordinates':[[[1,2]]]},
                {'type':'Polygon','coordinates':[RING,[[True,3]]]},
                {'type':'Polygon','coordinates':[RING,[[float('inf'),3]]]}):
            self.assertEqual(portal.floodzones_from_features([None,3,dict(FEATURE,geometry=geometry)]), [])

    def test_dropped_rings_and_polygons(self):
        f = dict(FEATURE,geometry={'type':'MultiPolygon','coordinates':[[[[1,2]]],[RING,[[1,2]],RING]]})
        result = portal.floodzones_from_features([f])[0]['geometry']
        self.assertEqual(result['type'],'MultiPolygon')
        self.assertEqual(len(result['coordinates']),1)
        self.assertEqual(len(result['coordinates'][0]),2)

    def test_pagination(self):
        pages = iter([{'count':2}, {'type':'FeatureCollection','properties':{'exceededTransferLimit':True},'features':[FEATURE]},
                      {'type':'FeatureCollection','features':[FEATURE]}])
        urls = []
        def opener(url):
            urls.append(url)
            return io.BytesIO(json.dumps(next(pages)).encode())
        self.assertIsNone(self.extract(opener=opener))
        self.assertEqual([parse_qs(urlparse(u).query)['resultOffset'] for u in urls[1:]], [['0'],['1']])
        path = self.state.obstacles_root() / 'test.floodzones.geojson'
        self.assertEqual(portal.inspect_floodzones_file(path)['count'], 2)
        self.assertEqual(json.loads(path.read_text())['count'], 2)
        self.assertEqual(path.stat().st_mode & 0o777, 0o644)
        self.assertNotIn(': ',path.read_text())
        self.assert_clean()

    def test_server_error(self):
        self.assertIn('bad bounds', self.extract([{'error':{'code':400,'message':'bad bounds'}}]))
        self.assertEqual(self.state.floodzone_files(), {})
        self.assert_clean()

    def test_invalid_response(self):
        self.assertIn('FeatureCollection', self.extract([{'type':'Point'}]))
        self.assert_clean()

    def test_feature_limit(self):
        with patch.object(portal,'MAP_FLOODZONES_MAX_FEATURES',0):
            self.assertIn('feature limit', self.extract())
        self.assert_clean()

    def test_cancel(self):
        def opener(url):
            self.state.map_build_cancel.set()
            return io.BytesIO(json.dumps({'type':'FeatureCollection','features':[FEATURE]}).encode())
        self.assertIsNone(self.extract(opener=opener))
        self.assertEqual(self.state.floodzone_files(), {})
        self.assert_clean()

    def test_source_rejected(self):
        for source in ('http://example.com','https://u:p@example.com/0'):
            opener = Mock()
            self.assertIn('HTTPS',self.state.extract_floodzones(source,self.builds(),opener=opener))
            opener.assert_not_called()

    def test_file_isolation(self):
        self.base()
        power = self.companion()
        obstacle = self.state.obstacles_root() / 'test.obstacles.geojson'
        obstacle.write_text(json.dumps({'type':'FeatureCollection','features':[]}))
        self.assertEqual(self.state.floodzone_files(), {'test.pmtiles':power.stat().st_size})
        self.assertEqual(self.state.obstacle_files(), {'test.pmtiles':obstacle.stat().st_size})
        powerline = self.state.obstacles_root() / 'test.powerlines.geojson'
        powerline.write_text(obstacle.read_text())
        self.assertEqual(self.state.powerline_files(), {'test.pmtiles':powerline.stat().st_size})
        self.assertEqual(len(self.state.floodzone_files()),1)
        self.state.obstacles_root().joinpath('bad.floodzones.geojson').write_text('bad')
        entry = self.state.floodzones_catalog()['maps'][0]
        self.assertEqual(entry['floodzones_count'],1)
        self.assertTrue(entry['floodzones_installed'])
        self.assertEqual(self.state.maps_status()['floodzone_files'],self.state.floodzone_files())
        self.assertEqual(self.state.maps_status()['floodzones_source'],portal.MAP_FLOODZONES_SOURCE_DEFAULT)

    def test_inspector(self):
        path = self.companion()
        self.assertEqual(portal.inspect_floodzones_file(path)['count'], 1)
        for data in ('bad', '[]', '{"type":"FeatureCollection","features":{}}'):
            path.write_text(data)
            self.assertFalse(portal.inspect_floodzones_file(path)['valid'])
        path.unlink()
        self.assertFalse(portal.inspect_floodzones_file(path)['valid'])
        self.assertTrue(portal.inspect_floodzones_file(self.companion(data={'type':'FeatureCollection','features':[],'count':0}))['valid'])
        path.write_text('{"type":"FeatureCollection","features":[' + 'junk'*100000 + '],"count":7}  \n')
        self.assertEqual(portal.inspect_floodzones_file(path)['count'],7)

    def test_start_selection_errors(self):
        for payload in ({}, [], {'filenames':[]}, {'filenames':[3]}):
            with self.assertRaisesRegex(ValueError, 'Select at least one installed map.'):
                self.state.start_floodzone_builds(payload)
        for name in ('missing.pmtiles', '../test.pmtiles'):
            with self.assertRaisesRegex(ValueError, 'A selected map is not installed.'):
                self.state.start_floodzone_builds({'filenames':[name]})
        self.base()
        self.companion()
        with self.assertRaisesRegex(ValueError, 'Flood zones are already installed'):
            self.state.start_floodzone_builds({'filenames':['test.pmtiles']})

    def test_start_source_and_busy(self):
        self.base()
        for source in ('http://example.com/a.zip', '/tmp/a.zip', 'https://u:p@example.com/a.zip'):
            self.state.maps_env.return_value = {'PREPPERCACHE_MAP_FLOODZONES_SOURCE':source}
            with self.assertRaises(RuntimeError):
                self.state.start_floodzone_builds({'filenames':['test.pmtiles']})
        self.state.maps_env.return_value = {}
        self.state.load_apply_state.return_value = {'status':'running','action':'full'}
        with self.assertRaisesRegex(RuntimeError, 'Wait for setup'):
            self.state.start_floodzone_builds({'filenames':['test.pmtiles']})
        self.state.load_apply_state.return_value = {}
        self.state.save_map_sync_state({'status':'running'})
        with self.assertRaisesRegex(RuntimeError, 'Another map job'):
            self.state.start_floodzone_builds({'filenames':['test.pmtiles']})

    def test_job_and_recovery(self):
        self.base()
        with patch.object(portal.request, 'urlopen', side_effect=lambda *a, **k: io.BytesIO(json.dumps({'type':'FeatureCollection','features':[FEATURE]}).encode())):
            self.state.start_floodzone_builds({'filenames':['test.pmtiles','test.pmtiles']})
            self.state.map_sync_thread.join(5)
        job = self.state.load_map_sync_state()
        self.assertEqual(job['operation'], 'floodzones')
        self.assertEqual(job['status'], 'succeeded')
        self.assertEqual(job['completed_files'], ['test.pmtiles'])
        self.assertEqual(job['progress_percent'], 100)
        self.state.save_map_sync_state({'status':'running','operation':'floodzones'})
        self.state.cancel_map_build()
        self.assertTrue(self.state.map_build_cancel.is_set())
        self.state.recover_interrupted_map_sync()
        self.assertEqual(self.state.load_map_sync_state()['status'], 'failed')

    def test_remove_and_errors(self):
        for value in (None, []):
            with self.assertRaisesRegex(ValueError, 'No flood zone files selected'):
                self.state.remove_floodzones(value)
        path = self.companion()
        with self.assertRaisesRegex(ValueError, 'Selected flood zone files were not found'):
            self.state.remove_floodzones(['../test.pmtiles'])
        self.state.remove_floodzones(['test.pmtiles'])
        self.assertFalse(path.exists())

    def test_remove_base_companion(self):
        self.base()
        path = self.companion()
        self.state.remove_map_packages(['test.pmtiles'])
        self.assertFalse(path.exists())

    def test_routes(self):
        self.base()
        handler = self.handler('/api/maps/floodzones')
        handler.do_GET()
        handler.send_json.assert_called_once_with(self.state.floodzones_catalog())
        for failure, code in [(None,202),(ValueError('bad'),400),(RuntimeError('busy'),409)]:
            self.state.start_floodzone_builds = Mock(return_value={'status':'running'}, side_effect=failure)
            handler = self.handler('/api/maps/floodzones', {'filenames':['test.pmtiles']})
            handler.do_POST()
            self.assertEqual(handler.send_json.call_args.kwargs['status'], code)
        self.state.remove_floodzones = Mock(return_value={})
        handler = self.handler('/api/maps/floodzones/remove', {'filenames':['test.pmtiles']})
        handler.do_POST()
        self.state.remove_floodzones.assert_called_once_with(['test.pmtiles'])
        self.assertIn('/api/maps/floodzones/remove', portal.RISKY_POST_PATHS)
        self.assertNotIn('/api/maps/floodzones', portal.RISKY_POST_PATHS)

    def test_runtime_state_json(self):
        self.base()
        self.companion()
        self.state.maps_web_root = Mock(return_value=self.root / 'web')
        portal.PortalState.write_maps_runtime_config(self.state)
        status = json.loads((self.root / 'web/state.json').read_text())
        self.assertEqual(status['floodzone_files'], self.state.floodzone_files())
        self.assertEqual(status['floodzones_source'], self.state.floodzones_source())

    def test_retry_then_success(self):
        self.base()
        responses = iter([{'count':1}, OSError('drop'), b'not json',
                          {'type':'FeatureCollection','features':[FEATURE]}])
        def opener(url):
            value = next(responses)
            if isinstance(value, Exception):
                raise value
            return io.BytesIO(value if isinstance(value, bytes) else json.dumps(value).encode())
        with patch.object(portal.time, 'sleep') as sleep:
            self.assertIsNone(self.extract(opener=opener))
        self.assertEqual(sum(call.args[0] for call in sleep.call_args_list), 2 * portal.MAP_FLOODZONES_RETRY_SECONDS)
        self.assertEqual(portal.inspect_floodzones_file(self.state.obstacles_root() / 'test.floodzones.geojson')['count'],1)
        self.assert_clean()

    def test_retry_exhausted(self):
        opener = Mock(side_effect=OSError('connection dropped'))
        with patch.object(portal.time, 'sleep'):
            self.assertIn('connection dropped',self.extract(opener=opener))
        self.assertEqual(opener.call_count,4)
        self.assertEqual(self.state.floodzone_files(),{})
        self.assert_clean()

    def test_count_failure_and_top_level_transfer_limit(self):
        self.base()
        urls = []
        pages = iter([{'type':'FeatureCollection','exceededTransferLimit':True,'features':[FEATURE]},
                      {'type':'FeatureCollection','features':[FEATURE]}])
        def opener(url):
            urls.append(url)
            if 'returnCountOnly' in url:
                raise OSError('count unavailable')
            return io.BytesIO(json.dumps(next(pages)).encode())
        self.assertIsNone(self.extract(opener=opener))
        self.assertEqual(len(urls),3)
        data = json.loads((self.state.obstacles_root() / 'test.floodzones.geojson').read_text())
        self.assertEqual(data['count'],len(data['features']))
        self.assertEqual(data['count'],2)
        self.assert_clean()

    def test_cancel_during_retry(self):
        self.base()
        def cancel(seconds):
            self.state.map_build_cancel.set()
        with patch.object(portal.time, 'sleep',side_effect=cancel):
            self.assertIsNone(self.extract(opener=Mock(side_effect=OSError('drop'))))
        self.assertEqual(self.state.floodzone_files(),{})
        self.assert_clean()

    def test_known_count_progress(self):
        self.base()
        progress = []
        original = self.state.save_map_sync_state
        def save(value):
            progress.append(dict(value))
            return original(value)
        self.state.save_map_sync_state = save
        self.assertIsNone(self.extract([{'type':'FeatureCollection','features':[FEATURE]}]))
        self.assertTrue(any(row.get('current_percent') == 50 and row.get('progress_percent') == 50 for row in progress))
