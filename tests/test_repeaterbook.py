"""RepeaterBook search client, parser and portal routes against a local fake server (never the internet)."""
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from test_kiwix_catalog import portal
import fieldcache_repeaterbook as rb
from fieldcache_vault import KeyVault

TOKEN = 'rbuapp_' + 'Fake0token' * 3 + 'Q9z1'
UA = 'Field Cache/1.0 (personal radio programming; owner@example.com)'

# Made-up rows in RepeaterBook's export format.
ROWS = [
    {'State ID': '06', 'Rptr ID': '501', 'Frequency': '146.82000', 'Input Freq': '146.22000', 'PL': '127.3', 'TSQ': '127.3',
     'Nearest City': 'Fresno', 'Landmark': 'Tower Hill', 'State': 'California', 'Lat': '36.7', 'Long': '-119.8',
     'Callsign': 'k6zzz', 'Use': 'OPEN', 'Operational Status': 'On-air', 'FM Analog': 'Yes', 'D-Star': 'No',
     'System Fusion': 'Yes', 'Notes': 'Net\tTuesdays', 'Last Update': '2026-09-15 12:00:00 extra text'},
    {'State ID': '06', 'Rptr ID': '502', 'Frequency': 442.1, 'Input Freq': 447.1, 'Nearest City': 'Clovis',
     'State': 'California', 'Callsign': 'W6ZZY', 'Use': 'CLOSED', 'Operational Status': 'On-air',
     'FM Analog': 'No', 'DMR': 'Yes', 'DMR Color Code': '3', 'DMR ID': 311555},
    {'State ID': '06', 'Rptr ID': 'x', 'Frequency': '145.31', 'Input Freq': '144.71', 'PL': 'D023',
     'Nearest City': 'Madera, North', 'Callsign': 'N6ZZX', 'Operational Status': 'Off-air', 'FM Analog': 'Yes'},
    {'Frequency': 'none', 'Callsign': 'BAD'},
    'not a row',
    {'Frequency': '1294.5', 'Callsign': 'AB6ZZ', 'Tetra Capable': True, 'M17': 1, 'Operational Status': 'Testing'},
]


class FakeRepeaterBook(BaseHTTPRequestHandler):
    reply = (200, {'count': len(ROWS), 'results': ROWS}, {})
    seen = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        FakeRepeaterBook.seen.append({'path': url.path, 'query': parse_qs(url.query), 'headers': self.headers})
        status, body, headers = FakeRepeaterBook.reply
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class ServerTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), FakeRepeaterBook)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = 'http://127.0.0.1:%d/api/export.php' % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        rb.reset_repeaterbook_throttle()
        self.addCleanup(rb.reset_repeaterbook_throttle)
        FakeRepeaterBook.seen = []
        FakeRepeaterBook.reply = (200, {'count': len(ROWS), 'results': ROWS}, {})
        env = patch.dict(os.environ, {rb.URL_ENV: self.url})
        env.start()
        self.addCleanup(env.stop)

    def respond(self, status, body, headers=None):
        FakeRepeaterBook.reply = (status, body, headers or {})


