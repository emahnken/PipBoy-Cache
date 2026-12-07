# Field Cache
# Copyright (c) 2026 Field Cache contributors.
# Checks for the fieldcache-sigint PortaPack service (runs against the simulator, no pyserial needed).
import importlib.util
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import time
import unittest
from urllib import error, request
import zlib

spec = importlib.util.spec_from_file_location('fieldcache_sigint', Path(__file__).resolve().parents[1] / 'app/fieldcache_sigint.py')
sigint = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sigint)
sigint.log.disabled = True

SMALL = bytes((i * 7 + 3) % 251 for i in range(50000))
FAST = 50000000


class AllowlistTests(unittest.TestCase):
    def test_allowed(self):
        for line in ['help', 'ls /CAPTURES', 'filesize /CAPTURES/My Folder/a b.C16', 'rtcset 2026 12 1 10 20 30',
                     'frb 4096', 'fwrite 0A1B', 'gotgps 33.1 -111.7 400', 'crc32 /LOGS/APP.TXT', 'screenshot']:
            with self.subTest(line=line):
                self.assertEqual(sigint.check_command(line), line)

    def test_refused(self):
        for line in ['', 'reboot', 'REBOOT', 'Ls /', '  reboot', ' ls /', 'sendpocsag 1234 5', 'appstart pocsagtx',
                     'unlink /CAPTURES/A', 'flash /FIRMWARE/x.bin', 'hackrf', 'button 5', 'touch 1 1', 'pmemreset',
                     'ls /\r\nreboot', 'ls /\nreboot', 'ls /;reboot', 'ls /\x00', 'ls /\x7f', 'ls\t/', 'exit',
                     'fread 10', 'fwb 12', 'fwb', None, b'ls /']:
            with self.subTest(line=line):
                with self.assertRaises(sigint.ForbiddenCommand):
                    sigint.check_command(line)

    def test_line_length(self):
        # The real PortaPack froze on an 87-character line; 55-character lines are known good.
        self.assertEqual(sigint.MAX_LINE_LENGTH, 56)
        for line in ['filesize /' + 'A' * 46, 'ls /' + 'B' * 52, 'fwrite ' + 'AB' * 24]:
            with self.subTest(length=len(line)):
                self.assertLessEqual(len(line), 56)
                self.assertEqual(sigint.check_command(line), line)
        for line in ['filesize /' + 'A' * 47, 'ls /' + 'B' * 53, 'crc32 /' + 'C' * 80, 'help' + ' ' * 53]:
            with self.subTest(length=len(line)):
                with self.assertRaises(sigint.ForbiddenCommand) as ctx:
                    sigint.check_command(line)
                self.assertIn('too long for the PortaPack console', str(ctx.exception))

    def test_fwrite_rules(self):
        for line in ['fwrite 0A', 'fwrite 0123456789ABCDEF', 'fwrite ' + 'F0' * 24]:
            with self.subTest(line=line):
                self.assertEqual(sigint.check_command(line), line)
        for line in ['fwrite', 'fwrite ', 'fwrite 0a', 'fwrite Ab', 'fwrite 0', 'fwrite ABC', 'fwrite XY',
                     'fwrite 0A 0B', 'fwrite  0A', 'fwrite 0A ', 'fwrite 0x0A', 'fwrite -1', 'fwrite ' + 'AB' * 25,
                     'fwrite ' + 'A' * 49]:
            with self.subTest(line=line):
                with self.assertRaises(sigint.ForbiddenCommand):
                    sigint.check_command(line)
        self.assertNotIn('fwb', sigint.ALLOWED_COMMANDS)
        self.assertIn('fwrite', sigint.UPLOAD_COMMANDS)
        self.assertNotIn('fwb', sigint.UPLOAD_COMMANDS)
        self.assertFalse(hasattr(sigint.MayhemConsole, 'fwb'))
        self.assertLessEqual(len('fwrite ') + 2 * sigint.FWRITE_CHUNK, 55)

    def test_mkdir_only_freqman(self):
        self.assertEqual(sigint.check_command('mkdir /FREQMAN'), 'mkdir /FREQMAN')
        for line in ['mkdir', 'mkdir /', 'mkdir /FREQMAN/X', 'mkdir /LOGS', 'mkdir /freqman', 'mkdir /FREQMAN2',
                     'mkdir /FREQMAN ', 'mkdir  /FREQMAN', ' mkdir /FREQMAN', 'mkdir /FREQMAN/', 'mkdir\t/FREQMAN',
                     'mkdir /FREQMAN;reboot', 'mkdir /FREQMAN\r\nreboot', 'MKDIR /FREQMAN']:
            with self.subTest(line=line):
                with self.assertRaises(sigint.ForbiddenCommand):
                    sigint.check_command(line)
        self.assertIn('mkdir', sigint.UPLOAD_COMMANDS)
        self.assertNotIn('mkdir', sigint.COPY_COMMANDS + sigint.ADSB_COMMANDS)

    def test_allowlist_contents(self):
        for name in ('sendpocsag', 'appstart', 'unlink', 'reboot', 'flash', 'dfu', 'write_memory', 'touch'):
            self.assertNotIn(name, sigint.ALLOWED_COMMANDS)
        self.assertIn('frb', sigint.ALLOWED_COMMANDS)

    def test_console_cannot_write_forbidden_lines(self):
        sim = sigint.SimulatedPortaPack(speed=FAST)
        console = sigint.MayhemConsole(sim, timeout=2)
        with self.assertRaises(sigint.ForbiddenCommand):
            console.run('reboot')
        with self.assertRaises(sigint.ForbiddenCommand):
            console.ls('/;reboot')
        self.assertEqual(sim.received, [])

    def test_simulator_refuses_unlisted_commands(self):
        sim = sigint.SimulatedPortaPack(speed=FAST)
        sim.write(b'sendpocsag 1 1\r\n')
        out = b''
        while not out.endswith(sigint.PROMPT):
            out += sim.read(100)
        self.assertIn(b'sendpocsag?', out)


def read_reply(sim, limit=2.0):
    """Read from the simulator until the prompt, or return what arrived when it stops answering."""
    out = b''
    end = time.time() + limit
    while not out.endswith(sigint.PROMPT) and time.time() < end:
        out += sim.read(100)
    return out


