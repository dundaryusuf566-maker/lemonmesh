import json
import os
import threading
import socket
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from lemonmesh.demo import make_demo
from lemonmesh.gateway import Node, make_server


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"LEMONMESH_API_KEY": ""})
        self.env.start()
        self.fixtures = [make_demo(0, name) for name in ("a", "b")]
        self.nodes = [Node(name, f"http://127.0.0.1:{server.server_port}/v1", ["demo-model"])
                      for name, server in zip(("a", "b"), self.fixtures)]
        self.gateway = make_server(self.nodes, port=0, min_free_memory_bytes=0, queue_timeout=1)
        self.servers = self.fixtures + [self.gateway]
        for server in self.servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.gateway.server_port}"

    def tearDown(self):
        for server in reversed(self.servers):
            server.shutdown()
            server.server_close()
        self.env.stop()

    def request(self, stream=False, model="demo-model"):
        return urlopen(Request(self.url + "/v1/chat/completions", data=json.dumps({
            "model": model, "messages": [{"role": "user", "content": "hello"}],
            "stream": stream}).encode(), headers={"Content-Type": "application/json"}), timeout=5)

    def test_routes_across_both_nodes(self):
        names = []
        for _ in range(4):
            with self.request() as response:
                names.append(response.headers["X-LemonMesh-Node"])
                self.assertIn("SYNTHETIC", json.load(response)["choices"][0]["message"]["content"])
        self.assertEqual(names, ["a", "b", "a", "b"])
        self.assertEqual(sum(n.inflight for n in self.nodes), 0)

    def test_stream_preserves_sse_and_done(self):
        with self.request(stream=True) as response:
            self.assertEqual(response.headers["Content-Type"], "text/event-stream")
            body = response.read().decode()
        self.assertIn("data: [DONE]\n\n", body)
        self.assertIn('"finish_reason": "stop"', body)

    def test_health_failure_routes_to_other_node(self):
        self.fixtures[0].shutdown()
        self.fixtures[0].server_close()
        with self.request() as response:
            self.assertEqual(response.headers["X-LemonMesh-Node"], "b")

    def test_unknown_model(self):
        with self.assertRaises(HTTPError) as error:
            self.request(model="unknown")
        self.assertEqual(error.exception.code, 404)
        error.exception.close()

    def test_capacity_and_release(self):
        pool = self.gateway.pool
        first, _ = pool.acquire("demo-model")
        second, _ = pool.acquire("demo-model")
        self.assertEqual(pool.acquire("demo-model"), (None, 429))
        pool.release(first, True)
        third, code = pool.acquire("demo-model")
        self.assertEqual(code, 200)
        pool.release(second, False)
        pool.release(third, True)
        self.assertEqual(sum(n.inflight for n in self.nodes), 0)

    def test_no_healthy_nodes(self):
        for fixture in self.fixtures:
            fixture.shutdown()
            fixture.server_close()
        with self.assertRaises(HTTPError) as error:
            self.request()
        self.assertEqual(error.exception.code, 503)
        error.exception.close()

    def test_connection_failure_releases_slot_without_replay(self):
        self.gateway.pool.refresh()
        self.fixtures[0].shutdown()
        self.fixtures[0].server_close()
        # Cached health can become stale between probe and dispatch.
        with self.assertRaises(HTTPError) as error:
            self.request()
        self.assertEqual(error.exception.code, 502)
        error.exception.close()
        deadline = time.monotonic() + 2  # the slot is released just after the error is written
        while self.nodes[0].inflight and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(self.nodes[0].inflight, 0)
        self.assertEqual(self.nodes[0].failures, 1)
        self.assertEqual(self.nodes[1].dispatched, 0)

    def test_simultaneous_reservations_never_exceed_capacity(self):
        from concurrent.futures import ThreadPoolExecutor
        pool = self.gateway.pool
        pool.refresh()
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(lambda _: pool.acquire("demo-model"), range(16)))
        self.assertEqual(sum(code == 200 for _, code in results), 2)
        self.assertEqual(sum(code == 429 for _, code in results), 14)
        for node, code in results:
            if code == 200:
                pool.release(node, True)

    def test_authentication(self):
        with patch.dict(os.environ, {"LEMONMESH_API_KEY": "test-secret"}):
            server = make_server(self.nodes, port=0, min_free_memory_bytes=0)
        self.servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/health"
        with self.assertRaises(HTTPError) as error:
            urlopen(url, timeout=5)
        self.assertEqual(error.exception.code, 401)
        error.exception.close()
        with urlopen(Request(url, headers={"Authorization": "Bearer test-secret"}), timeout=5) as response:
            self.assertEqual(response.status, 200)

    def test_rejects_invalid_payload(self):
        with self.assertRaises(HTTPError) as error:
            urlopen(Request(self.url + "/v1/chat/completions", data=b"[]"), timeout=5)
        self.assertEqual(error.exception.code, 400)
        error.exception.close()

    def test_http_queue_timeout_releases_waiter(self):
        pool = self.gateway.pool
        held = [pool.acquire("demo-model")[0] for _ in range(2)]
        try:
            with self.assertRaises(HTTPError) as error:
                self.request()
            self.assertEqual(error.exception.code, 504)
            error.exception.close()
            self.assertEqual(pool.queue_status()["depth"], 0)
            self.assertEqual(pool.queue_status()["timed_out_capacity"], 1)
        finally:
            for node in held:
                pool.release(node, True)

    def test_closed_http_client_is_removed_from_queue(self):
        pool = self.gateway.pool
        held = [pool.acquire("demo-model")[0] for _ in range(2)]
        client = socket.create_connection(self.gateway.server_address, timeout=2)
        body = json.dumps({"model": "demo-model", "messages": [{"role": "user", "content": "cancel"}]}).encode()
        try:
            client.sendall((f"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\nContent-Length: {len(body)}\r\n\r\n").encode() + body)
            deadline = time.monotonic() + 0.8
            while pool.queue_status()["depth"] != 1 and time.monotonic() < deadline:
                time.sleep(0.005)
            self.assertEqual(pool.queue_status()["depth"], 1)
            client.close()
            deadline = time.monotonic() + 0.8
            while pool.queue_status()["cancelled"] != 1 and time.monotonic() < deadline:
                time.sleep(0.005)
            self.assertEqual(pool.queue_status()["cancelled"], 1)
            self.assertEqual(pool.queue_status()["depth"], 0)
            self.assertEqual(sum(n.dispatched for n in self.nodes), 2)
        finally:
            client.close()
            for node in held:
                pool.release(node, True)


if __name__ == "__main__":
    unittest.main()
