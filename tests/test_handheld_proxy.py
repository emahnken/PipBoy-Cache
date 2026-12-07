# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Regression checks for the admin-only /api/handheld/* proxy to the fieldcache-handheld service.

from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import threading
import unittest
from unittest.mock import patch

from test_kiwix_catalog import portal


class FakeHandheld(BaseHTTPRequestHandler):
    seen = []
    reply_status = 200
    reply_body = None

    def handle_request(self):
        length = int(self.headers.get("Content-Length") or 0)
        FakeHandheld.seen.append({
            "method": self.command,
            "path": self.path,
            "body": self.rfile.read(length),
            "headers": dict(self.headers),
        })
        raw = FakeHandheld.reply_body
        if raw is None:
            raw = json.dumps({"path": self.path, "method": self.command}).encode()
        self.send_response(FakeHandheld.reply_status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = handle_request

    def log_message(self, fmt, *args):
        return


class StubAccess:
    def __init__(self):
        self.enabled = True
        self.authenticated = True

    def status(self, token):
        return {"enabled": self.enabled, "authenticated": self.authenticated}


class StubState:
    def __init__(self):
        self.admin_access = StubAccess()


def serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class HandheldProxyTests(unittest.TestCase):
    def setUp(self):
        FakeHandheld.seen = []
        FakeHandheld.reply_status = 200
        FakeHandheld.reply_body = None
        self.upstream = serve(FakeHandheld)
        self.addCleanup(self.upstream.server_close)
        self.addCleanup(self.upstream.shutdown)
        env = patch.dict(os.environ, {"FIELDCACHE_HANDHELD_URL": "http://127.0.0.1:%d/" % self.upstream.server_address[1]})
        env.start()
        self.addCleanup(env.stop)
        self.state = StubState()
        handler = type("Handler", (portal.PortalHandler,), {"portal_state": self.state})
        self.portal = serve(handler)
        self.addCleanup(self.portal.server_close)
        self.addCleanup(self.portal.shutdown)

    def send(self, method, path, body=None, headers=None):
        connection = HTTPConnection("127.0.0.1", self.portal.server_address[1], timeout=10)
        self.addCleanup(connection.close)
        sent = {"Content-Type": "application/json", "Cookie": "fieldcache_admin=abc", "Authorization": "Bearer x"}
        sent.update(headers or {})
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        connection.request(method, path, body=body, headers=sent)
        return connection.getresponse()

    def call(self, method, path, body=None, headers=None):
        response = self.send(method, path, body, headers)
        return response.status, json.loads(response.read() or b"{}")

    def test_default_url(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FIELDCACHE_HANDHELD_URL", None)
            self.assertEqual(portal.handheld_service_url(), "http://127.0.0.1:8098")

    def test_get_paths_are_forwarded(self):
        for path in ("status", "job", "backups"):
            with self.subTest(path=path):
                status, payload = self.call("GET", "/api/handheld/" + path)
                self.assertEqual((status, payload), (200, {"path": "/" + path, "method": "GET"}))
        status, payload = self.call("GET", "/api/handheld/backups/channels?id=20261203-101500")
        self.assertEqual((status, payload["path"]), (200, "/backups/channels?id=20261203-101500"))
        status, payload = self.call("GET", "/api/handheld/backups/settings?id=20261203-101500")
        self.assertEqual((status, payload), (200, {"path": "/backups/settings?id=20261203-101500", "method": "GET"}))

    def test_post_paths_forward_body_without_client_headers(self):
        for path, body in (("settings", {"serial_port": "auto"}), ("download", {}),
                           ("backups/delete", {"id": "20261203-101500"})):
            with self.subTest(path=path):
                status, payload = self.call("POST", "/api/handheld/" + path, body, {"X-Extra": "1"})
                self.assertEqual((status, payload), (200, {"path": "/" + path, "method": "POST"}))
                request = FakeHandheld.seen[-1]
                self.assertEqual(json.loads(request["body"]), body)
                self.assertEqual(request["headers"].get("Content-Type"), "application/json")
                names = {name.lower() for name in request["headers"]}
                for name in ("cookie", "authorization", "x-extra"):
                    self.assertNotIn(name, names)

    def test_template_paths_are_forwarded(self):
        status, payload = self.call("GET", "/api/handheld/templates")
        self.assertEqual((status, payload), (200, {"path": "/templates", "method": "GET"}))
        status, payload = self.call("GET", "/api/handheld/templates/get?id=20261203-101500-ab12")
        self.assertEqual((status, payload), (200, {"path": "/templates/get?id=20261203-101500-ab12", "method": "GET"}))
        tid = "20261203-101500-ab12"
        channel = {"name": "CALL", "rx_mhz": "146.520000", "tx_mode": "simplex", "power": "high"}
        for path, body in (("templates/create", {"name": "Local", "backup_id": "20261203-101500"}),
                           ("templates/rename", {"id": tid, "name": "Local 2"}),
                           ("templates/delete", {"id": tid}),
                           ("templates/channel", {"id": tid, "location": 1, "channel": channel}),
                           ("templates/remove", {"id": tid, "location": 1}),
                           ("templates/move", {"id": tid, "from": 1, "to": 5}),
                           ("templates/write", {"id": tid}),
                           ("templates/receive_only", {"id": tid, "locations": [0, 5, 127]})):
            with self.subTest(path=path):
                status, payload = self.call("POST", "/api/handheld/" + path + "?x=1", body, {"X-Extra": "1"})
                self.assertEqual((status, payload), (200, {"path": "/" + path + "?x=1", "method": "POST"}))
                request = FakeHandheld.seen[-1]
                self.assertEqual(json.loads(request["body"]), body)
                names = {name.lower() for name in request["headers"]}
                for name in ("cookie", "authorization", "x-extra"):
                    self.assertNotIn(name, names)

    def test_template_near_misses_are_not_found(self):
        for path in ("templatesx", "templates/", "templates/x", "templates/write/1", "templates/get/1",
                     "templates/writex", "template", "templates/../status", "templates/receive_onlyx",
                     "templates/receive_only/1", "templates/receive-only", "templates/receive_only/"):
            for method in ("GET", "POST"):
                with self.subTest(method=method, path=path):
                    status, payload = self.call(method, "/api/handheld/" + path, {} if method == "POST" else None)
                    self.assertEqual((status, payload), (404, {"error": "Not found"}))
        self.assertEqual(FakeHandheld.seen, [])

    def test_dm32_export_is_forwarded(self):
        query = "?id=20261203-101500-ab12&start=5&forbid=0"
        status, payload = self.call("GET", "/api/handheld/templates/dm32" + query, None, {"X-Extra": "1"})
        self.assertEqual((status, payload), (200, {"path": "/templates/dm32" + query, "method": "GET"}))
        names = {name.lower() for name in FakeHandheld.seen[-1]["headers"]}
        for name in ("cookie", "authorization", "x-extra"):
            self.assertNotIn(name, names)

    def test_dm32_near_misses_are_not_found(self):
        for path in ("templates/dm32x", "templates/dm32/1", "templates/dm-32", "templates/dm32/",
                     "templates/DM32", "templates/dm3"):
            for method in ("GET", "POST"):
                with self.subTest(method=method, path=path):
                    status, payload = self.call(method, "/api/handheld/" + path + "?id=x", {} if method == "POST" else None)
                    self.assertEqual((status, payload), (404, {"error": "Not found"}))
        self.assertEqual(FakeHandheld.seen, [])

    def test_dm32_export_needs_sign_in(self):
        self.state.admin_access.authenticated = False
        self.assertEqual(self.call("GET", "/api/handheld/templates/dm32?id=20261203-101500-ab12")[0], 401)
        self.assertEqual(FakeHandheld.seen, [])

    def test_dm32_backup_is_forwarded(self):
        status, payload = self.call("GET", "/api/handheld/backups/dm32?id=20261203-101500", None, {"X-Extra": "1"})
        self.assertEqual((status, payload), (200, {"path": "/backups/dm32?id=20261203-101500", "method": "GET"}))
        names = {name.lower() for name in FakeHandheld.seen[-1]["headers"]}
        for name in ("cookie", "authorization", "x-extra"):
            self.assertNotIn(name, names)

    def test_dm32_backup_near_misses_are_not_found(self):
        for path in ("backups/dm32x", "backups/dm32/1", "backups/dm-32", "backups/dm32/", "backups/DM32",
                     "backups/dm3", "dm32"):
            for method in ("GET", "POST"):
                with self.subTest(method=method, path=path):
                    status, payload = self.call(method, "/api/handheld/" + path + "?id=x", {} if method == "POST" else None)
                    self.assertEqual((status, payload), (404, {"error": "Not found"}))
        self.assertEqual(FakeHandheld.seen, [])

    def test_dm32_backup_needs_sign_in(self):
        self.state.admin_access.authenticated = False
        self.assertEqual(self.call("GET", "/api/handheld/backups/dm32?id=20261203-101500")[0], 401)
        self.assertEqual(FakeHandheld.seen, [])

    def test_import_and_restore_are_forwarded(self):
        for path, body in (("templates/import", {"id": "20261204-101500-cd34", "from": "20261203-101500-ab12"}),
                           ("backups/restore", {"id": "20261204-101500"})):
            with self.subTest(path=path):
                status, payload = self.call("POST", "/api/handheld/" + path + "?x=1", body, {"X-Extra": "1"})
                self.assertEqual((status, payload), (200, {"path": "/" + path + "?x=1", "method": "POST"}))
                request = FakeHandheld.seen[-1]
                self.assertEqual(json.loads(request["body"]), body)
                names = {name.lower() for name in request["headers"]}
                for name in ("cookie", "authorization", "x-extra"):
                    self.assertNotIn(name, names)

    def test_import_and_restore_near_misses_are_not_found(self):
        for path in ("templates/importx", "templates/import/1", "backups/restorex", "backups/restore/1",
                     "restore", "templates/restore", "backups/import", "templates/import/", "backups/restore/",
                     "import"):
            for method in ("GET", "POST"):
                with self.subTest(method=method, path=path):
                    status, payload = self.call(method, "/api/handheld/" + path, {} if method == "POST" else None)
                    self.assertEqual((status, payload), (404, {"error": "Not found"}))
        self.assertEqual(FakeHandheld.seen, [])

    def test_import_and_restore_need_sign_in(self):
        self.state.admin_access.authenticated = False
        self.assertEqual(self.call("POST", "/api/handheld/templates/import", {"id": "a", "from": "b"})[0], 401)
        self.assertEqual(self.call("POST", "/api/handheld/backups/restore", {"id": "20261204-101500"})[0], 401)
        self.assertEqual(FakeHandheld.seen, [])

    def test_radio_settings_paths_are_forwarded(self):
        status, payload = self.call("GET", "/api/handheld/radio_settings?backup_id=20261203-101500", None, {"X-Extra": "1"})
        self.assertEqual((status, payload), (200, {"path": "/radio_settings?backup_id=20261203-101500", "method": "GET"}))
        tid = "20261203-101500-ab12"
        channel = {"name": "CALL", "rx_mhz": "146.520000", "tx_mode": "simplex", "power": "high"}
        for path, body in (("radio_settings/write", {"radio": "uv82", "settings": {"squelch": 3}}),
                           ("templates/add_channels", {"id": tid, "channels": [channel, channel]}),
                           ("templates/talk_group", {"id": tid, "talk_group": {"name": "TEST", "id": 1234567}}),
                           ("templates/radio_id", {"id": tid, "radio_id": {"name": "TEST", "id": 1234567}})):
            with self.subTest(path=path):
                status, payload = self.call("POST", "/api/handheld/" + path + "?x=1", body, {"X-Extra": "1"})
                self.assertEqual((status, payload), (200, {"path": "/" + path + "?x=1", "method": "POST"}))
                request = FakeHandheld.seen[-1]
                self.assertEqual(json.loads(request["body"]), body)
                self.assertEqual(request["headers"].get("Content-Type"), "application/json")
                names = {name.lower() for name in request["headers"]}
                for name in ("cookie", "authorization", "x-extra"):
                    self.assertNotIn(name, names)

    def test_radio_settings_near_misses_are_not_found(self):
        for path in ("radio_settingsx", "radio_settings/", "radio_settings/1", "radio_settings/write/1",
                     "radio_settings/writex", "radio_settings/write/", "radio-settings", "radio_setting",
                     "settings/write", "templates/radio_settings", "templates/add_channel", "templates/add_channelsx",
                     "templates/add_channels/1", "templates/add-channels", "templates/talk_groups",
                     "templates/talk_group/1", "templates/talkgroup", "templates/radio_ids", "templates/radio_id/1",
                     "templates/radioid", "add_channels", "talk_group", "radio_id"):
            for method in ("GET", "POST"):
                with self.subTest(method=method, path=path):
                    status, payload = self.call(method, "/api/handheld/" + path, {} if method == "POST" else None)
                    self.assertEqual((status, payload), (404, {"error": "Not found"}))
        self.assertEqual(FakeHandheld.seen, [])

    def test_radio_settings_paths_need_sign_in(self):
        self.state.admin_access.authenticated = False
        self.assertEqual(self.call("GET", "/api/handheld/radio_settings")[0], 401)
        for path in ("radio_settings/write", "templates/add_channels", "templates/talk_group", "templates/radio_id"):
            with self.subTest(path=path):
                self.assertEqual(self.call("POST", "/api/handheld/" + path, {"id": "20261203-101500-ab12"})[0], 401)
        self.assertEqual(FakeHandheld.seen, [])

    def test_template_paths_need_sign_in(self):
        self.state.admin_access.authenticated = False
        self.assertEqual(self.call("GET", "/api/handheld/templates")[0], 401)
        self.assertEqual(self.call("POST", "/api/handheld/templates/write", {"id": "20261203-101500-ab12"})[0], 401)
        self.assertEqual(self.call("POST", "/api/handheld/templates/receive_only",
                                   {"id": "20261203-101500-ab12", "locations": [1]})[0], 401)
        self.assertEqual(FakeHandheld.seen, [])

    def test_upstream_status_and_errors_pass_through(self):
        FakeHandheld.reply_status = 409
        FakeHandheld.reply_body = b'{"error": "A download is already running."}'
        status, payload = self.call("POST", "/api/handheld/download", {})
        self.assertEqual((status, payload), (409, {"error": "A download is already running."}))
        FakeHandheld.reply_status = 404
        FakeHandheld.reply_body = b'{"error": "That backup was not found."}'
        status, payload = self.call("GET", "/api/handheld/backups/channels?id=20261203-101500")
        self.assertEqual((status, payload), (404, {"error": "That backup was not found."}))
        FakeHandheld.reply_status = 200
        FakeHandheld.reply_body = b"<html>"
        status, payload = self.call("GET", "/api/handheld/status")
        self.assertEqual(status, 502)
        self.assertIn("unexpected response", payload["error"])

    def test_unlisted_paths_are_not_found(self):
        for path in ("/api/handheld/", "/api/handheld/x", "/api/handheld/statusx", "/api/handheld/status/",
                     "/api/handheld/../sigint/status", "/api/handheld/backups/1", "/api/handheld/backups/channelsx",
                     "/api/handheld/backups/settingsx", "/api/handheld/backups/settings/1",
                     "/api/handheld/backups/settings/", "/api/handheld/backups/delete/1", "/api/handheld/job/cancel", "/api/handheld/write",
                     "/api/handheld/upload"):
            for method in ("GET", "POST"):
                with self.subTest(method=method, path=path):
                    status, payload = self.call(method, path, {} if method == "POST" else None)
                    self.assertEqual((status, payload), (404, {"error": "Not found"}))
        self.assertEqual(FakeHandheld.seen, [])

    def test_signed_out_is_rejected(self):
        self.state.admin_access.authenticated = False
        self.assertEqual(self.call("GET", "/api/handheld/status")[0], 401)
        self.assertEqual(self.call("GET", "/api/handheld/backups")[0], 401)
        self.assertEqual(self.call("POST", "/api/handheld/download", {})[0], 401)
        self.assertEqual(self.call("POST", "/api/handheld/backups/delete", {"id": "20261203-101500"})[0], 401)
        self.assertEqual(FakeHandheld.seen, [])

    def test_admin_password_is_required(self):
        self.state.admin_access.enabled = False
        for method, path in (("GET", "/api/handheld/status"), ("POST", "/api/handheld/download")):
            with self.subTest(method=method, path=path):
                status, payload = self.call(method, path, {} if method == "POST" else None)
                self.assertEqual(status, 403)
                self.assertTrue(payload["admin_password_required"])
        self.assertEqual(FakeHandheld.seen, [])

    def test_body_limit(self):
        # Phase 7: up to 200 channels in one templates/add_channels request, so a 120 KB body now passes.
        big = b"{" + b" " * 120000 + b"}"
        status, payload = self.call("POST", "/api/handheld/templates/add_channels", big)
        self.assertEqual((status, payload["path"]), (200, "/templates/add_channels"))
        self.assertEqual(FakeHandheld.seen[-1]["body"], big)
        FakeHandheld.seen = []
        # The portal answers from Content-Length alone, so send only the headers: streaming the whole body races the
        # portal closing the connection (a broken pipe on a busy machine).
        connection = HTTPConnection("127.0.0.1", self.portal.server_address[1], timeout=10)
        self.addCleanup(connection.close)
        connection.putrequest("POST", "/api/handheld/settings")
        for name, value in (("Content-Type", "application/json"), ("Cookie", "fieldcache_admin=abc"),
                            ("Content-Length", str(portal.HANDHELD_MAX_BODY + 1))):
            connection.putheader(name, value)
        connection.endheaders()
        response = connection.getresponse()
        self.assertEqual((response.status, json.loads(response.read())), (413, {"error": "That request is too large."}))
        self.assertEqual(portal.HANDHELD_MAX_BODY, 131072)
        self.assertEqual(FakeHandheld.seen, [])

    def test_cross_origin_post_is_rejected(self):
        status, _ = self.call("POST", "/api/handheld/download", {}, {"Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        self.assertEqual(FakeHandheld.seen, [])

    def test_service_down_is_bad_gateway(self):
        self.upstream.shutdown()
        self.upstream.server_close()
        status, payload = self.call("GET", "/api/handheld/status")
        self.assertEqual((status, payload), (502, {
            "error": "The handheld radio service is not running. Check the fieldcache-handheld service.",
        }))


if __name__ == "__main__":
    unittest.main()
