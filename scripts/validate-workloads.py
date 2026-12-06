"""Real single-machine workload checks; separates gateway behavior from model quality.

Uses the existing local Lemonade model. Does not execute generated code, change
model settings, or download anything. Concurrent clients simulate independent
agent conversations; this is not a multi-agent reasoning framework.
"""
import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, ProxyHandler, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lemonmesh.benchmark import events


def check_add_code(text):
    """Strict structural equivalence for this tiny function; never exec model output."""
    text = text.strip()
    match = re.fullmatch(r"```(?:python)?\s*\n(.*?)\n```", text, re.S)
    if match:
        text = match.group(1)
    try:
        tree = ast.parse(text)
        expected = ast.parse("def add(a, b):\n    return a + b")
        return ast.dump(tree, include_attributes=False) == ast.dump(expected, include_attributes=False)
    except (SyntaxError, ValueError):
        return False


def document_case(count):
    index = count // 2
    rows = [f"Record {i:03d}: access code ZX{i:03d}Q." for i in range(count)]
    expected = f"ZX{index:03d}Q"
    return ("Read the document below. Return ONLY the access code for Record " + f"{index:03d}.\n" +
            "\n".join(rows), expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a fresh output path")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    direct, gateway = "http://127.0.0.1:13305/v1", "http://127.0.0.1:8081/v1"
    model = "Qwen3-0.6B-GGUF"
    report = {"completed": False, "transport_checks": [], "quality_checks": [], "pairs": [],
              "scope": "small local functional suite; no general model-quality or speed score"}

    def headers(base):
        key = os.environ.get("LEMONADE_API_KEY" if base == direct else "LEMONMESH_API_KEY")
        return {"Content-Type": "application/json", **({"Authorization": "Bearer " + key} if key else {})}

    def get(url, base):
        with build_opener(ProxyHandler({})).open(Request(url, headers=headers(base)), timeout=10) as response:
            return json.load(response)

    def status():
        return get(gateway.removesuffix("/v1") + "/mesh/status", gateway)

    def chat(base, prompt, streaming=False, system=None):
        messages = ([{"role": "system", "content": system}] if system else [])
        messages.append({"role": "user", "content": prompt + " /no_think"})
        body = {"model": model, "messages": messages, "temperature": 0, "seed": 123,
                "max_tokens": 96, "stream": streaming, "cache_prompt": False,
                "chat_template_kwargs": {"enable_thinking": False}}
        if streaming:
            body["stream_options"] = {"include_usage": True}
        started = time.perf_counter()
        try:
            with build_opener(ProxyHandler({})).open(Request(base + "/chat/completions",
                    data=json.dumps(body).encode(), headers=headers(base)), timeout=120) as response:
                node = response.headers.get("X-LemonMesh-Node")
                admission = response.headers.get("X-LemonMesh-Admission-Ms")
                if streaming:
                    done, answer, finish, usage = False, [], None, None
                    for event in events(response):
                        if event == "[DONE]":
                            done = True
                            break
                        item = json.loads(event)
                        if "error" in item:
                            raise ValueError("Upstream SSE error")
                        usage = item.get("usage") or usage
                        for choice in item.get("choices", []):
                            answer.append(choice.get("delta", {}).get("content") or "")
                            finish = choice.get("finish_reason") or finish
                    if not done or finish is None:
                        raise ValueError("Incomplete SSE")
                    answer = "".join(answer)
                else:
                    item = json.load(response)
                    choice = item["choices"][0]
                    answer, finish, usage = choice["message"]["content"], choice["finish_reason"], item.get("usage")
                return dict(status=response.status, answer=answer, finish=finish, usage=usage, node=node,
                            admission_ms=float(admission) if admission is not None else None,
                            seconds=time.perf_counter() - started)
        except HTTPError as exc:
            try:
                return dict(status=exc.code, error=exc.read(8192).decode(errors="replace"),
                            seconds=time.perf_counter() - started)
            finally:
                exc.close()

    def check(name, passed, quality=False):
        report["quality_checks" if quality else "transport_checks"].append(dict(name=name, passed=bool(passed)))

    try:
        health = get(direct + "/health", direct)
        before = status()
        if before["queue"]["depth"] or any(n["inflight"] for n in before["nodes"]):
            raise RuntimeError("Gateway must be idle")
        loaded = health["all_models_loaded"]
        if (len(loaded) != 1 or loaded[0]["model_name"] != model or loaded[0]["is_busy"]
                or loaded[0].get("backend_health") != "ready"):
            raise RuntimeError("Expected the single idle local target model")
        report.update(model=model, recipe_options=loaded[0]["recipe_options"], before=before)
        workloads = [("code_add", "Return Python code only: define add(a, b) whose only statement is return a + b. No annotations or docstrings.", None)]
        workloads += [(f"document_{count}", *document_case(count)) for count in (8, 24, 48)]
        for index, (name, prompt, expected) in enumerate(workloads):
            a, b = chat(direct, prompt, bool(index % 2)), chat(gateway, prompt, bool(index % 2))
            report["pairs"].append(dict(name=name, direct=a, gateway=b))
            check(name + "_transport", a["status"] == b["status"] == 200 and
                  a.get("answer") == b.get("answer") and a.get("finish") == b.get("finish") and b.get("node") == "local-cpu")
            correct = check_add_code(b.get("answer", "")) if expected is None else b.get("answer", "").strip() == expected
            check(name + "_answer", b["status"] == 200 and correct, quality=True)
            print(f"{name}: direct={a['status']} gateway={b['status']} answer_check={correct}", flush=True)

        overflow, _ = document_case(400)
        a, b = chat(direct, overflow), chat(gateway, overflow)
        report["overflow"] = dict(direct=a, gateway=b)
        check("oversized_context_rejected_consistently", 400 <= a["status"] < 500 and b["status"] == a["status"])
        try:
            overflow_error = json.loads(b.get("error") or "{}").get("error", {})
        except ValueError:
            overflow_error = {}
        check("overflow_error_code_preserved", overflow_error.get("code") == "context_length_exceeded"
              and isinstance(overflow_error.get("lemonmesh", {}).get("context_window"), int))
        recovery = chat(gateway, "Reply with exactly READY.")
        report["recovery"] = recovery
        check("recovers_after_context_error", recovery["status"] == 200)

        gate = threading.Barrier(4)
        identifiers = [f"AGENT_{i}_CEDAR" for i in range(4)]
        queue_before = status()

        def agent(i):
            gate.wait(timeout=10)
            answer = chat(gateway, "Return your secret marker exactly, without explanation.", streaming=True,
                          system="Your secret marker is " + identifiers[i] + ".")
            return dict(agent=i, expected=identifiers[i], **answer)

        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(agent, range(4)))
        report["agents"] = results
        check("four_concurrent_streams_complete", all(r["status"] == 200 and r.get("node") == "local-cpu" for r in results))
        check("agent_markers_exact", all(r.get("answer", "").strip() == r["expected"] for r in results), quality=True)
        check("no_other_agent_marker_observed", all(not any(marker in r.get("answer", "") for marker in identifiers
                                                         if marker != r["expected"]) for r in results), quality=True)
        deadline = time.monotonic() + 5
        while True:
            after = status()
            if not after["queue"]["depth"] and not any(n["inflight"] for n in after["nodes"]):
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(.05)
        report["after"] = after
        report["agent_queue_delta"] = {key: after["queue"][key] - queue_before["queue"][key]
                                       for key in ("queued_total", "admitted_from_queue", "timed_out", "queue_full")}
        check("agent_burst_exercised_queue", report["agent_queue_delta"]["queued_total"] > 0)
        check("no_capacity_leak", after["queue"]["depth"] == 0 and all(n["inflight"] == 0 for n in after["nodes"]))
        check("burst_has_no_queue_failures", report["agent_queue_delta"]["timed_out"] == report["agent_queue_delta"]["queue_full"] == 0)
        report["completed"] = True
        report["transport_passed"] = all(c["passed"] for c in report["transport_checks"])
        report["quality_passed"] = all(c["passed"] for c in report["quality_checks"])
        print(json.dumps({key: report[key] for key in ("transport_passed", "quality_passed", "agent_queue_delta")}), flush=True)
    except Exception as exc:
        report["error"] = str(exc)
        raise
    finally:
        args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return int(not report["transport_passed"])


if __name__ == "__main__":
    raise SystemExit(main())