class ParserTests(unittest.TestCase):
    def parse(self, **options):
        return rb.parse_results(ROWS, **options)

    def test_fields(self):
        first = self.parse()[0]
        self.assertEqual(first['callsign'], 'K6ZZZ')
        self.assertEqual((first['output_mhz'], first['input_mhz'], first['offset_mhz']), (146.82, 146.22, -0.6))
        self.assertEqual((first['tone_up'], first['tone_down']), ('127.3', '127.3'))
        self.assertEqual(first['location'], 'Fresno, California')
        self.assertEqual((first['lat'], first['lon']), (36.7, -119.8))
        self.assertEqual((first['access'], first['status']), ('open', 'on-air'))
        self.assertEqual((first['mode'], first['modes']), ('FM', ['FM', 'FUSION']))
        self.assertEqual(first['notes'], 'Net Tuesdays')
        self.assertEqual(first['last_update'], '2026-09-15 12:00:00')
        self.assertEqual(first['rb_link'], 'https://www.repeaterbook.com/repeaters/details.php?state_id=06&ID=501')
        self.assertEqual(first['freqman'], 'f=146820000,d=K6ZZZ Fresno California')
        self.assertIsNone(first['freqman_skip'])

    def test_digital_and_numbers(self):
        dmr = next(r for r in self.parse() if r['callsign'] == 'W6ZZY')
        self.assertEqual((dmr['mode'], dmr['color_code'], dmr['dmr_id'], dmr['access']), ('DMR', 3, 311555, 'closed'))
        self.assertEqual(dmr['offset_mhz'], 5.0)
        self.assertIsNone(dmr['freqman'])
        self.assertEqual(dmr['freqman_skip'], 'The PortaPack cannot decode DMR.')
        other = next(r for r in self.parse() if r['callsign'] == 'AB6ZZ')
        self.assertEqual((other['mode'], other['modes'], other['status']), ('OTHER', ['OTHER'], 'unknown'))
        self.assertIsNone(other['location'])
        self.assertIsNone(other['rb_link'])

    def test_off_air_sort_and_skips(self):
        self.assertEqual([r['callsign'] for r in self.parse()], ['K6ZZZ', 'W6ZZY', 'AB6ZZ'])
        rows = self.parse(include_off_air=True)
        self.assertEqual([r['callsign'] for r in rows], ['N6ZZX', 'K6ZZZ', 'W6ZZY', 'AB6ZZ'])
        off = rows[0]
        self.assertEqual((off['status'], off['tone_up'], off['location'], off['rb_link']), ('off-air', 'D023N', 'Madera, North', None))

    def test_band_filter(self):
        self.assertEqual([r['callsign'] for r in self.parse(band='2m', include_off_air=True)], ['N6ZZX', 'K6ZZZ'])
        self.assertEqual([r['callsign'] for r in self.parse(band='70cm')], ['W6ZZY'])
        self.assertEqual(self.parse(band='10m'), [])

    def test_loose_keys_and_cap(self):
        rows = [{'FREQUENCY': '%.4f' % (440 + i / 1000), 'call sign': 'x y', 'Analog Capable': 'on', 'uplink_tone': '88.5',
                 'Repeater-ID': str(i), 'state id': '01'} for i in range(1200, 0, -1)]
        parsed = rb.parse_results(rows)
        self.assertEqual(len(parsed), rb.MAX_RESULTS)
        self.assertEqual(parsed[0]['output_mhz'], 440.001)
        self.assertEqual((parsed[0]['tone_up'], parsed[0]['mode'], parsed[0]['callsign']), ('88.5', 'FM', None))
        self.assertTrue(parsed[0]['rb_link'].endswith('state_id=01&ID=1'))

    def test_no_flags_is_fm(self):
        entry = rb.parse_row({'Frequency': '147.0'})
        self.assertEqual((entry['mode'], entry['modes'], entry['input_mhz'], entry['offset_mhz']), ('FM', [], None, None))

    def test_reply_shapes(self):
        self.assertEqual(rb.results_of([1]), [1])
        self.assertEqual(rb.results_of({'count': 0, 'results': None}), [])
        self.assertEqual(rb.results_of({'count': 0}), [])
        for bad in ('text', {'results': 'x'}, {'status': 'error', 'message': 'odd'}, None):
            with self.subTest(bad=bad), self.assertRaises(rb.RepeaterBookError) as caught:
                rb.results_of(bad)
            self.assertEqual(caught.exception.status, 502)


