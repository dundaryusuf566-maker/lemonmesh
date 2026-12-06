from pathlib import Path
import runpy
import unittest
import json
import tempfile
from unittest.mock import patch

probe = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "probe-lemonade-ngram.py"))


class LemonadeNgramReportTests(unittest.TestCase):
    def test_failed_mode_load_still_restores_original_recipe(self):
        original_options = dict(ctx_size=1024, llamacpp_args="--parallel 1", llamacpp_backend="cpu")
        loaded = dict(model_name="Qwen3-0.6B-GGUF", device="cpu", recipe="llamacpp",
                      recipe_options=original_options, backend_health="ready")
        loads = []

        class Response:
            def __init__(self, value):
                self.value = value
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def read(self):
                return json.dumps(self.value).encode()

        class Opener:
            def open(self, request, timeout):
                if request.full_url.endswith("/health"):
                    return Response(dict(version="2026.50.5", all_models_loaded=[loaded]))
                if request.full_url.endswith("/mesh/status"):
                    return Response(dict(queue={"depth": 0}, nodes=[{"inflight": 0}]))
                if request.full_url.endswith("/load"):
                    body = json.loads(request.data)
                    loads.append(body)
                    if "--spec-type" in body["llamacpp_args"]:
                        raise RuntimeError("Injected load failure")
                return Response({})

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "failed.json"
            with patch.dict(probe["main"].__globals__, build_opener=lambda *args: Opener()), \
                    patch("sys.argv", ["probe", "--output", str(output)]):
                with self.assertRaisesRegex(RuntimeError, "Injected"):
                    probe["main"]()
            report = json.loads(output.read_text(encoding="utf-8"))
        self.assertFalse(report["completed"])
        self.assertTrue(report["restored"])
        self.assertEqual(loads[-1], {"model_name": "Qwen3-0.6B-GGUF", **original_options})

    def test_missing_and_invalid_metrics_fail_closed(self):
        with self.assertRaises(ValueError):
            probe["metrics"]("# missing")
        for value in ("NaN", "Inf", "-1"):
            text = "\n".join(f"{name} {value}" for name in probe["COUNTERS"].values())
            with self.assertRaises(ValueError):
                probe["metrics"](text)

    def test_real_zero_is_not_missing(self):
        text = "\n".join(f"{name} 0" for name in probe["COUNTERS"].values())
        self.assertEqual(probe["metrics"](text), dict(drafted=0, accepted=0, steps=0))

    def test_faster_but_different_response_is_reported_as_mismatch(self):
        rows = []
        for workload in probe["PROMPTS"]:
            for mode, duration in (("none", 2), ("ngram-simple", 1), ("ngram-simple", 1), ("none", 2)):
                rows.append(dict(workload=workload, mode=mode, seconds=duration,
                                 response_hash="original" if mode == "none" else "different"))
        summary = probe["summarize"](rows)
        for item in summary.values():
            self.assertFalse(item["all_responses_identical"])
            self.assertEqual(item["observed_ratio"], 2)
            self.assertEqual(item["samples_per_mode"], 2)
