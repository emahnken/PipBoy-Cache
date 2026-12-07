# Field Cache
# Copyright (c) 2026 Field Cache contributors.
# Regression checks for the admin-only /api/mesh/* proxy to the fieldcache-mesh service.

from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import threading
import unittest
from unittest.mock import patch

from test_kiwix_catalog import portal


class FakeMesh(BaseHTTPRequestHandler):
    seen = []
    reply_status = 200
    reply_body = None

    def handle_request(self):
        length = int(self.headers.get("Content-Length") or 0)
        FakeMesh.seen.append({
            "method": self.command,
            "path": self.path,
            "body": self.rfile.read(length),
            "headers": dict(self.headers),
        })
        raw = FakeMesh.reply_body
        if raw is None:
            raw = json.dumps({"path": self.path, "method": self.command}).encode()
        self.send_response(FakeMesh.reply_status)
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


class MeshProxyTests(unittest.TestCase):
    def setUp(self):
        FakeMesh.seen = []
        FakeMesh.reply_status = 200
        FakeMesh.reply_body = None
        self.upstream = serve(FakeMesh)
        self.addCleanup(self.upstream.server_close)
        self.addCleanup(self.upstream.shutdown)
        env = patch.dict(os.environ, {"FIELDCACHE_MESH_URL": "http://127.0.0.1:%d/" % self.upstream.server_address[1]})
        env.start()
        self.addCleanup(env.stop)
        self.state = StubState()
        handler = type("Handler", (portal.PortalHandler,), {"portal_state": self.state})
        self.portal = serve(handler)
        self.addCleanup(self.portal.server_close)
        self.addCleanup(self.portal.shutdown)

    def call(self, method, path, body=None, headers=None):
        connection = HTTPConnection("127.0.0.1", self.portal.server_address[1], timeout=10)
        self.addCleanup(connection.close)
        sent = {"Content-Type": "application/json", "Cookie": "fieldcache_admin=abc", "Authorization": "Bearer x"}
        sent.update(headers or {})
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        connection.request(method, path, body=body, headers=sent)
        response = connection.getresponse()
        return response.status, json.loads(response.read() or b"{}")

    def test_get_forwards_path_and_query(self):
        status, payload = self.call("GET", "/api/mesh/tracks?node=5&since=10")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"path": "/tracks?node=5&since=10", "method": "GET"})

    def test_post_forwards_body_without_client_headers(self):
        status, payload = self.call("POST", "/api/mesh/nodes/42", {"tracked": True}, {"X-Extra": "1"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["path"], "/nodes/42")
        request = FakeMesh.seen[-1]
        self.assertEqual(json.loads(request["body"]), {"tracked": True})
        names = {name.lower() for name in request["headers"]}
        self.assertEqual(request["headers"].get("Content-Type"), "application/json")
        for name in ("cookie", "authorization", "x-extra"):
            self.assertNotIn(name, names)

    def test_radio_check_is_forwarded(self):
        status, payload = self.call("POST", "/api/mesh/check", {})
        self.assertEqual((status, payload["path"], payload["method"]), (200, "/check", "POST"))
        self.state.admin_access.authenticated = False
        self.assertEqual(self.call("POST", "/api/mesh/check", {})[0], 401)

    def test_upstream_status_and_errors_pass_through(self):
        FakeMesh.reply_status = 403
        FakeMesh.reply_body = b'{"error": "Messaging is off for that node."}'
        status, payload = self.call("POST", "/api/mesh/send", {"to": 7, "text": "hi"})
        self.assertEqual((status, payload), (403, {"error": "Messaging is off for that node."}))
        FakeMesh.reply_status = 200
        FakeMesh.reply_body = b"<html>"
        status, payload = self.call("GET", "/api/mesh/status")
        self.assertEqual(status, 502)
        self.assertIn("unexpected response", payload["error"])

    def test_unlisted_paths_are_not_found(self):
        for path in ("/api/mesh/", "/api/mesh/debug", "/api/mesh/../admin", "/api/mesh/nodes/../settings",
                     "/api/mesh/settings/x", "/api/mesh/nodes/abc", "/api/mesh/nodes/12345678901", "/api/mesh/status/"):
            for method in ("GET", "POST"):
                with self.subTest(method=method, path=path):
                    status, payload = self.call(method, path, {} if method == "POST" else None)
                    self.assertEqual((status, payload), (404, {"error": "Not found"}))
        self.assertEqual(FakeMesh.seen, [])

    def test_signed_out_is_rejected(self):
        self.state.admin_access.authenticated = False
        self.assertEqual(self.call("GET", "/api/mesh/nodes")[0], 401)
        self.assertEqual(self.call("POST", "/api/mesh/send", {"to": "broadcast", "text": "x"})[0], 401)
        self.assertEqual(FakeMesh.seen, [])

    def test_admin_password_is_required(self):
        self.state.admin_access.enabled = False
        for method, path in (("GET", "/api/mesh/nodes"), ("POST", "/api/mesh/settings")):
            with self.subTest(method=method):
                status, payload = self.call(method, path, {} if method == "POST" else None)
                self.assertEqual(status, 403)
                self.assertTrue(payload["admin_password_required"])
        self.assertEqual(FakeMesh.seen, [])

    def test_oversized_body_is_rejected(self):
        status, payload = self.call("POST", "/api/mesh/send", b"x" * (portal.MESH_MAX_BODY + 1))
        self.assertEqual((status, payload), (413, {"error": "That request is too large."}))
        self.assertEqual(FakeMesh.seen, [])

    def test_cross_origin_post_is_rejected(self):
        status, _ = self.call("POST", "/api/mesh/send", {"text": "x"}, {"Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        status, _ = self.call("POST", "/api/mesh/send", {"text": "x"}, {"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(status, 403)
        self.assertEqual(FakeMesh.seen, [])

    def test_service_down_is_bad_gateway(self):
        self.upstream.shutdown()
        self.upstream.server_close()
        status, payload = self.call("GET", "/api/mesh/status")
        self.assertEqual(status, 502)
        self.assertIn("mesh service is not running", payload["error"])


if __name__ == "__main__":
    unittest.main()
