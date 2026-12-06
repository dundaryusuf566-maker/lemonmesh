import json
import os
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from urllib.request import Request, build_opener, ProxyHandler

from lemonmesh import scheduler
from lemonmesh.demo import make_demo
from lemonmesh.gateway import Node, make_server


def node(name, slots, tpot=None, inflight=0, starts=()):
    n = Node(name, "http://127.0.0.1:1/v1", ["m"], max_inflight=slots)
    n.inflight = inflight
    if tpot is not None:
        n.speed.observe(0.0, tpot)
    n.speed.starts = list(starts)
    return n


class ChooseTests(unittest.TestCase):
    # Shapes from the real run: GPU ~0.4 s/request with 2 slots, CPU ~1.5 s with 1 slot (96 tokens).
    GPU, CPU = 0.4 / 96, 1.5 / 96

    def test_unmeasured_nodes_are_explored_least_loaded(self):
        gpu, cpu = node("gpu", 2), node("cpu", 1, self.CPU)
        self.assertEqual(scheduler.choose([gpu, cpu], [gpu, cpu], 96, 1, 0, 10), (gpu, "least_loaded"))

    def test_free_fast_node_wins(self):
        gpu, cpu = node("gpu", 2, self.GPU), node("cpu", 1, self.CPU)
        self.assertEqual(scheduler.choose([gpu, cpu], [gpu, cpu], 96, 1, 0, 10), (gpu, "fastest"))

    def test_short_queue_waits_for_busy_fast_node(self):
        gpu = node("gpu", 2, self.GPU, inflight=2, starts=[9.9, 9.9])
        cpu = node("cpu", 1, self.CPU)
        self.assertEqual(scheduler.choose([gpu, cpu], [cpu], 96, 1, 0, 10), (None, "faster_node"))

    def test_slow_node_helps_with_a_real_backlog(self):
        gpu = node("gpu", 2, self.GPU, inflight=2, starts=[9.9, 9.9])
        cpu = node("cpu", 1, self.CPU)
        self.assertEqual(scheduler.choose([gpu, cpu], [cpu], 96, 10, 0, 10), (cpu, "slow_node_helps"))

    def test_regret_bound_and_no_waiting_allowed(self):
        gpu = node("gpu", 2, self.GPU, inflight=2, starts=[0, 0])  # fast node, overdue (estimate says "any moment")
        cpu = node("cpu", 1, self.CPU)
        self.assertEqual(scheduler.choose([gpu, cpu], [cpu], 96, 1, 0.5, 10), (None, "faster_node"))
        self.assertEqual(scheduler.choose([gpu, cpu], [cpu], 96, 1, 1.6, 10), (cpu, "regret_bound"))
        self.assertEqual(scheduler.choose([gpu, cpu], [cpu], 96, 1, 0, 10, can_wait=False), (cpu, "regret_bound"))

    def test_near_ties_keep_balancing(self):
        a, b = node("a", 1, 0.010), node("b", 1, 0.011)
        b.dispatched = 0
        a.dispatched = 1
        self.assertEqual(scheduler.choose([a, b], [a, b], 96, 1, 0, 10), (b, "fastest"))

    def test_speed_ewma_ignores_garbage(self):
        speed = scheduler.Speed()
        for bad in (None, 0, -1, float("nan"), float("inf")):
            speed.observe(0.1, bad)
        self.assertEqual(speed.samples, 0)
        speed.observe(0.1, 0.01)
        speed.observe(0.2, 0.02)
        self.assertAlmostEqual(speed.tpot, 0.013)
        self.assertEqual(speed.snapshot()["samples"], 2)


class EstimateHealthTests(unittest.TestCase):
    def test_stale_or_forgotten_estimates_are_re_measured(self):
        gpu, cpu = node("gpu", 2, 0.5), node("cpu", 1, 0.01)  # gpu wrongly looks slow
        self.assertEqual(scheduler.choose([gpu, cpu], [gpu, cpu], 96, 1, 0, gpu.speed.updated + 1)[0], cpu)
        later = gpu.speed.updated + scheduler.STALE_SECONDS + 1
        cpu.speed.updated = later  # cpu fresh, gpu stale
        self.assertEqual(scheduler.choose([gpu, cpu], [gpu, cpu], 96, 1, 0, later), (gpu, "least_loaded"))
        gpu.speed.forget()
        self.assertIsNone(gpu.speed.service(96))

    def test_stream_speed_counts_tokens_not_events(self):
        from lemonmesh.stream_state import StreamState
        state = StreamState()
        packed = {"choices": [{"delta": {"content": "x" * 400}}]}  # one event carrying ~100 tokens
        state.feed(("data: " + json.dumps(packed) + "\n\n").encode())
        self.assertEqual((state.output_events, state.output_chars, state.usage_tokens), (1, 400, None))
        state.feed(b'data: {"choices": [], "usage": {"completion_tokens": 97}}\n\n')
        self.assertEqual(state.usage_tokens, 97)