class InputTests(unittest.TestCase):
    def test_options(self):
        options = rb.options()
        self.assertEqual(len(options['states']), 51)
        self.assertEqual(len({s['id'] for s in options['states']}), 51)
        self.assertIn({'name': 'District of Columbia', 'id': '11'}, options['states'])
        self.assertEqual(options['states'][0], {'name': 'Alabama', 'id': '01'})
        self.assertEqual(options['bands'], ['any', '10m', '6m', '2m', '1.25m', '70cm', '33cm', '23cm'])
        self.assertEqual((options['credit'], options['link']), ('Data courtesy of RepeaterBook.com', 'https://www.repeaterbook.com'))

    def test_valid(self):
        options = rb.validate_search({'state': '06', 'service': 'gmrs', 'mode': 'analog', 'band': '70cm', 'city': " St. Mary's-Hill ",
                                      'callsign': ' k6% ', 'include_off_air': True})
        self.assertEqual(options, {'state': '06', 'service': 'gmrs', 'mode': 'analog', 'band': '70cm', 'city': "St. Mary's-Hill",
                                   'callsign': 'K6%', 'include_off_air': True})
        self.assertEqual(rb.search_query(options), [('state_id', '06'), ('mode', 'analog'), ('city', "St. Mary's-Hill"),
                                                    ('callsign', 'K6%'), ('stype', 'gmrs')])
        plain = rb.validate_search({'state': '06', 'service': 'amateur', 'city': '', 'callsign': None})
        self.assertEqual(rb.search_query(plain), [('state_id', '06')])
        self.assertEqual(rb.search_purpose(plain), 'RepeaterBook search: California')

    def test_invalid(self):
        good = {'state': '06', 'service': 'amateur'}
        for change, word in (({'state': '03'}, 'state'), ({'state': 6}, 'state'), ({'service': 'marine'}, 'service'),
                             ({'mode': 'fm'}, 'mode'), ({'band': '2km'}, 'band'), ({'city': 'x' * 41}, 'city'),
                             ({'city': 'a&b'}, 'city'), ({'city': 5}, 'city'), ({'callsign': 'W6-AB'}, 'call sign'),
                             ({'callsign': 'A' * 11}, 'call sign'), ({'include_off_air': 'yes'}, 'include_off_air')):
            with self.subTest(change=change), self.assertRaises(rb.RepeaterBookError) as caught:
                rb.validate_search(dict(good, **change))
            self.assertEqual(caught.exception.status, 400)
            self.assertIn(word, caught.exception.message)

    def test_base_url(self):
        for url in ('https://rb.example/api/export.php', 'http://127.0.0.1:9/x', 'http://localhost/x'):
            with self.subTest(url=url), patch.dict(os.environ, {rb.URL_ENV: url}):
                self.assertEqual(rb.base_url(), url)
        for url in ('http://example.com/x', 'ftp://127.0.0.1/x', 'https://user:pw@rb.example/x', 'file:///etc/passwd',
                    'http://127.0.0.2.example/x'):
            with self.subTest(url=url), patch.dict(os.environ, {rb.URL_ENV: url}), self.assertRaises(rb.RepeaterBookError) as caught:
                rb.base_url()
            self.assertEqual((caught.exception.status, caught.exception.message), (500, 'The RepeaterBook address is not allowed.'))
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(rb.base_url(), 'https://www.repeaterbook.com/api/export.php')

    def test_build_url(self):
        self.assertEqual(rb.build_url([('state_id', '06'), ('city', 'San Luis Obispo'), ('callsign', 'K6%')], 'https://x/e.php'),
                         'https://x/e.php?state_id=06&city=San%20Luis%20Obispo&callsign=K6%25')


