import json
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.request import Request, build_opener, ProxyHandler
from lemonmesh.gateway import Node, make_server
from lemonmesh.stream_state import StreamState


class StreamStateTests(unittest.TestCase):
    def test_fragmented_crlf_and_multiline_event(self):
        state = StreamState()
        for chunk in (b': comment\r\ndata: {"choices":\r\ndata: []}\r\n\r\n', b'data: [DO', b'NE]\r\n\r\n'):
            state.feed(chunk)
        self.assertTrue(state.done)

    def test_unterminated_done_is_not_complete(self):
        state = StreamState()
        state.feed(b'data: [DONE]\n')
        self.assertFalse(state.done)

    def test_error_malformed_and_oversized_events_rejected(self):
        for data in (b'data: {"error":"failure"}\n\n', b'data: invalid\n\n', b'x' * (1024 * 1024 + 1)):
            with self.assertRaises(ValueError):
                StreamState().feed(data)


class StreamLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"LEMONMESH_API_KEY": ""})
        self.env.start()
        self.body = b'data: {"choices": []}\n\n'
        owner = self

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
                self.wfile.write(owner.body)

        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.node = Node("test", f"http://127.0.0.1:{self.upstream.server_port}/v1", ["model"])
        self.gateway = make_server([self.node], port=0, min_free_memory_bytes=0)
        for server in (self.upstream, self.gateway):
            threading.Thread(target=server.serve_forever, daemon=True).start()

    def tearDown(self):
        for server in (self.gateway, self.upstream):
            server.shutdown()
            server.server_close()
        self.env.stop()

    def send(self):
        payload = dict(model="model", messages=[{"role": "user", "content": "hello"}], stream=True)
        request = Request(f"http://127.0.0.1:{self.gateway.server_port}/v1/chat/completions",
                          data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
        with build_opener(ProxyHandler({})).open(request, timeout=5) as response:
            body = response.read()
        deadline = time.monotonic() + 2
        while self.node.inflight and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(self.node.inflight, 0)
        return body

    def test_truncated_stream_is_failure_and_next_request_can_run(self):
        self.assertNotIn(b'[DONE]', self.send())
        self.assertEqual(self.node.failures, 1)
        self.assertEqual(self.node.completed, 0)
        self.body += b'data: [DONE]\n\n'
        self.assertIn(b'[DONE]', self.send())
        self.assertEqual(self.node.completed, 1)
        self.assertEqual(self.node.dispatched, 2)

    def test_error_event_does_not_count_as_success(self):
        self.body = b'data: {"error":"failed"}\n\n'
        self.send()
        self.assertEqual(self.node.failures, 1)
