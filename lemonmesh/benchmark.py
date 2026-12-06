"""Sequential paired streaming measurements; no distributed speedup claims."""
import hashlib
import json
import os
from pathlib import Path
import statistics
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, ProxyHandler, build_opener

from .hardware import snapshot


def events(response):
    """Decode SSE event boundaries, including multi-line data and comments."""
    data = []
    for raw in response:
        line = raw.decode("utf-8").rstrip("\r\n")
        if not line:
            if data:
                yield "\n".join(data)
                data = []
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
    # EOF without an event boundary is not a completed SSE event.


def measure(base_url, payload, key=None):
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    if key:
        headers["Authorization"] = "Bearer " + key
    request = Request(base_url.rstrip("/") + "/chat/completions",
                      data=json.dumps(payload).encode(), headers=headers)
    opener = build_opener(ProxyHandler({}))
    start = time.perf_counter()
    first = None
    content = []
    usage = None
    done = False
    finish_reason = None
    with opener.open(request, timeout=120) as response:
        if "text/event-stream" not in response.headers.get("Content-Type", ""):
            raise ValueError("Expected an SSE response")
        node = response.headers.get("X-LemonMesh-Node")
        for event in events(response):
            if event == "[DONE]":
                done = True
                break
            chunk = json.loads(event)
            if "error" in chunk:
                raise ValueError("Upstream stream reported an error")
            if chunk.get("usage"):
                usage = chunk["usage"]
            for choice in chunk.get("choices", []):
                delta = choice.get("delta") or {}
                text = delta.get("content") or ""
                reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
                if first is None and (text or reasoning):
                    first = time.perf_counter() - start
                content.append(text)
                if choice.get("finish_reason") is not None:
                    finish_reason = choice["finish_reason"]
        elapsed = time.perf_counter() - start
    if not done or first is None or finish_reason is None:
        raise ValueError("Incomplete stream, missing finish reason or no generated text")
    tokens = (usage or {}).get("completion_tokens")
    if not isinstance(tokens, int) or isinstance(tokens, bool) or tokens <= 0:
        tokens = None
    return {"ok": True, "first_text_seconds": first, "total_seconds": elapsed,
            "completion_tokens": tokens,
            "effective_tokens_per_second": tokens / elapsed if tokens else None,
            "usage": usage, "finish_reason": finish_reason, "node": node,
            "answer_sha256": hashlib.sha256("".join(content).encode()).hexdigest()}


def summarize(samples):
    result = {}
    for route in ("direct", "gateway"):
        rows = [s for s in samples if s["route"] == route]
        successful = [s for s in rows if s["ok"]]
        summary = {"requests": len(rows), "successes": len(successful),
                   "failures": len(rows) - len(successful)}
        for metric in ("first_text_seconds", "total_seconds", "effective_tokens_per_second"):
            values = [s[metric] for s in successful if s.get(metric) is not None]
            summary[metric + "_median"] = statistics.median(values) if values else None
        result[route] = summary
    pairs = {}
    for sample in samples:
        if sample["ok"]:
            pairs.setdefault(sample["pair"], {})[sample["route"]] = sample
    deltas = [pair["gateway"]["total_seconds"] - pair["direct"]["total_seconds"]
              for pair in pairs.values() if len(pair) == 2]
    result["paired_total_delta_seconds_median"] = statistics.median(deltas) if deltas else None
    result["paired_identical_answers"] = sum(
        p["direct"]["answer_sha256"] == p["gateway"]["answer_sha256"]
        for p in pairs.values() if len(p) == 2)
    return result


def add_arguments(parser):
    parser.add_argument("--model", required=True)
    parser.add_argument("--direct-url", default="http://127.0.0.1:13305/v1")
    parser.add_argument("--gateway-url", default="http://127.0.0.1:8081/v1")
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--max-tokens", type=int, default=96)
    parser.add_argument("--output", default="artifacts/benchmark.json")


def run(args):
    if not 1 <= args.rounds <= 100 or not 1 <= args.max_tokens <= 2048:
        raise ValueError("rounds must be 1..100 and max-tokens must be 1..2048")
    output = Path(args.output)
    # Fail before inference if the result cannot be stored.
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise ValueError("Output already exists; choose a new --output path")
    routes = {"direct": (args.direct_url, os.environ.get("LEMONADE_API_KEY")),
              "gateway": (args.gateway_url, os.environ.get("LEMONMESH_API_KEY"))}
    report = {"schema_version": 1, "started_utc": datetime.now(timezone.utc).isoformat(),
              "model": args.model, "max_tokens": args.max_tokens,
              "hardware_before": snapshot(), "warmups": [], "samples": [],
              "method": {"concurrency": 1, "warmups_per_route": 1,
                         "order": "alternating direct/gateway and gateway/direct",
                         "cache": "not cleared; paired requests share the same prompt",
                         "first_text": "first nonempty content or reasoning SSE delta, not role/header",
                         "throughput": "server-reported completion tokens / full client elapsed time",
                         "limitations": "Single host; small sample; cache and thermal effects remain. "
                         "Paired time delta is not isolated gateway overhead. No cold-start measurement."}}

    def request(route, pair):
        payload = {"model": args.model, "stream": True,
                   "stream_options": {"include_usage": True},
                   "messages": [{"role": "user", "content":
                       f"Trial {pair}. Explain why measuring latency is useful in five short sentences. /no_think"}],
                   "max_tokens": args.max_tokens, "temperature": 0,
                   "chat_template_kwargs": {"enable_thinking": False}}
        try:
            row = measure(routes[route][0], payload, key=routes[route][1])
        except HTTPError as exc:
            row = {"ok": False, "error": f"HTTP {exc.code}"}
            exc.close()
        except (OSError, URLError, ValueError) as exc:
            row = {"ok": False, "error": type(exc).__name__}
        return {"route": route, "pair": pair, **row}

    try:
        for route in routes:
            row = request(route, -1)
            report["warmups"].append(row)
            if not row["ok"]:
                raise ValueError(f"Warmup failed for {route}: {row['error']}")
        for pair in range(args.rounds):
            for route in (("direct", "gateway") if pair % 2 == 0 else ("gateway", "direct")):
                row = request(route, pair)
                report["samples"].append(row)
                print(json.dumps(row), flush=True)
    finally:
        report["hardware_after"] = snapshot()
        report["summary"] = summarize(report["samples"])
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))
    print(f"Report: {output.resolve()}")
    return int(any(not s["ok"] for s in report["samples"]))