class SimulatorLockupTests(unittest.TestCase):
    # Like the real PortaPack: fwb data and over-long lines freeze it until it is power cycled.
    def setUp(self):
        self.sim = sigint.SimulatedPortaPack(speed=FAST, timeout=0.1)

    def assert_frozen(self):
        self.assertTrue(self.sim.locked)
        self.sim.write(b'help\r\n')
        self.assertEqual(read_reply(self.sim, 0.3), b'')
        self.sim.reopen()
        self.sim.write(b'help\r\n')
        self.assertEqual(read_reply(self.sim, 0.3), b'')
        fresh = sigint.SimulatedPortaPack(speed=FAST, timeout=0.1)
        fresh.write(b'help\r\n')
        self.assertIn(b'Commands:', read_reply(fresh))

    def test_fwb_data_locks_up(self):
        for ending in (b'\r\n', b'\r'):
            with self.subTest(ending=ending):
                self.setUp()
                self.sim.write(b'fopen /FREQMAN/EMERGENCY.TXT\r\n')
                self.assertIn(b'ok', read_reply(self.sim))
                self.sim.write(b'fwb 4\r\n')
                self.assertIn(b'send 4 bytes\r\n', read_reply(self.sim, 0.3))
                self.assertFalse(self.sim.locked)
                self.sim.write(b'f=1' + ending)
                self.assert_frozen()
                self.assertTrue(bytes(self.sim.files['/FREQMAN/EMERGENCY.TXT']).startswith(b'f=146520000'))

    def test_long_line_locks_up(self):
        self.sim.write(b'ls /' + b'A' * 60 + b'\r\n')  # 64 characters: still answered
        self.assertIn(b'No path', read_reply(self.sim))
        self.assertFalse(self.sim.locked)
        self.sim.write(b'ls /' + b'A' * 61 + b'\r\n')
        self.assert_frozen()

    def test_long_line_without_ending_locks_up(self):
        self.sim.write(b'fwrite ' + b'AB' * 60)
        self.assert_frozen()

    def test_fwrite_like_the_firmware(self):
        console = sigint.MayhemConsole(self.sim, timeout=2)
        for line, reply in (('fwrite 0A', b'no open file'), ('fwrite', b'usage: fwrite 0123456789ABCDEF')):
            self.sim.write(line.encode() + b'\r\n')
            self.assertIn(reply, read_reply(self.sim))
        console.fopen('/FREQMAN/EMERGENCY.TXT')
        console.fseek(0)
        for line in ('fwrite 0', 'fwrite ABC', 'fwrite 0G', 'fwrite 0a'):
            self.sim.write(line.encode() + b'\r\n')
            self.assertIn(b'usage: fwrite 0123456789ABCDEF', read_reply(self.sim))
        self.sim.write(b'fwrite 4142\r\n')
        self.assertIn(b'ok', read_reply(self.sim))
        console.fwrite(b'CD')
        console.fclose()
        data = bytes(self.sim.files['/FREQMAN/EMERGENCY.TXT'])
        self.assertTrue(data.startswith(b'ABCD6520000,d=Calling\n'), data[:30])
        self.assertFalse(self.sim.locked)


class CrcTests(unittest.TestCase):
    def test_check_values(self):
        self.assertEqual(sigint.mayhem_crc32(b'123456789'), 0xFC891918)
        self.assertEqual(sigint.mayhem_crc32(b''), 0)
        self.assertEqual(sigint.mayhem_crc32(b'a'), 0x19939B6B)
        self.assertNotEqual(sigint.mayhem_crc32(b'123456789'), zlib.crc32(b'123456789'))

    def test_chaining(self):
        blob = bytes(range(256)) * 300 + b'PortaPack'
        crc = 0
        for start in range(0, len(blob), 7000):
            crc = sigint.mayhem_crc32(blob[start:start + 7000], crc)
        self.assertEqual(crc, sigint.mayhem_crc32(blob))
        self.assertEqual(sigint.mayhem_crc32(b'', crc), crc)

    def test_speed(self):
        start = time.time()
        sigint.mayhem_crc32(bytes(1000000))
        self.assertLess(time.time() - start, 3)


class PathTests(unittest.TestCase):
    def test_sd_paths(self):
        self.assertEqual(sigint.check_sd_path('/'), '/')
        self.assertEqual(sigint.check_sd_path('/CAPTURES/'), '/CAPTURES')
        self.assertEqual(sigint.check_sd_path('/CAPTURES/My Folder'), '/CAPTURES/My Folder')
        for bad in ['', 'CAPTURES', '/CAPTURES/../x', '/..', '/a\x01b', '/a\nb', '/a;b', '/' + 'x' * 250,
                    '/a//b', '/a  b', '/a ', None, 5]:
            with self.subTest(path=bad):
                with self.assertRaises(sigint.ApiError) as ctx:
                    sigint.check_sd_path(bad)
                self.assertEqual(ctx.exception.status, 400)

    def test_copies_stay_inside(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = sigint.SigintService(tmp, simulate=True)
            root = (Path(tmp) / 'sigint' / 'copies').resolve()
            self.assertEqual(service.copy_local_path('/CAPTURES/A.C16'), root / 'CAPTURES' / 'A.C16')
            os.symlink('/etc', root / 'LINK')
            with self.assertRaises(sigint.ApiError):
                service.copy_local_path('/LINK/passwd')
            with self.assertRaises(sigint.ApiError):
                service.copy_local_path('/')


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        self.sim = sigint.SimulatedPortaPack(speed=FAST)
        self.console = sigint.MayhemConsole(self.sim, timeout=2)

    def test_parsing(self):
        words = self.console.help()
        self.assertIn('frb', words)
        self.assertIn('sendpocsag', words)
        self.assertTrue(self.console.echo)
        self.assertRegex(self.console.sysinfo(), r'^\d+d \d\d:\d\d:\d\d$')
        self.assertAlmostEqual(self.console.rtcget() - time.time(), 3600, delta=3)
        self.console.rtcset(time.localtime())
        self.assertAlmostEqual(self.console.rtcget(), time.time(), delta=3)
        entries = self.console.ls('/CAPTURES')
        self.assertIn(('My Folder', True), entries)
        self.assertIn(('TEST_433.C16', False), entries)
        self.assertEqual(self.console.ls('/CAPTURES/My Folder'), [('note 1.TXT', False)])
        self.assertEqual(self.console.filesize('/CAPTURES/TEST_433.C16'), 50000)
        self.assertIsNone(self.console.filesize('/CAPTURES/NOPE'))
        self.assertNotIn('/CAPTURES/NOPE', self.sim.files)
        self.assertEqual(self.console.crc32('/CAPTURES/TEST_433.C16'), sigint.mayhem_crc32(SMALL))
        self.assertNotEqual(self.console.crc32('/CAPTURES/TEST_433.C16'), zlib.crc32(SMALL))
        with self.assertRaises(sigint.ConsoleError):
            self.console.ls('/NOPE')
        self.assertEqual(self.console.screenshot(), '/SCREENSHOTS/SCR_0001.PNG')
        self.assertEqual(self.console.screenshot(), '/SCREENSHOTS/SCR_0002.PNG')
        self.console.gotgps(33.5, -111.9, 400)
        self.assertEqual(self.sim.gps, [33.5, -111.9, 400.0])

    def test_read_blocks(self):
        self.console.fopen('/CAPTURES/TEST_433.C16')
        self.console.fseek(0)
        data = b''.join(self.console.frb(min(4096, 50000 - n)) for n in range(0, 50000, 4096))
        self.console.fclose()
        self.assertEqual(data, SMALL)
        # A file left open (for example by an earlier session) is closed and reopened.
        self.sim.open_path, self.sim.pos = '/LOGS/APP.TXT', 0
        self.console.fopen('/CAPTURES/TEST_433.C16')
        self.console.fseek(0)
        self.assertEqual(self.console.frb(10), SMALL[:10])
        self.console.fclose()
        with self.assertRaises(sigint.ConsoleError):
            self.console.frb(10)

    def test_fopen_leaves_position_at_end(self):
        # Like Mayhem v2.4.0: right after fopen, frb returns nothing until fseek.
        # The empty frb only ends by timing out, so keep that timeout short.
        self.console.timeout = self.sim.timeout = 0.2
        self.console.fopen('/CAPTURES/TEST_433.C16')
        self.assertEqual(self.sim.pos, 50000)
        with self.assertRaises(sigint.ConsoleError):
            self.console.frb(64)
        self.console.fseek(0)
        self.assertEqual(self.console.frb(64), SMALL[:64])
        self.console.fclose()

    def test_crc32_matches_mayhem_crc32(self):
        self.sim.adsb_running = False
        for path, data in list(self.sim.files.items()):
            self.assertEqual(self.console.crc32(path), sigint.mayhem_crc32(data), path)

    def test_writes_only_freqman(self):
        self.console.fopen('/LOGS/APP.TXT')
        with self.assertRaises(sigint.ForbiddenCommand):
            self.console.ftruncate()
        with self.assertRaises(sigint.ForbiddenCommand):
            self.console.fwrite(b'x')
        self.console.fclose()
        self.assertEqual(bytes(self.sim.files['/LOGS/APP.TXT']), b'Mayhem simulator started.\n')
        self.console.fopen('/FREQMAN/EMERGENCY.TXT')
        self.console.fseek(0)
        self.console.ftruncate()
        self.console.fwrite(b'f=1\n')
        with self.assertRaises(sigint.ForbiddenCommand):
            self.console.fwrite(b'x' * (sigint.FWRITE_CHUNK + 1))
        self.console.fclose()
        self.assertEqual(bytes(self.sim.files['/FREQMAN/EMERGENCY.TXT']), b'f=1\n')
        self.assertIn('fwrite 663D310A', self.sim.received)
        self.assertFalse(any(len(line) > sigint.MAX_LINE_LENGTH for line in self.sim.received))


class ServiceCase(unittest.TestCase):
    sim_speed = FAST
    sim_freqman = True

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.service = sigint.SigintService(self.tmp.name, simulate=True, sim_speed=self.sim_speed,
                                            sim_freqman=self.sim_freqman)
        self.addCleanup(self.service.stop)
        self.service.start()
        server = sigint.make_server(self.service, '127.0.0.1', 0)
        # A short poll interval keeps server.shutdown() in the cleanup from waiting 0.5 s per test.
        threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_address[1]
        self.wait(lambda: self.service.status()['connected'])

    def wait(self, check, limit=15):
        end = time.time() + limit
        while time.time() < end:
            value = check()
            if value:
                return value
            time.sleep(0.05)
        self.fail('timed out waiting')

    def call(self, method, path, body=None, raw=None):
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        req = request.Request('http://127.0.0.1:%d%s' % (self.port, path), data=data, method=method)
        try:
            with request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b'{}')

    def finished_job(self):
        return self.wait(lambda: (self.service.get_job()['job'] or {}).get('state') not in (None, 'running')
                         and self.service.get_job()['job'])


