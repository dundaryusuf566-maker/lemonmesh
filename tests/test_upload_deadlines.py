import json
import os
import socket
import threading
import time
import unittest
from unittest.mock import patch
from urllib.request import build_opener, ProxyHandler
from lemonmesh.gateway import make_server


class UploadDeadlineTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"LEMONMESH_API_KEY": ""})
        self.env.start()
        self.server = make_server([], port=0, max_connections=2, header_timeout=.2, body_timeout=.25)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.address = ("127.0.0.1", self.server.server_port)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.env.stop()

    def receive(self, client):
        result = b""
        while True:
            try:
                chunk = client.recv(8192)
            except ConnectionResetError:
                break
            if not chunk:
                break
            result += chunk
        return result

    def status(self):
        deadline = time.monotonic() + 1
        while self.server.connection_status()["active"] and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertEqual(self.server.connection_status()["active"], 0)
        with build_opener(ProxyHandler({})).open(
                f"http://127.0.0.1:{self.server.server_port}/mesh/status", timeout=2) as response:
            return json.load(response)

    def drip(self, client, data, stop):
        try:
            for byte in data:
                if stop.wait(.03):
                    break
                client.sendall(bytes([byte]))
        except OSError:
            pass

    def test_idle_header_connection_expires_and_releases_slot(self):
        with socket.create_connection(self.address, timeout=2) as client:
            started = time.monotonic()
            self.assertEqual(self.receive(client), b"")
            self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(self.status()["uploads"]["header_timeout"], 1)

    def test_header_drip_cannot_extend_absolute_deadline(self):
        stop = threading.Event()
        with socket.create_connection(self.address, timeout=2) as client:
            thread = threading.Thread(target=self.drip, args=(client, b"GET /health HTTP/1.1\r\nHost: localhost\r\n\r\n", stop))
            thread.start()
            started = time.monotonic()
            try:
                self.receive(client)
                self.assertLess(time.monotonic() - started, 1)
            finally:
                stop.set()
                thread.join(timeout=1)
        self.assertEqual(self.status()["uploads"]["header_timeout"], 1)

    def test_body_drip_returns_408_and_never_dispatches(self):
        stop = threading.Event()
        with socket.create_connection(self.address, timeout=2) as client:
            client.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\nContent-Length: 100\r\n\r\n")
            thread = threading.Thread(target=self.drip, args=(client, b"x" * 100, stop))
            thread.start()
            started = time.monotonic()
            try:
                self.assertIn(b"408", self.receive(client))
                self.assertLess(time.monotonic() - started, 1)
            finally:
                stop.set()
                thread.join(timeout=1)
        status = self.status()
        self.assertEqual(status["uploads"]["body_timeout"], 1)
        self.assertEqual(status["queue"]["queued_total"], 0)

    def test_headers_and_body_in_same_packet_are_not_lost(self):
        body = json.dumps(dict(model="unknown", messages=[{"role": "user", "content": "hi"}])).encode()
        with socket.create_connection(self.address, timeout=2) as client:
            client.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\nContent-Length: " +
                           str(len(body)).encode() + b"\r\n\r\n" + body)
            self.assertIn(b"404", self.receive(client))
        self.assertEqual(self.status()["uploads"], {"header_timeout": 0, "body_timeout": 0})

    def test_duplicate_content_length_rejected(self):
        with socket.create_connection(self.address, timeout=2) as client:
            client.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\nContent-Length: 2\r\nContent-Length: 3\r\n\r\n{}")
            self.assertIn(b"400", self.receive(client))
        self.assertEqual(self.status()["queue"]["queued_total"], 0)

    def test_invalid_timeouts_rejected(self):
        for value in (0, -1, float("nan"), float("inf"), 3601):
            with self.assertRaises(ValueError):
                make_server([], port=0, body_timeout=value)
