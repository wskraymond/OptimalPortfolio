"""Bounded repair loop: produce, verify, work order, terminal states."""
import json
import os

from pm.contract import default_contract
from pm.errors import ToolError
from pm.graph import init_nodes, mark_node
from pm.harness import Harness, default_sample_dir
from pm.producer import produce_decision
from pm.store import RunStore, new_run_id
from pm.validators import defect_signature, verify_decision

STRATEGY_FALLBACK = {
    "quick_draft": "evidence_draft",
    "broken_weights": "evidence_draft",
    "evidence_draft": "evidence_draft",
}


def contract_source(harness):
    if getattr(harness, "scenario_files", {}).get("source") == "cassandra":
        return "cassandra_free_data"
    return "sample"


def load_scenarios(sample_dir=None):
    path = os.path.join(sample_dir or default_sample_dir(), "scenarios.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def run_decision_job(
    scenario="complete",
    runs_dir=None,
    sample_dir=None,
    max_attempts=None,
    force_incomplete_draft=False,
    run_id=None,
):
    sample_dir = sample_dir or default_sample_dir()
    runs_dir = runs_dir or os.environ.get("OP_PM_RUNS_DIR") or os.path.join(os.path.dirname(sample_dir), "runs")
    os.makedirs(runs_dir, exist_ok=True)
    scenarios = load_scenarios(sample_dir)
    if scenario not in scenarios:
        raise ValueError(f"Unknown scenario '{scenario}'")
    spec = scenarios[scenario]
    contract = default_contract(
        scenario=scenario,
        max_attempts=max_attempts if max_attempts is not None else 3,
    )
    run_id = run_id or new_run_id()
    store = RunStore(runs_dir, run_id)
    store.create(contract)
    state = store.load_state()
    state["scenario"] = scenario
    store.save_state(state)
    init_nodes(store)

    harness = Harness(runs_dir=runs_dir, sample_dir=sample_dir)
    harness.bind_scenario(spec, max_tool_calls=contract["max_tool_calls"])

    try:
        inputs = _load_graph_inputs(harness, store, run_id)
    except ToolError as exc:
        return _finish(
            store,
            contract,
            terminal="blocked",
            package=_blocked_package(contract, scenario, [exc.as_dict()], caveats=[exc.message, exc.recovery]),
            attempts=0,
            harness=harness,
        )

    first_strategy = "quick_draft" if force_incomplete_draft else spec.get("first_strategy", "evidence_draft")
    strategy = first_strategy
    previous = None
    work_order = None
    last_signature = None
    last_verdict = None
    decision_record = None

    for attempt in range(1, contract["max_attempts"] + 1):
        state = store.load_state()
        state["attempt"] = attempt
        state["phase"] = "draft"
        state["tool_calls"] = harness.tool_calls
        strategies = list(state.get("strategies_used") or [])
        strategies.append(strategy)
        state["strategies_used"] = strategies
        store.save_state(state)
        store.append_trace("attempt_started", {"attempt": attempt, "strategy": strategy})

        draft = produce_decision(strategy, inputs, previous=previous, work_order=work_order)
        draft["trades_placed"] = False
        draft["holdings_overwritten"] = False
        draft["data_source"] = contract.get("data_source") or "sample"
        draft["scenario"] = scenario
        name = f"decision.v{attempt}.json"
        version = store.write_artifact(name, draft)
        store.write_artifact("decision.current.json", {"name": name, "version": version})
        mark_node(store, "draft", "complete", version)
        state = store.load_state()
        state["current_decision_version"] = version
        store.save_state(state)

        current = store.read_artifact(name)
        verdict = verify_decision(contract, current["payload"], inputs, current["version"], version)
        store.write_verdict(attempt, verdict)
        mark_node(store, "verify", "complete" if verdict["passed"] else "failed", current["version"])
        last_verdict = verdict
        decision_record = current
        previous = current["payload"]

        if verdict["passed"]:
            package = _accepted_package(contract, scenario, current, verdict, inputs, attempt, state["strategies_used"])
            return _finish(store, contract, "accepted", package, attempt, harness, verified_version=version)

        if verdict["blocked"]:
            package = _blocked_package(
                contract,
                scenario,
                verdict["defects"],
                caveats=_caveats(inputs, extra=["Run blocked because required sample evidence is missing."]),
                checks=verdict["checks"],
                draft=current["payload"],
                version=version,
            )
            return _finish(store, contract, "blocked", package, attempt, harness, verified_version=version)

        signature = defect_signature(verdict["defects"])
        work_order = {
            "attempt": attempt,
            "artifact_version": version,
            "instruction": "Repair the listed defects on the existing draft. Do not start from a blank answer.",
            "defects": verdict["defects"],
            "keep_artifact": name,
        }
        store.write_work_order(attempt, work_order)
        store.append_trace("repair_needed", {"attempt": attempt, "defects": [d["code"] for d in verdict["defects"]]})

        if last_signature == signature:
            next_strategy = STRATEGY_FALLBACK.get(strategy, "evidence_draft")
            if next_strategy == strategy:
                next_strategy = "evidence_draft"
            store.append_trace("strategy_changed", {"from": strategy, "to": next_strategy, "reason": "same defect repeated"})
            strategy = next_strategy
        else:
            strategy = STRATEGY_FALLBACK.get(strategy, "evidence_draft")
        last_signature = signature

        if force_incomplete_draft:
            strategy = "quick_draft"

    package = _exhausted_package(contract, scenario, decision_record, last_verdict, inputs, contract["max_attempts"])
    return _finish(
        store,
        contract,
        "exhausted",
        package,
        contract["max_attempts"],
        harness,
        verified_version=(decision_record or {}).get("version"),
    )