class ApiTests(ServiceCase):
    def test_status_and_settings(self):
        st, status = self.call('GET', '/status')
        self.assertEqual(st, 200)
        self.assertTrue(status['simulate'])
        self.assertTrue(status['connected'])
        self.assertIn('frb', status['commands'])
        self.assertNotIn('sendpocsag', status['commands'])
        self.assertNotIn('appstart', status['commands'])
        self.assertRegex(status['device_time'], r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$')
        self.assertFalse(status['busy'])
        self.assertEqual(self.call('GET', '/settings'), (200, {'enabled': False, 'serial_port': 'auto',
                                                              'aircraft_import': False, 'aircraft_retention_hours': 24}))
        for bad in ({'nope': 1}, {'enabled': 'yes'}, {'serial_port': '/etc/passwd'}, {'serial_port': '/dev/../x'},
                    {'aircraft_import': 1}, {'aircraft_retention_hours': 0}, {'aircraft_retention_hours': 169},
                    {'aircraft_retention_hours': True}, {'aircraft_retention_hours': 2.5}):
            st, r = self.call('POST', '/settings', bad)
            self.assertEqual(st, 400, bad)
            self.assertIn('error', r)
        self.assertEqual(self.call('POST', '/settings', {'serial_port': '/dev/ttyACM0'})[1]['serial_port'], '/dev/ttyACM0')
        path = Path(self.tmp.name) / 'sigint' / 'settings.json'
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(path.parent).st_mode), 0o700)
        self.assertEqual(json.loads(path.read_text())['serial_port'], '/dev/ttyACM0')

    def test_files(self):
        st, r = self.call('GET', '/files?path=/CAPTURES')
        self.assertEqual(st, 200)
        self.assertEqual(r['entries'][0], {'name': 'My Folder', 'type': 'dir', 'size': None})
        sizes = {e['name']: e['size'] for e in r['entries']}
        self.assertEqual(sizes['TEST_433.C16'], 50000)
        self.assertEqual(sizes['BIG.C16'], 1000000)
        st, r = self.call('GET', '/files')
        self.assertEqual(r['path'], '/')
        self.assertEqual(self.call('GET', '/files?path=%2FNOPE')[0], 404)
        for bad in ('CAPTURES', '/CAPTURES/..', '/a%01b', '/a%3Bb'):
            self.assertEqual(self.call('GET', '/files?path=' + bad)[0], 400, bad)

    def test_copy_download_delete(self):
        self.assertEqual(self.call('POST', '/copy', {'path': '/CAPTURES/NOPE.C16'})[0], 404)
        self.assertNotIn('/CAPTURES/NOPE.C16', self.service._sim.files)
        self.assertEqual(self.call('POST', '/copy', {'path': '/CAPTURES'})[0], 400)
        self.assertEqual(self.call('POST', '/copy', {'path': '/CAPTURES/My Folder/note 1.TXT'})[0], 200)
        self.assertEqual(self.finished_job()['state'], 'done')
        st, r = self.call('POST', '/copy', {'path': '/CAPTURES/TEST_433.C16'})
        self.assertEqual(st, 200)
        self.assertEqual(r['job']['kind'], 'copy')
        job = self.finished_job()
        self.assertEqual((job['state'], job['bytes_done'], job['bytes_total']), ('done', 50000, 50000))
        local = Path(self.tmp.name) / 'sigint' / 'copies' / 'CAPTURES' / 'TEST_433.C16'
        self.assertEqual(local.read_bytes(), SMALL)
        paths = [c['path'] for c in self.call('GET', '/copies')[1]['copies']]
        self.assertEqual(sorted(paths), ['/CAPTURES/My Folder/note 1.TXT', '/CAPTURES/TEST_433.C16'])

        with request.urlopen('http://127.0.0.1:%d/copies/download?path=%%2FCAPTURES%%2FMy%%20Folder%%2Fnote%%201.TXT'
                             % self.port, timeout=10) as resp:
            self.assertEqual(resp.headers['Content-Type'], 'application/octet-stream')
            self.assertEqual(resp.headers['Content-Disposition'], 'attachment; filename="note_1.TXT"')
            self.assertEqual(resp.read(), b'Folder and file names with spaces work.\n')
        self.assertIn(self.call('GET', '/copies/download?path=/../../etc/passwd')[0], (400, 404))
        self.assertEqual(self.call('GET', '/copies/download?path=/CAPTURES/NOPE')[0], 404)

        st, r = self.call('POST', '/copies/delete', {'path': '/CAPTURES/My Folder/note 1.TXT'})
        self.assertEqual([c['path'] for c in r['copies']], ['/CAPTURES/TEST_433.C16'])
        self.assertFalse((local.parent / 'My Folder').exists())
        self.assertIn('/CAPTURES/My Folder/note 1.TXT', self.service._sim.files)
        self.assertEqual(self.call('POST', '/copies/delete', {'path': '/CAPTURES/NOPE'})[0], 404)

    def test_crc_mismatch_deletes_copy(self):
        console_crc = sigint.MayhemConsole.crc32
        self.addCleanup(setattr, sigint.MayhemConsole, 'crc32', console_crc)
        sigint.MayhemConsole.crc32 = lambda self, path, timeout=None: 0
        self.call('POST', '/copy', {'path': '/CAPTURES/TEST_433.C16'})
        job = self.finished_job()
        self.assertEqual(job['state'], 'failed')
        self.assertIn('CRC32', job['error'])
        folder = Path(self.tmp.name) / 'sigint' / 'copies' / 'CAPTURES'
        self.assertEqual(list(folder.iterdir()), [])

    def test_copy_verifies_with_device_crc(self):
        self.assertEqual(self.call('POST', '/copy', {'path': '/AUDIO/REC_0001.WAV'})[0], 200)
        self.assertEqual(self.finished_job()['state'], 'done')
        local = Path(self.tmp.name) / 'sigint' / 'copies' / 'AUDIO' / 'REC_0001.WAV'
        self.assertEqual(local.read_bytes(), bytes(self.service._sim.files['/AUDIO/REC_0001.WAV']))
        received = self.service._sim.received
        self.assertLess(received.index('fseek 0'), next(i for i, l in enumerate(received) if l.startswith('frb')))

    def test_file_growing_during_copy_fails(self):
        sim = self.service._sim
        sim.adsb_running = False
        path = '/LOGS/APP.TXT'
        frb = sim._cmd_frb

        def frb_then_append(arg, args):
            frb(arg, args)
            sim.files[path] += b'Another line.\n'
        sim._cmd_frb = frb_then_append
        self.call('POST', '/copy', {'path': path})
        job = self.finished_job()
        self.assertEqual(job['state'], 'failed')
        self.assertIn('changed while it was being copied', job['error'])
        self.assertNotIn('CRC32', job['error'])
        self.assertEqual(list((Path(self.tmp.name) / 'sigint' / 'copies' / 'LOGS').iterdir()), [])

    def test_file_growing_after_size_check_is_not_a_crc_mismatch(self):
        # The app appends between the size check and crc32: still reported as a changed file.
        sim = self.service._sim
        sim.adsb_running = False
        path = '/LOGS/APP.TXT'
        crc32 = sim._cmd_crc32

        def append_then_crc32(arg, args):
            sim.files[path] += b'Another line.\n'
            crc32(arg, args)
        sim._cmd_crc32 = append_then_crc32
        self.call('POST', '/copy', {'path': path})
        job = self.finished_job()
        self.assertEqual(job['state'], 'failed')
        self.assertEqual(job['error'], sigint.FILE_CHANGED)

    def test_freqman(self):
        text = 'f=146520000,d=Calling\nf=162550000,d=NOAA WX\n'
        for bad in ({'name': '../x', 'text': text}, {'name': '', 'text': text}, {'name': 'A' * 33, 'text': text},
                    {'name': 'OK', 'text': 'bad\x07'}, {'name': 'OK', 'text': 'x' * 70000}, {'name': 'OK'},
                    {'name': 'OK', 'text': 'caf\u00e9'}, {'name': 'OK', 'text': text, 'path': '/x'}):
            self.assertEqual(self.call('POST', '/freqman', bad)[0], 400)
        st, r = self.call('POST', '/freqman', {'name': 'LOCAL_1', 'text': text * 200})
        self.assertEqual(st, 200)
        self.assertIn({'name': 'LOCAL_1.TXT', 'size': len(text) * 200}, r['files'])
        self.call('POST', '/freqman', {'name': 'LOCAL_1', 'text': 'f=1\n'})
        self.assertIn({'name': 'LOCAL_1.TXT', 'size': 4}, self.call('GET', '/freqman')[1]['files'])
        self.assertEqual(bytes(self.service._sim.files['/FREQMAN/LOCAL_1.TXT']), b'f=1\n')
        self.assertEqual(self.service.get_job()['job']['kind'], 'upload')
        self.assertEqual(self.service._sim.open_path, None)
        self.assertNotIn('mkdir /FREQMAN', self.service._sim.received)

    def test_freqman_writes_with_fwrite_and_verifies(self):
        sim = self.service._sim
        text = ''.join('f=%d,d=Repeater %02d\n' % (146000000 + i * 15000, i) for i in range(40))
        data = text.encode()
        before = len(sim.received)
        st, r = self.call('POST', '/freqman', {'name': 'REPEATERS', 'text': text})
        self.assertEqual(st, 200, r)
        self.assertEqual(bytes(sim.files['/FREQMAN/REPEATERS.TXT']), data)
        sent = sim.received[before:]
        writes = [line for line in sent if line.startswith('fwrite ')]
        chunk = sigint.FWRITE_CHUNK
        self.assertEqual(writes, ['fwrite ' + data[i:i + chunk].hex().upper() for i in range(0, len(data), chunk)])
        self.assertGreater(len(writes), 10)
        self.assertTrue(all(len(line) <= 55 for line in sent))
        self.assertFalse(any(line.startswith('fwb') for line in sent))
        start = sent.index('fopen /FREQMAN/REPEATERS.TXT')
        self.assertEqual(sent[start + 1:start + 3], ['fseek 0', 'ftruncate'])
        end = len(sent) - 1 - sent[::-1].index('fclose')
        self.assertEqual(sent[end + 1:end + 3], ['filesize /FREQMAN/REPEATERS.TXT', 'crc32 /FREQMAN/REPEATERS.TXT'])
        job = self.service.get_job()['job']
        self.assertEqual((job['state'], job['bytes_done'], job['bytes_total']), ('done', len(data), len(data)))
        self.assertFalse(sim.locked)

        # A shorter list replaces the longer one completely.
        st, r = self.call('POST', '/freqman', {'name': 'REPEATERS', 'text': 'f=146520000,d=Short\n'})
        self.assertEqual(st, 200, r)
        self.assertEqual(bytes(sim.files['/FREQMAN/REPEATERS.TXT']), b'f=146520000,d=Short\n')
        self.assertIn({'name': 'REPEATERS.TXT', 'size': 20}, r['files'])

    def test_freqman_largest_list(self):
        text = ('f=146520000,d=Calling\n' * 3000)[:sigint.MAX_FREQMAN_BYTES]
        st, r = self.call('POST', '/freqman', {'name': 'BIG', 'text': text})
        self.assertEqual(st, 200, r)
        self.assertEqual(bytes(self.service._sim.files['/FREQMAN/BIG.TXT']), text.encode())
        self.assertEqual(self.call('POST', '/freqman', {'name': 'BIG', 'text': text + 'f'})[0], 400)

    def test_freqman_verify_failure(self):
        sim = self.service._sim
        fwrite = sim._cmd_fwrite
        for broken in ('drop', 'flip'):
            with self.subTest(broken=broken):
                def lossy(arg, args, broken=broken):
                    # The device answers ok but the SD card ends up different.
                    # Only the first chunk starts with "f" (66): drop it (wrong size) or change it (wrong CRC).
                    if args and args[0].startswith('66'):
                        args = [args[0][2:]] if broken == 'drop' else ['67' + args[0][2:]]
                    fwrite(' '.join(args), args)
                sim._cmd_fwrite = lossy
                st, r = self.call('POST', '/freqman', {'name': 'LIST', 'text': 'f=1,d=One\nf=2,d=Two\nNOAA\n'})
                self.assertEqual((st, r), (502, {'error': sigint.FREQMAN_NOT_SAVED}))
                job = self.service.get_job()['job']
                self.assertEqual((job['kind'], job['state'], job['error']), ('upload', 'failed', sigint.FREQMAN_NOT_SAVED))
                self.assertIsNone(sim.open_path)
                self.assertFalse(self.service.status()['busy'])

    def test_too_long_paths(self):
        sim = self.service._sim
        message = 'That path is too long for the PortaPack console (at most %d characters).' % sigint.MAX_CONSOLE_PATH
        long_dir = '/CAPTURES/' + 'D' * 40
        long_file = '/CAPTURES/' + 'F' * 36 + '.C16'
        sim.dirs.add(long_dir)
        sim.files[long_file] = bytearray(b'data')
        sim.files['/FREQMAN/' + 'L' * 40 + '.TXT'] = bytearray(b'f=1\n')
        before = len(sim.received)
        self.assertEqual(self.call('GET', '/files?path=' + long_dir), (400, {'error': message}))
        self.assertEqual(self.call('POST', '/copy', {'path': long_file}), (400, {'error': message}))
        self.assertEqual(sim.received[before:], [])
        # Listings still work; entries too long to ask about are shown without a size.
        st, r = self.call('GET', '/files?path=/CAPTURES')
        self.assertEqual(st, 200)
        self.assertIn({'name': 'F' * 36 + '.C16', 'type': 'file', 'size': None}, r['entries'])
        st, r = self.call('GET', '/freqman')
        self.assertEqual(st, 200)
        self.assertIn({'name': 'L' * 40 + '.TXT', 'size': None}, r['files'])
        self.assertTrue(all(len(line) <= sigint.MAX_LINE_LENGTH for line in sim.received))
        self.assertFalse(sim.locked)
        self.assertTrue(self.service.status()['connected'])
        # A console call that would still build a too-long line is a 400, not a 500 or a hang.
        console = self.service.console
        with self.assertRaises(sigint.ApiError) as ctx:
            self.service._device(console, console.crc32, '/' + 'X' * 60)
        self.assertEqual((ctx.exception.status, ctx.exception.message), (400, message))

    def test_gps_clock_screenshot(self):
        st, r = self.call('POST', '/gps', {'source': 'manual', 'lat': 33.5, 'lon': -111.9})
        self.assertEqual((st, r), (200, {'sent': {'lat': 33.5, 'lon': -111.9, 'alt': None}}))
        for bad in ({'source': 'manual', 'lat': 91, 'lon': 0}, {'source': 'manual', 'lat': 0, 'lon': -181},
                    {'source': 'manual', 'lat': True, 'lon': 0}, {'source': 'server'}, {},
                    {'source': 'manual', 'lat': 1, 'lon': 1, 'alt': 'high'}):
            self.assertEqual(self.call('POST', '/gps', bad)[0], 400, bad)
        self.service.mesh_url = 'http://127.0.0.1:9'
        self.assertEqual(self.call('POST', '/gps', {'source': 'mesh'})[0], 502)
        st, r = self.call('POST', '/clock/sync', {})
        self.assertEqual(st, 200)
        device = time.mktime(time.strptime(r['device_time'], '%Y-%m-%d %H:%M:%S'))
        self.assertLess(abs(device - time.time()), 3)
        self.assertEqual(self.call('POST', '/screenshot', {}), (200, {'path': '/SCREENSHOTS/SCR_0001.PNG'}))

    def test_http_limits(self):
        self.assertEqual(self.call('POST', '/freqman', raw=b'x' * 140000)[0], 413)
        self.assertEqual(self.call('POST', '/freqman', raw=b'not json')[0], 400)
        for path in ('/nope', '/command', '/raw?cmd=reboot'):
            self.assertEqual(self.call('GET', path)[0], 404)
        self.assertEqual(self.call('GET', '/copy')[0], 405)
        self.assertEqual(self.call('POST', '/status', {})[0], 405)
        self.assertEqual(self.call('POST', '/job/cancel', {})[0], 409)

    def test_never_sends_forbidden_commands(self):
        self.call('GET', '/files?path=/CAPTURES')
        self.call('POST', '/copy', {'path': '/CAPTURES/TEST_433.C16'})
        self.finished_job()
        self.call('POST', '/freqman', {'name': 'A', 'text': 'f=1\n'})
        for line in self.service._sim.received:
            sigint.check_command(line)


