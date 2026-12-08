# Field Cache
# Copyright (c) 2026 Field Cache contributors.
# Checks for the fieldcache-mesh radio service (runs without the meshtastic package).
import importlib.util
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from urllib import error, request

spec = importlib.util.spec_from_file_location('fieldcache_mesh', Path(__file__).resolve().parents[1] / 'app/fieldcache_mesh.py')
mesh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mesh)
mesh.log.disabled = True

REMOTE = 0x11223344
OTHER = 0x55667788


def packet(num, decoded, **extra):
    data = {'from': num, 'to': 0xFFFFFFFF, 'channel': 0, 'rxSnr': 6.5, 'rxRssi': -80, 'hopStart': 3, 'hopLimit': 1,
            'decoded': decoded}
    data.update(extra)
    return data


class ServiceCase(unittest.TestCase):
    simulate = False
    sim_interval = 10

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.service = mesh.MeshService(self.tmp.name, simulate=self.simulate, sim_interval=self.sim_interval)
        self.addCleanup(self.service.store.close)
        self.addCleanup(self.service.stop)

    def serve(self):
        server = mesh.make_server(self.service, '127.0.0.1', 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_address[1]

    def call(self, method, path, body=None, raw=None):
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        req = request.Request('http://127.0.0.1:%d%s' % (self.port, path), data=data, method=method)
        try:
            with request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b'{}')


class SettingsTests(ServiceCase):
    def test_defaults_and_storage(self):
        self.assertEqual(self.service.get_settings(), mesh.DEFAULT_SETTINGS)
        mesh_dir = Path(self.tmp.name) / 'mesh'
        self.assertEqual(stat.S_IMODE(os.stat(mesh_dir).st_mode), 0o700)
        self.assertTrue((mesh_dir / 'mesh.db').exists())
        self.service.update_settings({'host': 'radio.local', 'enabled': True})
        path = mesh_dir / 'settings.json'
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(json.loads(path.read_text())['host'], 'radio.local')
        self.assertEqual(mesh.MeshService(self.tmp.name).get_settings()['enabled'], True)

    def test_validation(self):
        bad = [{'bogus': 1}, {'port': 0}, {'port': 70000}, {'port': True}, {'port': '4403'},
               {'retention_days': 0}, {'retention_days': 3651}, {'enabled': 'yes'}, {'transport': 'ble'},
               {'host': 'bad host'}, {'host': 'a;b'}, {'host': '-x.example'}, {'serial_port': 'COM3'},
               {'serial_port': '/dev/../etc/passwd'}, {'show_untracked': 1}, {'enabled': True}]
        for update in bad:
            with self.subTest(update=update):
                with self.assertRaises(mesh.ApiError) as ctx:
                    mesh.validate_settings(update, mesh.DEFAULT_SETTINGS)
                self.assertEqual(ctx.exception.status, 400)
        good = [{'host': '192.168.1.40'}, {'host': 'fe80::1'}, {'host': 'cardputer.lan'}, {'serial_port': '/dev/ttyACM0'},
                {'serial_port': 'auto'}, {'port': 65535}, {'retention_days': 3650}, {'transport': 'serial', 'enabled': True}]
        for update in good:
            with self.subTest(update=update):
                mesh.validate_settings(update, mesh.DEFAULT_SETTINGS)

    def test_bad_file_falls_back(self):
        path = Path(self.tmp.name) / 'mesh' / 'settings.json'
        path.write_text(json.dumps({'port': 'x', 'retention_days': 9, 'enabled': True}))
        settings = mesh.MeshService(self.tmp.name).get_settings()
        self.assertEqual(settings['port'], 4403)
        self.assertEqual(settings['retention_days'], 9)
        self.assertFalse(settings['enabled'])

    def test_loopback_only(self):
        for host in ('127.0.0.1', '127.1.2.3', '::1', 'localhost'):
            self.assertTrue(mesh.is_loopback(host), host)
        for host in ('0.0.0.0', '192.168.1.2', '::', 'example.com'):
            self.assertFalse(mesh.is_loopback(host), host)
        self.assertNotEqual(mesh.main(['--listen', '0.0.0.0', '--data-dir', self.tmp.name]), 0)


