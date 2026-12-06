import json
import socket
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from urllib.request import build_opener, ProxyHandler

from lemonmesh.gateway import Node, Pool, make_server
from test_readiness import HealthResponse


def until(predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.005)
    raise AssertionError("Condition timed out")


class ConnectionLimitTests(unittest.TestCase):
    def test_idle_connections_cannot_spawn_unbounded_handlers_and_slots_recover(self):
        server = make_server([Node("unused", "http://localhost:1/v1", ["m"])], port=0, max_connections=2)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        clients = []
        try:
            for _ in range(2):
                clients.append(socket.create_connection(("127.0.0.1", server.server_port), timeout=2))
            until(lambda: server.connection_status()["active"] == 2)
            for _ in range(12):
                with socket.create_connection(("127.0.0.1", server.server_port), timeout=2) as rejected:
                    response = rejected.recv(1024)
                    self.assertTrue(not response or b"503" in response)
                self.assertLessEqual(server.connection_status()["active"], 2)
            self.assertEqual(server.connection_status()["rejected"], 12)
            for client in clients:
                client.close()
            until(lambda: server.connection_status()["active"] == 0)
            opener = build_opener(ProxyHandler({}))
            with opener.open(f"http://127.0.0.1:{server.server_port}/health", timeout=2) as response:
                self.assertEqual(json.load(response)["status"], "ok")
            until(lambda: server.connection_status()["active"] == 0)
        finally:
            for client in clients:
                client.close()
            server.shutdown()
            server.server_close()

    def test_invalid_connection_limits_rejected(self):
        for limit in (0, -1, 1025, True):
            with self.assertRaises(ValueError):
                make_server([], port=0, max_connections=limit)

    def test_thread_start_failure_returns_connection_slot(self):
        server = make_server([], port=0, max_connections=1)
        left, right = socket.socketpair()
        try:
            with patch("threading.Thread.start", side_effect=RuntimeError("Cannot start thread")):
                with self.assertRaises(RuntimeError):
                    server.process_request(left, ("127.0.0.1", 1234))
            self.assertEqual(server.connection_status()["active"], 0)
            self.assertTrue(server.connection_slots.acquire(blocking=False))
            server.connection_slots.release()
        finally:
            left.close()
            right.close()
            server.server_close()


class QueuedReadinessTests(unittest.TestCase):
    def fixture(self):
        node = Node("local", "http://localhost:1/v1", ["m"], healthy=True,
                    health_mode="lemonade", ready_models=["m"])
        pool = Pool([node], min_free_memory_bytes=1, memory_reader=lambda: {"available_bytes": 2})
        pool.checked_at = time.monotonic()
        pool.health_ttl = .1
        return pool, node

    def test_model_unloaded_while_queued_is_not_dispatched(self):
        pool, node = self.fixture()
        held, _ = pool.acquire("m")
        with patch("lemonmesh.gateway.open_upstream", side_effect=lambda *args: HealthResponse(b'{"all_models_loaded":[]}')):
            with ThreadPoolExecutor(max_workers=1) as executor:
                pending = executor.submit(pool.acquire, "m", 1)
                until(lambda: pool.queue_status()["depth"] == 1)
                self.assertEqual(pending.result(timeout=2), (None, 503))
        self.assertEqual(node.dispatched, 1)
        self.assertEqual(pool.queue_status()["depth"], 0)
        pool.release(held, True)

    def test_slow_probe_does_not_hold_capacity_lock_or_queue_deadline(self):
        pool, node = self.fixture()
        held, _ = pool.acquire("m")
        entered, finish = threading.Event(), threading.Event()
        calls = []

        def slow(*args):
            calls.append(1)
            entered.set()
            finish.wait(2)
            return HealthResponse(b'{"all_models_loaded":[]}')

        try:
            with patch("lemonmesh.gateway.open_upstream", side_effect=slow):
                with ThreadPoolExecutor(max_workers=2) as executor:
                    pending = [executor.submit(pool.acquire, "m", .35) for _ in range(2)]
                    self.assertTrue(entered.wait(1))
                    # Release while probe is blocked: stale ready data must not dispatch a waiter.
                    pool.release(held, True)
                    for request in pending:
                        self.assertEqual(request.result(timeout=1), (None, 504))
                    self.assertEqual(node.dispatched, 1)
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(pool.queue_status()["timed_out_health"], 2)
                    finish.set()
                    until(lambda: not pool.refreshing)
        finally:
            finish.set()

    def test_cancelled_waiter_leaves_while_probe_is_blocked(self):
        pool, node = self.fixture()
        held, _ = pool.acquire("m")
        cancelled, entered, finish = threading.Event(), threading.Event(), threading.Event()

        def slow(*args):
            entered.set()
            finish.wait(2)
            return HealthResponse(b'{"all_models_loaded":[]}')

        try:
            with patch("lemonmesh.gateway.open_upstream", side_effect=slow):
                with ThreadPoolExecutor(max_workers=1) as executor:
                    request = executor.submit(pool.acquire, "m", 2, cancelled.is_set)
                    self.assertTrue(entered.wait(1))
                    cancelled.set()
                    self.assertEqual(request.result(timeout=1), (None, 499))
                    finish.set()
                    until(lambda: not pool.refreshing)
            pool.release(held, True)
            self.assertEqual(pool.queue_status()["depth"], 0)
        finally:
            finish.set()


class ListenBacklogTests(unittest.TestCase):
    def test_backlog_follows_connection_limit(self):
        from lemonmesh.gateway import Server
        from http.server import BaseHTTPRequestHandler
        for limit, expected in ((64, 64), (4, 16)):
            server = Server(("127.0.0.1", 0), BaseHTTPRequestHandler, max_connections=limit)
            try:
                self.assertEqual(server.request_queue_size, expected)
            finally:
                server.server_close()