class NoFreqmanFolderTests(ServiceCase):
    # Like the first real SD card: no /FREQMAN folder, and fopen cannot create folders.
    sim_freqman = False
    text = 'f=146940000,d=W7ABC\n'

    def test_simulator_has_no_folder(self):
        names = [e['name'] for e in self.call('GET', '/files?path=/')[1]['entries']]
        self.assertNotIn('FREQMAN', names)
        self.assertFalse(any(p.startswith('/FREQMAN') for p in self.service._sim.files))
        self.assertEqual(self.call('GET', '/freqman'), (200, {'files': []}))

    def test_simulator_mkdir(self):
        sim = sigint.SimulatedPortaPack(speed=FAST, freqman=False)
        console = sigint.MayhemConsole(sim, timeout=2)
        console.mkdir('/FREQMAN')
        self.assertIn('/FREQMAN', sim.dirs)
        with self.assertRaises(sigint.ConsoleError):
            console.mkdir('/FREQMAN')
        sim._command('mkdir /NOPE/X')
        out = b''
        while not out.endswith(sigint.PROMPT):
            out += sim.read(100)
        self.assertIn(b'5 No path', out)
        self.assertNotIn('/NOPE/X', sim.dirs)

    def test_folder_created_once(self):
        received = self.service._sim.received
        st, r = self.call('POST', '/freqman', {'name': 'REPEATERS', 'text': self.text})
        self.assertEqual(st, 200, r)
        self.assertEqual(r['files'], [{'name': 'REPEATERS.TXT', 'size': len(self.text)}])
        self.assertEqual(received.count('mkdir /FREQMAN'), 1)
        mkdir = received.index('mkdir /FREQMAN')
        self.assertEqual(received[mkdir - 1], 'ls /')
        self.assertEqual(received[mkdir + 1], 'ls /')
        self.assertLess(mkdir, received.index('fopen /FREQMAN/REPEATERS.TXT'))
        self.assertEqual(bytes(self.service._sim.files['/FREQMAN/REPEATERS.TXT']), self.text.encode())
        self.assertIn('FREQMAN', [e['name'] for e in self.call('GET', '/files?path=/')[1]['entries']])

        # A second save finds the folder and does not call mkdir again.
        before = len(received)
        st, r = self.call('POST', '/freqman', {'name': 'SECOND', 'text': 'f=162550000,d=NOAA\n'})
        self.assertEqual(st, 200, r)
        self.assertEqual([f['name'] for f in r['files']], ['REPEATERS.TXT', 'SECOND.TXT'])
        self.assertNotIn('mkdir /FREQMAN', received[before:])
        self.assertEqual(received.count('mkdir /FREQMAN'), 1)

    def test_mkdir_failure(self):
        sim = self.service._sim
        for reply in ('ok', 'Error calling f_mkdir: 7 Denied'):
            with self.subTest(reply=reply):
                # The device answers but the folder never appears.
                sim._cmd_mkdir = lambda arg, args, reply=reply: sim._reply(reply)
                before = len(sim.received)
                st, r = self.call('POST', '/freqman', {'name': 'REPEATERS', 'text': self.text})
                self.assertEqual((st, r), (502, {'error': 'The PortaPack could not create the FREQMAN folder.'}))
                self.assertEqual(sim.received[before:], ['ls /', 'mkdir /FREQMAN', 'ls /'])
                job = self.service.get_job()['job']
                self.assertEqual((job['kind'], job['state']), ('upload', 'failed'))
                self.assertEqual(job['error'], 'The PortaPack could not create the FREQMAN folder.')
                self.assertNotIn('/FREQMAN/REPEATERS.TXT', sim.files)
                self.assertFalse(self.service.status()['busy'])

    def test_firmware_without_mkdir(self):
        with self.service.lock:
            self.service.commands = [c for c in self.service.commands if c != 'mkdir']
        st, r = self.call('POST', '/freqman', {'name': 'REPEATERS', 'text': self.text})
        self.assertEqual(st, 503)
        self.assertIn('mkdir', r['error'])
        self.assertNotIn('mkdir /FREQMAN', self.service._sim.received)