class FindPortTests(unittest.TestCase):
    LIKELY = [0x239A, 0x303A]
    NEVER = [0x1366, 0x1915, 0x0483, 0x04B4, 0x0925]

    @staticmethod
    def port(device, vid):
        return SimpleNamespace(device=device, vid=vid)

    def find(self, *ports):
        return mesh.find_mesh_port(list(ports), self.LIKELY, self.NEVER)

    def test_portapack_alone_is_not_a_radio(self):
        with self.assertRaisesRegex(RuntimeError, 'No Meshtastic radio'):
            self.find(self.port('/dev/ttyACM0', mesh.PORTAPACK_VID))

    def test_radio_found_next_to_portapack(self):
        portapack = self.port('/dev/ttyACM0', mesh.PORTAPACK_VID)
        self.assertEqual(self.find(portapack, self.port('/dev/ttyACM1', 0x303A)), '/dev/ttyACM1')
        # A radio from a maker the library does not know is still found when it is the only other port.
        self.assertEqual(self.find(portapack, self.port('/dev/ttyUSB0', 0x10C4)), '/dev/ttyUSB0')

    def test_known_radio_maker_wins(self):
        self.assertEqual(self.find(self.port('/dev/ttyUSB0', 0x1A86), self.port('/dev/ttyACM1', 0x303A)), '/dev/ttyACM1')

    def test_ruled_out_and_non_usb_ports_are_skipped(self):
        with self.assertRaisesRegex(RuntimeError, 'No Meshtastic radio'):
            self.find(self.port('/dev/ttyACM0', 0x0483), self.port('/dev/ttyS0', None))

    def test_several_candidates_ask_for_the_port(self):
        with self.assertRaisesRegex(RuntimeError, r'/dev/ttyUSB0, /dev/ttyUSB1.*USB port setting'):
            self.find(self.port('/dev/ttyUSB1', 0x1A86), self.port('/dev/ttyUSB0', 0x10C4))