class ClientTests(ServerTestCase):
    def credentials(self):
        self.used = getattr(self, 'used', 0) + 1
        return TOKEN, UA

    def search(self, **body):
        return rb.search(rb.validate_search(dict({'state': '06', 'service': 'amateur'}, **body)), self.credentials)

    def error(self, call):
        rb.reset_repeaterbook_throttle()
        with self.assertRaises(rb.RepeaterBookError) as caught:
            call()
        return caught.exception.status, caught.exception.message

    def test_search_request(self):
        result = self.search(mode='DMR', callsign='k6%')
        self.assertEqual((result['total'], result['count']), (6, 3))
        self.assertEqual(result['credit'], 'Data courtesy of RepeaterBook.com')
        request = FakeRepeaterBook.seen[-1]
        self.assertEqual(request['path'], '/api/export.php')
        self.assertEqual(request['query'], {'state_id': ['06'], 'mode': ['DMR'], 'callsign': ['K6%']})
        self.assertEqual(request['headers']['X-RB-App-Token'], TOKEN)
        self.assertEqual(request['headers']['User-Agent'], UA)
        self.assertEqual(request['headers']['Accept'], 'application/json')

    def test_check_token(self):
        self.assertEqual(rb.check_token(self.credentials), {'ok': True, 'message': 'RepeaterBook accepted the token.'})
        self.assertEqual(FakeRepeaterBook.seen[-1]['query'], {'callsign': ['W1AW']})

    def test_throttle(self):
        self.search()
        with self.assertRaises(rb.RepeaterBookError) as caught:
            self.search()
        self.assertEqual(caught.exception.status, 429)
        self.assertRegex(caught.exception.message, r'^Wait (10|9) seconds before asking RepeaterBook again\.$')
        self.assertEqual((len(FakeRepeaterBook.seen), self.used), (1, 1))

    def test_retry_after_blocks(self):
        self.respond(429, {'code': 'rate_limited'}, {'Retry-After': '120'})
        self.assertEqual(self.error(self.search), (429, 'RepeaterBook asked us to slow down. Try again in 120 seconds.'))
        self.respond(200, ROWS)
        with patch.object(rb.time, 'monotonic', return_value=rb.time.monotonic() + 30):
            with self.assertRaises(rb.RepeaterBookError) as caught:
                self.search()
        self.assertIn('Wait 9', caught.exception.message)
        self.assertEqual(len(FakeRepeaterBook.seen), 1)

    def test_retry_after_values(self):
        self.assertEqual(rb.retry_after(None), 60)
        self.assertEqual(rb.retry_after('junk'), 60)
        self.assertEqual(rb.retry_after('0'), 1)
        self.assertEqual(rb.retry_after('99999'), 3600)
        self.assertEqual(rb.retry_after('Wed, 21 Oct 2015 07:28:00 GMT'), 1)
        self.respond(429, b'')
        self.assertEqual(self.error(self.search), (429, 'RepeaterBook asked us to slow down. Try again in 60 seconds.'))

    def test_error_table(self):
        cases = (
            ((401, {'status': 'error', 'code': 'auth_missing'}), 'rejected the token'),
            ((401, b''), 'rejected the token'),
            ((200, {'status': 'error', 'code': 'auth_invalid'}), 'rejected the token'),
            ((403, {'code': 'auth_revoked'}), 'no longer active'),
            ((403, {'error': 'auth_inactive'}), 'no longer active'),
            ((403, {'code': 'auth_scope_denied'}), 'North America'),
            ((403, b'Forbidden'), 'North America'),
            ((403, {'error': 'ua_mismatch'}), 'User-Agent does not match'),
            ((500, {'code': 'server'}), 'could not read'),
            ((404, b'nope'), 'could not read'),
            ((200, b'<html>'), 'could not read'),
            ((304, b''), 'redirected'),
        )
        for (status, body), words in cases:
            self.respond(status, body)
            with self.subTest(status=status, body=body):
                code, message = self.error(self.search)
                self.assertEqual(code, 502)
                self.assertIn(words, message)
                self.assertNotIn(TOKEN, message)

    def test_redirect_not_followed(self):
        self.respond(302, b'', {'Location': self.url.replace('/api/export.php', '/elsewhere')})
        self.assertEqual(self.error(self.search), (502, 'RepeaterBook redirected the request, so it was stopped.'))
        self.assertEqual([s['path'] for s in FakeRepeaterBook.seen], ['/api/export.php'])

    def test_reply_cap(self):
        with patch.object(rb, 'MAX_REPLY', 100):
            self.assertEqual(self.error(self.search), (502, 'RepeaterBook sent a reply Field Cache could not read.'))

    def test_unreachable(self):
        with patch.dict(os.environ, {rb.URL_ENV: 'http://127.0.0.1:1/api/export.php'}):
            self.assertEqual(self.error(self.search), (502, 'No internet connection, or RepeaterBook could not be reached.'))

    def test_bad_address_skips_throttle_and_token(self):
        with patch.dict(os.environ, {rb.URL_ENV: 'http://example.com/x'}):
            self.assertEqual(self.error(self.search)[0], 500)
        self.assertEqual(getattr(self, 'used', 0), 0)
        self.search()

    def test_tls_verification_on(self):
        handlers = rb.opener_for('https://rb.example/x').handlers
        https = next(h for h in handlers if isinstance(h, rb.urlrequest.HTTPSHandler))
        self.assertEqual(https._context.verify_mode, rb.ssl.CERT_REQUIRED)
        self.assertTrue(https._context.check_hostname)


