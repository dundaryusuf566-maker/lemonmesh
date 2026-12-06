import json
import os
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

from lemonmesh import context
from lemonmesh.demo import make_demo
from lemonmesh.gateway import Node, make_server


class BudgetMathTests(unittest.TestCase):
    def test_text_extraction_and_byte_upper_bound(self):
        messages = [{"role": "system", "content": "abc"},
                    {"role": "user", "content": [{"type": "text", "text": "çay"}, {"type": "image_url", "image_url": {}}]}]
        text = context.message_text(messages)
        self.assertEqual(text, "abc\nçay")
        self.assertEqual(context.upper_bound(messages, text), len(text.encode()) + 2 * 8 + 16)

    def test_exclusion_is_certain_and_preference_is_whole_request(self):
        node = Node("n", "http://127.0.0.1:1/v1", ["m"])
        node.context_windows["m"] = 1024
        budget = {"prompt_tokens_min": 1000, "prompt_tokens_max": 1040, "max_tokens": 0}
        self.assertFalse(context.excluded(node, "m", budget))  # template margin alone never excludes
        self.assertFalse(context.roomy(node, "m", budget))
        self.assertTrue(context.excluded(node, "m", dict(budget, prompt_tokens_min=1025)))
        unknown = Node("u", "http://127.0.0.1:1/v1", ["m"])
        self.assertFalse(context.excluded(unknown, "m", dict(budget, prompt_tokens_min=10 ** 6)))


class ContextRoutingTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"LEMONMESH_API_KEY": ""})
        self.env.start()
        self.small = make_demo(0, "small", context=1024, lemonade_health=True)
        self.large = make_demo(0, "large", context=4096, lemonade_health=True)
        self.nodes = [Node("small", f"http://127.0.0.1:{self.small.server_port}/v1", ["demo-model"],
                           max_inflight=2, health_mode="lemonade"),
                      Node("large", f"http://127.0.0.1:{self.large.server_port}/v1", ["demo-model"],
                           max_inflight=1, health_mode="lemonade")]
        self.gateway = make_server(self.nodes, port=0, min_free_memory_bytes=0, queue_timeout=5)
        for server in (self.small, self.large, self.gateway):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.gateway.server_port}"

    def tearDown(self):
        for server in (self.gateway, self.small, self.large):
            server.shutdown()
            server.server_close()
        self.env.stop()

    def chat(self, content, **extra):
        body = json.dumps({"model": "demo-model", "messages": [{"role": "user", "content": content}], **extra}).encode()
        request = Request(self.base + "/v1/chat/completions", data=body, headers={"Content-Type": "application/json"})
        try:
            with build_opener(ProxyHandler({})).open(request, timeout=5) as response:
                return response.status, dict(response.headers), json.load(response)
        except HTTPError as error:
            try:
                return error.code, dict(error.headers), json.load(error)
            finally:
                error.close()

    def test_windows_are_known_before_the_first_request(self):
        self.gateway.pool.refresh()
        self.assertEqual([n.context_windows for n in self.nodes], [{"demo-model": 1024}, {"demo-model": 4096}])

    def test_short_prompt_skips_tokenizer(self):
        status, headers, _ = self.chat("hello")
        self.assertEqual(status, 200)
        self.assertEqual(headers["X-LemonMesh-Context-Check"], "byte_bound")

    def test_long_prompt_goes_to_the_node_whose_window_fits(self):
        for _ in range(3):
            status, headers, body = self.chat("x" * 8000)  # ~2000 tokens: too long for 1024
            self.assertEqual(status, 200)
            self.assertEqual(headers["X-LemonMesh-Node"], "large")
            self.assertEqual(headers["X-LemonMesh-Context-Check"], "tokenizer; prompt_tokens=2000")
        self.assertEqual(self.nodes[0].dispatched, 0)

    def test_requested_output_counts_toward_the_window(self):
        status, headers, _ = self.chat("y" * 2000, max_tokens=900)  # 500 + 900 > 1024, fits 4096
        self.assertEqual((status, headers["X-LemonMesh-Node"]), (200, "large"))

    def test_prompt_that_fits_nowhere_never_reaches_a_node(self):
        status, headers, body = self.chat("z" * 30000)  # ~7500 tokens
        self.assertEqual((status, headers["X-LemonMesh-Error-Code"]), (400, "context_length_exceeded"))
        meta = body["error"]["lemonmesh"]
        self.assertTrue(meta["preflight"])
        self.assertEqual((meta["prompt_tokens"], meta["context_window"], meta["overflow_tokens"]), (7500, 4096, 3404))
        self.assertEqual(sum(n.dispatched for n in self.nodes), 0)
        self.assertEqual(sum(n.rejected for n in self.nodes), 0)

    def test_tokenizer_outage_falls_back_to_the_backend(self):
        with patch("lemonmesh.context.tokenize", side_effect=OSError("down")):
            status, headers, _ = self.chat("x" * 8000)
        self.assertEqual(status, 200)
        self.assertEqual(headers["X-LemonMesh-Context-Check"], "unavailable")


if __name__ == "__main__":
    unittest.main()