class PacketTests(ServiceCase):
    def test_text_message(self):
        self.service.handle_packet(packet(REMOTE, {'portnum': 'TEXT_MESSAGE_APP', 'text': 'hello there'}, channel=1))
        msgs = self.service.store.messages(0, 10)
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]['text'], 'hello there')
        self.assertEqual((msgs[0]['direction'], msgs[0]['delivery'], msgs[0]['to'], msgs[0]['channel']),
                         ('in', 'received', 'broadcast', 1))
        node = self.service.store.get_node(REMOTE)
        self.assertEqual((node['snr'], node['rssi'], node['hops_away'], node['id']), (6.5, -80, 2, '!11223344'))
        self.assertIsNotNone(node['last_heard'])

    def test_position_tracked_vs_untracked(self):
        pos = {'portnum': 'POSITION_APP', 'position': {'latitudeI': 388977000, 'longitudeI': -770365000, 'altitude': 12}}
        self.service.handle_packet(packet(REMOTE, pos))
        self.service.handle_packet(packet(OTHER, {'portnum': 'POSITION_APP', 'position': {'latitude': 38.9, 'longitude': -77.0}}))
        node = self.service.store.get_node(REMOTE)
        self.assertAlmostEqual(node['lat'], 38.8977)
        self.assertAlmostEqual(node['lon'], -77.0365)
        self.assertEqual(self.service.store.tracks(REMOTE, 0)[str(REMOTE)], [])
        self.service.set_node_flags(REMOTE, {'tracked': True})
        self.service.handle_packet(packet(REMOTE, pos))
        self.service.handle_packet(packet(OTHER, {'portnum': 'POSITION_APP', 'position': {'latitude': 38.9, 'longitude': -77.0}}))
        self.assertEqual(len(self.service.store.tracks(REMOTE, 0)[str(REMOTE)]), 1)
        self.assertEqual(self.service.store.tracks(OTHER, 0)[str(OTHER)], [])
        self.assertEqual(list(self.service.store.tracks(None, 0)), [str(REMOTE)])
        self.assertAlmostEqual(self.service.store.get_node(OTHER)['lat'], 38.9)

    def test_telemetry_and_nodeinfo(self):
        self.service.handle_packet(packet(REMOTE, {'portnum': 'TELEMETRY_APP', 'telemetry': {'deviceMetrics': {'batteryLevel': 77}}}))
        self.service.handle_packet(packet(REMOTE, {'portnum': 'NODEINFO_APP', 'user': {
            'id': '!11223344', 'longName': 'Ridge', 'shortName': 'RDG', 'hwModel': 'HELTEC_V3'}}))
        node = self.service.store.get_node(REMOTE)
        self.assertEqual((node['battery'], node['long_name'], node['short_name'], node['hw_model']), (77, 'Ridge', 'RDG', 'HELTEC_V3'))

    def test_defensive(self):
        for bad in (None, [], {}, {'from': 'x'}, {'from': 5, 'decoded': 'x'}, {'from': 5, 'decoded': {'portnum': 'POSITION_APP'}},
                    {'from': 6, 'decoded': {'portnum': 'TELEMETRY_APP', 'telemetry': 3}},
                    {'from': 7, 'decoded': {'portnum': 'POSITION_APP', 'position': {'latitude': 'a'}}}):
            self.service.handle_packet(bad)
        self.assertEqual(self.service.store.messages(0, 10), [])
        self.assertIsNone(self.service.store.get_node(5)['lat'])

    def test_merge_nodes(self):
        self.service.merge_nodes({REMOTE: {'num': REMOTE, 'user': {'longName': 'Merged', 'shortName': 'MRG', 'hwModel': 'T_ECHO'},
                                           'position': {'latitude': 1.5, 'longitude': 2.5, 'time': int(time.time())},
                                           'deviceMetrics': {'batteryLevel': 55}, 'lastHeard': int(time.time()),
                                           'snr': 3.0, 'hopsAway': 1}})
        node = self.service.store.get_node(REMOTE)
        self.assertEqual((node['long_name'], node['battery'], node['hops_away'], node['lat']), ('Merged', 55, 1, 1.5))

    def test_prune(self):
        self.service.handle_packet(packet(REMOTE, {'portnum': 'NODEINFO_APP', 'user': {}}))
        self.service.set_node_flags(REMOTE, {'tracked': True})
        now = time.time()
        for age_days in (40, 31, 5, 0):
            self.service.store.set_position(REMOTE, 1.0, 2.0, None, None, now - age_days * 86400, True)
        self.service.prune()
        self.assertEqual(len(self.service.store.tracks(REMOTE, 0)[str(REMOTE)]), 2)
        self.service.update_settings({'retention_days': 1})
        self.service.prune()
        self.assertEqual(len(self.service.store.tracks(REMOTE, 0)[str(REMOTE)]), 1)


