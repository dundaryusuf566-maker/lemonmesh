import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from lemonmesh.gateway import Node, Pool


class AdmissionTests(unittest.TestCase):
    def pool(self, capacity=2, memory=100):
        self.free = memory
        node = Node("local", "http://127.0.0.1:1/v1", ["model"], healthy=True)
        pool = Pool([node], queue_capacity=capacity, min_free_memory_bytes=50,
                    memory_reader=lambda: {"available_bytes": self.free})
        pool.refresh = lambda: None  # Health is controlled independently of admission.
        pool.checked_at = time.monotonic()
        return pool, node

    def wait_depth(self, pool, depth):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if pool.queue_status()["depth"] == depth:
                return
            time.sleep(0.005)
        self.fail(f"Queue did not reach depth {depth}")

    def test_fifo_capacity_and_slot_release(self):
        pool, node = self.pool()
        self.assertEqual(pool.acquire("model"), (node, 200))
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(pool.acquire, "model", 2)
            self.wait_depth(pool, 1)
            second = executor.submit(pool.acquire, "model", 2)
            self.wait_depth(pool, 2)
            self.assertEqual(pool.acquire("model", 2), (None, 429))
            pool.release(node, True)
            self.assertEqual(first.result(timeout=1), (node, 200))
            self.assertFalse(second.done())
            pool.release(node, True)
            self.assertEqual(second.result(timeout=1), (node, 200))
            pool.release(node, True)
        stats = pool.queue_status()
        self.assertEqual(stats["depth"], 0)
        self.assertEqual(stats["queue_full"], 1)
        self.assertEqual(stats["admitted_from_queue"], 2)
        self.assertEqual(node.inflight, 0)

    def test_low_memory_waits_then_recovers(self):
        pool, node = self.pool(memory=10)
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(pool.acquire, "model", 2)
            self.wait_depth(pool, 1)
            self.assertEqual(node.dispatched, 0)
            self.assertEqual(pool.queue_status()["waiting_reasons"]["memory"], 1)
            self.free = 100
            self.assertEqual(future.result(timeout=1), (node, 200))
        pool.release(node, True)
        self.assertEqual(pool.queue_status()["memory_deferred"], 1)

    def test_timeout_never_dispatches(self):
        pool, node = self.pool(memory=0)
        self.assertEqual(pool.acquire("model", 0.03), (None, 504))
        self.assertEqual(node.dispatched, 0)
        self.assertEqual(pool.queue_status()["timed_out"], 1)
        self.assertEqual(pool.queue_status()["depth"], 0)

    def test_cancelled_waiter_is_removed_without_dispatch(self):
        pool, node = self.pool(memory=0)
        cancelled = threading.Event()
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(pool.acquire, "model", 2, cancelled.is_set)
            self.wait_depth(pool, 1)
            cancelled.set()
            self.assertEqual(future.result(timeout=1), (None, 499))
        self.assertEqual(node.dispatched, 0)
        self.assertEqual(pool.queue_status()["cancelled"], 1)
        self.assertEqual(pool.queue_status()["depth"], 0)

    def test_unknown_memory_blocks_local_but_not_remote(self):
        pool, node = self.pool()
        pool.memory_reader = lambda: None
        self.assertEqual(pool.acquire("model", 0.02), (None, 504))
        node.base_url = "https://remote.example/v1"
        self.assertEqual(pool.acquire("model"), (node, 200))
        pool.release(node, True)

    def test_zero_queue_disables_waiting(self):
        pool, node = self.pool(capacity=0)
        self.assertEqual(pool.acquire("model"), (node, 200))
        self.assertEqual(pool.acquire("model", 2), (None, 429))
        self.assertEqual(pool.queue_status()["depth"], 0)
        pool.release(node, True)


if __name__ == "__main__":
    unittest.main()
