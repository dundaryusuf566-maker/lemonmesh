"""Opt-in, no-download experiment against the installed llama.cpp engine.

Runs one temporary engine at a time, leaving Lemonade/LemonMesh unchanged.
This tests local n-gram speculation, NOT remote draft-model speculation.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import socket
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from urllib.request import Request, build_opener, ProxyHandler

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lemonmesh.hardware import memory_snapshot


COUNTERS = {
    "drafted": "llamacpp:spec_decode_num_draft_tokens_total",
    "accepted": "llamacpp:spec_decode_num_accepted_tokens_total",
    "verification_steps": "llamacpp:spec_decode_num_drafts_total",
}
PROMPTS = {
    "repetition": "Continue the repeating sequence, without explanation:\n" + "red green blue " * 24,
    "ordinary": "Explain in a short paragraph how a computer manages a queue of requests:\n",
}


def parse_metrics(text):
    result = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) >= 2 and parts[0] in COUNTERS.values():
            value = float(parts[1])
            if not math.isfinite(value) or value < 0:
                raise ValueError("Invalid speculative counter value")
            result[parts[0]] = value
    if not all(name in result for name in COUNTERS.values()):
        raise ValueError("Engine does not expose the required speculative counters")
    return {key: result[value] for key, value in COUNTERS.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", required=True, type=Path)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--output", type=Path, default=Path("artifacts/speculative-probe.json"))
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Output already exists; choose a fresh path")
    if not args.server.is_file() or not args.model.is_file():
        parser.error("Existing local server executable and GGUF model are required")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    version = subprocess.run([str(args.server), "--version"], capture_output=True, text=True,
                             check=True, creationflags=flags)
    with args.model.open("rb") as file:
        model_sha256 = hashlib.file_digest(file, "sha256").hexdigest()
    report = {"started_utc": datetime.now(timezone.utc).isoformat(),
              "completed": False,
              "engine_version": (version.stdout + version.stderr).strip(),
              "model_sha256": model_sha256, "samples": [], "launches": [],
              "method": {"modes": ["none", "ngram-simple", "ngram-simple", "none"],
                         "threads": 6, "context": 1024, "max_output_tokens": 96,
                         "temperature": 0, "seed": 123, "cache_prompt": False,
                         "ngram_lookup": 3, "ngram_draft": 8,
                         "warmup": "one 8-token completion per engine process, excluded",
                         "limitations": "Two samples per workload/mode. Local CPU only, no remote draft model. "
                         "No synthetic acceptance. Engine load excluded; OS file cache not cleared. "
                         "Existing Lemonade stays running but must be idle."}}
    opener = build_opener(ProxyHandler({}))
    try:
        for run, mode in enumerate(report["method"]["modes"]):
            memory = memory_snapshot()
            if memory is None or memory["available_bytes"] < 1024 ** 3:
                raise RuntimeError("Need at least 1 GiB available RAM before starting the test engine")
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            base = f"http://127.0.0.1:{port}"
            command = [str(args.server.resolve()), "-m", str(args.model.resolve()),
                       "--host", "127.0.0.1", "--port", str(port), "-ngl", "0", "-t", "6", "-tb", "6",
                       "-c", "1024", "-np", "1", "--metrics", "--spec-type", mode]
            if mode != "none":
                command += ["--spec-ngram-simple-size-n", "3", "--spec-ngram-simple-size-m", "8"]
            report["launches"].append({"run": run, "mode": mode, "command": command})
            log_path = args.output.with_suffix(f".run-{run}.log")

            def call(path, payload=None, timeout=120):
                req = Request(base + path, data=json.dumps(payload).encode() if payload is not None else None,
                              headers={"Content-Type": "application/json"})
                with opener.open(req, timeout=timeout) as response:
                    return response.read().decode()

            with log_path.open("wb") as log:
                process = subprocess.Popen(command, stdout=log, stderr=log, creationflags=flags)
                try:
                    deadline = time.monotonic() + 45
                    while True:
                        if process.poll() is not None:
                            raise RuntimeError(f"Test engine exited: see {log_path}")
                        try:
                            json.loads(call("/health", timeout=1))
                            break
                        except OSError:
                            if time.monotonic() >= deadline:
                                raise TimeoutError("Test engine startup timed out")
                            time.sleep(0.1)
                    call("/completion", {"prompt": "Hello", "n_predict": 8, "temperature": 0, "cache_prompt": False})
                    for workload, prompt in PROMPTS.items():
                        before = parse_metrics(call("/metrics"))
                        started = time.perf_counter()
                        result = json.loads(call("/completion", {
                            "prompt": prompt, "n_predict": 96, "temperature": 0, "seed": 123,
                            "cache_prompt": False, "return_tokens": True}))
                        elapsed = time.perf_counter() - started
                        after = parse_metrics(call("/metrics"))
                        counts = {key: after[key] - before[key] for key in COUNTERS}
                        if any(value < 0 for value in counts.values()):
                            raise ValueError("Speculative counters reset during a request")
                        tokens = result.get("tokens")
                        if not tokens or not result.get("content"):
                            raise ValueError("Engine did not return generated tokens/content")
                        row = {"run": run, "mode": mode, "workload": workload, "seconds": elapsed,
                               "tokens_predicted": result.get("tokens_predicted"), "counters": counts,
                               "acceptance_fraction": counts["accepted"] / counts["drafted"] if counts["drafted"] else None,
                               "token_ids_sha256": hashlib.sha256(json.dumps(tokens).encode()).hexdigest(),
                               "content": result["content"], "timings": result.get("timings"),
                               "stop_type": result.get("stop_type"), "truncated": result.get("truncated")}
                        report["samples"].append(row)
                        print(json.dumps({k: v for k, v in row.items() if k not in ("content", "timings")}), flush=True)
                finally:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
        report["summary"] = {}
        for workload in PROMPTS:
            rows = [s for s in report["samples"] if s["workload"] == workload]
            medians = {mode: statistics.median(s["seconds"] for s in rows if s["mode"] == mode)
                       for mode in ("none", "ngram-simple")}
            report["summary"][workload] = {"seconds_medians": medians,
                "observed_speed_ratio": medians["none"] / medians["ngram-simple"],
                "all_generated_token_sequences_identical": len({s["token_ids_sha256"] for s in rows}) == 1}
        report["completed"] = True
        print(json.dumps(report["summary"], indent=2))
    finally:
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"Report: {args.output.resolve()}")


if __name__ == "__main__":
    main()
