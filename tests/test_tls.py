"""TLS portal tests using an offline recording script."""
from email.message import Message
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

from test_kiwix_catalog import portal


class TlsTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = portal.PortalState.__new__(portal.PortalState)
        self.state.repo_root = self.root
        self.state.preppercache_env = self.root / 'portal.env'
        self.state.tls_lock = threading.Lock()
        self.state.admin_access = portal.AdminAccess(self.root / 'admin.json')
        self.script = self.root / 'tls stand-in.sh'
        self.record = self.root / 'calls'
        self.script.write_text('''printf '%s|%s|%s\\n' "$1" "$2" "$PREPPERCACHE_ENV_FILE" >> "$TLS_TEST_RECORD"
if [ "$1" = status ]; then
    printf '%s\\n' '{"present":true,"server":{"names":["pipboy.local"]}}'
fi
''')
        environment = patch.dict(os.environ, {
            'PREPPERCACHE_TLS_SCRIPT': str(self.script), 'TLS_TEST_RECORD': str(self.record),
        })
        environment.start()
        self.addCleanup(environment.stop)

    def handler(self, path, payload=None, token=''):
        handler = portal.PortalHandler.__new__(portal.PortalHandler)
        handler.portal_state = self.state
        handler.path = path
        handler.admin_token = Mock(return_value=token)
        handler.send_json = Mock()
        handler.headers = Message()
        handler.headers['Host'] = 'pipboy.local'
        raw = json.dumps(payload if payload is not None else {}).encode()
        handler.headers['Content-Length'] = str(len(raw))
        handler.rfile = BytesIO(raw)
        return handler

    def enable_password(self):
        with patch.object(portal.AdminAccess, 'HASH_ITERATIONS', 1000):
            return self.state.admin_access.configure('', True, '', 'test admin password')

    def test_status(self):
        status = self.state.tls_status()
        self.assertTrue(status['present'])
        self.assertEqual(status['server']['names'], ['pipboy.local'])
        self.assertEqual(status['download_path'], '/trust/authority.crt')
        self.assertEqual(self.record.read_text(), f'status||{self.state.preppercache_env}\n')

    def test_missing_script(self):
        self.script.unlink()
        status = self.state.tls_status()
        self.assertFalse(status['present'])
        self.assertTrue(status['error'])
        self.assertEqual(status['download_path'], '/trust/authority.crt')

    def test_invalid_status(self):
        for output in ('not json', '[]', 'null'):
            self.script.write_text("printf '%s' '" + output + "'\n")
            status = self.state.tls_status()
            self.assertFalse(status['present'])
            self.assertTrue(status['error'])

    def test_regenerate_commands(self):
        for kind in ('server', 'authority'):
            self.record.unlink(missing_ok=True)
            self.assertTrue(self.state.tls_regenerate(kind)['present'])
            self.assertEqual(self.record.read_text().splitlines(), [
                f'renew-{kind}|--reload|{self.state.preppercache_env}',
                f'status||{self.state.preppercache_env}',
            ])

    def test_invalid_kind_never_runs(self):
        for kind in ('', 'SERVER', None, [], 1):
            with self.assertRaisesRegex(ValueError, 'Choose the server certificate'):
                self.state.tls_regenerate(kind)
        self.assertFalse(self.record.exists())

    def test_script_failure(self):
        self.script.write_text("echo 'test certificate failure' >&2\nexit 7\n")
        with self.assertRaisesRegex(RuntimeError, '^Could not regenerate the certificate.*test certificate failure'):
            self.state.tls_regenerate('server')
        self.assertFalse(self.state.tls_status()['present'])

    def test_authority_confirmation(self):
        token = self.enable_password()
        for payload in ({}, {'confirm': 'regenerate'}, {'confirm': True}, []):
            handler = self.handler('/api/security/tls/renew-authority', payload, token)
            handler.do_POST()
            handler.send_json.assert_called_once_with({
                'error': 'Type REGENERATE to replace the certificate authority.',
            }, status=400)
            self.assertFalse(self.record.exists())
        handler = self.handler('/api/security/tls/renew-authority', {'confirm': 'REGENERATE'}, token)
        handler.do_POST()
        self.assertTrue(handler.send_json.call_args.args[0]['present'])
        self.assertIn('renew-authority|--reload|', self.record.read_text())

    def test_risky_paths_and_session_gate(self):
        for kind in ('server', 'authority'):
            path = '/api/security/tls/renew-' + kind
            self.assertIn(path, portal.RISKY_POST_PATHS)
            handler = self.handler(path)
            handler.do_POST()
            self.assertEqual(handler.send_json.call_args.kwargs['status'], 403)
        self.enable_password()
        handler = self.handler('/api/security/tls/renew-server')
        handler.do_POST()
        self.assertEqual(handler.send_json.call_args.kwargs['status'], 401)
        self.assertFalse(self.record.exists())

    def test_get_route(self):
        handler = self.handler('/api/security/tls')
        handler.do_GET()
        self.assertTrue(handler.send_json.call_args.args[0]['present'])
        self.record.unlink()
        self.enable_password()
        handler = self.handler('/api/security/tls')
        handler.do_GET()
        self.assertEqual(handler.send_json.call_args.kwargs['status'], 401)
        self.assertFalse(self.record.exists())

    def test_post_errors_and_server_success(self):
        token = self.enable_password()
        handler = self.handler('/api/security/tls/renew-server', token=token)
        handler.do_POST()
        self.assertTrue(handler.send_json.call_args.args[0]['present'])
        for error, code in ((ValueError('invalid'), 400), (RuntimeError('failed'), 500)):
            for kind in ('server', 'authority'):
                with patch.object(self.state, 'tls_regenerate', side_effect=error):
                    handler = self.handler('/api/security/tls/renew-' + kind, {'confirm': 'REGENERATE'}, token)
                    handler.do_POST()
                    handler.send_json.assert_called_once_with({'error': str(error)}, status=code)

    def test_timeout_and_start_failure(self):
        for error in (portal.subprocess.TimeoutExpired(['bash'], 120, stderr=b'timeout detail'),
                      OSError('start detail')):
            with patch.object(portal.subprocess, 'run', side_effect=error):
                self.assertFalse(self.state.tls_status()['present'])
                with self.assertRaisesRegex(RuntimeError, '^Could not regenerate the certificate.*detail'):
                    self.state.tls_regenerate('server')
