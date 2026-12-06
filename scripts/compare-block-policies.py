"""Run fixed/adaptive/adaptive/fixed experiments without changing external services."""
import argparse
import copy
import json
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lemonmesh import draft


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    draft.add_arguments(parser)
    args = parser.parse_args()
    base = Path(args.output)
    paths = [base.with_name(base.stem + f"-{i}-{policy}.json")
             for i, policy in enumerate(("fixed", "adaptive", "adaptive", "fixed"))]
    if any(p.exists() for p in [base, *paths]):
        parser.error("Output or run report already exists; choose a new output name")
    report = {"completed": False, "order": ["fixed", "adaptive", "adaptive", "fixed"],
              "scope": "short local ABBA comparison; not a general speedup claim", "runs": []}
    base.parent.mkdir(parents=True, exist_ok=True)
    try:
        for policy, path in zip(report["order"], paths):
            current = copy.copy(args)
            current.block_policy, current.output = policy, str(path)
            draft.run(current)
            run = json.loads(path.read_text(encoding="utf-8"))
            if not run["completed"] or not all(c["matches_reference"] for c in run["cases"]):
                raise AssertionError("Incomplete or incorrect run")
            report["runs"].append({"policy": policy, "path": str(path), "cases": run["cases"]})
        # Compare outputs between policies/runs, not merely each run's own baseline.
        expected = [(c["prompt"], c["tokens"]) for c in report["runs"][0]["cases"]]
        if any([(c["prompt"], c["tokens"]) for c in r["cases"]] != expected for r in report["runs"]):
            raise AssertionError("Outputs differ across runs")
        report["summary"] = {}
        for policy in ("fixed", "adaptive"):
            cases = [c for r in report["runs"] if r["policy"] == policy for c in r["cases"]]
            report["summary"][policy] = {
                "cases": len(cases), "blocks": sum(len(c["blocks"]) for c in cases),
                "proposed_tokens": sum(c["proposed_tokens"] for c in cases),
                "accepted_tokens": sum(c["accepted_tokens"] for c in cases),
                "total_seconds": sum(c["speculative_seconds"] for c in cases),
                "median_case_seconds": statistics.median(c["speculative_seconds"] for c in cases)}
        report["completed"] = True
        print(json.dumps(report["summary"], indent=2))
    except Exception as exc:
        report["error"] = str(exc)
        raise
    finally:
        base.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