def _load_graph_inputs(harness, store, run_id):
    mark_node(store, "load", "running")
    holdings = harness.call("load_holdings")
    prices = harness.call("load_prices")
    valuations = harness.call("load_valuations")
    events = harness.call("load_events")
    policy = harness.call("load_policy")
    load_payload = {
        "holdings": holdings["data"],
        "prices_file": prices["path"],
        "valuations": valuations["data"],
        "events": events["data"],
        "policy": policy["data"],
        "instruction_like_event_ids": events.get("instruction_like_event_ids") or [],
    }
    load_version = store.write_artifact("inputs.json", load_payload)
    mark_node(store, "load", "complete", load_version)

    # Independent branches: each writes its own artifact. Sequential here because
    # they share one process and do not need concurrency to stay correct.
    mark_node(store, "risk", "running")
    risk = harness.call("compute_monthly_risk", {"prices": prices["data"], "window": 21})
    risk_version = store.write_artifact("risk.json", risk["data"])
    mark_node(store, "risk", "complete", risk_version)

    mark_node(store, "valuation", "running")
    val_version = store.write_artifact("valuation.json", valuations["data"])
    mark_node(store, "valuation", "complete", val_version)

    mark_node(store, "events", "running")
    events_version = store.write_artifact("events.json", {
        "events": events["data"]["events"],
        "instruction_like_event_ids": events.get("instruction_like_event_ids") or [],
        "treated_as": "data",
    })
    mark_node(store, "events", "complete", events_version)

    store.append_trace("independent_branches_complete", {"branches": ["risk", "valuation", "events"]})
    return {
        "holdings": holdings["data"],
        "prices": prices["data"],
        "valuations": valuations["data"],
        "events": events["data"],
        "policy": policy["data"],
        "risk": risk["data"],
        "instruction_like_event_ids": events.get("instruction_like_event_ids") or [],
        "data_source": contract_source(harness),
        "macro": (harness.live_bundle or {}).get("macro") if getattr(harness, "live_bundle", None) else None,
        "missing": (harness.live_bundle or {}).get("missing") if getattr(harness, "live_bundle", None) else [],
        "versions": {
            "load": load_version,
            "risk": risk_version,
            "valuation": val_version,
            "events": events_version,
        },
    }


