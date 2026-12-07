import json
import os
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

from lemonmesh.demo import make_demo
from lemonmesh.gateway import Node, make_server


class DashboardAndBrowserSafetyTests(unittest.TestCase):
    def start(self, key=""):
        self.env = patch.dict(os.environ, {"LEMONMESH_API_KEY": key})
        self.env.start()
        self.fixture = make_demo(0, "demo")
        node = Node("demo", f"http://127.0.0.1:{self.fixture.server_port}/v1", ["demo-model"])
        self.gateway = make_server([node], port=0, min_free_memory_bytes=0)
        for server in (self.fixture, self.gateway):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.gateway.server_port}"
        self.opener = build_opener(ProxyHandler({}))

    def tearDown(self):
        for server in (self.gateway, self.fixture):
            server.shutdown()
            server.server_close()
        self.env.stop()

    def fetch(self, path, data=None, headers=None):
        request = Request(self.base + path, data=data, headers=headers or {})
        try:
            with self.opener.open(request, timeout=5) as response:
                return response.status, dict(response.headers), response.read()
        except HTTPError as error:
            try:
                return error.code, dict(error.headers), error.read()
            finally:
                error.close()

    def test_static_page_is_public_but_data_stays_locked(self):
        self.start(key="secret")
        for path, kind in (("/mesh", "text/html"), ("/mesh/app.js", "text/javascript"), ("/mesh/app.css", "text/css"),
                           ("/mesh/icon.svg", "image/svg+xml")):
            status, headers, body = self.fetch(path)
            self.assertEqual(status, 200, path)
            self.assertTrue(headers["Content-Type"].startswith(kind))
            self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertTrue(body)
        self.assertEqual(self.fetch("/mesh?refresh=0.5")[0], 200)  # query string: same static page
        self.assertEqual(self.fetch("/mesh/status")[0], 401)
        status, _, body = self.fetch("/mesh/status", headers={"Authorization": "Bearer secret"})
        self.assertEqual(status, 200)
        self.assertIn("rejections", json.loads(body))

    def test_page_references_only_same_origin_assets(self):
        self.start()
        page = self.fetch("/mesh")[2].decode()
        self.assertNotIn("http://", page.replace('href="/mesh/status"', ""))
        self.assertNotIn("https://", page)
        script = self.fetch("/mesh/app.js")[2].decode()
        self.assertNotIn(".innerHTML", script)
        self.assertNotIn("eval(", script)

    def test_status_has_every_field_the_page_reads(self):
        self.start()
        status = json.loads(self.fetch("/mesh/status")[2])
        for key in ("nodes", "queue", "connections", "lifecycle", "uploads", "rejections", "hardware"):
            self.assertIn(key, status)
        for key in ("depth", "capacity", "oldest_wait_seconds", "timeout_seconds", "min_free_memory_bytes",
                    "available_memory_bytes", "queued_total", "admitted_from_queue", "cancelled",
                    "memory_deferred", "wait_seconds_max", "queue_full", "timed_out"):
            self.assertIn(key, status["queue"])
        for key in ("name", "healthy", "ready_models", "inflight", "max_inflight", "completed",
                    "failures", "rejected", "context_windows", "health_error"):
            self.assertIn(key, status["nodes"][0])

    def chat(self, headers):
        body = json.dumps({"model": "demo-model", "messages": [{"role": "user", "content": "hi"}]}).encode()
        return self.fetch("/v1/chat/completions", body, {"Content-Type": "application/json", **headers})

    def test_foreign_host_header_is_rejected_on_loopback(self):
        self.start()
        status, _, body = self.chat({"Host": "attacker.example:8081"})
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body)["error"]["code"], "host_not_allowed")
        self.assertEqual(self.fetch("/mesh/status", headers={"Host": "rebind.example"})[0], 403)
        for host in (f"localhost:{self.gateway.server_port}", f"127.0.0.1:{self.gateway.server_port}"):
            self.assertEqual(self.chat({"Host": host})[0], 200)

    def test_cross_origin_browser_post_is_rejected(self):
        self.start()
        status, _, body = self.fetch("/v1/chat/completions", b'{"model":"demo-model","messages":[{"role":"user","content":"x"}]}',
                                     {"Content-Type": "text/plain", "Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body)["error"]["code"], "cross_origin_forbidden")
        self.assertEqual(self.chat({"Origin": "null"})[0], 403)
        self.assertEqual(self.chat({"Origin": f"http://127.0.0.1:{self.gateway.server_port}"})[0], 200)
        self.assertEqual(self.gateway.pool.nodes[0].dispatched, 1)  # rejected requests never reached a node


if __name__ == "__main__":
    unittest.main()