RAW = '8DA1B2C3990C3A1F5004A2D3E1F7'
SHORT = '5DA1B2C3990C3A' + ' ' * 14


class AdsbParserTests(unittest.TestCase):
    def test_full_line(self):
        line = ('20261201153001 %s ICAO:a1b2c3 Squawk:1200 UAL123 Alt:35000 Lat:38.8977123 Lon:-77.0365456 '
                'Type:1 Hdg:270 Spd:450 Vrate:-640 Sil:3\r\n' % RAW)
        self.assertEqual(sigint.parse_adsb_line(line), {
            'time': time.mktime((2026, 12, 1, 15, 30, 1, 0, 0, -1)), 'icao': 'A1B2C3', 'squawk': '1200',
            'callsign': 'UAL123', 'alt_ft': 35000, 'lat': 38.8977123, 'lon': -77.0365456, 'heading': 270,
            'speed_kt': 450, 'speed_type': 'ground', 'vrate': -640, 'sil': 3})

    def test_partial_lines(self):
        record = sigint.parse_adsb_line('%s ICAO:A1B2C3 Alt:12000' % RAW)
        self.assertEqual((record['time'], record['alt_ft'], record['lat'], record['callsign']), (None, 12000, None, None))
        record = sigint.parse_adsb_line('20261201153001 %s ICAO:A1B2C3 Squawk:7700' % SHORT)
        self.assertEqual((record['icao'], record['squawk'], record['alt_ft']), ('A1B2C3', '7700', None))
        self.assertIsNotNone(record['time'])
        # A short frame without a timestamp: 14 hex digits that look like a date are not mistaken for one.
        record = sigint.parse_adsb_line('20261201153001' + ' ' * 15 + 'ICAO:A1B2C3 Alt:900')
        self.assertEqual((record['time'], record['alt_ft']), (None, 900))
        record = sigint.parse_adsb_line('%s ICAO:ABCDEF N12345 Alt:0 Type:3 Hdg:90 IAS:120 Vrate:0' % RAW)
        self.assertEqual((record['callsign'], record['alt_ft'], record['speed_type'], record['speed_kt'], record['heading']),
                         ('N12345', None, 'ias', 120, 90))
        record = sigint.parse_adsb_line('%s ICAO:ABCDEF TAS:300 Hdg:400' % RAW)
        self.assertEqual((record['speed_type'], record['heading']), ('tas', None))

    def test_bad_positions_are_dropped(self):
        for fields in ('Lat:95.0 Lon:10.0', 'Lat:10.0 Lon:-181', 'Lat:nan Lon:1', 'Lat:10.0'):
            record = sigint.parse_adsb_line('%s ICAO:A1B2C3 Alt:500 %s' % (RAW, fields))
            self.assertEqual((record['lat'], record['lon'], record['alt_ft']), (None, None, 500), fields)

    def test_garbage(self):
        for line in ('', '   ', 'garbage', 'ICAO:A1B2C3', 'ICAO:ZZZZZZ', '20261201153001 abc', RAW,
                     '%s ICAO:ZZZZZZ Alt:100' % RAW, '%s ICAO:A1B2C Alt:100' % RAW, '20261399999999 %s ICAO:A1B2C3' % RAW,
                     '8DA1B2C3 ICAO:A1B2C3', None, 5):
            self.assertIsNone(sigint.parse_adsb_line(line), line)

    def test_simulator_lines(self):
        now = int(time.time())
        records = [sigint.parse_adsb_line(sigint.sim_adsb_line(plane, when, 3600))
                   for when in range(now, now + 30) for plane in sigint.SIM_AIRCRAFT]
        self.assertTrue(all(records))
        by_icao = {}
        for record in records:
            by_icao.setdefault(record['icao'], []).append(record)
        self.assertEqual(len(by_icao), 5)
        self.assertAlmostEqual(records[0]['time'], now + 3600, delta=1)
        positioned = {icao for icao, rs in by_icao.items() if any(r['lat'] is not None for r in rs)}
        self.assertEqual(len(positioned), 4)
        for icao in positioned:
            for r in by_icao[icao]:
                if r['lat'] is not None:
                    self.assertLess(abs(r['lat'] - 38.8977), 1.5)
                    self.assertLess(abs(r['lon'] + 77.0365), 1.5)
                    self.assertTrue(0 <= r['heading'] < 360)
        self.assertTrue(any(r['speed_type'] == 'ias' and r['callsign'] is None for r in records))
        self.assertTrue(any(r['callsign'] and r['lat'] is None and r['alt_ft'] for r in records))
        self.assertTrue(any(r['speed_kt'] and 250 <= r['speed_kt'] <= 460 and r['squawk'] and r['callsign'] for r in records))
        self.assertTrue(all(r['alt_ft'] is None for r in by_icao['AC07D2']))
        short = [line for line in (sigint.sim_adsb_line(p, w) for w in range(now, now + 30) for p in sigint.SIM_AIRCRAFT)
                 if line.split(' ')[1][14:15] == '']
        self.assertTrue(short)

    def test_simulator_appends_once_a_second(self):
        sim = sigint.SimulatedPortaPack(speed=FAST)
        console = sigint.MayhemConsole(sim, timeout=2)
        first = console.filesize(sigint.ADSB_LOG)
        self.assertGreater(first, 0)
        sim._adsb_tick -= 1  # as if a second had passed, without sleeping
        self.assertGreater(console.filesize(sigint.ADSB_LOG), first)
        self.assertIn(('ADSB.TXT', False), console.ls('/LOGS'))