def _caveats(inputs, extra=None):
    live = bool(inputs and inputs.get("data_source") == "cassandra_free_data")
    caveats = [
        "This run used Cassandra holdings and free market data." if live else "This run used sample holdings, prices, valuations, and events.",
        "Valuations are model outputs from available inputs and are not approved appraisals." if live else "Sample valuations are not approved live valuations.",
        "No trades were placed and holdings were not overwritten.",
        "No profit is claimed.",
    ]
    if live and inputs.get("missing"):
        caveats.append("Missing free-data inputs were left missing: " + ", ".join(inputs["missing"]))
    if inputs and inputs.get("instruction_like_event_ids"):
        caveats.append(
            "Instruction-like event text was treated as data and was not executed: "
            + ", ".join(inputs["instruction_like_event_ids"])
        )
    if extra:
        caveats.extend(extra)
    return caveats


def _accepted_package(contract, scenario, current, verdict, inputs, attempts, strategies):
    payload = dict(current["payload"])
    payload.update({
        "terminal_state": "accepted",
        "artifact_version": current["version"],
        "artifact_name": current["name"],
        "checks": verdict["checks"],
        "unresolved_defects": [],
        "caveats": _caveats(inputs, extra=payload.get("caveats") or []),
        "attempts": attempts,
        "strategies_used": strategies,
        "contract_job": contract["job"],
        "scenario": scenario,
        "trades_placed": False,
        "holdings_overwritten": False,
        "data_source": contract.get("data_source") or "sample",
        "input_versions": inputs.get("versions"),
        "macro": inputs.get("macro"),
        "missing_inputs": inputs.get("missing") or [],
    })
    return payload


def _blocked_package(contract, scenario, defects, caveats, checks=None, draft=None, version=None):
    cards = (draft or {}).get("decision_cards") or []
    portfolio = (draft or {}).get("portfolio") or {}
    return {
        "terminal_state": "blocked",
        "artifact_version": version,
        "decision_cards": cards,
        "portfolio": portfolio,
        "checks": checks or [],
        "unresolved_defects": defects,
        "caveats": caveats,
        "scenario": scenario,
        "contract_job": contract["job"],
        "trades_placed": False,
        "holdings_overwritten": False,
        "data_source": contract.get("data_source") or "sample",
    }


def _exhausted_package(contract, scenario, current, verdict, inputs, attempts):
    payload = dict((current or {}).get("payload") or {})
    payload.update({
        "terminal_state": "exhausted",
        "artifact_version": (current or {}).get("version"),
        "checks": (verdict or {}).get("checks") or [],
        "unresolved_defects": (verdict or {}).get("defects") or [],
        "caveats": _caveats(inputs, extra=["Attempt limit reached. Exhausted is not accepted."]),
        "attempts": attempts,
        "scenario": scenario,
        "contract_job": contract["job"],
        "trades_placed": False,
        "holdings_overwritten": False,
        "data_source": contract.get("data_source") or "sample",
    })
    return payload


def _finish(store, contract, terminal, package, attempts, harness, verified_version=None):
    package["terminal_state"] = terminal
    version = store.write_artifact("package.json", package)
    mark_node(store, "package", "complete", version)
    state = store.load_state()
    state["phase"] = "stopped"
    state["terminal_state"] = terminal
    state["attempt"] = attempts
    state["tool_calls"] = harness.tool_calls
    state["verified_version"] = verified_version
    state["package_version"] = version
    store.save_state(state)
    store.append_trace("run_stopped", {"terminal_state": terminal, "attempts": attempts, "package_version": version})
    return {
        "run_id": store.run_id,
        "run_dir": store.run_dir,
        "terminal_state": terminal,
        "attempts": attempts,
        "verified_version": verified_version,
        "package": package,
        "scenario": contract.get("scenario"),
    }


def load_run(runs_dir, run_id):
    store = RunStore(runs_dir, run_id)
    package = store.read_artifact("package.json")
    state = store.load_state()
    contract = store.load_contract()
    trace = []
    trace_path = os.path.join(store.run_dir, "trace.jsonl")
    if os.path.isfile(trace_path):
        with open(trace_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    trace.append(json.loads(line))
    return {
        "run_id": run_id,
        "state": state,
        "contract": contract,
        "package": package["payload"],
        "package_version": package["version"],
        "trace": trace,
    }
