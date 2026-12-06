import io
import json
import os
import tempfile
import threading
import tomllib
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lemonmesh import configure
from lemonmesh.gateway import Node, Pool, load_nodes, nodes_from_rows
from lemonmesh.lemonade import model_facts

# Trimmed from a real Lemonade 2026.50.5 /v1/health entry (artifacts/lemonade-ngram-chat-2026-12-06.json).
LOADED = {"model_name": "Qwen3-0.6B-GGUF", "loaded": True, "backend_alive": True, "backend_health": "ready",
          "device": "cpu", "recipe": "llamacpp", "max_context_window": 40960,
          "recipe_options": {"ctx_size": 1024, "llamacpp_args": "--parallel 2", "llamacpp_backend": "cpu"},
          "launch_command": ["llama-server.exe", "-m", "model.gguf", "--ctx-size", "1024", "--parallel", "2"]}


def fake_server(health, models):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = {"/v1/health": health, "/v1/models": models}.get(self.path)
            data = json.dumps(body).encode()
            self.send_response(200 if body is not None else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class ModelFactsTests(unittest.TestCase):
    def test_reads_recipe_options_then_launch_command(self):
        self.assertEqual(model_facts(LOADED), {"ctx_size": 1024, "parallel": 2, "device": "cpu", "window": 512})
        unified = dict(LOADED, recipe_options=dict(LOADED["recipe_options"], llamacpp_args="--parallel 2 --kv-unified"))
        self.assertEqual(model_facts(unified)["window"], 1024)
        bare = {"launch_command": ["llama-server", "--ctx-size", "4096", "-np", "3"], "recipe_options": {}}
        self.assertEqual(model_facts(bare), {"ctx_size": 4096, "parallel": 3, "device": None, "window": 1365})
        self.assertEqual(model_facts({"recipe_options": {"ctx_size": True, "llamacpp_args": "--parallel x"}}),
                         {"ctx_size": None, "parallel": None, "device": None, "window": None})


class InitTests(unittest.TestCase):
    def setUp(self):
        self.servers = []
        self.tmp = tempfile.TemporaryDirectory()
        self.output = Path(self.tmp.name) / "config.local.toml"

    def tearDown(self):
        for server in self.servers:
            server.shutdown()
            server.server_close()
        self.tmp.cleanup()

    def lemonade(self, loaded=(LOADED,), installed=("Qwen3-0.6B-GGUF", "Llama-3.2-1B-Instruct-GGUF")):
        server = fake_server({"status": "ok", "version": "2026.50.5", "all_models_loaded": list(loaded)},
                             {"object": "list", "data": [{"id": m} for m in installed]})
        self.servers.append(server)
        return f"http://127.0.0.1:{server.server_port}/v1"

    def run_init(self, urls, **extra):
        args = SimpleNamespace(urls=urls, output=str(self.output), max_inflight=None, api_key_env=None, force=False)
        vars(args).update(extra)
        out = io.StringIO()
        with redirect_stdout(out):
            code = configure.run(args)
        return code, out.getvalue()

    def test_writes_loadable_config_from_loaded_models(self):
        code, out = self.run_init([self.lemonade()])
        self.assertEqual(code, 0, out)
        text = self.output.read_text(encoding="utf-8")
        node = load_nodes(self.output)[0]
        self.assertEqual((node.name, node.models, node.max_inflight, node.health_mode),
                         ("local-cpu", ["Qwen3-0.6B-GGUF"], 2, "lemonade"))
        self.assertIn("llama.cpp --parallel 2", text)
        self.assertIn("loaded on cpu, context 512 tokens per request (1024 split over 2 slots)", text)
        self.assertIn("Installed but not loaded", text)
        self.assertIn("/mesh", out)

    def test_two_servers_become_two_uniquely_named_nodes(self):
        gpu = dict(LOADED, device="gpu")
        code, _ = self.run_init([self.lemonade(), self.lemonade(), self.lemonade(loaded=(gpu,)),
                                 "fast=" + self.lemonade()], max_inflight=3)
        self.assertEqual(code, 0)
        nodes = load_nodes(self.output)
        self.assertEqual([n.name for n in nodes], ["local-cpu", "local-cpu-2", "local-gpu", "fast"])
        self.assertEqual({n.max_inflight for n in nodes}, {3})

    def test_standby_flag_marks_the_named_node(self):
        gpu = dict(LOADED, device="gpu")
        code, _ = self.run_init([self.lemonade(), self.lemonade(loaded=(gpu,))], standby=["local-cpu"])
        self.assertEqual(code, 0)
        self.assertEqual([(n.name, n.standby) for n in load_nodes(self.output)], [("local-cpu", True), ("local-gpu", False)])
        self.assertIn("standby = true", self.output.read_text(encoding="utf-8"))

    def test_nothing_loaded_falls_back_to_installed_models(self):
        code, out = self.run_init([self.lemonade(loaded=())])
        self.assertEqual(code, 0)
        self.assertEqual(load_nodes(self.output)[0].models, ["Llama-3.2-1B-Instruct-GGUF", "Qwen3-0.6B-GGUF"])
        self.assertIn("none loaded yet", out)

    def test_generic_openai_server_uses_basic_health(self):
        server = fake_server({"status": "ok"}, {"data": [{"id": "my-model"}]})
        self.servers.append(server)
        self.assertEqual(self.run_init([f"http://127.0.0.1:{server.server_port}/v1"])[0], 0)
        node = load_nodes(self.output)[0]
        self.assertEqual((node.health_mode, node.models, node.max_inflight), ("basic", ["my-model"], 1))

    def test_refuses_overwrite_and_reports_unreachable(self):
        self.output.write_text("keep", encoding="utf-8")
        self.assertEqual(self.run_init([self.lemonade()])[0], 2)
        self.assertEqual(self.output.read_text(encoding="utf-8"), "keep")
        code, out = self.run_init(["http://127.0.0.1:9/v1"], force=True)
        self.assertEqual(code, 1)
        self.assertIn("No usable Lemonade server", out)
        self.assertEqual(self.output.read_text(encoding="utf-8"), "keep")

    def test_api_key_env_is_named_never_written(self):
        with patch.dict(os.environ, {"LEMONADE_API_KEY": "s3cret"}):
            code, _ = self.run_init([self.lemonade()], api_key_env="LEMONADE_API_KEY")
        self.assertEqual(code, 0)
        text = self.output.read_text(encoding="utf-8")
        self.assertIn('api_key_env = "LEMONADE_API_KEY"', text)
        self.assertNotIn("s3cret", text)


class ConfigValidationTests(unittest.TestCase):
    def test_unknown_or_internal_keys_are_rejected(self):
        row = {"name": "a", "base_url": "http://127.0.0.1:1/v1", "models": ["m"]}
        for bad in ({"max_inflght": 2}, {"inflight": 5}):
            with self.assertRaises(ValueError):
                nodes_from_rows([{**row, **bad}])
        self.assertEqual(nodes_from_rows([row])[0].max_inflight, 1)
        with self.assertRaises(ValueError):
            nodes_from_rows(tomllib.loads('nodes = "x"')["nodes"])


class HealthLearnsContextTests(unittest.TestCase):
    def test_refresh_records_context_window_and_device_before_any_request(self):
        server = fake_server({"status": "ok", "all_models_loaded": [LOADED]}, {"data": []})
        try:
            node = Node("n", f"http://127.0.0.1:{server.server_port}/v1", ["Qwen3-0.6B-GGUF"], health_mode="lemonade")
            pool = Pool([node])
            pool.refresh()
            status = pool.status()[0]
            self.assertEqual(status["ready_models"], ["Qwen3-0.6B-GGUF"])
            self.assertEqual(status["context_windows"], {"Qwen3-0.6B-GGUF": 512})
            self.assertEqual(status["devices"], {"Qwen3-0.6B-GGUF": "cpu"})
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
