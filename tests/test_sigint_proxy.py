# Field Cache
# Copyright (c) 2026 Field Cache contributors.
# Regression checks for the admin-only /api/sigint/* proxy to the fieldcache-sigint service.

from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import threading
import unittest
from unittest.mock import patch

from test_kiwix_catalog import portal


BLOB = bytes((index * 31 + 7) % 256 for index in range(2 * 1024 * 1024 + 123))


class FakeSigint(BaseHTTPRequestHandler):
    seen = []
    reply_status = 200
    reply_body = None

    def handle_request(self):
        length = int(self.headers.get("Content-Length") or 0)
        FakeSigint.seen.append({
            "method": self.command,
            "path": self.path,
            "body": self.rfile.read(length),
            "headers": dict(self.headers),
        })
        if self.path.startswith("/copies/download"):
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(BLOB)))
            self.send_header("Content-Disposition", 'attachment; filename="A.C16"')
            self.end_headers()
            for start in range(0, len(BLOB), 50000):
                self.wfile.write(BLOB[start:start + 50000])
            return
        raw = FakeSigint.reply_body
        if raw is None:
            raw = json.dumps({"path": self.path, "method": self.command}).encode()
        self.send_response(FakeSigint.reply_status)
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


class SigintProxyTests(unittest.TestCase):
    def setUp(self):
        FakeSigint.seen = []
        FakeSigint.reply_status = 200
        FakeSigint.reply_body = None
        self.upstream = serve(FakeSigint)
        self.addCleanup(self.upstream.server_close)
        self.addCleanup(self.upstream.shutdown)
        env = patch.dict(os.environ, {"FIELDCACHE_SIGINT_URL": "http://127.0.0.1:%d/" % self.upstream.server_address[1]})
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

    def test_get_forwards_path_and_query(self):
        status, payload = self.call("GET", "/api/sigint/files?path=%2FCAPTURES")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"path": "/files?path=%2FCAPTURES", "method": "GET"})
        status, payload = self.call("GET", "/api/sigint/status")
        self.assertEqual((status, payload["path"]), (200, "/status"))

    def test_post_forwards_body_without_client_headers(self):
        status, payload = self.call("POST", "/api/sigint/copy", {"path": "/CAPTURES/A.C16"}, {"X-Extra": "1"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["path"], "/copy")
        request = FakeSigint.seen[-1]
        self.assertEqual(json.loads(request["body"]), {"path": "/CAPTURES/A.C16"})
        names = {name.lower() for name in request["headers"]}
        self.assertEqual(request["headers"].get("Content-Type"), "application/json")
        for name in ("cookie", "authorization", "x-extra"):
            self.assertNotIn(name, names)

    def test_body_under_limit_is_forwarded(self):
        status, payload = self.call("POST", "/api/sigint/freqman", {"name": "BIG", "text": "f=1\n" * 20000})
        self.assertEqual((status, payload["path"]), (200, "/freqman"))

    def test_upstream_status_and_errors_pass_through(self):
        FakeSigint.reply_status = 409
        FakeSigint.reply_body = b'{"error": "Another copy is running."}'
        status, payload = self.call("POST", "/api/sigint/copy", {"path": "/CAPTURES/B.C16"})
        self.assertEqual((status, payload), (409, {"error": "Another copy is running."}))
        FakeSigint.reply_status = 200
        FakeSigint.reply_body = b"<html>"
        status, payload = self.call("GET", "/api/sigint/status")
        self.assertEqual(status, 502)
        self.assertIn("unexpected response", payload["error"])

    def test_aircraft_paths_are_forwarded(self):
        status, payload = self.call("GET", "/api/sigint/aircraft?max_age=600")
        self.assertEqual((status, payload["path"]), (200, "/aircraft?max_age=600"))
        status, payload = self.call("GET", "/api/sigint/aircraft/tracks?icao=A1B2C3&since=0")
        self.assertEqual((status, payload["path"]), (200, "/aircraft/tracks?icao=A1B2C3&since=0"))
        status, payload = self.call("POST", "/api/sigint/aircraft/import", {})
        self.assertEqual((status, payload), (200, {"path": "/aircraft/import", "method": "POST"}))

    def test_unlisted_paths_are_not_found(self):
        for path in ("/api/sigint/", "/api/sigint/raw", "/api/sigint/command", "/api/sigint/../admin",
                     "/api/sigint/copies/../settings", "/api/sigint/settings/x", "/api/sigint/copies/x",
                     "/api/sigint/job/x", "/api/sigint/status/", "/api/sigint/aircraft/", "/api/sigint/aircraftx",
                     "/api/sigint/aircraft/x", "/api/sigint/aircraft/../status", "/api/sigint/aircraft/tracks/x",
                     "/api/sigint/aircraft/import/x"):
            for method in ("GET", "POST"):
                with self.subTest(method=method, path=path):
                    status, payload = self.call(method, path, {} if method == "POST" else None)
                    self.assertEqual((status, payload), (404, {"error": "Not found"}))
        self.assertEqual(FakeSigint.seen, [])

    def test_signed_out_is_rejected(self):
        self.state.admin_access.authenticated = False
        self.assertEqual(self.call("GET", "/api/sigint/files")[0], 401)
        self.assertEqual(self.call("GET", "/api/sigint/copies/download?path=%2FA.C16")[0], 401)
        self.assertEqual(self.call("POST", "/api/sigint/gps", {"source": "manual", "lat": 1, "lon": 2})[0], 401)
        self.assertEqual(FakeSigint.seen, [])

    def test_admin_password_is_required(self):
        self.state.admin_access.enabled = False
        for method, path in (("GET", "/api/sigint/files"), ("GET", "/api/sigint/copies/download?path=%2FA"),
                             ("POST", "/api/sigint/settings")):
            with self.subTest(method=method, path=path):
                status, payload = self.call(method, path, {} if method == "POST" else None)
                self.assertEqual(status, 403)
                self.assertEqual(payload, {
                    "error": "Set an admin password in Settings before using the PortaPack.",
                    "admin_password_required": True,
                })
        self.assertEqual(FakeSigint.seen, [])

    def test_oversized_body_is_rejected(self):
        status, payload = self.call("POST", "/api/sigint/freqman", b"x" * (portal.SIGINT_MAX_BODY + 1))
        self.assertEqual((status, payload), (413, {"error": "That request is too large."}))
        self.assertEqual(FakeSigint.seen, [])

    def test_cross_origin_post_is_rejected(self):
        status, _ = self.call("POST", "/api/sigint/screenshot", {}, {"Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        status, _ = self.call("POST", "/api/sigint/screenshot", {}, {"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(status, 403)
        self.assertEqual(FakeSigint.seen, [])

    def test_download_streams_byte_for_byte(self):
        response = self.send("GET", "/api/sigint/copies/download?path=%2FCAPTURES%2FA.C16")
        data = response.read()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Type"), "application/octet-stream")
        self.assertEqual(response.getheader("Content-Length"), str(len(BLOB)))
        self.assertEqual(response.getheader("Content-Disposition"), 'attachment; filename="A.C16"')
        self.assertEqual(data, BLOB)
        request = FakeSigint.seen[-1]
        self.assertEqual(request["path"], "/copies/download?path=%2FCAPTURES%2FA.C16")
        self.assertNotIn("cookie", {name.lower() for name in request["headers"]})

    def test_service_down_is_bad_gateway(self):
        self.upstream.shutdown()
        self.upstream.server_close()
        for path in ("/api/sigint/status", "/api/sigint/copies/download?path=%2FA.C16"):
            with self.subTest(path=path):
                status, payload = self.call("GET", path)
                self.assertEqual((status, payload), (502, {
                    "error": "The PortaPack service is not running. Check the fieldcache-sigint service.",
                }))


if __name__ == "__main__":
    unittest.main()