class HeterogeneousMeshTests(unittest.TestCase):
    """End to end over HTTP: a fast 2-slot node and a slow 1-slot node, like the GPU/CPU run."""
    def setUp(self):
        self.env = patch.dict(os.environ, {"LEMONMESH_API_KEY": ""})
        self.env.start()
        self.fast = make_demo(0, "fast", seconds=0.08)
        self.slow = make_demo(0, "slow", seconds=0.6)
        for server in (self.fast, self.slow):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        self.servers = [self.fast, self.slow]

    def tearDown(self):
        for server in reversed(self.servers):
            server.shutdown()
            server.server_close()
        self.env.stop()

    def gateway(self, names):
        ports = {"fast": (self.fast.server_port, 2), "slow": (self.slow.server_port, 1)}
        nodes = [Node(n, f"http://127.0.0.1:{ports[n][0]}/v1", ["demo-model"], max_inflight=ports[n][1]) for n in names]
        server = make_server(nodes, port=0, min_free_memory_bytes=0, queue_capacity=32, queue_timeout=30)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.servers.append(server)
        return server, nodes

    def burst(self, server, count):
        url = f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
        body = json.dumps({"model": "demo-model", "max_tokens": 32, "messages": [{"role": "user", "content": "hi"}]}).encode()
        opener = build_opener(ProxyHandler({}))

        def one(_):
            with opener.open(Request(url, data=body, headers={"Content-Type": "application/json"}), timeout=30) as r:
                return r.headers["X-LemonMesh-Node"], json.load(r)
        started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=count) as pool:
            results = list(pool.map(one, range(count)))
        return time.perf_counter() - started, [name for name, _ in results]

    def test_mesh_is_not_slower_than_its_fastest_node(self):
        fast_only, _ = self.gateway(["fast"])
        mesh, nodes = self.gateway(["fast", "slow"])
        self.burst(mesh, 3)  # warm-up: every node gets measured
        self.assertTrue(all(n.speed.samples for n in nodes))
        fast_wall, _ = self.burst(fast_only, 12)
        mesh_wall, used = self.burst(mesh, 12)
        self.assertLessEqual(mesh_wall, fast_wall * 1.25 + 0.05, (mesh_wall, fast_wall, used))
        self.assertLessEqual(used.count("slow"), 2, used)
        status = mesh.pool.queue_status()
        self.assertEqual(status["depth"], 0)
        self.assertGreater(status["route_fastest"], 0)


if __name__ == "__main__":
    unittest.main()


class StandbyTests(unittest.TestCase):
    def pool(self):
        from lemonmesh.gateway import Pool
        gpu = Node("gpu", "http://127.0.0.1:1/v1", ["m"], max_inflight=1)
        cpu = Node("cpu", "http://127.0.0.1:1/v1", ["m"], max_inflight=1, standby=True)
        for n in (gpu, cpu):
            n.healthy = True
        pool = Pool([gpu, cpu])
        pool.checked_at = time.monotonic() + 3600  # keep the hand-set health
        return pool, gpu, cpu

    def test_standby_waits_while_active_node_can_serve(self):
        pool, gpu, cpu = self.pool()
        self.assertEqual(pool.acquire("m"), (gpu, 200))
        self.assertEqual(pool.acquire("m"), (None, 429))  # active node busy: queue, do not spill to standby
        pool.release(gpu, True)
        self.assertEqual(cpu.dispatched, 0)

    def test_standby_serves_when_active_node_is_gone(self):
        pool, gpu, cpu = self.pool()
        gpu.healthy = False
        self.assertEqual(pool.acquire("m"), (cpu, 200))
        pool.release(cpu, True)

    def test_config_accepts_standby_and_rejects_non_bool(self):
        from lemonmesh.gateway import nodes_from_rows
        row = {"name": "c", "base_url": "http://127.0.0.1:1/v1", "models": ["m"]}
        self.assertTrue(nodes_from_rows([dict(row, standby=True)])[0].standby)
        with self.assertRaises(ValueError):
            nodes_from_rows([dict(row, standby="yes")])
