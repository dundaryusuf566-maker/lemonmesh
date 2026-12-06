"""Opt-in live Lemonade chat experiment; temporarily reloads the installed model.

Do not send other requests during the experiment. Restores original recipe options
in finally; does not restore prompt/KV cache. No downloads or service shutdowns.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import time
from urllib.request import Request, ProxyHandler, build_opener

COUNTERS = {"drafted": "llamacpp:spec_decode_num_draft_tokens_total",
            "accepted": "llamacpp:spec_decode_num_accepted_tokens_total",
            "steps": "llamacpp:spec_decode_num_drafts_total"}
PROMPTS = {
    "repetition": "Continue this sequence without explanation:\n" + "red green blue " * 24,
    "ordinary": "Explain how a computer manages a queue of requests in five short sentences.",
    "code": "Write only Python code for a function that returns the first n Fibonacci numbers.",
}


def metrics(text):
    values = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] in COUNTERS.values():
            value = float(parts[1])
            if not math.isfinite(value) or value < 0:
                raise ValueError("Invalid speculative counter")
            values[parts[0]] = value
    if not all(name in values for name in COUNTERS.values()):
        raise ValueError("Required speculative counters missing")
    return {key: values[name] for key, name in COUNTERS.items()}


def summarize(rows):
    result = {}
    for workload in PROMPTS:
        samples = [r for r in rows if r["workload"] == workload]
        medians = {mode: statistics.median(r["seconds"] for r in samples if r["mode"] == mode)
                   for mode in ("none", "ngram-simple")}
        identical = len({r["response_hash"] for r in samples}) == 1
        result[workload] = {"seconds_medians": medians,
                            "observed_ratio": medians["none"] / medians["ngram-simple"],
                            "all_responses_identical": identical,
                            "samples_per_mode": len(samples) // 2}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cycles", type=int, default=2, help="Number of ABBA cycles (1..4)")
    args = parser.parse_args()
    if args.output.exists() or not 1 <= args.cycles <= 4:
        parser.error("Use a fresh output path and cycles 1..4")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    opener = build_opener(ProxyHandler({}))
    base = "http://127.0.0.1:13305/v1"
    gateway = "http://127.0.0.1:8081"
    model = "Qwen3-0.6B-GGUF"

    def call(url, body=None, raw=False):
        headers = {"Content-Type": "application/json"}
        key = os.environ.get("LEMONMESH_API_KEY" if url.startswith(gateway + "/") else "LEMONADE_API_KEY")
        if key:
            headers["Authorization"] = "Bearer " + key
        request = Request(url, data=json.dumps(body).encode() if body is not None else None, headers=headers)
        with opener.open(request, timeout=120) as response:
            value = response.read().decode()
        return value if raw else json.loads(value)

    def idle_model():
        health = call(base + "/health")
        status = call(gateway + "/mesh/status")
        loaded = health.get("all_models_loaded", [])
        if (len(loaded) != 1 or loaded[0]["model_name"] != model or
                loaded[0].get("is_busy") or loaded[0].get("is_streaming") or
                status["queue"]["depth"] or any(n["inflight"] for n in status["nodes"])):
            raise RuntimeError("Requires the single target model loaded and both services idle")
        if loaded[0]["recipe"] != "llamacpp" or loaded[0]["device"] != "cpu":
            raise RuntimeError("Requires installed CPU llama.cpp model")
        return health, loaded[0]

    health, original = idle_model()
    if health["version"] != "2026.50.5":
        raise RuntimeError("This experiment is pinned to Lemonade 2026.50.5")
    restore_body = {"model_name": model, **original["recipe_options"]}
    report = {"completed": False, "restored": False, "original": original,
              "lemonade_version": health["version"], "samples": [], "launches": [],
              "method": {"order": ["none", "ngram-simple", "ngram-simple", "none"] * args.cycles,
                         "path": "LemonMesh chat API -> Lemonade -> managed llama.cpp",
                         "context": 1024, "threads": 6, "max_tokens": 96,
                         "temperature": 0, "seed": 123, "cache_prompt": False,
                         "warmup": "8 output tokens per reload, excluded",
                         "limits": "Local CPU; short workload set; cache/thermal effects remain; no latency guarantee",
                         "correctness": "Exact message, finish reason, completion token count; no token IDs from chat API"}}
    changed = False
    try:
        for run, mode in enumerate(report["method"]["order"]):
            idle_model()
            changed = True  # A failed unload/load still requires restoration.
            call(base + "/unload", {"model_name": model})
            flags = f"--parallel 1 -t 6 -tb 6 --spec-type {mode}"
            if mode == "ngram-simple":
                flags += " --spec-ngram-simple-size-n 3 --spec-ngram-simple-size-m 8"
            call(base + "/load", {"model_name": model, "llamacpp_backend": "cpu",
                                  "ctx_size": 1024, "llamacpp_args": flags})
            _, loaded = idle_model()
            command = loaded["launch_command"]
            if "--spec-type" not in command or command[command.index("--spec-type") + 1] != mode:
                raise RuntimeError("Lemonade did not apply requested speculative mode")
            report["launches"].append({"run": run, "mode": mode, "command": command})
            engine = loaded["backend_url"].removesuffix("/v1")
            if engine != "http://127.0.0.1:8001":
                raise RuntimeError("Unexpected engine metrics address")

            def chat(prompt, budget):
                return call(gateway + "/v1/chat/completions", {
                    "model": model, "messages": [{"role": "user", "content": prompt + " /no_think"}],
                    "max_tokens": budget, "temperature": 0, "seed": 123, "stream": False,
                    "cache_prompt": False, "chat_template_kwargs": {"enable_thinking": False}})

            chat("Say hello.", 8)
            workloads = list(PROMPTS)
            workloads = workloads[run % 3:] + workloads[:run % 3]
            for workload in workloads:
                before = metrics(call(engine + "/metrics", raw=True))
                started = time.perf_counter()
                response = chat(PROMPTS[workload], 96)
                elapsed = time.perf_counter() - started
                after = metrics(call(engine + "/metrics", raw=True))
                delta = {k: after[k] - before[k] for k in COUNTERS}
                if any(v < 0 for v in delta.values()) or delta["accepted"] > delta["drafted"]:
                    raise RuntimeError("Inconsistent speculative counters")
                if mode == "none" and any(delta.values()):
                    raise RuntimeError("Speculation unexpectedly active in baseline")
                choice = response["choices"][0]
                count = response["usage"]["completion_tokens"]
                if not choice["message"].get("content") or count < 1:
                    raise RuntimeError("Empty chat output")
                canonical = {"message": choice["message"], "finish_reason": choice["finish_reason"], "tokens": count}
                digest = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
                row = dict(run=run, mode=mode, workload=workload, seconds=elapsed,
                           counters=delta, response_hash=digest, response=canonical)
                report["samples"].append(row)
                print(json.dumps({k: v for k, v in row.items() if k != "response"}), flush=True)
        report["summary"] = summarize(report["samples"])
        if not any(r["counters"]["drafted"] > 0 for r in report["samples"] if r["mode"] == "ngram-simple"):
            raise RuntimeError("No actual speculative proposals observed")
        report["completed"] = True
        print(json.dumps(report["summary"], indent=2), flush=True)
    except Exception as exc:
        report["error"] = str(exc)
        raise
    finally:
        try:
            if changed:
                call(base + "/unload", {"model_name": model})
                call(base + "/load", restore_body)
                _, restored = idle_model()
                if restored["recipe_options"] != original["recipe_options"] or restored["backend_health"] != "ready":
                    raise RuntimeError("Original recipe options not restored")
            report["restored"] = True
        except Exception as exc:
            report["restore_error"] = str(exc)
            raise
        finally:
            args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
