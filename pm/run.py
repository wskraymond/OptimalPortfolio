"""CLI for the sample portfolio decision job.

    python -m pm.run --scenario complete
    python -m pm.run --scenario missing_valuation
"""
import argparse
import json
import os
import sys

from pm.loop import load_scenarios, run_decision_job
from pm.store import list_runs


def default_runs_dir():
    return os.environ.get("OP_PM_RUNS_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "runs")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the sample portfolio decision job.")
    parser.add_argument("--scenario", default="complete", help="Sample scenario name")
    parser.add_argument("--runs-dir", default=default_runs_dir())
    parser.add_argument("--list-scenarios", action="store_true")
    parser.add_argument("--list-runs", action="store_true")
    args = parser.parse_args(argv)

    if args.list_scenarios:
        print(json.dumps(load_scenarios(), indent=2))
        return 0
    if args.list_runs:
        print(json.dumps(list_runs(args.runs_dir), indent=2))
        return 0

    result = run_decision_job(scenario=args.scenario, runs_dir=args.runs_dir)
    summary = {
        "run_id": result["run_id"],
        "run_dir": result["run_dir"],
        "scenario": result["scenario"],
        "terminal_state": result["terminal_state"],
        "attempts": result["attempts"],
        "verified_version": result["verified_version"],
        "cards": [
            {
                "ticker": c.get("ticker"),
                "action": c.get("action"),
                "suggested_weight_pct": c.get("suggested_weight_pct"),
            }
            for c in result["package"].get("decision_cards") or []
        ],
        "caveats": result["package"].get("caveats"),
        "unresolved_defects": result["package"].get("unresolved_defects"),
    }
    print(json.dumps(summary, indent=2))
    return 0 if result["terminal_state"] in ("accepted", "blocked", "exhausted") else 1


if __name__ == "__main__":
    sys.exit(main())
