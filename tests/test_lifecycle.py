import json
import os
import select
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

from lemonmesh.gateway import Node, make_server, _TLS_CONTEXT
from lemonmesh.upstream import Exchange, Timeouts


class DeadlineTests(unittest.TestCase):
    def test_independent_phase_deadlines_and_total_cap(self):
        exchange = Exchange(Timeouts(1, 2, 3, 10), lambda: False, None, _TLS_CONTEXT)
        exchange.began = 0
        self.assertEqual(exchange.deadline_reason(1), "connect_timeout")
        exchange.connected = True
        exchange.phase_since = 1
        self.assertIsNone(exchange.deadline_reason(2))
        self.assertEqual(exchange.deadline_reason(3), "first_token_timeout")
        exchange.first_output = True
        exchange.last_byte = 4
        self.assertEqual(exchange.deadline_reason(7), "idle_timeout")
        exchange.last_byte = 9
        self.assertEqual(exchange.deadline_reason(10), "total_timeout")

    def test_invalid_limits_rejected(self):
        for value in (0, -1, float("inf"), float("nan"), 3601):
            with self.assertRaises(ValueError):
                Timeouts(first_token=value)

    def test_stalled_tls_handshake_hits_connect_deadline(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        stop = threading.Event()

        def accept():
            peer, _ = listener.accept()
            with peer:
                stop.wait(2)

        thread = threading.Thread(target=accept, daemon=True)
        thread.start()
        exchange = Exchange(Timeouts(.2, 2, 2, 3), lambda: False, None, _TLS_CONTEXT)
        started = time.monotonic()
        try:
            with self.assertRaises(OSError), exchange:
                exchange.open(f"https://127.0.0.1:{listener.getsockname()[1]}/v1/chat/completions", b'{}', {})
            self.assertEqual(exchange.reason, "connect_timeout")
            self.assertLess(time.monotonic() - started, 1.5)
        finally:
            stop.set()
            listener.close()
            thread.join(timeout=2)


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {"LEMONMESH_API_KEY": ""})
        self.environment.start()
        self.mode = "headers"
        self.entered = threading.Event()
        self.closed = threading.Event()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                owner.entered.set()
                try:
                    if owner.mode != "headers":
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.end_headers()
                    if owner.mode in ("idle", "complete"):
                        self.wfile.write(b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n')
                        self.wfile.flush()
                    if owner.mode == "complete":
                        self.wfile.write(b'data: [DONE]\n\n')
                        self.wfile.flush()
                        return
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline:
                        readable, _, _ = select.select([self.connection], [], [], .02)
                        if readable and not self.connection.recv(1, socket.MSG_PEEK):
                            owner.closed.set()
                            return
                        if owner.mode in ("heartbeat", "total"):
                            data = (b': keepalive\n\n' if owner.mode == "heartbeat" else
                                    b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n')
                            self.wfile.write(data)
                            self.wfile.flush()
                except OSError:
                    owner.closed.set()

        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.node = Node("test", f"http://127.0.0.1:{self.upstream.server_port}/v1", ["model"])
        self.gateway = make_server([self.node], port=0, min_free_memory_bytes=0,
                                   timeouts=Timeouts(.5, .25, .25, .7))
        for server in (self.upstream, self.gateway):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.gateway.server_port}"
        self.opener = build_opener(ProxyHandler({}))

    def tearDown(self):
        for server in (self.gateway, self.upstream):
            server.shutdown()
            server.server_close()
        self.environment.stop()

    def payload(self):
        return json.dumps(dict(model="model", messages=[{"role": "user", "content": "hi"}], stream=True)).encode()

    def request(self):
        return self.opener.open(Request(self.base + "/v1/chat/completions", data=self.payload(),
                                       headers={"Content-Type": "application/json"}), timeout=3)

    def assert_released(self, reason):
        deadline = time.monotonic() + 1
        while self.node.inflight and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(self.node.inflight, 0)
        self.assertEqual(self.node.failures, 1)
        with self.opener.open(self.base + "/mesh/status", timeout=3) as response:
            self.assertEqual(json.load(response)["lifecycle"][reason], 1)
        self.assertTrue(self.closed.wait(1), "Upstream connection remained open")

    def test_silent_headers_return_504_and_close_upstream(self):
        with self.assertRaises(HTTPError) as error:
            self.request()
        self.assertEqual(error.exception.code, 504)
        error.exception.close()
        self.assert_released("first_token_timeout")

    def test_heartbeat_does_not_satisfy_first_token(self):
        self.mode = "heartbeat"
        with self.request() as response:
            self.assertNotIn(b'[DONE]', response.read())
        self.assert_released("first_token_timeout")

    def test_silent_stream_after_content_hits_idle_limit(self):
        self.mode = "idle"
        with self.request() as response:
            body = response.read()
        self.assertIn(b'hi', body)
        self.assertNotIn(b'[DONE]', body)
        self.assert_released("idle_timeout")

    def test_continuous_output_cannot_escape_total_limit(self):
        self.mode = "total"
        with self.request() as response:
            self.assertNotIn(b'[DONE]', response.read())
        self.assert_released("total_timeout")

    def test_client_disconnect_before_headers_closes_upstream(self):
        client = socket.create_connection(("127.0.0.1", self.gateway.server_port), timeout=3)
        body = self.payload()
        client.sendall(b'POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\nContent-Length: ' +
                       str(len(body)).encode() + b'\r\n\r\n' + body)
        self.assertTrue(self.entered.wait(1))
        client.close()
        self.assertTrue(self.closed.wait(.8))
        self.assert_released("client_disconnected")

    def test_normal_completion_keeps_success_semantics(self):
        self.mode = "complete"
        with self.request() as response:
            self.assertIn(b'[DONE]', response.read())
        deadline = time.monotonic() + 1
        while self.node.inflight and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(self.node.completed, 1)
        self.assertEqual(self.node.failures, 0)

    def test_client_disconnect_during_stream_closes_upstream(self):
        self.mode = "idle"
        client = socket.create_connection(("127.0.0.1", self.gateway.server_port), timeout=3)
        try:
            body = self.payload()
            client.sendall(b'POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\nContent-Length: ' +
                           str(len(body)).encode() + b'\r\n\r\n' + body)
            received = b""
            while b'"hi"' not in received:
                chunk = client.recv(4096)
                self.assertTrue(chunk)
                received += chunk
        finally:
            client.close()
        self.assertTrue(self.closed.wait(.8))
        self.assert_released("client_disconnected")
