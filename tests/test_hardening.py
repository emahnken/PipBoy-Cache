"""Security regression tests without a server or system changes."""
from email.message import Message
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from test_kiwix_catalog import portal


class HardeningTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = portal.PortalState.__new__(portal.PortalState)
        self.state.preppercache_env = self.root / 'portal.env'
        self.state.install_profile_env = self.root / 'profile.env'
        self.state.state_file = self.root / 'state.json'
        self.state.admin_access = portal.AdminAccess(self.root / 'admin.json')
        self.state.read_service_statuses = Mock(return_value={})
        self.state.read_service_enabled_statuses = Mock(return_value={})
        subprocess = patch.object(portal.subprocess, 'run', side_effect=AssertionError('System call forbidden'))
        subprocess.start()
        self.addCleanup(subprocess.stop)

    def enable_password(self):
        with patch.object(portal.AdminAccess, 'HASH_ITERATIONS', 1000):
            return self.state.admin_access.configure('', True, '', 'test admin password')

    def store(self, value):
        portal.update_env_file(self.state.preppercache_env, {'PREPPERCACHE_AP_PASSPHRASE': value})

    def handler(self, path, token=''):
        handler = portal.PortalHandler.__new__(portal.PortalHandler)
        handler.path = path
        handler.portal_state = self.state
        handler.admin_token = Mock(return_value=token)
        handler.send_json = Mock()
        handler.headers = Message()
        handler.headers['Host'] = 'pipboy.local'
        handler.rfile = Mock()
        return handler

    def test_all_risky_paths_require_password(self):
        self.assertIsInstance(portal.RISKY_POST_PATHS, frozenset)
        self.assertEqual(len(portal.RISKY_POST_PATHS), 39)
        for path in ("/api/security/tls/renew-server", "/api/security/tls/renew-authority", "/api/files/delete", "/api/files/move", "/api/files/copy", "/api/files/rename",
                     "/api/files/mkdir", "/api/content/set", "/api/maps/terrain/remove", "/api/maps/obstacles/remove", "/api/maps/powerlines/remove", "/api/maps/floodzones/remove"):
            self.assertIn(path, portal.RISKY_POST_PATHS)
        for suffix in ('create', 'unlock', 'lock', 'recover', 'destroy', 'radio-keys/generate', 'radio-keys/import', 'radio-keys/reveal', 'radio-keys/delete', 'device-key/regenerate'):
            self.assertIn("/api/security/vault/" + suffix, portal.RISKY_POST_PATHS)
        for suffix in ('token', 'token/delete', 'test', 'search'):
            self.assertIn("/api/repeaterbook/" + suffix, portal.RISKY_POST_PATHS)
        for path in portal.RISKY_POST_PATHS:
            with self.subTest(path=path):
                self.assertTrue(portal.admin_password_required(path, False))
                self.assertFalse(portal.admin_password_required(path, True))

    def test_wizard_download_and_admin_paths_remain_open(self):
        for path in ('/api/setup', '/api/apply', '/api/content/download-selected', '/api/maps/select',
                     '/api/admin/login', '/api/admin/logout', '/api/admin/password'):
            self.assertFalse(portal.admin_password_required(path, False))

    def test_queries_are_ignored(self):
        for path in portal.RISKY_POST_PATHS:
            self.assertTrue(portal.admin_password_required(path + '?name=file.zim', False))

    def test_http_gate_never_reads_body_or_dispatches(self):
        for path in portal.RISKY_POST_PATHS:
            handler = self.handler(path + '?test=1')
            handler.receive_zim_upload = Mock()
            handler.do_POST()
            handler.send_json.assert_called_once_with({
                'error': 'Set an admin password in Settings before using this action.',
                'admin_password_required': True,
            }, status=403)
            handler.rfile.read.assert_not_called()
            handler.receive_zim_upload.assert_not_called()

    def test_enabled_session_dispatches_upload(self):
        token = self.enable_password()
        handler = self.handler('/api/content/upload?name=file.zim', token)
        handler.receive_zim_upload = Mock()
        handler.do_POST()
        handler.receive_zim_upload.assert_called_once_with('name=file.zim')

    def test_passphrase_boundaries_preserve_value(self):
        for value in ('a' * 12, 'b' * 63, '  twelve chars  '):
            self.assertEqual(portal.validate_ap_passphrase(value), value)

    def test_invalid_passphrases(self):
        for value in ('a' * 11, 'a' * 64, ' ' * 12, '\t' * 20, None, 123456789012,
                      'prepperlocal', 'PREPPERLOCAL', 'PrEpPeRlOcAl'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'Wi-Fi passphrase'):
                portal.validate_ap_passphrase(value)

    def test_enable_rejects_missing_and_weak_stored_keys_without_writes(self):
        for value in ('', 'short', 'prepperlocal'):
            self.store(value)
            before = self.state.preppercache_env.read_bytes()
            with self.assertRaises(ValueError):
                self.state.update_access_point_settings({'enabled': True})
            self.assertEqual(self.state.preppercache_env.read_bytes(), before)

    def test_disable_allowed_with_missing_or_weak_key(self):
        for value in ('', 'short'):
            self.store(value)
            self.assertFalse(self.state.update_access_point_settings({'enabled': False})['enabled'])

    def test_submitted_key_validated_and_used_for_enable(self):
        self.store('short')
        for value in (123456789012, 'short', ' ' * 12):
            with self.assertRaises(ValueError):
                self.state.update_access_point_settings({'enabled': True, 'passphrase': value})
        result = self.state.update_access_point_settings({'enabled': True, 'passphrase': 'secure chosen key'})
        self.assertTrue(result['enabled'])
        self.assertEqual(result['passphrase'], 'secure chosen key')
        self.assertTrue(self.state.update_access_point_settings({'enabled': True})['enabled'])

    def test_status_hides_key_when_requested(self):
        self.store('secure chosen key')
        result = self.state.access_point_status(include_passphrase=False)
        self.assertEqual(result['passphrase'], '')
        self.assertTrue(result['passphrase_hidden'])
        self.assertFalse(self.state.access_point_status()['passphrase_hidden'])

    def test_get_disclosure_depends_on_password_and_session(self):
        self.store('secure chosen key')
        handler = self.handler('/api/system/access-point')
        handler.do_GET()
        self.assertEqual(handler.send_json.call_args.args[0]['passphrase'], '')
        token = self.enable_password()
        handler = self.handler('/api/system/access-point', token)
        handler.do_GET()
        self.assertEqual(handler.send_json.call_args.args[0]['passphrase'], 'secure chosen key')
        self.assertFalse(handler.send_json.call_args.args[0]['passphrase_hidden'])
        handler = self.handler('/api/system/access-point')
        handler.do_GET()
        self.assertEqual(handler.send_json.call_args.kwargs['status'], 401)

    def prepare_setup(self):
        self.state.read_custom_zim_selection = Mock(return_value={})
        self.state.wikipedia_catalog = Mock(return_value={'options': []})
        self.state.zim_mirrors = Mock(return_value=[])
        self.state.zim_catalog_root = Mock(return_value='test')
        self.state.setup_storage_summary = Mock(return_value={})
        self.state.preferred_zim_install_dir = Mock(return_value=self.root)
        self.state.preferred_wikipedia_install_dir = Mock(return_value=self.root)
        self.state.kiwix_library_dir = Mock(return_value=self.root)
        self.state.validate_install_destination = Mock(return_value=str(self.root))
        self.state.write_maps_runtime_config = Mock()

    def test_state_hotspot_ready_requires_password_and_valid_key(self):
        self.prepare_setup()
        self.store('secure chosen key')
        self.assertFalse(self.state.load_state()['hotspot_ready'])
        self.enable_password()
        self.assertTrue(self.state.load_state()['hotspot_ready'])
        for value in ('', 'short', 'prepperlocal'):
            self.store(value)
            self.assertFalse(self.state.load_state()['hotspot_ready'])

    def test_setup_rejects_hotspot_before_any_save(self):
        self.prepare_setup()
        with self.assertRaisesRegex(ValueError, 'Set an admin password and a Wi-Fi passphrase'):
            self.state.save_setup({'ap_enabled': True})
        self.assertFalse(self.state.install_profile_env.exists())
        self.assertFalse(self.state.preppercache_env.exists())
        self.assertFalse(self.state.state_file.exists())
        self.state.write_maps_runtime_config.assert_not_called()

    def test_setup_off_works_without_password_and_on_when_ready(self):
        self.prepare_setup()
        self.assertFalse(self.state.save_setup({'ap_enabled': False})['profile']['ap_enabled'])
        self.store('secure chosen key')
        self.enable_password()
        self.assertTrue(self.state.save_setup({'ap_enabled': True})['profile']['ap_enabled'])
