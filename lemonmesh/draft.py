"""Independent quantized draft experiment over the loopback verifier protocol."""
import json
from pathlib import Path
import threading
import time
import uuid
from urllib.request import Request, ProxyHandler, build_opener

from .gguf_metadata import tokenizer_signature
from .paths import default_runtime_dir
from .draft_policy import DraftBlockPolicy
from .native_worker import NativeWorker
from .verifier import SessionManager, make_verifier_server, prefix_hash


def generate_with_draft(draft, call, prompt, budget, block_size=4, sync_mode="incremental", block_policy="fixed"):
    """Keep resident draft KV aligned with the target's committed prefix."""
    if type(block_size) is not int or not 1 <= block_size <= 8:
        raise ValueError("Block size must be 1..8")
    if sync_mode not in ("incremental", "reset"):
        raise ValueError("Unknown draft synchronization mode")
    policy = DraftBlockPolicy(block_size, block_policy)
    state = call("/sessions", {"request_id": uuid.uuid4().hex, "prompt": prompt,
                               "max_output_tokens": budget})
    path = "/sessions/" + state["session_id"]
    committed = list(state["prompt_tokens"])
    emitted, blocks = [], []
    try:
        # Metadata equality is checked by the runner; this catches runtime/options mismatch.
        if draft.tokenize(prompt) != committed:
            raise ValueError("Draft/target prompt tokenization mismatch")
        while not state["terminal"]:
            started = time.perf_counter()
            before = draft.state()["decoded_tokens"] if hasattr(draft, "state") else None
            if not blocks or sync_mode == "reset":
                synced = draft.reset(committed)
            else:
                synced = draft.synchronize(committed)
            sync_tokens = synced["decoded_tokens"] - before if before is not None else None
            requested_size = policy.choose(state["remaining_tokens"])
            candidates = draft.generate(requested_size)
            draft_seconds = time.perf_counter() - started
            if not candidates:
                raise ValueError("Draft produced no candidate")
            body = {"request_id": uuid.uuid4().hex, "expected_version": state["version"],
                    "position": state["position"], "prefix_sha256": state["prefix_sha256"],
                    "model_sha256": state["model_sha256"],
                    "tokenizer_fingerprint": state["tokenizer_fingerprint"], "draft_tokens": candidates}
            started = time.perf_counter()
            reply = call(path + "/verify", body)
            verify_seconds = time.perf_counter() - started
            output = reply["emitted_tokens"]
            accepted = reply["accepted_draft_tokens"]
            if (reply["session_id"] != state["session_id"] or reply["request_id"] != body["request_id"]
                    or reply["version"] != state["version"] + 1
                    or not 1 <= len(output) <= min(len(candidates) + 1, state["remaining_tokens"])
                    or not 0 <= accepted <= min(len(candidates), len(output))
                    or output[:accepted] != candidates[:accepted]
                    or reply["position"] != len(committed) + len(output)
                    or reply["prefix_sha256"] != prefix_hash(committed + output)
                    or reply["remaining_tokens"] != state["remaining_tokens"] - len(output)):
                raise ValueError("Invalid verifier commit response")
            committed.extend(output)
            emitted.extend(output)
            decision = policy.observe(len(candidates), accepted, terminal=reply["terminal"])
            blocks.append({"draft_tokens": candidates, "emitted_tokens": output, "accepted": accepted,
                           "requested_block_size": requested_size, "next_block_size": policy.size,
                           "policy_decision": decision,
                           "sync_decoded_tokens": sync_tokens, "full_reset_tokens": len(committed) - len(output),
                           "draft_seconds": draft_seconds, "verify_http_seconds": verify_seconds})
            state = reply
        return {"tokens": emitted, "blocks": blocks,
                "proposed_tokens": sum(len(b["draft_tokens"]) for b in blocks),
                "accepted_tokens": sum(b["accepted"] for b in blocks)}
    finally:
        call(path, method="DELETE")


