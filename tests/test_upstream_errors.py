import json
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

from lemonmesh.demo import make_demo, DEMO_CONTEXT
from lemonmesh.errors import parse_upstream_error, upstream_error_envelope
from lemonmesh.gateway import Node, make_server

# Verbatim shape returned by Lemonade 2026.50.5 + llama-server (artifacts/workloads-2026-12-06.json).
LEMONADE_OVERFLOW = json.dumps({"error": {
    "code": "context_length_exceeded",
    "details": {"backend": "llama-server", "response": {"error": {
        "code": 400, "message": "request (5633 tokens) exceeds the available context size (1024 tokens), try increasing it",
        "n_ctx": 1024, "n_prompt_tokens": 5633, "type": "exceed_context_size_error"}}},
    "message": "request (5633 tokens) exceeds the available context size (1024 tokens), try increasing it",
    "status_code": 400, "type": "invalid_request_error"}}).encode()


class ErrorMappingTests(unittest.TestCase):
    def test_lemonade_overflow_is_structured(self):
        status, body, code = upstream_error_envelope(400, LEMONADE_OVERFLOW, "local-cpu")
        error = body["error"]
        self.assertEqual((status, code, error["code"], error["type"], error["param"]),
                         (400, "context_length_exceeded", "context_length_exceeded", "invalid_request_error", "messages"))
        self.assertEqual(error["lemonmesh"]["context_window"], 1024)
        self.assertEqual(error["lemonmesh"]["prompt_tokens"], 5633)
        self.assertEqual(error["lemonmesh"]["overflow_tokens"], 4609)
        self.assertIn("5633", error["message"])
        self.assertNotIn("details", error)  # raw backend payload is never echoed

    def test_plain_llama_server_and_text_only_overflow(self):
        bare = json.dumps({"error": {"code": 400, "message": "x", "n_ctx": 512, "n_prompt_tokens": 900,
                                     "type": "exceed_context_size_error"}}).encode()
        self.assertEqual(parse_upstream_error(400, bare)["code"], "context_length_exceeded")
        text = b'{"error": {"message": "the request exceeds the available context size"}}'
        self.assertEqual(upstream_error_envelope(400, text, "n")[2], "context_length_exceeded")

    def test_unrelated_and_malformed_errors(self):
        status, body, code = upstream_error_envelope(400, b'{"error": "bad sampling value"}', "n")
        self.assertEqual((status, code, body["error"]["message"]), (400, "upstream_error", "bad sampling value"))
        status, body, code = upstream_error_envelope(500, b"<html>oops", "n")
        self.assertEqual((status, body["error"]["type"], body["error"]["message"]),
                         (500, "upstream_error", "Upstream rejected request"))
        self.assertEqual(upstream_error_envelope(302, None, "n")[0], 502)

    def test_message_is_bounded_and_single_line(self):
        raw = json.dumps({"error": {"message": "a\n" * 5000}}).encode()
        message = upstream_error_envelope(400, raw, "n")[1]["error"]["message"]
        self.assertLessEqual(len(message), 1000)
        self.assertNotIn("\n", message)


def _client():
    return build_opener(ProxyHandler({}))


class GatewayOverflowTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"LEMONMESH_API_KEY": ""})
        self.env.start()
        self.fixture = make_demo(0, "demo")
        self.node = Node("demo", f"http://127.0.0.1:{self.fixture.server_port}/v1", ["demo-model"])
        self.gateway = make_server([self.node], port=0, min_free_memory_bytes=0, queue_timeout=1)
        for server in (self.fixture, self.gateway):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.gateway.server_port}"

    def tearDown(self):
        for server in (self.gateway, self.fixture):
            server.shutdown()
            server.server_close()
        self.env.stop()

    def chat(self, content, stream=False):
        body = json.dumps({"model": "demo-model", "stream": stream,
                           "messages": [{"role": "user", "content": content}]}).encode()
        return _client().open(Request(self.base + "/v1/chat/completions", data=body,
                                      headers={"Content-Type": "application/json"}), timeout=5)

    def test_overflow_reaches_client_and_node_stays_usable(self):
        for stream in (False, True):
            with self.assertRaises(HTTPError) as caught:
                self.chat("x" * (DEMO_CONTEXT * 6), stream=stream)
            self.assertEqual(caught.exception.code, 400)
            self.assertEqual(caught.exception.headers["X-LemonMesh-Error-Code"], "context_length_exceeded")
            error = json.load(caught.exception)["error"]
            caught.exception.close()
            self.assertEqual(error["code"], "context_length_exceeded")
            self.assertEqual(error["lemonmesh"]["context_window"], DEMO_CONTEXT)
            self.assertGreater(error["lemonmesh"]["prompt_tokens"], DEMO_CONTEXT)
        with self.chat("hello") as response:  # recovery
            self.assertEqual(response.status, 200)
            self.assertIn("SYNTHETIC", json.load(response)["choices"][0]["message"]["content"])
        deadline = time.monotonic() + 2
        while self.node.inflight and time.monotonic() < deadline:
            time.sleep(.01)
        with _client().open(self.base + "/mesh/status", timeout=5) as response:
            status = json.load(response)
        node = status["nodes"][0]
        # The first overflow reached the node and taught the gateway its window; the second was
        # then stopped by the pre-flight check without touching the node.
        self.assertEqual((node["rejected"], node["failures"], node["completed"], node["inflight"]), (1, 0, 1, 0))
        self.assertEqual(node["context_windows"], {"demo-model": DEMO_CONTEXT})
        self.assertEqual(status["rejections"]["context_length_exceeded"], 1)
        self.assertEqual(status["rejections"]["context_length_exceeded_preflight"], 1)


class StreamErrorEventTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"LEMONMESH_API_KEY": ""})
        self.env.start()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.end_headers()

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n')
                self.wfile.write(b'data: {"error":{"message":"backend crashed","type":"server_error"}}\n\n')

        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.node = Node("n", f"http://127.0.0.1:{self.upstream.server_port}/v1", ["m"])
        self.gateway = make_server([self.node], port=0, min_free_memory_bytes=0)
        for server in (self.upstream, self.gateway):
            threading.Thread(target=server.serve_forever, daemon=True).start()

    def tearDown(self):
        for server in (self.gateway, self.upstream):
            server.shutdown()
            server.server_close()
        self.env.stop()

    def test_error_event_is_forwarded_and_counted_as_failure(self):
        body = json.dumps({"model": "m", "stream": True, "messages": [{"role": "user", "content": "x"}]}).encode()
        request = Request(f"http://127.0.0.1:{self.gateway.server_port}/v1/chat/completions", data=body,
                          headers={"Content-Type": "application/json"})
        with _client().open(request, timeout=5) as response:
            data = response.read()
        self.assertIn(b"backend crashed", data)
        self.assertNotIn(b"[DONE]", data)
        deadline = time.monotonic() + 2
        while self.node.inflight and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual((self.node.failures, self.node.completed, self.node.inflight), (1, 0, 0))


if __name__ == "__main__":
    unittest.main()
