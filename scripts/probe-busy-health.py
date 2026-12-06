"""Record what Lemonade's /health reports while the model is generating (read-only diagnostic)."""
import argparse
import json
from pathlib import Path
import threading
import time
from urllib.request import Request, ProxyHandler, build_opener

opener = build_opener(ProxyHandler({}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:13305/v1")
    parser.add_argument("--model", default="Qwen3-0.6B-GGUF")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    samples, stop = [], threading.Event()

    def generate():
        body = {"model": args.model, "stream": True, "max_tokens": 400, "temperature": 0,
                "chat_template_kwargs": {"enable_thinking": False},
                "messages": [{"role": "user", "content": "Write a long story about a lighthouse. /no_think"}]}
        request = Request(args.url + "/chat/completions", data=json.dumps(body).encode(),
                          headers={"Content-Type": "application/json"})
        with opener.open(request, timeout=120) as response:
            for _ in response:
                pass
        stop.set()

    worker = threading.Thread(target=generate, daemon=True)
    started = time.perf_counter()
    worker.start()
    while not stop.is_set() and time.perf_counter() - started < 30:
        t0 = time.perf_counter()
        try:
            with opener.open(args.url + "/health", timeout=5) as response:
                health = json.load(response)
            entries = [{k: e.get(k) for k in ("model_name", "loaded", "backend_alive", "backend_health",
                                              "status", "is_busy", "is_streaming")}
                       for e in health.get("all_models_loaded", [])]
            samples.append({"t": round(t0 - started, 2), "ms": round((time.perf_counter() - t0) * 1000, 1),
                            "status": health.get("status"), "models": entries})
        except Exception as exc:
            samples.append({"t": round(t0 - started, 2), "error": f"{exc.__class__.__name__}: {exc}"})
        time.sleep(0.25)
    Path(args.output).write_text(json.dumps(samples, indent=1), encoding="utf-8")
    states = {(m.get("backend_health"), m.get("status"), m.get("is_busy")) for s in samples for m in s.get("models", [])}
    print("observed (backend_health, status, is_busy):", sorted(states, key=str))
    print("max /health latency ms:", max((s.get("ms", 0) for s in samples), default=None))


if __name__ == "__main__":
    main()