class SendTests(ServiceCase):
    def setUp(self):
        super().setUp()
        self.sent = []
        self.service.handle_packet(packet(REMOTE, {'portnum': 'NODEINFO_APP', 'user': {'longName': 'Remote'}}))

    def connect(self):
        sent = self.sent

        class FakeIface:
            def sendText(self, text, destinationId='^all', wantAck=False, channelIndex=0):
                sent.append((text, destinationId, wantAck, channelIndex))
                return SimpleNamespace(id=99)
        self.service.iface, self.service.connected = FakeIface(), True

    def status_of(self, body):
        try:
            self.service.send(body)
        except mesh.ApiError as exc:
            return exc.status
        return 200

    def test_validation(self):
        self.connect()
        self.assertEqual(self.status_of({'to': 'broadcast', 'text': ''}), 400)
        self.assertEqual(self.status_of({'to': 'broadcast', 'text': '   '}), 400)
        self.assertEqual(self.status_of({'to': 'broadcast', 'text': 'x' * 201}), 400)
        self.assertEqual(self.status_of({'to': 'broadcast', 'text': 'é' * 101}), 400)
        self.assertEqual(self.status_of({'to': 'broadcast', 'text': 'é' * 100}), 200)
        self.assertEqual(self.status_of({'to': 'broadcast', 'text': 'hi', 'channel': 8}), 400)
        self.assertEqual(self.status_of({'to': 'everyone', 'text': 'hi'}), 400)
        self.assertEqual(self.status_of({'to': True, 'text': 'hi'}), 400)
        self.assertEqual(self.status_of({'to': 'broadcast', 'text': 'hi', 'extra': 1}), 400)
        self.assertEqual(self.sent, [('é' * 100, '^all', False, 0)])

    def test_messaging_flag(self):
        self.connect()
        self.assertEqual(self.status_of({'to': REMOTE, 'text': 'dm'}), 403)
        self.assertEqual(self.status_of({'to': OTHER, 'text': 'dm'}), 404)
        self.service.set_node_flags(REMOTE, {'messaging': True})
        result = self.service.send({'to': REMOTE, 'channel': 1, 'text': 'dm'})['message']
        self.assertEqual((result['to'], result['direction'], result['delivery'], result['channel']), (REMOTE, 'out', 'sent', 1))
        self.assertEqual(self.sent, [('dm', REMOTE, True, 1)])
        # A routing reply from the destination marks it delivered.
        self.service.handle_packet({'from': REMOTE, 'decoded': {'portnum': 'ROUTING_APP', 'requestId': 99}})
        self.assertEqual(self.service.store.messages(0, 10)[-1]['delivery'], 'delivered')

    def test_not_connected(self):
        self.assertEqual(self.status_of({'to': 'broadcast', 'text': 'hi'}), 503)
        self.assertEqual(self.service.store.messages(0, 10), [])

    def test_send_failure_is_stored(self):
        class Broken:
            def sendText(self, *args, **kwargs):
                raise OSError('radio busy')
        self.service.iface, self.service.connected = Broken(), True
        self.assertEqual(self.service.send({'to': 'broadcast', 'text': 'hi'})['message']['delivery'], 'failed')


class SecretChannelTests(ServiceCase):
    def test_status_never_exposes_channel_key(self):
        touched = []

        class ChannelSettings:
            name = ''

            @property
            def psk(self):
                touched.append(True)
                return b'\x01SECRETKEYBYTES'

        class SecondSettings(ChannelSettings):
            name = 'Ops'

        iface = SimpleNamespace(
            getMyNodeInfo=lambda: {'num': REMOTE, 'user': {'longName': 'Local', 'shortName': 'LOC', 'hwModel': 'M5STACK_CARDPUTER_ADV'}},
            metadata=SimpleNamespace(firmware_version='2.6.11'),
            localNode=SimpleNamespace(localConfig=SimpleNamespace(lora=SimpleNamespace(region='US')), channels=[
                SimpleNamespace(index=0, role=1, settings=ChannelSettings()),
                SimpleNamespace(index=1, role=2, settings=SecondSettings()),
                SimpleNamespace(index=2, role=0, settings=ChannelSettings())]),
            nodesByNum={})
        self.service._sync_from_iface(iface)
        self.service.iface, self.service.connected = iface, True
        self.serve()
        status, body = self.call('GET', '/status')
        self.assertEqual(status, 200)
        self.assertEqual(body['channels'], [{'index': 0, 'name': 'Primary', 'role': 'PRIMARY'},
                                            {'index': 1, 'name': 'Ops', 'role': 'SECONDARY'}])
        self.assertEqual((body['firmware_version'], body['region'], body['local_node']['num']), ('2.6.11', 'US', REMOTE))
        text = json.dumps(body)
        self.assertNotIn('psk', text.lower())
        self.assertNotIn('SECRET', text)
        self.assertEqual(touched, [])
        db = (Path(self.tmp.name) / 'mesh' / 'mesh.db').read_bytes()
        self.assertNotIn(b'SECRET', db)


