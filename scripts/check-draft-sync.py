"""Check KV invariants; measure (not assume) draft equality with full re-prefill."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lemonmesh.paths import default_runtime_dir
from lemonmesh.native_worker import NativeWorker


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--runtime", default=default_runtime_dir())
    parser.add_argument("--worker", default="artifacts/native/verify-worker.exe")
    parser.add_argument("--output", required=True)
    parser.add_argument("--replay-report", help="Previous successful independent-draft report; replay recorded target decisions")
    args = parser.parse_args()
    output = Path(args.output)
    if output.exists():
        parser.error("Output exists")
    worker = NativeWorker(args.runtime, args.model, args.worker, str(output) + ".log")
    report = dict(completed=False, model_sha256=worker.model_sha256, engine_version=worker.engine_version,
                  scope="single resident draft; controlled target decisions, no end-to-end speed claim", cases=[])
    try:
        for prompt in ["A computer handles a queue of requests by", "def fibonacci(n):\n    ", "Türkiye'nin başkenti"]:
            prefix = worker.tokenize(prompt)
            worker.reset(prefix)
            proposal = worker.generate(4)
            assert len(proposal) == 4
            correction = worker.tokenize(" different")[0]
            fixtures = {"unchanged": prefix + proposal,
                        "all_accepted_bonus": prefix + proposal + [correction],
                        "reject_first": prefix + [correction],
                        "reject_middle": prefix + proposal[:2] + [correction],
                        "truncate_only": prefix + proposal[:2],
                        "truncate_to_prompt": prefix,
                        "replace_entire_prefix": worker.tokenize("Hello world")}
            for name, desired in fixtures.items():
                worker.reset(prefix)
                assert worker.generate(4) == proposal
                before = worker.state()
                synced = worker.synchronize(desired)
                delta = synced["decoded_tokens"] - before["decoded_tokens"]
                source = prefix + proposal
                common = 0
                while common < min(len(source), len(desired)) and source[common] == desired[common]:
                    common += 1
                expected = 0 if source == desired else max(1, len(desired) - common)
                assert delta == expected, (name, delta, expected)
                assert synced["position"] == len(desired) and synced["kv_tail"] == len(desired) - 1
                incremental = worker.generate(6)
                worker.reset(desired)
                reference = worker.generate(6)
                report["cases"].append(dict(prompt=prompt, scenario=name, decoded_tokens=delta,
                                            reset_tokens=len(desired), continuation_matches=incremental == reference,
                                            incremental_tokens=incremental, reset_tokens_output=reference))
                if name == "unchanged":
                    worker.reset(prefix)
                    history_reference = worker.generate(10)[4:]
                    assert incremental == history_reference, "No-op sync changed identical decode history"
        # EOS is deliberately removed by rollback; generation must resume correctly.
        prefix = worker.tokenize("Hello world")
        eos = worker.tokenize("<|im_end|>")
        assert len(eos) == 1
        worker.reset(prefix)
        worker.synchronize(prefix + eos)
        assert worker.state()["terminal"] and worker.generate(2) == []
        worker.synchronize(prefix)
        resumed = worker.generate(6)
        worker.reset(prefix)
        assert resumed == worker.generate(6)
        if args.replay_report:
            replay = json.loads(Path(args.replay_report).read_text(encoding="utf-8"))
            assert replay["completed"] and replay["draft_sha256"] == worker.model_sha256
            replay_checks, replay_sync, replay_reset, replay_matches = 0, 0, 0, 0
            for case in replay["cases"]:
                committed = worker.tokenize(case["prompt"])
                worker.reset(committed)
                for index, block in enumerate(case["blocks"]):
                    if index:
                        before = worker.state()["decoded_tokens"]
                        worker.synchronize(committed)
                        replay_sync += worker.state()["decoded_tokens"] - before
                        replay_reset += len(committed)
                    candidates = worker.generate(len(block["draft_tokens"]))
                    replay_matches += candidates == block["draft_tokens"]
                    committed.extend(block["emitted_tokens"])
                    replay_checks += 1
            report["recorded_decision_replay"] = dict(blocks_checked=replay_checks, blocks_matched=replay_matches,
                sync_decoded_tokens=replay_sync, reset_decoded_tokens=replay_reset,
                scope="real resident draft with previously recorded target replies; not a live target benchmark")
        report.update(completed=True, eos_rollback_passed=True,
                      sync_decoded_tokens=sum(c["decoded_tokens"] for c in report["cases"]),
                      reset_decoded_tokens=sum(c["reset_tokens"] for c in report["cases"]))
        matches = sum(c["continuation_matches"] for c in report["cases"])
        report["continuations_matching_reset"] = matches
        print(f"PASS: {len(report['cases'])} KV invariants + EOS rollback; "
              f"{matches} continuations match reset (draft equality is not a correctness requirement)", flush=True)
    finally:
        worker.close()
        output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
