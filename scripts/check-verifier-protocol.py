"""Real-model loopback protocol check, using oracle candidates for correctness."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import threading
from urllib.error import HTTPError
from urllib.request import Request, ProxyHandler, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lemonmesh.paths import default_runtime_dir
from lemonmesh.native_worker import NativeWorker
from lemonmesh.verifier import SessionManager, make_verifier_server


def proposal(state, rid, tokens):
    return {"request_id": rid, "expected_version": state["version"], "position": state["position"],
            "prefix_sha256": state["prefix_sha256"], "model_sha256": state["model_sha256"],
            "tokenizer_fingerprint": state["tokenizer_fingerprint"], "draft_tokens": tokens}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", default=default_runtime_dir())
    parser.add_argument("--model", required=True)
    parser.add_argument("--worker", default="artifacts/native/verify-worker.exe")
    parser.add_argument("--output", default="artifacts/verifier-protocol.json")
    args = parser.parse_args()
    output = Path(args.output)
    if output.exists():
        parser.error("Output exists; use a new path")
    output.parent.mkdir(parents=True, exist_ok=True)
    backend = NativeWorker(args.runtime, args.model, args.worker, str(output) + ".native.log")
    server = None
    checks = []
    report = {"completed": False, "checks": checks, "engine_version": backend.engine_version,
              "model_sha256": backend.model_sha256,
              "scope": "real greedy worker over loopback; oracle candidates; no independent draft or speed claim"}

    def check(condition, name):
        if not condition:
            raise AssertionError(name)
        checks.append(name)

    try:
        prompt = "A computer handles a queue of requests by"
        prompt_tokens = backend.tokenize(prompt)
        backend.reset(prompt_tokens)
        reference = backend.generate(24)
        check(len(reference) >= 16, "reference_fixture_has_enough_tokens")
        backend.clear()
        manager = SessionManager(backend)
        server = make_verifier_server(manager, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"

        def call(path, body=None, method=None, expected=200, discard=False):
            request = Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                              headers={"Content-Type": "application/json"})
            try:
                with build_opener(ProxyHandler({})).open(request, timeout=60) as response:
                    assert response.status == expected
                    return None if discard else json.load(response)
            except HTTPError as error:
                try:
                    assert error.code == expected, (error.code, expected)
                    return json.load(error)
                finally:
                    error.close()

        open_body = {"request_id": "open-probe", "prompt": prompt, "max_output_tokens": 16}
        state = call("/sessions", open_body, expected=201)
        check(call("/sessions", open_body, expected=201) == state, "session_creation_retry_is_identical")
        sid = state["session_id"]
        path = f"/sessions/{sid}/verify"
        wrong = reference[:4]
        wrong[2] = (wrong[2] + 1) % backend.vocab_size
        body1 = proposal(state, "block-1", wrong)
        # Commit has completed when headers arrive, but the client discards the body.
        call(path, body1, discard=True)
        native_before_retry = backend.state()
        result1 = call(path, body1)
        check(backend.state() == native_before_retry, "lost_response_retry_does_not_redecode_or_advance_kv")
        check(result1["accepted_draft_tokens"] == 2 and result1["emitted_tokens"] == reference[:3],
              "partial_acceptance_and_correction_match_reference")
        for field, value in (("expected_version", 999), ("position", 999), ("prefix_sha256", "wrong"),
                             ("model_sha256", "wrong"), ("tokenizer_fingerprint", "wrong")):
            bad = proposal(result1, "bad-" + field, reference[3:7])
            bad[field] = value
            before = backend.state()
            call(path, bad, expected=409)
            check(backend.state() == before, "reject_" + field + "_before_native_call")
        changed = {**body1, "draft_tokens": reference[:4]}
        call(path, changed, expected=409)
        check(backend.state() == native_before_retry, "same_id_changed_body_rejected")
        body2 = proposal(result1, "block-2", reference[3:7])
        before = backend.state()
        with ThreadPoolExecutor(max_workers=2) as executor:
            replies = list(executor.map(lambda _: call(path, body2), range(2)))
        result2 = replies[0]
        check(replies[0] == replies[1], "concurrent_duplicate_responses_identical")
        check(backend.state()["decode_calls"] - before["decode_calls"] == 2,
              "concurrent_duplicate_executes_one_verification_and_one_bonus_decode")
        check(result2["version"] == 2 and result2["emitted_tokens"] == reference[3:8],
              "second_commit_continues_reference_sequence")
        current = call(f"/sessions/{sid}")
        check(call(path, body1) == result1 and call(f"/sessions/{sid}") == current,
              "older_retry_does_not_rewind_newer_commit")
        result3 = call(path, proposal(result2, "block-3", reference[8:16]))
        check(result3["emitted_tokens"] == reference[8:16] and result3["remaining_tokens"] == 0
              and result3["terminal"], "output_budget_preserved_over_http")
        call(path, proposal(result3, "block-after-complete", reference[:1]), expected=409)
        check(backend.state()["position"] == len(prompt_tokens) + 16, "final_kv_position_exact")
        call(f"/sessions/{sid}", method="DELETE")
        check(backend.state()["position"] == 0 and backend.state()["kv_tail"] == -1,
              "delete_clears_real_kv_state")
        report.update(completed=True, passed_count=len(checks), metrics=dict(manager.metrics),
                      final_emitted_tokens=result1["emitted_tokens"] + result2["emitted_tokens"] + result3["emitted_tokens"])
        print(f"REAL LOOPBACK VERIFIER: PASS ({len(checks)} checks)")
    finally:
        if server:
            server.shutdown()
            server.server_close()
        backend.close()
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"Report: {output.resolve()}")


if __name__ == "__main__":
    main()