class CheckTests(ServiceCase):
    def test_not_connected(self):
        result = self.service.check()
        self.assertFalse(result['ok'])
        self.assertIn('turned off', result['message'])
        self.assertIsNone(result['ms'])
        self.assertEqual(self.service.status()['last_check']['ok'], False)

    def test_answer_records_firmware_and_last_heard(self):
        class Answers:
            def ping(self, timeout):
                return '2.7.22'
        self.service.iface, self.service.connected = Answers(), True
        result = self.service.check()
        self.assertTrue(result['ok'])
        status = self.service.status()
        self.assertEqual(status['firmware_version'], '2.7.22')
        self.assertIsNotNone(status['last_rx'])
        self.assertFalse(self.service._lost)

    def test_no_answer_drops_the_connection(self):
        for error_class, words in ((TimeoutError, 'did not answer'), (BrokenPipeError, 'BrokenPipeError')):
            with self.subTest(error=error_class.__name__):
                class Silent:
                    def ping(self, timeout):
                        raise error_class('x')
                iface = Silent()
                self.service.iface, self.service.connected, self.service._lost = iface, True, False
                result = self.service.check()
                self.assertFalse(result['ok'])
                self.assertIn(words, result['message'])
                self.assertTrue(self.service._lost)
                self.assertIn('Reconnecting', self.service._lost_reason)

    def test_closed_connection_ends_the_reader(self):
        replies = [b'x', b'']
        iface = SimpleNamespace(_readBytes=lambda length: replies.pop(0))
        mesh._guard_reads(iface)
        self.assertEqual(iface._readBytes(1), b'x')
        with self.assertRaises(ConnectionResetError):
            iface._readBytes(1)
        quiet = SimpleNamespace(_readBytes=lambda length: None)
        mesh._guard_reads(quiet)
        self.assertIsNone(quiet._readBytes(1))

    def test_real_probe_reads_metadata_reply(self):
        import sys
        sent = []

        class AdminMessage:
            get_device_metadata_request = False

        class Node:
            def _sendAdmin(self, request, wantResponse=True, onResponse=None):
                sent.append(request.get_device_metadata_request)
                onResponse({'decoded': {'portnum': 'ADMIN_APP', 'admin': {
                    'getDeviceMetadataResponse': {'firmwareVersion': '2.7.22.abc'}}}})
        pkg, sub = type(sys)('meshtastic'), type(sys)('meshtastic.protobuf')
        sub.admin_pb2 = SimpleNamespace(AdminMessage=AdminMessage)
        pkg.protobuf = sub
        old = {k: sys.modules.get(k) for k in ('meshtastic', 'meshtastic.protobuf')}
        sys.modules.update({'meshtastic': pkg, 'meshtastic.protobuf': sub})
        try:
            firmware = mesh.MeshService._probe(SimpleNamespace(localNode=Node()), 1)
        finally:
            for key, value in old.items():
                if value is None:
                    sys.modules.pop(key, None)
                else:
                    sys.modules[key] = value
        self.assertEqual((firmware, sent), ('2.7.22.abc', [True]))


