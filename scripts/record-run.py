"""Record a real LemonMesh run for the demo video.

Starts its own gateway (config.local.toml, port 8081), runs scripts/showcase.py load, long and failover
against it, and saves everything the status page showed (/mesh/status every 0.25 s) plus the showcase
output with timestamps to artifacts/demo-run-<time>/run.json. The video is then rendered from that file,
so no screen recording is needed. The gateway it started is stopped at the end; the Lemonade nodes keep
running (stop them with Stop-All).

    python scripts/record-run.py
"""
import argparse, json, subprocess, sys, threading, time, urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

def get_status(url):
    try:
        with urllib.request.urlopen(url + "/mesh/status", timeout=2) as r:
            return json.loads(r.read())
    except Exception:
        return None

def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--config", default="config.local.toml")
    p.add_argument("--port", type=int, default=8081)
    p.add_argument("--node-name", default="rtx", help="node taken down in the failover step")
    p.add_argument("--node-url", default="http://127.0.0.1:13306/v1")
    args = p.parse_args()
    gw = f"http://127.0.0.1:{args.port}"
    if get_status(gw) is not None:
        sys.exit(f"Something is already answering on {gw}. Stop that gateway (Ctrl+C in its window) and run this again.")
    out = ROOT / "artifacts" / ("demo-run-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    out.mkdir(parents=True)
    log = open(out / "gateway.log", "w", encoding="utf-8")
    gateway = subprocess.Popen([sys.executable, "-u", "-m", "lemonmesh", "serve", "--config", args.config, "--port", str(args.port)],
                               cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
    t0 = time.perf_counter()
    status, steps, stop = [], [], threading.Event()
    try:
        for _ in range(60):
            if gateway.poll() is not None:
                log.flush()
                sys.exit("The gateway stopped while starting:\n" + (out / "gateway.log").read_text(encoding="utf-8"))
            if get_status(gw) is not None:
                break
            time.sleep(0.25)
        else:
            sys.exit(f"The gateway did not answer on {gw} within 15 s. See {out / 'gateway.log'}")
        print(f"Gateway running at {gw}/v1, status page {gw}/mesh. Recording to {out}\n", flush=True)

        def poll():
            while not stop.is_set():
                s = get_status(gw)
                if s is not None:
                    status.append([round(time.perf_counter() - t0, 3), s])
                stop.wait(0.25)
        threading.Thread(target=poll, daemon=True).start()

        show = [sys.executable, "-u", str(ROOT / "scripts" / "showcase.py")]
        common = ["--gateway", gw, "--node-name", args.node_name, "--node-url", args.node_url, "--tokenize-url", args.node_url]
        plan = [("warmup", ["load", "--requests", "4"]), ("load", ["load", "--requests", "12"]),
                ("long", ["long"]), ("failover", ["failover", "--requests", "8"])]
        for name, extra in plan:
            time.sleep(3)
            step = {"name": name, "command": "python scripts/showcase.py " + " ".join(extra), "start": round(time.perf_counter() - t0, 3), "lines": []}
            print(f"--- {name}: {step['command']}", flush=True)
            proc = subprocess.Popen(show + extra + common, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace")
            for line in proc.stdout:
                step["lines"].append([round(time.perf_counter() - t0, 3), line.rstrip("\n")])
                print(line, end="", flush=True)
            step["exit_code"] = proc.wait()
            step["end"] = round(time.perf_counter() - t0, 3)
            steps.append(step)
        time.sleep(3)
    finally:
        stop.set()
        gateway.terminate()
        try:
            gateway.wait(10)
        except subprocess.TimeoutExpired:
            gateway.kill()
        log.close()
        (out / "run.json").write_text(json.dumps({"recorded": datetime.now().isoformat(timespec="seconds"), "gateway": gw,
                                                   "steps": steps, "status": status}), encoding="utf-8")
    print(f"\nSaved {len(status)} status snapshots and {len(steps)} steps to {out / 'run.json'}. Gateway stopped.")

if __name__ == "__main__":
    main()
