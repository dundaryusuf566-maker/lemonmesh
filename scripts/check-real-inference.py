"""Explicit opt-in real inference check. Run from the project root.

By default starts a temporary gateway; --gateway-url checks an existing gateway.
Requires a running Lemonade with the configured model already downloaded/loaded.
"""
import json
import argparse
import os
from pathlib import Path
import sys
import threading
import time
from urllib.request import Request, build_opener, ProxyHandler

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lemonmesh.gateway import load_nodes, make_server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", nargs="?", default="config.local.toml")
    parser.add_argument("--gateway-url", help="Check an existing gateway instead of starting a temporary one")
    args = parser.parse_args()
    nodes = load_nodes(args.config)
    server = thread = None
    if args.gateway_url:
        base_url = args.gateway_url.rstrip("/")
    else:
        server = make_server(nodes, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{server.server_port}/v1"
    opener = build_opener(ProxyHandler({}))
    try:
        for streaming in (False, True):
            payload = {"model": nodes[0].models[0], "messages": [
                {"role": "user", "content": "Say hello in one short sentence. /no_think"}],
                "max_tokens": 64, "temperature": 0, "stream": streaming,
                "chat_template_kwargs": {"enable_thinking": False}}
            headers = {"Content-Type": "application/json"}
            if os.environ.get("LEMONMESH_API_KEY"):
                headers["Authorization"] = "Bearer " + os.environ["LEMONMESH_API_KEY"]
            request = Request(base_url + "/chat/completions",
                              data=json.dumps(payload).encode(), headers=headers)
            start = time.perf_counter()
            with opener.open(request, timeout=180) as response:
                body = response.read().decode()
                assert response.headers.get("X-LemonMesh-Node") == nodes[0].name
            if streaming:
                assert "data: [DONE]" in body, "Incomplete SSE stream"
                chunks = [json.loads(line[6:]) for line in body.splitlines()
                          if line.startswith("data: ") and line != "data: [DONE]"]
                answer = "".join(c["choices"][0].get("delta", {}).get("content") or ""
                                 for c in chunks if c.get("choices"))
            else:
                result = json.loads(body)
                answer = result["choices"][0]["message"]["content"]
            assert answer.strip(), "Empty model response"
            assert "SYNTHETIC DEMO" not in answer
            print(json.dumps({"stream": streaming, "node": nodes[0].name,
                              "elapsed_seconds": round(time.perf_counter() - start, 3),
                              "answer": answer}, ensure_ascii=True), flush=True)
        print("REAL INFERENCE CHECK: PASS (single-machine functional check, not a benchmark)")
    finally:
        if server:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    main()