def add_arguments(parser):
    parser.add_argument("--target-model", required=True)
    parser.add_argument("--draft-model", required=True)
    parser.add_argument("--runtime", default=default_runtime_dir(),
                        help="llama.cpp CPU runtime folder (see lemonmesh/paths.py)")
    parser.add_argument("--worker", default="artifacts/native/verify-worker.exe")
    parser.add_argument("--prompt", action="append", help="Repeat for multiple raw completion prompts")
    parser.add_argument("--tokens", type=int, default=24)
    parser.add_argument("--block-size", type=int, default=4)
    parser.add_argument("--block-policy", choices=("fixed", "adaptive"), default="fixed",
                        help="Adaptive starts at --block-size and adjusts within 1..8; fixed remains the default")
    parser.add_argument("--output", required=True)
    parser.add_argument("--draft-sync", choices=("incremental", "reset"), default="incremental")
    parser.add_argument("--serial-models", action="store_true",
                        help="Keep one model resident at a time; correctness experiment, not a speed benchmark")


def run(args):
    if not 1 <= args.tokens <= 128 or not 1 <= args.block_size <= 8:
        raise ValueError("Tokens must be 1..128; block size 1..8")
    output = Path(args.output)
    if output.exists():
        raise ValueError("Output exists; choose a new report path")
    signature = tokenizer_signature(args.target_model)
    if signature != tokenizer_signature(args.draft_model):
        raise ValueError("Tokenizer metadata mismatch; token IDs cannot be shared")
    output.parent.mkdir(parents=True, exist_ok=True)
    target = draft = server = pool = None
    report = {"completed": False, "scope": "independent quantization, same parameter count, loopback only",
              "tokenizer_metadata_sha256": signature,
              "draft_sync": "reset after eviction" if args.serial_models else args.draft_sync,
              "serial_models": args.serial_models,
              "speed_benchmark": False,
              "block_policy": args.block_policy, "initial_block_size": args.block_size,
              "cases": []}
    try:
        if args.serial_models:
            from .model_pool import SerialModelPool
            pool = SerialModelPool(args.runtime, args.worker)
            target = pool.slot(args.target_model, str(output) + ".target.log")
            draft = pool.slot(args.draft_model, str(output) + ".draft.log")
        else:
            target = NativeWorker(args.runtime, args.target_model, args.worker, str(output) + ".target.log")
            draft = NativeWorker(args.runtime, args.draft_model, args.worker, str(output) + ".draft.log")
        if target.model_sha256 == draft.model_sha256:
            raise ValueError("Draft and target must have different weights")
        report.update(target_sha256=target.model_sha256, draft_sha256=draft.model_sha256,
                      engine_version=target.engine_version)
        manager = SessionManager(target)
        server = make_verifier_server(manager, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        opener = build_opener(ProxyHandler({}))

        def call(path, body=None, method=None):
            data = json.dumps(body).encode() if body is not None else None
            request = Request(f"http://127.0.0.1:{server.server_port}" + path, data=data, method=method,
                              headers={"Content-Type": "application/json"})
            with opener.open(request, timeout=120) as response:
                return json.load(response)

        for prompt in args.prompt or ["A computer handles a queue of requests by",
                                      "def fibonacci(n):\n    ", "Türkiye'nin başkenti"]:
            prompt_tokens = target.tokenize(prompt)
            if len(prompt_tokens) + args.tokens + 9 > 512:
                raise ValueError("Prompt/output budget exceeds context capacity")
            started = time.perf_counter()
            target.reset(prompt_tokens)
            reference = target.generate(args.tokens)
            baseline_seconds = time.perf_counter() - started
            target.clear()
            started = time.perf_counter()
            result = generate_with_draft(draft, call, prompt, args.tokens, args.block_size, args.draft_sync, args.block_policy)
            elapsed = time.perf_counter() - started
            case = dict(result, prompt=prompt, reference_tokens=reference, matches_reference=result["tokens"] == reference,
                        baseline_seconds=baseline_seconds, speculative_seconds=elapsed,
                        observed_ratio=baseline_seconds / elapsed)
            report["cases"].append(case)
            if not case["matches_reference"]:
                raise AssertionError("Speculative output differs from target greedy output")
            print(f"PASS: {len(result['tokens'])} tokens, accepted {result['accepted_tokens']}/{result['proposed_tokens']}, "
                  f"observed ratio {case['observed_ratio']:.3f}x", flush=True)
        report.update(completed=True, metrics=dict(manager.metrics))
        return 0
    finally:
        if server:
            server.shutdown()
            server.server_close()
        if draft:
            draft.close()
        if target:
            target.close()
        if pool:
            pool.close()
            report["model_loads"] = pool.loads
        output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