class RouteTests(ServerTestCase):
    def setUp(self):
        super().setUp()
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for target, value in ((KeyVault, 1024), (portal.AdminAccess, 1000)):
            setting = patch.object(target, 'SCRYPT_N' if target is KeyVault else 'HASH_ITERATIONS', value)
            setting.start()
            self.addCleanup(setting.stop)
        self.vault = KeyVault(self.root / 'vault.json', self.root / 'audit.log')
        self.password = 'test admin password'
        self.state = portal.PortalState.__new__(portal.PortalState)
        self.state.key_vault = self.vault
        self.state.admin_access = portal.AdminAccess(self.root / 'admin.json')
        self.token = self.state.admin_access.configure('', True, '', self.password)
        self.replies = []

    def handler(self, path, payload=None, token=None):
        handler = portal.PortalHandler.__new__(portal.PortalHandler)
        handler.portal_state = self.state
        handler.path = path
        handler.admin_token = Mock(return_value=self.token if token is None else token)
        handler.send_json = Mock(side_effect=lambda body, status=200, **_: self.replies.append(json.dumps(body)))
        handler.headers = Message()
        handler.headers['Host'] = 'fieldcache.local'
        handler.headers['Content-Type'] = 'application/json'
        raw = json.dumps(payload or {}).encode()
        handler.headers['Content-Length'] = str(len(raw))
        handler.rfile = BytesIO(raw)
        return handler

    def get(self, path='/api/repeaterbook', **options):
        handler = self.handler(path, **options)
        handler.do_GET()
        call = handler.send_json.call_args
        return call.kwargs.get('status', 200), call.args[0]

    def post(self, suffix, payload=None, **options):
        handler = self.handler('/api/repeaterbook/' + suffix, payload, **options)
        handler.do_POST()
        call = handler.send_json.call_args
        return call.kwargs.get('status', 200), call.args[0]

    def save(self):
        return self.post('token', {'token': TOKEN, 'user_agent': UA})

    def test_get_without_vault(self):
        status, body = self.get()
        self.assertEqual(status, 200)
        self.assertEqual(body['vault'], {'available': True, 'exists': False, 'unlocked': False})
        self.assertIsNone(body['token'])
        self.assertEqual(body['modes'], ['any', 'analog', 'DMR', 'NXDN', 'P25', 'tetra'])
        self.assertEqual(body['services'], ['amateur', 'gmrs'])
        self.assertEqual(len(body['states']), 51)

    def test_vault_messages(self):
        self.assertEqual(self.save(), (404, {'error': 'Create the key vault first in Settings > Security.'}))
        self.assertEqual(self.post('search', {'state': '06', 'service': 'amateur'})[0], 404)
        self.vault.create(self.password)
        self.vault.lock()
        self.assertEqual(self.save(), (423, {'error': 'Unlock the key vault first: sign out and sign in again.'}))

    def test_token_lifecycle(self):
        self.vault.create(self.password)
        self.assertEqual(self.post('search', {'state': '06', 'service': 'amateur'}),
                         (409, {'error': 'Save your RepeaterBook token first.'}))
        self.assertEqual(self.post('token/delete', {'confirm': 'DELETE'}), (404, {'error': 'No RepeaterBook token is saved.'}))
        status, body = self.save()
        self.assertEqual(status, 200)
        self.assertEqual((body['token']['last4'], body['token']['user_agent']), ('Q9z1', UA))
        self.assertTrue(body['vault']['unlocked'])
        self.assertEqual(self.post('token/delete', {'confirm': 'yes'}), (400, {'error': 'Type DELETE to confirm this action.'}))
        status, body = self.post('token/delete', {'confirm': 'DELETE'})
        self.assertEqual((status, body['token']), (200, None))

    def test_bad_token_input(self):
        self.vault.create(self.password)
        for payload in ({'token': 'xyz_' + 'a' * 20, 'user_agent': UA}, {'token': 'app_short', 'user_agent': UA},
                        {'token': TOKEN + '!', 'user_agent': UA}, {'token': None, 'user_agent': UA},
                        {'token': TOKEN, 'user_agent': 'no email address'}, {'token': TOKEN, 'user_agent': 'a@b.c'},
                        {'token': TOKEN, 'user_agent': 'owner@example.com\r\nX: 1'}):
            with self.subTest(payload=payload):
                status, body = self.post('token', payload)
                self.assertEqual(status, 400)
        self.assertIsNone(self.vault.service_token_info('repeaterbook'))

    def test_search_and_test(self):
        self.vault.create(self.password)
        self.save()
        status, body = self.post('test')
        self.assertEqual((status, body), (200, {'ok': True, 'message': 'RepeaterBook accepted the token.'}))
        self.assertEqual(self.post('search', {'state': '06', 'service': 'amateur'})[0], 429)
        rb.reset_repeaterbook_throttle()
        status, body = self.post('search', {'state': '06', 'service': 'gmrs', 'band': '2m', 'include_off_air': True})
        self.assertEqual(status, 200)
        self.assertEqual([r['callsign'] for r in body['repeaters']], ['N6ZZX', 'K6ZZZ'])
        self.assertEqual((body['total'], body['count'], body['link']), (6, 2, 'https://www.repeaterbook.com'))
        self.assertEqual(FakeRepeaterBook.seen[-1]['query'], {'state_id': ['06'], 'stype': ['gmrs']})
        self.assertEqual(self.post('search', {'state': '06', 'service': 'amateur', 'band': 'x'})[0], 400)
        self.vault.lock()
        rb.reset_repeaterbook_throttle()
        self.assertEqual(self.post('search', {'state': '06', 'service': 'amateur'})[0], 423)
        audit = self.vault.audit_path.read_text()
        for action in ('service-token-saved', 'service-token-used', 'RepeaterBook search: California', 'RepeaterBook connection test'):
            self.assertIn(action, audit)
        self.assertNotIn(TOKEN, audit)
        self.assertFalse(any(TOKEN in reply for reply in self.replies))

    def test_errors_pass_through(self):
        self.vault.create(self.password)
        self.save()
        self.respond(403, {'error': 'ua_mismatch'})
        self.assertEqual(self.post('test'), (502, {'error': rb.UA_MISMATCH}))

    def test_paths_and_gates(self):
        for path in ('x', 'token/', 'token/../test', 'search/1', ''):
            with self.subTest(path=path):
                self.assertEqual(self.post(path)[0], 404)
        self.assertEqual(self.get('/api/repeaterbook/states')[0], 404)
        self.assertEqual(self.get(token='wrong')[0], 401)
        self.assertEqual(self.post('search', token='wrong')[0], 401)
        handler = self.handler('/api/repeaterbook/token', {'token': TOKEN, 'user_agent': UA})
        handler.headers.replace_header('Content-Type', 'text/plain')
        handler.do_POST()
        self.assertEqual(handler.send_json.call_args.kwargs['status'], 415)
        handler = self.handler('/api/repeaterbook/test')
        handler.headers['Origin'] = 'http://evil.example'
        handler.do_POST()
        self.assertEqual(handler.send_json.call_args.kwargs['status'], 403)
        handler = self.handler('/api/repeaterbook/test', {'pad': 'x' * 5000})
        handler.do_POST()
        self.assertEqual(handler.send_json.call_args.kwargs['status'], 413)

    def test_no_admin_password(self):
        self.state.admin_access = portal.AdminAccess(self.root / 'none.json')
        for status, body in (self.get(token=''), self.post('search', {'state': '06', 'service': 'amateur'}, token='')):
            self.assertEqual(status, 403)
            self.assertTrue(body['admin_password_required'])
        self.assertEqual(FakeRepeaterBook.seen, [])

    def test_module_missing(self):
        with patch.object(portal, 'fieldcache_repeaterbook', None):
            self.assertEqual(self.get(), (503, {'error': 'Install the repeater service first.'}))
            self.assertEqual(self.post('search'), (503, {'error': 'Install the repeater service first.'}))

    def test_minimal_state(self):
        class State:
            admin_access = self.state.admin_access
            key_vault = self.vault
        self.state = State()
        self.assertEqual(self.get()[0], 200)


if __name__ == '__main__':
    unittest.main()
