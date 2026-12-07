"""Short, readable demo steps for a screen recording. Talks to a running LemonMesh gateway.

  python scripts/showcase.py load        # 12 concurrent chats: watch the slots and the queue on /mesh
  python scripts/showcase.py long        # a long document routed to the big window; a too-long one refused
  python scripts/showcase.py failover    # unload the fast node's model, keep serving, then reload it

Every step uses only public APIs: the gateway's OpenAI endpoint and /mesh/status, and for `failover`
Lemonade's own /unload and /load on the node you name (its original options are restored afterwards).
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, ProxyHandler, build_opener

opener = build_opener(ProxyHandler({}))
TOPICS = ["tides", "volcanoes", "bread", "compilers", "bees", "glass", "rivers", "chess", "lightning",
          "maps", "coffee", "satellites"]
SENTENCE = "The harbour master logged each ship, its cargo and the hour it docked. "


def call(url, body=None, timeout=300, gateway=False):
    headers = {"Content-Type": "application/json"}
    if gateway and os.environ.get("LEMONMESH_API_KEY"):
        headers["Authorization"] = "Bearer " + os.environ["LEMONMESH_API_KEY"]
    request = Request(url, data=json.dumps(body).encode() if body is not None else None, headers=headers)
    with opener.open(request, timeout=timeout) as response:
        return response.status, dict(response.headers), json.load(response)


def chat(args, content, max_tokens=96):
    body = {"model": args.model, "max_tokens": max_tokens, "temperature": 0,
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [{"role": "user", "content": content + " /no_think"}]}
    started = time.perf_counter()
    try:
        status, headers, data = call(args.gateway + "/v1/chat/completions", body, gateway=True)
        tokens = (data.get("usage") or {}).get("completion_tokens")
        return {"ok": True, "node": headers.get("X-LemonMesh-Node"), "seconds": time.perf_counter() - started,
                "tokens": tokens, "check": headers.get("X-LemonMesh-Context-Check")}
    except HTTPError as exc:
        error = json.load(exc).get("error", {})
        exc.close()
        return {"ok": False, "status": exc.code, "code": error.get("code"), "message": error.get("message"),
                "meta": error.get("lemonmesh") or {}, "seconds": time.perf_counter() - started}


def status(args):
    return call(args.gateway + "/mesh/status", gateway=True)[2]


def burst(args, count, label):
    print(f"\n{label}: sending {count} requests at once through {args.gateway} ...", flush=True)
    started = time.perf_counter()

    def one(i):
        result = chat(args, f"In about 60 words, explain how {TOPICS[i % len(TOPICS)]} work.")
        mark = "OK  " if result["ok"] else "FAIL"
        where = result.get("node") or f"HTTP {result.get('status')}"
        print(f"  {mark} #{i + 1:02d}  {where:<14} {result['seconds']:5.2f} s", flush=True)
        return result
    with ThreadPoolExecutor(max_workers=count) as pool:
        results = list(pool.map(one, range(count)))
    nodes = {}
    for r in results:
        if r["ok"]:
            nodes[r["node"]] = nodes.get(r["node"], 0) + 1
    print(f"  -> {sum(r['ok'] for r in results)}/{count} answered in {time.perf_counter() - started:.2f} s, "
          f"by node: {nodes}", flush=True)
    return results


def step_load(args):
    burst(args, args.requests, "Load")


def step_long(args):
    nodes = status(args)["nodes"]
    windows = {n["name"]: n["context_windows"].get(args.model) for n in nodes if n["context_windows"].get(args.model)}
    if len(windows) < 1:
        sys.exit("No context windows known yet: send one request first, or check that nodes are ready.")
    per_sentence = len(call(args.tokenize_url + "/tokenize", {"content": SENTENCE * 20})[2]["tokens"]) / 20
    small, large = min(windows.values()), max(windows.values())
    fits_large = int(((small + large) / 2 - 64) / per_sentence)
    too_long = int(large * 1.6 / per_sentence)
    print(f"\nContext windows per request: {windows}")
    for repeats, label in ((fits_large, "Long document"), (too_long, "Too-long document")):
        print(f"\n{label}: about {int(repeats * per_sentence)} tokens ...", flush=True)
        r = chat(args, SENTENCE * repeats + "\nSummarise the log in one sentence.", max_tokens=48)
        if r["ok"]:
            print(f"  OK   routed to {r['node']}  ({r['check']})  {r['seconds']:.2f} s")
        else:
            meta = r["meta"]
            where = "before any node was contacted" if meta.get("preflight") else f"by {meta.get('node')}"
            print(f"  REFUSED {r['status']} {r['code']} {where}")
            print(f"  {r['message']}")


def wait_for(args, node_name, ready, seconds=60):
    deadline = time.time() + seconds
    while time.time() < deadline:
        node = next((n for n in status(args)["nodes"] if n["name"] == node_name), None)
        if node is None:
            sys.exit(f"Gateway has no node named {node_name!r}; use --node-name.")
        if bool(node["ready_models"]) == ready:
            return True
        time.sleep(0.25)
    return False


def step_failover(args):
    health = call(args.node_url + "/health")[2]
    entry = next((e for e in health.get("all_models_loaded", []) if e.get("model_name") == args.model), None)
    if entry is None:
        sys.exit(f"{args.model} is not loaded on {args.node_url}")
    restore = {"model_name": args.model, **entry["recipe_options"]}
    print(f"\nFailover: unloading {args.model} from node '{args.node_name}' ({args.node_url}) ...", flush=True)
    started = time.perf_counter()
    try:
        call(args.node_url + "/unload", {"model_name": args.model})
        noticed = wait_for(args, args.node_name, ready=False, seconds=15)
        print(f"  gateway noticed in {time.perf_counter() - started:.2f} s" if noticed else "  gateway did not notice in 15 s")
        burst(args, max(2, args.requests // 2), "While the fast node is down")
    finally:
        print(f"\nReloading {args.model} on '{args.node_name}' with its original options ...", flush=True)
        call(args.node_url + "/load", restore)
        wait_for(args, args.node_name, ready=True, seconds=120)
    burst(args, max(2, args.requests // 2), "After recovery")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=["load", "long", "failover"])
    parser.add_argument("--gateway", default="http://127.0.0.1:8081")
    parser.add_argument("--model", default="Qwen3-0.6B-GGUF")
    parser.add_argument("--requests", type=int, default=12)
    parser.add_argument("--node-name", default="rtx", help="failover: gateway name of the node to take down")
    parser.add_argument("--node-url", default="http://127.0.0.1:13306/v1", help="failover: that node's Lemonade URL")
    parser.add_argument("--tokenize-url", default="http://127.0.0.1:13306/v1", help="long: a Lemonade URL for /tokenize")
    args = parser.parse_args()
    args.gateway = args.gateway.rstrip("/")
    {"load": step_load, "long": step_long, "failover": step_failover}[args.step](args)


if __name__ == "__main__":
    main()
