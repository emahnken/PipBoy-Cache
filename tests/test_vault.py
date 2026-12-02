"""Offline vault lifecycle and HTTP authorization regressions."""
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from test_kiwix_catalog import portal
from preppercache_vault import KeyVault, VaultError


class VaultTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        setting = patch.object(KeyVault, 'SCRYPT_N', 1024)
        setting.start()
        self.addCleanup(setting.stop)
        setting = patch.object(portal.AdminAccess, 'HASH_ITERATIONS', 1000)
        setting.start()
        self.addCleanup(setting.stop)
        self.vault = KeyVault(self.root / 'vault.json', self.root / 'audit.log')
        self.password = 'test admin password'
        self.state = portal.PortalState.__new__(portal.PortalState)
        self.state.key_vault = self.vault
        self.state.admin_access = portal.AdminAccess(self.root / 'admin.json')
        self.token = self.state.admin_access.configure('', True, '', self.password)

    def create(self):
        return self.vault.create(self.password)

    def handler(self, suffix, payload=None, admin=False):
        handler = portal.PortalHandler.__new__(portal.PortalHandler)
        handler.portal_state = self.state
        handler.path = ('/api/admin/' if admin else '/api/security/vault/') + suffix
        handler.admin_token = Mock(return_value=self.token)
        handler.send_json = Mock()
        handler.headers = Message()
        handler.headers['Host'] = 'pipboy.local'
        handler.headers['Content-Type'] = 'application/json'
        handler.headers['X-Real-IP'] = '192.0.2.1'
        raw = json.dumps(payload or {}).encode()
        handler.headers['Content-Length'] = str(len(raw))
        handler.rfile = BytesIO(raw)
        return handler

    def post(self, suffix, payload=None, admin=False):
        handler = self.handler(suffix, payload, admin)
        handler.do_POST()
        return handler.send_json.call_args

    def test_missing(self):
        self.assertFalse(self.vault.status()['exists'])
        self.assertFalse(self.vault.unlock(self.password))
        with self.assertRaises(VaultError) as error:
            self.vault.generate_radio_key('Radio', 1)
        self.assertEqual(error.exception.status, 404)

    def test_create_and_restart(self):
        code = self.create()
        self.assertRegex(code, r'^[0-9A-HJKMNP-TV-Z]{4}(-[0-9A-HJKMNP-TV-Z]{4}){5}$')
        self.assertTrue(self.vault.status()['unlocked'])
        restarted = KeyVault(self.vault.path, self.vault.audit_path)
        self.assertFalse(restarted.status()['unlocked'])
        self.assertTrue(restarted.unlock(self.password))

    def test_duplicate_create(self):
        self.create()
        with self.assertRaises(VaultError) as error:
            self.create()
        self.assertEqual(error.exception.status, 409)

    def test_lock_unlock(self):
        self.create(); self.vault.lock()
        self.assertFalse(self.vault.unlock('wrong'))
        self.assertTrue(self.vault.status()['needs_recovery'])
        self.assertTrue(self.vault.unlock(self.password))
        self.assertFalse(self.vault.status()['needs_recovery'])

    def test_rewrap_locked(self):
        self.create(); self.vault.lock()
        self.vault.rewrap(self.password, 'new password')
        self.assertFalse(self.vault.unlock(self.password))
        self.assertTrue(self.vault.unlock('new password'))

    def test_rewrap_wrong(self):
        self.create()
        with self.assertRaises(VaultError) as error:
            self.vault.rewrap('wrong', 'new password')
        self.assertEqual(error.exception.status, 403)

    def test_recover_rotates(self):
        code = self.create(); self.vault.lock()
        replacement = self.vault.recover(code.lower().replace('-', ' '), 'new password')
        self.assertNotEqual(code, replacement)
        with self.assertRaises(VaultError):
            self.vault.recover(code, self.password)
        self.assertTrue(self.vault.unlock('new password'))

    def test_destroy(self):
        self.create(); self.vault.destroy()
        self.assertFalse(self.vault.status()['exists'])
        self.assertTrue(self.vault.audit_path.exists())

    def test_generate(self):
        self.create()
        for algorithm, length, slot in [('aes-128', 32, 1), ('aes-256', 64, 2)]:
            key = self.vault.generate_radio_key('Radio', slot, algorithm)
            value = self.vault.reveal_radio_key(key['id'])
            self.assertEqual(len(value), length)
            self.assertEqual(value, value.upper())

    def test_import(self):
        self.create()
        key = self.vault.import_radio_key(' Radio ', 2, ':'.join(['ab'] * 32))
        self.assertEqual(key['label'], 'Radio')
        self.assertEqual(self.vault.reveal_radio_key(key['id']), 'AB' * 32)

    def test_invalid_import(self):
        self.create()
        for raw in ['00'*32, 'xy'*32, 'aa', None, 'ab\t'*32]:
            with self.subTest(raw=raw), self.assertRaises(VaultError):
                self.vault.import_radio_key('Radio', 1, raw)

    def test_invalid_metadata(self):
        self.create()
        for field, values in [('label', ['', 'x'*33, 'bad\n', None]), ('slot', [True, '1', 0, 256]), ('algorithm', ['ECB', None]), ('note', ['x'*201, 'bad\x00', None])]:
            for value in values:
                options = dict(label='Radio', slot=1)
                options[field] = value
                with self.subTest(field=field, value=value), self.assertRaises(VaultError) as error:
                    self.vault.generate_radio_key(**options)
                self.assertEqual(error.exception.status, 400)

    def test_duplicate_slot(self):
        self.create(); self.vault.generate_radio_key('Radio', 1)
        with self.assertRaises(VaultError):
            self.vault.generate_radio_key('Other', 1)

    def test_delete_unknown(self):
        self.create()
        key = self.vault.generate_radio_key('Radio', 1)
        self.vault.delete_radio_key(key['id'])
        with self.assertRaises(VaultError) as error:
            self.vault.reveal_radio_key(key['id'])
        self.assertEqual(error.exception.status, 404)

    def test_locked_metadata(self):
        self.create(); self.vault.generate_radio_key('Radio', 9); self.vault.generate_radio_key('Other', 1)
        self.vault.lock()
        status = self.vault.status()
        self.assertEqual([k['slot'] for k in status['radio_keys']], [1, 9])
        self.assertEqual(set(status['radio_keys'][0]), {'id', 'slot', 'label', 'algorithm', 'created_at', 'note'})
        self.assertIn('PUBLIC KEY', self.vault.device_public_pem())

    def test_device_regenerate(self):
        self.create()
        previous = self.vault.status()['device_key']
        self.assertRegex(previous['fingerprint_sha256'], r'^([0-9A-F]{2}:){31}[0-9A-F]{2}$')
        self.assertNotEqual(previous, self.vault.regenerate_device_key())

    def test_modes_and_no_secrets(self):
        code = self.create()
        key = self.vault.import_radio_key('Radio', 1, 'AB'*32)
        for path in (self.vault.path, self.vault.audit_path):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            text = path.read_text()
            for secret in (code, self.password, 'AB'*32, 'ab'*32, 'PRIVATE KEY'):
                self.assertNotIn(secret, text)
        self.assertEqual(len(self.vault.reveal_radio_key(key['id'])), 64)

    def test_tamper_metadata(self):
        self.create()
        key = self.vault.generate_radio_key('Radio', 1)
        data = json.loads(self.vault.path.read_text())
        data['radio_keys'][0]['label'] = 'Changed'
        self.vault.path.write_text(json.dumps(data))
        restarted = KeyVault(self.vault.path, self.vault.audit_path)
        restarted.unlock(self.password)
        with self.assertRaises(VaultError) as error:
            restarted.reveal_radio_key(key['id'])
        self.assertEqual(error.exception.status, 500)

    def test_damaged_preserved(self):
        for value in ('garbage', '{}', '[]', '{"version":1}'):
            self.vault.path.write_text(value)
            damaged = KeyVault(self.vault.path, self.vault.audit_path)
            self.assertTrue(damaged.status()['exists'])
            self.assertTrue(damaged.status()['error'])
            with self.assertRaises(VaultError):
                damaged.create(self.password)
            self.assertEqual(self.vault.path.read_text(), value)

    def test_audit(self):
        self.create()
        for i in range(1005):
            self.vault.record('test', str(i), remote='192.0.2.1')
        self.assertEqual(len(self.vault.audit_path.read_text().splitlines()), 1000)
        audit = self.vault.status()['audit']
        self.assertEqual(len(audit), 50)
        self.assertEqual(audit[0]['detail'], '1004')
        self.assertEqual(audit[0]['remote'], '192.0.2.1')

    def test_audit_failure(self):
        self.vault.audit_path = self.root / 'missing' / 'audit'
        self.create()
        self.assertTrue(self.vault.status()['unlocked'])

    def test_route_create_password(self):
        result = self.post('create', {'password': 'wrong'})
        self.assertEqual(result.kwargs['status'], 403)
        result = self.post('create', {'password': self.password})
        self.assertIn('recovery_code', result.args[0])

    def test_route_reveal_locked(self):
        self.create(); key = self.vault.generate_radio_key('Radio', 1); self.vault.lock()
        self.assertEqual(self.post('radio-keys/reveal', {'id': key['id']}).kwargs['status'], 423)

    def test_route_confirmations(self):
        self.create(); key = self.vault.generate_radio_key('Radio', 1)
        for action in ('destroy', 'radio-keys/delete', 'device-key/regenerate'):
            self.assertEqual(self.post(action, {'password': self.password, 'id': key['id']}).kwargs['status'], 400)
        self.post('radio-keys/delete', {'id': key['id'], 'confirm': 'DELETE'})
        self.post('destroy', {'password': self.password, 'confirm': 'DESTROY'})
        self.assertFalse(self.vault.status()['exists'])

    def test_login_logout_hooks(self):
        self.create(); self.vault.lock()
        self.post('login', {'password': self.password}, True)
        self.assertTrue(self.vault.status()['unlocked'])
        self.post('logout', {}, True)
        self.assertFalse(self.vault.status()['unlocked'])

    def test_password_hook(self):
        self.create()
        self.post('password', {'enabled': True, 'current_password': self.password, 'new_password': 'replacement password'}, True)
        self.vault.lock()
        self.assertTrue(self.vault.unlock('replacement password'))
        self.assertFalse(self.vault.unlock(self.password))

    def test_disable_refused(self):
        self.create()
        result = self.post('password', {'enabled': False, 'current_password': self.password}, True)
        self.assertEqual(result.kwargs['status'], 400)
        self.assertTrue(self.state.admin_access.status(self.token)['enabled'])

    def test_route_paths(self):
        for action in ('create', 'unlock', 'lock', 'recover', 'destroy', 'radio-keys/generate', 'radio-keys/import', 'radio-keys/reveal', 'radio-keys/delete', 'device-key/regenerate'):
            self.assertIn('/api/security/vault/' + action, portal.RISKY_POST_PATHS)

    def test_route_generate_import_reveal(self):
        self.create()
        result = self.post('radio-keys/import', {'label': 'Radio', 'slot': 1, 'key_hex': 'AB'*16})
        key = result.args[0]['key']
        result = self.post('radio-keys/reveal', {'id': key['id']})
        self.assertEqual(result.args[0]['key_hex'], 'AB'*16)
        self.assertEqual(self.post('radio-keys/generate', {'label': 'Other', 'slot': 2}).args[0]['key']['algorithm'], 'aes-256')

    def test_route_recover(self):
        code = self.create()
        self.vault.lock()
        self.assertEqual(self.post('unlock', {'password': 'wrong'}).kwargs['status'], 403)
        result = self.post('recover', {'recovery_code': code, 'password': self.password})
        self.assertNotEqual(result.args[0]['recovery_code'], code)

    def test_get_status_and_pem(self):
        self.create(); self.vault.lock()
        handler = self.handler(''); handler.path = '/api/security/vault'; handler.do_GET()
        self.assertTrue(handler.send_json.call_args.args[0]['exists'])
        handler = self.handler('device-key.pem')
        handler.send_response = Mock(); handler.send_header = Mock(); handler.end_headers = Mock(); handler.wfile = BytesIO()
        handler.do_GET()
        self.assertIn(b'PUBLIC KEY', handler.wfile.getvalue())
        handler.send_header.assert_any_call('Cache-Control', 'no-store')

    def test_missing_crypto(self):
        import preppercache_vault
        with patch.object(preppercache_vault, '_AVAILABLE', False):
            self.assertFalse(self.vault.status()['available'])
            with self.assertRaises(VaultError) as error:
                self.create()
            self.assertEqual(error.exception.status, 503)

    def test_failed_write_rolls_back(self):
        self.create()
        before = self.vault.path.read_bytes()
        with patch('preppercache_vault.os.replace', side_effect=OSError('storage failure')):
            with self.assertRaises(VaultError):
                self.vault.generate_radio_key('Radio', 1)
        self.assertEqual(self.vault.status()['radio_keys'], [])
        self.assertEqual(before, self.vault.path.read_bytes())

    def test_stored_scrypt_parameters(self):
        self.create()
        with patch.object(KeyVault, 'SCRYPT_N', 2048):
            self.assertTrue(self.vault.unlock(self.password))
            self.vault.rewrap(self.password, 'replacement password')
        data = json.loads(self.vault.path.read_text())
        self.assertEqual(data['password_wrap']['scrypt']['n'], 2048)
        self.assertTrue(self.vault.unlock('replacement password'))

    SERVICE_TOKEN = 'rbuapp_' + 'Vault7test' * 3 + 'Zq4m'
    SERVICE_UA = 'PipBoy-Cache/1.0 (personal radio programming; owner@example.com)'

    def test_service_token_lifecycle(self):
        self.assertIsNone(self.vault.service_token_info('repeaterbook'))
        with self.assertRaises(VaultError) as error:
            self.vault.set_service_token('repeaterbook', self.SERVICE_TOKEN, self.SERVICE_UA)
        self.assertEqual(error.exception.status, 404)
        self.create()
        info = self.vault.set_service_token('repeaterbook', '  ' + self.SERVICE_TOKEN + ' ', self.SERVICE_UA, remote='192.0.2.1')
        self.assertEqual(set(info), {'created_at', 'last4', 'user_agent'})
        self.assertEqual((info['last4'], info['user_agent']), ('Zq4m', self.SERVICE_UA))
        self.assertEqual(self.vault.status()['service_tokens'], {'repeaterbook': info})
        self.assertEqual(self.vault.use_service_token('repeaterbook', 'RepeaterBook search: Ohio'), (self.SERVICE_TOKEN, self.SERVICE_UA))
        replaced = self.vault.set_service_token('repeaterbook', 'app_' + 'b' * 12, self.SERVICE_UA)
        self.assertEqual(replaced['last4'], 'bbbb')
        self.vault.lock()
        self.assertEqual(self.vault.service_token_info('repeaterbook'), replaced)
        for call in (lambda: self.vault.use_service_token('repeaterbook', 'x'),
                     lambda: self.vault.set_service_token('repeaterbook', self.SERVICE_TOKEN, self.SERVICE_UA)):
            with self.assertRaises(VaultError) as error:
                call()
            self.assertEqual(error.exception.status, 423)
        self.vault.delete_service_token('repeaterbook')
        self.assertIsNone(self.vault.service_token_info('repeaterbook'))
        self.assertEqual(self.vault.status()['service_tokens'], {})
        with self.assertRaises(VaultError) as error:
            self.vault.delete_service_token('repeaterbook')
        self.assertEqual((error.exception.status, error.exception.message), (404, 'No RepeaterBook token is saved.'))
        actions = [json.loads(line) for line in self.vault.audit_path.read_text().splitlines()]
        details = {(a['action'], a['detail']) for a in actions}
        self.assertIn(('service-token-saved', 'RepeaterBook token ending Zq4m'), details)
        self.assertIn(('service-token-used', 'RepeaterBook search: Ohio'), details)
        self.assertIn('service-token-deleted', {a['action'] for a in actions})

    def test_service_token_validation(self):
        self.create()
        for token, user_agent in (('abc_' + 'a' * 20, self.SERVICE_UA), ('app_1234567', self.SERVICE_UA),
                                  ('app_' + 'a' * 201, self.SERVICE_UA), ('app_has space here', self.SERVICE_UA),
                                  (None, self.SERVICE_UA), (self.SERVICE_TOKEN, 'no email here'), (self.SERVICE_TOKEN, 'a@b.c'),
                                  (self.SERVICE_TOKEN, 'x@example.com' + 'x' * 200), (self.SERVICE_TOKEN, 'me@example.com\nX-Other: 1'),
                                  (self.SERVICE_TOKEN, 'mé@example.com'), (self.SERVICE_TOKEN, None)):
            with self.subTest(token=token, user_agent=user_agent), self.assertRaises(VaultError) as error:
                self.vault.set_service_token('repeaterbook', token, user_agent)
            self.assertEqual(error.exception.status, 400)
            self.assertNotIn(self.SERVICE_TOKEN, error.exception.message)
        with self.assertRaises(VaultError) as error:
            self.vault.set_service_token('other', self.SERVICE_TOKEN, self.SERVICE_UA)
        self.assertEqual(error.exception.status, 400)
        self.assertIsNone(self.vault.service_token_info('repeaterbook'))

    def test_service_token_never_plain(self):
        self.create()
        self.vault.set_service_token('repeaterbook', self.SERVICE_TOKEN, self.SERVICE_UA)
        self.vault.use_service_token('repeaterbook', 'check')
        for path in (self.vault.path, self.vault.audit_path):
            self.assertNotIn(self.SERVICE_TOKEN[7:], path.read_text())
        self.assertNotIn(self.SERVICE_TOKEN, json.dumps(self.vault.status()))
        data = json.loads(self.vault.path.read_text())
        self.assertEqual(set(data['service_tokens']['repeaterbook']), {'created_at', 'last4', 'user_agent', 'secret'})

    def test_service_token_survives_rewrap_recover_restart(self):
        code = self.create()
        self.vault.set_service_token('repeaterbook', self.SERVICE_TOKEN, self.SERVICE_UA)
        self.vault.rewrap(self.password, 'second password')
        self.vault.recover(code, 'third password')
        restarted = KeyVault(self.vault.path, self.vault.audit_path)
        self.assertEqual(restarted.service_token_info('repeaterbook')['last4'], 'Zq4m')
        self.assertTrue(restarted.unlock('third password'))
        self.assertEqual(restarted.use_service_token('repeaterbook', 'x')[0], self.SERVICE_TOKEN)
        restarted.destroy()
        self.assertIsNone(restarted.service_token_info('repeaterbook'))

    def test_service_token_file_validation(self):
        self.create()
        self.vault.set_service_token('repeaterbook', self.SERVICE_TOKEN, self.SERVICE_UA)
        good = json.loads(self.vault.path.read_text())
        entry = good['service_tokens']['repeaterbook']
        old = json.loads(self.vault.path.read_text())
        del old['service_tokens']
        self.vault.path.write_text(json.dumps(old))
        self.assertIsNone(KeyVault(self.vault.path, self.vault.audit_path).status()['error'])
        for tokens in ([], {'other': entry}, {'repeaterbook': dict(entry, last4=4)},
                       {'repeaterbook': {k: v for k, v in entry.items() if k != 'user_agent'}},
                       {'repeaterbook': dict(entry, secret={'nonce': '00', 'ciphertext': '00' * 16})}):
            with self.subTest(tokens=tokens):
                self.vault.path.write_text(json.dumps(dict(good, service_tokens=tokens)))
                self.assertTrue(KeyVault(self.vault.path, self.vault.audit_path).status()['error'])
        tampered = dict(good, service_tokens={'repeaterbook': dict(entry, secret=dict(entry['secret'], ciphertext='11' * 32))})
        self.vault.path.write_text(json.dumps(tampered))
        restarted = KeyVault(self.vault.path, self.vault.audit_path)
        restarted.unlock(self.password)
        with self.assertRaises(VaultError) as error:
            restarted.use_service_token('repeaterbook', 'x')
        self.assertEqual(error.exception.status, 500)

    def test_password_rewrap_failure_locks(self):
        self.create()
        with patch.object(self.vault, 'rewrap', side_effect=VaultError(403, 'Cannot unlock.')):
            result = self.post('password', {'enabled': True, 'current_password': self.password,
                                           'new_password': 'replacement password'}, True)
        self.assertTrue(result.args[0]['enabled'])
        self.assertFalse(self.vault.status()['unlocked'])