class AircraftImportTests(ServiceCase):
    def setUp(self):
        super().setUp()
        self.sim = self.service._sim
        self.sim.adsb_running = False
        self.sim.files.pop(sigint.ADSB_LOG, None)

    def stamp(self, ago=0):
        return time.strftime('%Y%m%d%H%M%S', time.localtime(time.time() - ago + self.service.clock_offset))

    def log(self, text):
        self.sim.files[sigint.ADSB_LOG] = bytearray(text.encode('ascii'))

    def append(self, text):
        self.sim.files[sigint.ADSB_LOG] += text.encode('ascii')

    def test_missing_log_is_never_created(self):
        state = self.service.import_aircraft_now()
        self.assertIsNone(state['log_size'])
        self.assertIn('no ADS-B log', state['error'])
        self.assertNotIn(sigint.ADSB_LOG, self.sim.files)
        self.assertFalse(any(line.startswith('fopen') for line in self.sim.received))

    def test_offset_and_partial_lines(self):
        first = ('%s %s ICAO:A1B2C3 Squawk:1200 UAL123 Alt:35000\r\n'
                 '%s %s ICAO:A1B2C3 Lat:38.9 Lon:-77.0 Type:1 Hdg:90 Spd:400 Vrate:0\r\n'
                 % (self.stamp(2), RAW, self.stamp(1), RAW))
        self.log(first + '%s ICAO:A1B2C3 Al' % RAW)
        state = self.service.import_aircraft_now()
        self.assertEqual((state['offset'], state['lines_imported'], state['error']), (len(first), 2, None))
        self.assertEqual(state['log_size'], len(self.sim.files[sigint.ADSB_LOG]))
        self.append('t:36000\r\n')
        state = self.service.import_aircraft_now()
        self.assertEqual((state['offset'], state['lines_imported']), (len(self.sim.files[sigint.ADSB_LOG]), 3))
        (plane,) = self.service.list_aircraft()['aircraft']
        self.assertEqual({k: plane[k] for k in ('icao', 'callsign', 'squawk', 'alt_ft', 'lat', 'lon', 'heading', 'speed_kt',
                                                 'speed_type', 'vrate')},
                         {'icao': 'A1B2C3', 'callsign': 'UAL123', 'squawk': '1200', 'alt_ft': 36000, 'lat': 38.9,
                          'lon': -77.0, 'heading': 90, 'speed_kt': 400, 'speed_type': 'ground', 'vrate': 0})
        # The device clock is an hour ahead; times are stored in server time.
        self.assertAlmostEqual(plane['position_time'], time.time() - 1, delta=3)
        self.assertAlmostEqual(plane['last_seen'], time.time(), delta=3)
        self.assertEqual(len(self.service.aircraft_tracks('A1B2C3')['tracks']['A1B2C3']), 1)
        # Nothing new: same offset, nothing imported; the file was only closed again.
        self.assertEqual(self.service.import_aircraft_now()['lines_imported'], 3)
        self.assertIsNone(self.sim.open_path)

    def test_first_check_reads_only_the_last_64_kb(self):
        line = '%s ICAO:%%06X Alt:1000\r\n' % RAW
        text = ''.join(line % n for n in range(3000))
        self.log(text)
        state = self.service.import_aircraft_now()
        size = len(text)
        self.assertGreater(size, sigint.ADSB_CHUNK)
        self.assertEqual(state['offset'], size)
        whole = text[size - sigint.ADSB_CHUNK:].split('\n', 1)[1]
        self.assertEqual(state['lines_imported'], whole.count('\n'))
        self.assertEqual(len(self.service.list_aircraft()['aircraft']), whole.count('\n'))
        frb = [int(c.split()[1]) for c in self.sim.received if c.startswith('frb ')]
        self.assertEqual(sum(frb), sigint.ADSB_CHUNK)
        self.assertTrue(all(n <= sigint.BLOCK for n in frb))
        # A smaller file (a new log) starts over from its beginning.
        self.log('%s ICAO:ABCDEF Alt:2000\r\n' % RAW)
        state = self.service.import_aircraft_now()
        self.assertEqual((state['offset'], state['lines_imported']), (len(self.sim.files[sigint.ADSB_LOG]),
                                                                       whole.count('\n') + 1))

    def test_offset_survives_a_restart(self):
        text = '%s ICAO:A1B2C3 Alt:1000\r\n' % RAW
        self.log(text)
        self.service.import_aircraft_now()
        self.append('%s ICAO:A1B2C3 Alt:2000\r\n' % RAW)
        self.service.stop()
        again = sigint.SigintService(self.tmp.name, simulate=True, sim_speed=FAST)
        self.addCleanup(again.stop)
        self.assertEqual(again.aircraft_import_status()['offset'], len(text))
        again._sim = self.sim
        again.start()
        self.wait(lambda: again.status()['connected'])
        state = again.import_aircraft_now()
        self.assertEqual((state['offset'], state['lines_imported']), (len(self.sim.files[sigint.ADSB_LOG]), 1))
        self.assertEqual(again.list_aircraft()['aircraft'][0]['alt_ft'], 2000)

    def backlog(self, size):
        """Append exactly size bytes of old reports, one per aircraft (a filler line pads the end)."""
        line = '%s ICAO:%%06X Alt:1000\r\n' % RAW
        lines = [line % (0x100000 + n) for n in range(size // len(line % 0) - 1)]
        rest = size - sum(map(len, lines))
        self.append(''.join(lines) + 'x' * (rest - 2) + '\r\n')
        return lines

    def frb_bytes(self, since):
        return sum(int(c.split()[1]) for c in self.sim.received[since:] if c.startswith('frb '))

    def test_long_backlog_is_skipped(self):
        self.log('%s ICAO:A1B2C3 Alt:1000\r\n' % RAW)
        offset = self.service.import_aircraft_now()['offset']
        lines = self.backlog(sigint.ADSB_MAX_BACKLOG + 1000)
        self.append('%s ICAO:ABCDEF Alt:2000\r\n' % RAW)
        size = len(self.sim.files[sigint.ADSB_LOG])
        sent = len(self.sim.received)
        sigint.log.disabled = False
        self.addCleanup(setattr, sigint.log, 'disabled', True)
        with self.assertLogs('fieldcache-sigint', 'INFO') as logs:
            state = self.service.import_aircraft_now()
        skipped = size - sigint.ADSB_CHUNK - offset
        self.assertEqual((state['offset'], state['log_size'], state['skipped_bytes']), (size, size, skipped))
        self.assertEqual(self.frb_bytes(sent), sigint.ADSB_CHUNK)
        self.assertIn('fseek %d' % (size - sigint.ADSB_CHUNK), self.sim.received[sent:])
        self.assertIn('Skipped %d KB of old ADS-B log.' % (skipped // 1024), [r.getMessage() for r in logs.records])
        icaos = {plane['icao'] for plane in self.service.list_aircraft()['aircraft']}
        self.assertIn('ABCDEF', icaos)
        self.assertNotIn('%06X' % (0x100000 + len(lines) // 2), icaos)
        self.assertNotIn('100000', icaos)
        # The next check reads only new lines and skips nothing more.
        self.append('%s ICAO:ABCDEF Alt:3000\r\n' % RAW)
        state = self.service.import_aircraft_now()
        self.assertEqual((state['offset'], state['skipped_bytes']), (len(self.sim.files[sigint.ADSB_LOG]), skipped))

    def test_backlog_of_256_kb_is_read(self):
        self.log('%s ICAO:A1B2C3 Alt:1000\r\n' % RAW)
        offset = self.service.import_aircraft_now()['offset']
        lines = self.backlog(sigint.ADSB_MAX_BACKLOG)
        sent = len(self.sim.received)
        state = self.service.import_aircraft_now()
        self.assertEqual(state['skipped_bytes'], 0)
        self.assertEqual(self.frb_bytes(sent), sigint.ADSB_CHUNK)
        self.assertIn('fseek %d' % offset, self.sim.received[sent:])
        self.assertLess(state['offset'], offset + sigint.ADSB_CHUNK + 1)
        self.assertGreater(state['offset'], offset + sigint.ADSB_CHUNK - len(lines[0]))
        self.assertIn('100000', {plane['icao'] for plane in self.service.list_aircraft()['aircraft']})
        for _ in range(4):
            state = self.service.import_aircraft_now()
        self.assertEqual((state['offset'], state['skipped_bytes']), (len(self.sim.files[sigint.ADSB_LOG]), 0))
        self.assertEqual(state['lines_imported'], len(lines) + 1)

    def test_skipped_bytes_start_at_zero_after_a_restart(self):
        self.log('%s ICAO:A1B2C3 Alt:1000\r\n' % RAW)
        self.assertEqual(self.service.import_aircraft_now()['skipped_bytes'], 0)
        self.backlog(sigint.ADSB_MAX_BACKLOG + 1)
        state = self.service.import_aircraft_now()
        self.assertGreater(state['skipped_bytes'], 0)
        size = len(self.sim.files[sigint.ADSB_LOG])
        self.assertEqual(json.loads(self.service.aircraft_state_path.read_text()), {'offset': size, 'log_size': size})
        self.service.stop()
        again = sigint.SigintService(self.tmp.name, simulate=True, sim_speed=FAST)
        self.addCleanup(again.stop)
        state = again.aircraft_import_status()
        self.assertEqual((state['offset'], state['skipped_bytes']), (size, 0))

    def test_prune(self):
        old = time.time() - 3 * 3600
        with self.service.db_lock, self.service._db as db:
            db.execute("INSERT INTO aircraft (icao, last_seen) VALUES ('AAAAAA', ?)", (old,))
            db.execute("INSERT INTO positions VALUES ('AAAAAA', ?, 1, 2, 3)", (old,))
        self.service.update_settings({'aircraft_retention_hours': 2})
        self.service.prune_aircraft()
        self.assertEqual(self.service.list_aircraft(86400)['aircraft'], [])
        self.assertEqual(self.service.aircraft_tracks(since=0)['tracks'], {})

    def test_import_requires_connection_and_no_job(self):
        self.call('POST', '/copy', {'path': '/CAPTURES/BIG.C16'})
        st, r = self.call('POST', '/aircraft/import', {})
        if self.service.get_job()['job']['state'] == 'running':
            self.assertEqual(st, 409)
        self.finished_job()
        self.service.stop()
        self.assertEqual(self.call('POST', '/aircraft/import', {})[0], 503)


class AircraftApiTests(ServiceCase):
    def test_simulated_aircraft(self):
        st, r = self.call('GET', '/aircraft')
        self.assertEqual((st, r['aircraft'], r['import']['enabled']), (200, [], False))
        self.assertEqual(self.call('POST', '/settings', {'aircraft_import': True})[1]['aircraft_import'], True)
        self.assertTrue(self.service.status()['connected'])
        r = self.wait(lambda: (lambda a: len(a['aircraft']) == 5 and a)(self.call('GET', '/aircraft')[1]))
        planes = {a['icao']: a for a in r['aircraft']}
        self.assertTrue(r['import']['enabled'])
        self.assertGreater(r['import']['lines_imported'], 0)
        self.assertEqual(sorted(planes['A12F45']), sorted(sigint.AIRCRAFT_FIELDS))
        self.assertIsNone(planes['A12F45']['callsign'])
        self.assertEqual(planes['A12F45']['speed_type'], 'ias')
        self.assertIsNone(planes['A8D3B9']['lat'])
        self.assertEqual(planes['A8D3B9']['callsign'], 'EJA512')
        self.assertIsNone(planes['AC07D2']['alt_ft'])
        self.assertIsNotNone(planes['AC07D2']['lat'])
        seen = [a['last_seen'] for a in r['aircraft']]
        self.assertEqual(seen, sorted(seen, reverse=True))
        self.assertLess(abs(max(seen) - time.time()), 10)
        st, r = self.call('GET', '/aircraft/tracks?icao=a4f2b1')
        points = r['tracks']['A4F2B1']
        self.assertGreater(len(points), 5)
        self.assertEqual([p[0] for p in points], sorted(p[0] for p in points))
        self.assertTrue(all(len(p) == 4 for p in points))
        st, r = self.call('GET', '/aircraft/tracks?since=0')
        self.assertEqual(sorted(r['tracks']), ['A12F45', 'A4F2B1', 'A6C3E9', 'AC07D2'])
        self.assertEqual(self.call('GET', '/aircraft/tracks?since=%d' % (time.time() + 600))[1], {'tracks': {}})
        self.assertEqual(self.call('POST', '/aircraft/import', {})[0], 200)
        for bad in ('/aircraft?max_age=9', '/aircraft?max_age=86401', '/aircraft?max_age=x', '/aircraft?max_age=1.5',
                    '/aircraft/tracks?icao=XYZ', '/aircraft/tracks?icao=A1B2C3D', '/aircraft/tracks?since=abc',
                    '/aircraft/tracks?since=1.5'):
            self.assertEqual(self.call('GET', bad)[0], 400, bad)
        self.assertEqual(self.call('POST', '/aircraft', {})[0], 405)
        self.assertEqual(self.call('GET', '/aircraft/import')[0], 405)
        self.assertEqual(stat.S_IMODE(os.stat(Path(self.tmp.name) / 'sigint' / 'aircraft.db').st_mode), 0o600)
        for line in self.service._sim.received:
            sigint.check_command(line)


class SlowCopyTests(ServiceCase):
    sim_speed = 200000

    def test_progress_busy_and_cancel(self):
        self.assertEqual(self.call('POST', '/copy', {'path': '/CAPTURES/BIG.C16'})[0], 200)
        self.wait(lambda: self.service.get_job()['job']['bytes_done'] > 0)
        self.assertTrue(self.call('GET', '/status')[1]['busy'])
        self.assertEqual(self.call('POST', '/copy', {'path': '/CAPTURES/TEST_433.C16'})[0], 409)
        self.assertEqual(self.call('POST', '/freqman', {'name': 'A', 'text': 'f=1\n'})[0], 409)
        st, r = self.call('POST', '/job/cancel', {})
        self.assertEqual(st, 200)
        job = self.finished_job()
        self.assertEqual(job['state'], 'canceled')
        self.assertLess(job['bytes_done'], 1000000)
        folder = Path(self.tmp.name) / 'sigint' / 'copies' / 'CAPTURES'
        self.assertEqual(list(folder.iterdir()), [])
        self.assertIsNone(self.service._sim.open_path)
        self.assertFalse(self.call('GET', '/status')[1]['busy'])
        self.assertEqual(self.call('POST', '/job/cancel', {})[0], 409)


if __name__ == '__main__':
    unittest.main()
