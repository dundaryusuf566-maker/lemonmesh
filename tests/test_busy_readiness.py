import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from lemonmesh.gateway import Node, Pool


class FlakyHealth:
    """Lemonade-shaped /health whose backend_health can be switched while requests run."""
    def __init__(self):
        self.state = "ready"
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                body = json.dumps({"status": "ok", "all_models_loaded": [{
                    "model_name": "m", "loaded": True, "backend_alive": True,
                    "backend_health": owner.state}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class BusyReadinessTests(unittest.TestCase):
    def setUp(self):
        self.upstream = FlakyHealth()
        self.node = Node("n", self.upstream.url, ["m"], health_mode="lemonade")
        self.pool = Pool([self.node])
        self.pool.health_ttl = 0.05

    def tearDown(self):
        self.upstream.close()

    def test_queued_request_waits_while_busy_node_reports_not_ready(self):
        first, code = self.pool.acquire("m")
        self.assertEqual(code, 200)
        self.upstream.state = "unresponsive"  # loaded but not ready while our request runs
        time.sleep(0.1)
        result = {}
        waiter = threading.Thread(target=lambda: result.update(r=self.pool.acquire("m", wait_timeout=5)))
        waiter.start()
        time.sleep(0.4)
        self.assertTrue(waiter.is_alive(), "queued request must not fail fast while our request runs")
        self.assertEqual(self.pool.queue_status()["waiting_reasons"]["busy"], 1)
        self.upstream.state = "ready"
        self.pool.release(first, True)
        waiter.join(3)
        self.assertEqual(result["r"][1], 200)
        self.pool.release(result["r"][0], True)
        self.assertGreaterEqual(self.pool.metrics["busy_not_ready_waits"], 1)
        self.assertEqual(self.pool.metrics["no_healthy_node"], 0)

    def test_busy_is_routable_and_capacity_still_applies(self):
        self.upstream.state = "busy"  # Lemonade 2026.50.5 while generating (artifacts/busy-health-*.json)
        time.sleep(0.1)
        first, code = self.pool.acquire("m")
        self.assertEqual(code, 200)
        self.assertEqual(self.pool.acquire("m"), (None, 429))  # max_inflight=1 and waiting disabled
        self.pool.release(first, True)

    def test_idle_node_that_is_not_ready_still_fails_fast(self):
        self.upstream.state = "error"
        time.sleep(0.1)
        started = time.monotonic()
        self.assertEqual(self.pool.acquire("m", wait_timeout=5), (None, 503))
        self.assertLess(time.monotonic() - started, 2)


if __name__ == "__main__":
    unittest.main()
