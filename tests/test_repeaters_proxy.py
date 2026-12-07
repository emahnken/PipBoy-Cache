# Field Cache
# Copyright (c) 2026 Field Cache contributors.
# Regression checks for the admin-only /api/repeaters/* proxy to the fieldcache-repeaters service.

from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import threading
import unittest
from unittest.mock import patch

from test_kiwix_catalog import portal


class FakeRepeaters(BaseHTTPRequestHandler):
    seen = []
    reply_status = 200
    reply_body = None

    def handle_request(self):
        length = int(self.headers.get("Content-Length") or 0)
        FakeRepeaters.seen.append({
            "method": self.command,
            "path": self.path,
            "body": self.rfile.read(length),
            "headers": dict(self.headers),
        })
        raw = FakeRepeaters.reply_body
        if raw is None:
            raw = json.dumps({"path": self.path, "method": self.command}).encode()
        self.send_response(FakeRepeaters.reply_status)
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


class RepeatersProxyTests(unittest.TestCase):
    def setUp(self):
        FakeRepeaters.seen = []
        FakeRepeaters.reply_status = 200
        FakeRepeaters.reply_body = None
        self.upstream = serve(FakeRepeaters)
        self.addCleanup(self.upstream.server_close)
        self.addCleanup(self.upstream.shutdown)
        env = patch.dict(os.environ, {"FIELDCACHE_REPEATERS_URL": "http://127.0.0.1:%d/" % self.upstream.server_address[1]})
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
            os.environ.pop("FIELDCACHE_REPEATERS_URL", None)
            self.assertEqual(portal.repeaters_service_url(), "http://127.0.0.1:8097")

    def test_get_paths_are_forwarded(self):
        for path in ("status", "lists", "repeaters", "repeaters/map"):
            with self.subTest(path=path):
                status, payload = self.call("GET", "/api/repeaters/" + path)
                self.assertEqual((status, payload), (200, {"path": "/" + path, "method": "GET"}))
        status, payload = self.call("GET", "/api/repeaters/repeaters?band=2m&q=mesa&limit=50")
        self.assertEqual((status, payload["path"]), (200, "/repeaters?band=2m&q=mesa&limit=50"))

    def test_post_paths_forward_body_without_client_headers(self):
        for path in ("import/preview", "import", "lists/delete", "repeaters/save", "repeaters/delete", "freqman"):
            with self.subTest(path=path):
                status, payload = self.call("POST", "/api/repeaters/" + path, {"id": 3}, {"X-Extra": "1"})
                self.assertEqual((status, payload), (200, {"path": "/" + path, "method": "POST"}))
                request = FakeRepeaters.seen[-1]
                self.assertEqual(json.loads(request["body"]), {"id": 3})
                self.assertEqual(request["headers"].get("Content-Type"), "application/json")
                names = {name.lower() for name in request["headers"]}
                for name in ("cookie", "authorization", "x-extra"):
                    self.assertNotIn(name, names)

    def test_online_source_paths_are_forwarded(self):
        for path in ("sources", "talkgroups"):
            with self.subTest(path=path):
                status, payload = self.call("GET", "/api/repeaters/" + path)
                self.assertEqual((status, payload), (200, {"path": "/" + path, "method": "GET"}))
        status, payload = self.call("GET", "/api/repeaters/talkgroups?q=arizona&limit=50")
        self.assertEqual((status, payload["path"]), (200, "/talkgroups?q=arizona&limit=50"))
        for path in ("sources/save", "sources/update"):
            with self.subTest(path=path):
                status, payload = self.call("POST", "/api/repeaters/" + path, {"id": "osm"}, {"X-Extra": "1"})
                self.assertEqual((status, payload), (200, {"path": "/" + path, "method": "POST"}))
                request = FakeRepeaters.seen[-1]
                self.assertEqual(json.loads(request["body"]), {"id": "osm"})
                names = {name.lower() for name in request["headers"]}
                for name in ("cookie", "authorization", "x-extra"):
                    self.assertNotIn(name, names)

    def test_chirp_paths_are_forwarded(self):
        status, payload = self.call("GET", "/api/repeaters/chirp/radios")
        self.assertEqual((status, payload), (200, {"path": "/chirp/radios", "method": "GET"}))
        body = {"radio": "uv82", "receive_only": True, "ids": [3]}
        status, payload = self.call("POST", "/api/repeaters/chirp", body, {"X-Extra": "1"})
        self.assertEqual((status, payload), (200, {"path": "/chirp", "method": "POST"}))
        request = FakeRepeaters.seen[-1]
        self.assertEqual(json.loads(request["body"]), body)
        names = {name.lower() for name in request["headers"]}
        for name in ("cookie", "authorization", "x-extra"):
            self.assertNotIn(name, names)

    def test_chirp_paths_need_admin_and_exact_match(self):
        self.state.admin_access.authenticated = False
        self.assertEqual(self.call("GET", "/api/repeaters/chirp/radios")[0], 401)
        self.assertEqual(self.call("POST", "/api/repeaters/chirp", {"radio": "uv82", "ids": [1]})[0], 401)
        self.state.admin_access.authenticated = True
        for path in ("/api/repeaters/chirp/x", "/api/repeaters/chirpy", "/api/repeaters/chirp/radios/1",
                     "/api/repeaters/chirp/", "/api/repeaters/chirp/radiosx", "/api/repeaters/chirp/../status"):
            for method in ("GET", "POST"):
                with self.subTest(method=method, path=path):
                    status, payload = self.call(method, path, {} if method == "POST" else None)
                    self.assertEqual((status, payload), (404, {"error": "Not found"}))
        self.assertEqual(FakeRepeaters.seen, [])

    def test_handheld_path_is_forwarded(self):
        body = {"radio": "uv82", "template_id": "20261203-101500-ab12", "receive_only": True, "ids": [3, 4]}
        status, payload = self.call("POST", "/api/repeaters/handheld", body, {"X-Extra": "1"})
        self.assertEqual((status, payload), (200, {"path": "/handheld", "method": "POST"}))
        request = FakeRepeaters.seen[-1]
        self.assertEqual(json.loads(request["body"]), body)
        self.assertEqual(request["headers"].get("Content-Type"), "application/json")
        names = {name.lower() for name in request["headers"]}
        for name in ("cookie", "authorization", "x-extra"):
            self.assertNotIn(name, names)

    def test_handheld_path_needs_admin_and_exact_match(self):
        self.state.admin_access.authenticated = False
        self.assertEqual(self.call("POST", "/api/repeaters/handheld", {"radio": "uv82", "ids": [1]})[0], 401)
        self.state.admin_access.authenticated = True
        for path in ("/api/repeaters/handheldx", "/api/repeaters/handheld/1", "/api/repeaters/handheld/",
                     "/api/repeaters/handhelds", "/api/repeaters/hand", "/api/repeaters/handheld/../status"):
            for method in ("GET", "POST"):
                with self.subTest(method=method, path=path):
                    status, payload = self.call(method, path, {} if method == "POST" else None)
                    self.assertEqual((status, payload), (404, {"error": "Not found"}))
        self.assertEqual(FakeRepeaters.seen, [])

    def test_online_source_paths_need_admin(self):
        self.state.admin_access.authenticated = False
        self.assertEqual(self.call("GET", "/api/repeaters/sources")[0], 401)
        self.assertEqual(self.call("GET", "/api/repeaters/talkgroups")[0], 401)
        self.assertEqual(self.call("POST", "/api/repeaters/sources/update", {"id": "osm"})[0], 401)
        self.assertEqual(self.call("POST", "/api/repeaters/sources/save", {"area": None})[0], 401)
        self.assertEqual(FakeRepeaters.seen, [])

    def test_two_megabyte_file_is_forwarded(self):
        text = "Frequency,Call\n" + "146.520,N0CALL\n" * (2_000_000 // 15)
        status, payload = self.call("POST", "/api/repeaters/import", {"name": "Big", "text": text, "format": "auto"})
        self.assertEqual((status, payload["path"]), (200, "/import"))
        self.assertEqual(json.loads(FakeRepeaters.seen[-1]["body"])["text"], text)

    def test_upstream_status_and_errors_pass_through(self):
        FakeRepeaters.reply_status = 400
        FakeRepeaters.reply_body = b'{"error": "Enter a list name."}'
        status, payload = self.call("POST", "/api/repeaters/import", {"name": ""})
        self.assertEqual((status, payload), (400, {"error": "Enter a list name."}))
        FakeRepeaters.reply_status = 200
        FakeRepeaters.reply_body = b"<html>"
        status, payload = self.call("GET", "/api/repeaters/status")
        self.assertEqual(status, 502)
        self.assertIn("unexpected response", payload["error"])

    def test_unlisted_paths_are_not_found(self):
        for path in ("/api/repeaters/", "/api/repeaters/x", "/api/repeaters/statusx", "/api/repeaters/status/",
                     "/api/repeaters/../sigint/status", "/api/repeaters/repeaters/1", "/api/repeaters/lists/1",
                     "/api/repeaters/import/x", "/api/repeaters/repeaters/map/x", "/api/repeaters/freqman/x",
                     "/api/repeaters/sources/x", "/api/repeaters/sources/../status", "/api/repeaters/sourcesx",
                     "/api/repeaters/talkgroups/1", "/api/repeaters/sources/update/osm", "/api/repeaters/fetch"):
            for method in ("GET", "POST"):
                with self.subTest(method=method, path=path):
                    status, payload = self.call(method, path, {} if method == "POST" else None)
                    self.assertEqual((status, payload), (404, {"error": "Not found"}))
        self.assertEqual(FakeRepeaters.seen, [])

    def test_signed_out_is_rejected(self):
        self.state.admin_access.authenticated = False
        self.assertEqual(self.call("GET", "/api/repeaters/repeaters")[0], 401)
        self.assertEqual(self.call("GET", "/api/repeaters/repeaters/map")[0], 401)
        self.assertEqual(self.call("POST", "/api/repeaters/import", {"name": "A", "text": "x"})[0], 401)
        self.assertEqual(FakeRepeaters.seen, [])

    def test_admin_password_is_required(self):
        self.state.admin_access.enabled = False
        for method, path in (("GET", "/api/repeaters/status"), ("POST", "/api/repeaters/repeaters/save")):
            with self.subTest(method=method, path=path):
                status, payload = self.call(method, path, {} if method == "POST" else None)
                self.assertEqual(status, 403)
                self.assertTrue(payload["admin_password_required"])
        self.assertEqual(FakeRepeaters.seen, [])

    def test_oversized_body_is_rejected(self):
        # The portal answers from Content-Length alone, so send only the headers: streaming the whole body races the
        # portal closing the connection (a broken pipe on a busy machine).
        connection = HTTPConnection("127.0.0.1", self.portal.server_address[1], timeout=10)
        self.addCleanup(connection.close)
        connection.putrequest("POST", "/api/repeaters/import")
        for name, value in (("Content-Type", "application/json"), ("Cookie", "fieldcache_admin=abc"),
                            ("Content-Length", str(portal.REPEATERS_MAX_BODY + 1))):
            connection.putheader(name, value)
        connection.endheaders()
        response = connection.getresponse()
        self.assertEqual((response.status, json.loads(response.read())), (413, {"error": "That request is too large."}))
        self.assertEqual(FakeRepeaters.seen, [])

    def test_cross_origin_post_is_rejected(self):
        status, _ = self.call("POST", "/api/repeaters/repeaters/delete", {"id": 1}, {"Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        self.assertEqual(FakeRepeaters.seen, [])

    def test_service_down_is_bad_gateway(self):
        self.upstream.shutdown()
        self.upstream.server_close()
        status, payload = self.call("GET", "/api/repeaters/status")
        self.assertEqual((status, payload), (502, {
            "error": "The repeater service is not running. Check the fieldcache-repeaters service.",
        }))


if __name__ == "__main__":
    unittest.main()
