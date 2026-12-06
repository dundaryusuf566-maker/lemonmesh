"""Real two-node mesh check: CPU-only vs CPU+GPU routing, then failover and recovery.

Needs two running Lemonade servers with the same model loaded (scripts/start-local-stack.ps1
and scripts/start-gpu-node.ps1). Starts its own temporary gateways on free loopback ports, so
a gateway already running on 8081 is not used or changed. The GPU node's model is unloaded
once for the failover phase and always reloaded with its original options in `finally`.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import statistics
import sys
import threading
import time
from urllib.request import Request, ProxyHandler, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lemonmesh.benchmark import measure
from lemonmesh.configure import probe
from lemonmesh.gateway import Node, make_server
from lemonmesh.hardware import snapshot

TOPICS = ["tides", "volcanoes", "bread", "compilers", "bees", "glass", "rivers", "chess", "lightning",
          "maps", "coffee", "satellites", "paper", "bridges", "salt", "owls"]
opener = build_opener(ProxyHandler({}))


def call(url, body=None, timeout=300):
    request = Request(url, data=json.dumps(body).encode() if body is not None else None,
                      headers={"Content-Type": "application/json"})
    with opener.open(request, timeout=timeout) as response:
        return json.load(response)


def entry(base, model):
    return next(e for e in call(base + "/health")["all_models_loaded"] if e["model_name"] == model)


class Gateway:
    def __init__(self, nodes):
        self.server = make_server(nodes, port=0, queue_capacity=64, queue_timeout=300)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"

    def status(self):
        return call(self.url.removesuffix("/v1") + "/mesh/status")

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def payload(model, index, max_tokens):
    return {"model": model, "stream": True, "temperature": 0, "max_tokens": max_tokens,
            "stream_options": {"include_usage": True}, "chat_template_kwargs": {"enable_thinking": False},
            "messages": [{"role": "user", "content": f"In about 80 words, explain how {TOPICS[index % len(TOPICS)]} work. /no_think"}]}


def burst(gateway, model, count, max_tokens):
    def one(i):
        try:
            return {"index": i, **measure(gateway.url, payload(model, i, max_tokens))}
        except Exception as exc:  # recorded, never hidden
            detail = None
            if hasattr(exc, "read"):
                try:
                    detail = json.loads(exc.read(4096)).get("error")
                except (ValueError, OSError, AttributeError):
                    pass
            return {"index": i, "ok": False, "error": f"{exc.__class__.__name__}: {exc}", "detail": detail}
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=count) as pool:
        rows = list(pool.map(one, range(count)))
    wall = time.perf_counter() - started
    ok = [r for r in rows if r["ok"]]
    tokens = sum(r["completion_tokens"] or 0 for r in ok)
    median = lambda values: statistics.median(values) if values else None
    shares = {}
    for r in ok:
        shares[r["node"]] = shares.get(r["node"], 0) + 1
    return {"requests": count, "successes": len(ok), "wall_seconds": wall,
            "completion_tokens": tokens, "aggregate_tokens_per_second": tokens / wall if wall else None,
            "median_first_text_seconds": median([r["first_text_seconds"] for r in ok]),
            "median_total_seconds": median([r["total_seconds"] for r in ok]),
            "per_node": shares, "rows": rows}


def node_for(server, name, standby=False):
    slots = min([f["parallel"] for f in server["loaded"].values() if f["parallel"]] or [1])
    return Node(name, server["base_url"], server["models"], max_inflight=slots, health_mode="lemonade", standby=standby)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cpu-url", default="http://127.0.0.1:13305/v1")
    parser.add_argument("--gpu-url", default="http://127.0.0.1:13306/v1")
    parser.add_argument("--model", default="Qwen3-0.6B-GGUF")
    parser.add_argument("--requests", type=int, default=12)
    parser.add_argument("--max-tokens", type=int, default=96)
    parser.add_argument("--names", default="local-cpu,local-gpu",
                        help="Labels for the --cpu-url and --gpu-url nodes (e.g. radeon-igpu,rtx)")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    slow_name, fast_name = [n.strip() for n in args.names.split(",")]
    output = Path(args.output)
    if output.exists():
        parser.error("Output exists; choose a new path")
    if not 2 <= args.requests <= 32:
        parser.error("--requests must be 2..32")
    cpu, gpu = probe(args.cpu_url), probe(args.gpu_url)
    for server in (cpu, gpu):
        if args.model not in server["loaded"]:
            raise SystemExit(f"{args.model} is not loaded and ready on {server['base_url']}")
    report = {"started_utc": datetime.now(timezone.utc).isoformat(), "model": args.model,
              "scope": "one PC, two Lemonade processes (CPU and Vulkan GPU); small sample, not a general benchmark",
              "nodes": {slow_name: cpu, fast_name: gpu}, "hardware_before": snapshot(),
              "settings": vars(args), "bursts": [], "checks": []}
    original_gpu = entry(args.gpu_url, args.model)
    restore = {"model_name": args.model, **original_gpu["recipe_options"]}
    report["gpu_recipe_options"] = original_gpu["recipe_options"]
    configs = {"cpu_only": [node_for(cpu, slow_name)], "gpu_only": [node_for(gpu, fast_name)],
               "mesh": [node_for(cpu, slow_name), node_for(gpu, fast_name)],
               # Recommended on one PC: CPU and GPU inference contend, so the CPU only covers failures.
               "mesh_standby": [node_for(cpu, slow_name, standby=True), node_for(gpu, fast_name)]}

    def check(name, passed, detail=None):
        report["checks"].append({"name": name, "passed": bool(passed), "detail": detail})
        print(("PASS " if passed else "FAIL ") + name + (f"  ({detail})" if detail else ""), flush=True)

    gateways = {}
    try:
        for name, nodes in configs.items():
            gateways[name] = Gateway(nodes)
        for name in configs:  # warm-up, excluded
            burst(gateways[name], args.model, 2, 16)
        sequence = ("cpu_only", "gpu_only", "mesh", "mesh_standby", "mesh_standby", "mesh", "gpu_only", "cpu_only")
        for order, name in enumerate(sequence):  # ABCDDCBA
            result = burst(gateways[name], args.model, args.requests, args.max_tokens)
            report["bursts"].append({"config": name, "order": order, **result})
            print(f"{name:9s} wall={result['wall_seconds']:.2f}s tok/s={result['aggregate_tokens_per_second']:.1f} "
                  f"ok={result['successes']}/{args.requests} per_node={result['per_node']}", flush=True)
        summary = {}
        med = lambda values: statistics.median([v for v in values if v is not None] or [float("nan")])
        for name in configs:
            rows = [b for b in report["bursts"] if b["config"] == name]
            summary[name] = {"wall_seconds_median": med(b["wall_seconds"] for b in rows),
                             "aggregate_tokens_per_second_median": med(b["aggregate_tokens_per_second"] for b in rows),
                             "median_first_text_seconds": med(b["median_first_text_seconds"] for b in rows),
                             "successes": sum(b["successes"] for b in rows), "requests": sum(b["requests"] for b in rows)}
        summary["mesh_vs_cpu_wall_ratio"] = summary["mesh"]["wall_seconds_median"] / summary["cpu_only"]["wall_seconds_median"]
        summary["mesh_vs_gpu_wall_ratio"] = summary["mesh"]["wall_seconds_median"] / summary["gpu_only"]["wall_seconds_median"]
        summary["mesh_standby_vs_gpu_wall_ratio"] = (summary["mesh_standby"]["wall_seconds_median"]
                                                     / summary["gpu_only"]["wall_seconds_median"])
        report["summary"] = summary
        check("all_requests_succeeded", all(s["successes"] == s["requests"] for k, s in summary.items() if isinstance(s, dict)))
        mesh_nodes = {n for b in report["bursts"] if b["config"] == "mesh" for n in b["per_node"]}
        check("mesh_used_both_nodes", mesh_nodes == {slow_name, fast_name}, sorted(mesh_nodes))

        # Context-aware routing with the real tokenizer. Document sizes are calibrated against the
        # per-request windows the gateway learned (llama.cpp splits ctx_size across --parallel slots):
        # one document fits only the larger window, another fits none and must never reach a node.
        mesh = gateways["mesh_standby"]
        sentence = "The harbour master logged each ship, its cargo and the hour it docked. "
        mesh.status()
        windows = {n["name"]: n["context_windows"].get(args.model) for n in mesh.status()["nodes"]}
        per_sentence = len(call(args.gpu_url + "/tokenize", {"content": sentence * 20})["tokens"]) / 20
        small, large = sorted(windows.values())
        fits_large = int((small + large - 64) / 2 / per_sentence)  # between the two windows
        fits_none = int(large * 1.6 / per_sentence)
        report["context_windows"] = windows
        def doc_request(gateway, repeats):
            body = {"model": args.model, "max_tokens": 48, "temperature": 0,
                    "chat_template_kwargs": {"enable_thinking": False},
                    "messages": [{"role": "user", "content": sentence * repeats + "\nSummarise the log in one sentence. /no_think"}]}
            request = Request(gateway.url + "/chat/completions", data=json.dumps(body).encode(),
                              headers={"Content-Type": "application/json"})
            try:
                with opener.open(request, timeout=300) as response:
                    response.read()
                    return {"status": response.status, "node": response.headers.get("X-LemonMesh-Node"),
                            "context_check": response.headers.get("X-LemonMesh-Context-Check")}
            except Exception as exc:
                error = json.loads(exc.read(8192)).get("error", {}) if hasattr(exc, "read") else {}
                return {"status": getattr(exc, "code", None), "code": error.get("code"), "meta": error.get("lemonmesh")}
        before = {n["name"]: n["dispatched"] for n in mesh.status()["nodes"]}
        with ThreadPoolExecutor(max_workers=4) as pool:
            long_docs = list(pool.map(lambda _: doc_request(mesh, fits_large), range(4)))
        cpu_alone = doc_request(gateways["cpu_only"], fits_large)
        too_long = doc_request(mesh, fits_none)
        after = {n["name"]: n["dispatched"] for n in mesh.status()["nodes"]}
        report["context_routing"] = {"windows": windows, "tokens_per_sentence": per_sentence,
                                     "long_doc_sentences": fits_large, "too_long_sentences": fits_none,
                                     "long_docs_via_mesh": long_docs, "long_doc_cpu_only": cpu_alone,
                                     "too_long_via_mesh": too_long, "dispatched_delta": {k: after[k] - before[k] for k in after}}
        large_node = max(windows, key=windows.get)
        check("long_documents_routed_to_large_window", all(r["status"] == 200 and r["node"] == large_node
              and (r["context_check"] or "").startswith("tokenizer") for r in long_docs),
              [r.get("context_check") for r in long_docs][:1])
        standby_nodes = {n for b in report["bursts"] if b["config"] == "mesh_standby" for n in b["per_node"]}
        check("standby_idle_while_gpu_serves", standby_nodes == {fast_name}, sorted(standby_nodes))
        check("cpu_only_cannot_take_long_document", cpu_alone["status"] == 400 and cpu_alone["code"] == "context_length_exceeded")
        check("too_long_refused_before_any_node", too_long["status"] == 400 and (too_long["meta"] or {}).get("preflight") is True
              and sum(report["context_routing"]["dispatched_delta"].values()) == len(long_docs), too_long.get("meta", {}).get("prompt_tokens"))

        # Failover: take the GPU node's model away, then bring it back with the same options.
        call(args.gpu_url + "/unload", {"model_name": args.model})
        unloaded_at = time.perf_counter()
        while time.perf_counter() - unloaded_at < 15:
            gpu_status = next(n for n in mesh.status()["nodes"] if n["name"] == fast_name)
            if not gpu_status["ready_models"]:
                break
            time.sleep(0.1)
        report["failover_detect_seconds"] = time.perf_counter() - unloaded_at
        degraded = burst(mesh, args.model, max(2, args.requests // 2), args.max_tokens)
        report["failover_burst"] = degraded
        check("failover_detected", not gpu_status["ready_models"], f"{report['failover_detect_seconds']:.2f}s")
        check("failover_served_everything_on_cpu", degraded["successes"] == degraded["requests"]
              and set(degraded["per_node"]) == {slow_name}, degraded["per_node"])
        call(args.gpu_url + "/load", restore)
        reloaded_at = time.perf_counter()
        recovered = burst(mesh, args.model, args.requests, args.max_tokens)
        report["recovery_seconds_to_reload"] = time.perf_counter() - reloaded_at
        report["recovery_burst"] = recovered
        check("recovered_uses_gpu_again", recovered["successes"] == recovered["requests"]
              and recovered["per_node"].get(fast_name, 0) > 0, recovered["per_node"])
        final = mesh.status()
        check("no_capacity_leak", final["queue"]["depth"] == 0 and all(n["inflight"] == 0 for n in final["nodes"]))
        report["final_status"] = final
        report["passed"] = all(c["passed"] for c in report["checks"])
        print(json.dumps({"passed": report["passed"], "summary": summary}, indent=2), flush=True)
    except Exception as exc:
        report["error"] = f"{exc.__class__.__name__}: {exc}"
        raise
    finally:
        try:  # always leave the GPU node as we found it
            if not any(e["model_name"] == args.model and e.get("backend_health") == "ready"
                       for e in call(args.gpu_url + "/health")["all_models_loaded"]):
                call(args.gpu_url + "/load", restore)
            report["gpu_restored"] = entry(args.gpu_url, args.model)["recipe_options"] == original_gpu["recipe_options"]
        except Exception as exc:
            report["gpu_restored"] = False
            report["restore_error"] = str(exc)
        for gateway in gateways.values():
            gateway.close()
        report["hardware_after"] = snapshot()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0 if report.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