class HttpSimulateTests(ServiceCase):
    simulate = True
    sim_interval = 0.2

    def setUp(self):
        super().setUp()
        self.serve()
        self.service.start()
        self.wait_for(lambda: self.call('GET', '/status')[1].get('connected'))

    def wait_for(self, check, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            if check():
                return
            time.sleep(0.1)
        self.fail('timed out')

    def test_end_to_end(self):
        status, body = self.call('GET', '/status')
        self.assertTrue(body['simulate'])
        self.assertEqual(body['local_node']['long_name'], 'FieldCache Sim')
        self.assertEqual([c['name'] for c in body['channels']], ['Primary', 'Ops'])
        self.assertEqual((body['region'], body['firmware_version']), ('US', 'sim'))
        self.wait_for(lambda: len([n for n in self.call('GET', '/nodes')[1]['nodes'] if n['lat'] is not None]) >= 3)
        nodes = self.call('GET', '/nodes')[1]['nodes']
        remote = [n for n in nodes if not n['is_local']]
        self.assertEqual(len(remote), 3)
        self.assertEqual({n['hw_model'] for n in remote}, {'M5STACK_CARDPUTER_ADV', 'HELTEC_V3', 'T_ECHO'})
        self.assertTrue(all(n['battery'] is not None and n['snr'] is not None for n in remote))
        a, b = remote[0]['num'], remote[1]['num']

        self.assertEqual(self.call('POST', '/nodes/%d' % a, {'tracked': True})[0], 200)
        self.assertEqual(self.call('POST', '/nodes/%d' % a, {'tracked': 'yes'})[0], 400)
        self.assertEqual(self.call('POST', '/nodes/%d' % a, {})[0], 400)
        self.assertEqual(self.call('POST', '/nodes/999999999', {'tracked': True})[0], 404)
        self.wait_for(lambda: len(self.call('GET', '/tracks?node=%d' % a)[1]['tracks'][str(a)]) >= 2)
        self.assertEqual(self.call('GET', '/tracks?node=%d' % b)[1]['tracks'][str(b)], [])
        self.assertIn(str(a), self.call('GET', '/tracks')[1]['tracks'])
        self.assertEqual(self.call('GET', '/tracks?node=abc')[0], 400)

        self.assertEqual(self.call('POST', '/send', {'to': 'broadcast', 'text': 'hello mesh'})[0], 200)
        self.assertEqual(self.call('POST', '/send', {'to': b, 'text': 'dm'})[0], 403)
        self.call('POST', '/nodes/%d' % b, {'messaging': True})
        status, body = self.call('POST', '/send', {'to': b, 'text': 'dm ok'})
        self.assertEqual((status, body['message']['delivery']), (200, 'sent'))
        self.wait_for(lambda: self.call('GET', '/messages')[1]['messages'][-1]['delivery'] == 'delivered', timeout=5)
        msgs = self.call('GET', '/messages?limit=5000')[1]['messages']
        self.assertEqual([m['text'] for m in msgs if m['direction'] == 'out'], ['hello mesh', 'dm ok'])
        self.assertEqual(msgs[0]['from_name'], 'FieldCache Sim')
        self.assertEqual(len(self.call('GET', '/messages?limit=1')[1]['messages']), 1)
        self.assertEqual(self.call('GET', '/messages?limit=0')[0], 400)

        self.assertEqual(self.call('GET', '/settings')[1], mesh.DEFAULT_SETTINGS)
        self.assertEqual(self.call('POST', '/settings', {'port': 70000})[0], 400)
        self.assertEqual(self.call('POST', '/settings', {'bogus': 1})[0], 400)
        status, body = self.call('POST', '/settings', {'retention_days': 7})
        self.assertEqual((status, body['retention_days']), (200, 7))
        self.assertEqual(self.call('GET', '/nope')[0], 404)
        self.assertEqual(self.call('GET', '/send')[0], 405)
        self.assertEqual(self.call('POST', '/send', raw=b'[1]')[0], 400)
        self.assertEqual(self.call('POST', '/send', raw=b'{bad')[0], 400)
        self.assertEqual(self.call('POST', '/send', raw=b'x' * (17 * 1024))[0], 413)

    def test_check_endpoint(self):
        self.assertEqual(self.call('GET', '/check')[0], 405)
        status, body = self.call('POST', '/check', {})
        self.assertEqual((status, body['ok'], body['source']), (200, True, 'manual'))
        status = self.call('GET', '/status')[1]
        self.assertTrue(status['last_check']['ok'])
        self.assertIsNotNone(status['last_rx'])

    def test_quiet_link_is_checked_and_reconnected(self):
        first = self.service.iface
        first._stop.set()  # the simulated link goes dead: no packets, and writes fail
        old = mesh.AUTO_CHECK_INTERVAL
        mesh.AUTO_CHECK_INTERVAL = 0.5
        self.addCleanup(setattr, mesh, 'AUTO_CHECK_INTERVAL', old)
        self.wait_for(lambda: self.service.iface is not None and self.service.iface is not first, timeout=20)
        self.assertEqual(self.service.last_check['source'], 'auto')

    def test_reconnect_on_settings_change(self):
        first = self.service.iface
        self.call('POST', '/settings', {'host': '10.0.0.5'})
        self.wait_for(lambda: self.service.connected and self.service.iface is not first)
        self.assertEqual(self.call('GET', '/status')[1]['last_error'], None)


if __name__ == '__main__':
    unittest.main()
