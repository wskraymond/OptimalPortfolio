"""Bounded loop for one typed ticker: retrieve or read stored rows, verify, package."""
import os

from pm.errors import ToolError
from pm.marketstore import MarketStore
from pm.retrieve import normalize_ticker
from pm.store import RunStore, new_run_id
from pm.ticker_contract import ticker_contract
from pm.ticker_graph import init_nodes, mark_node
from pm.ticker_harness import TickerHarness


def run_ticker_job(
    ticker,
    mode="retrieve",
    store=None,
    runs_dir=None,
    fetchers=None,
    years=6,
    include_intraday=False,
    max_attempts=3,
    families=None,
    models=None,
    save_choice=False,
):
    runs_dir = runs_dir or os.environ.get("OP_PM_RUNS_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "runs")
    os.makedirs(runs_dir, exist_ok=True)
    own_store = store is None
    contract = ticker_contract(ticker=str(ticker or ""), mode=mode, max_attempts=max_attempts)
    run_id = new_run_id()
    run_store = RunStore(runs_dir, run_id)
    run_store.create(contract)
    state = run_store.load_state()
    state["ticker"] = ticker
    state["mode"] = mode
    run_store.save_state(state)
    init_nodes(run_store, mode=mode)

    try:
        normalized = normalize_ticker(ticker)
    except ValueError as exc:
        return _finish(run_store, contract, "blocked", {
            "ticker": ticker,
            "mode": mode,
            "agent_collected": False,
            "reason": str(exc),
            "missing": ["ticker"],
        }, 0, None)

    if store is None:
        store = MarketStore()
    harness = TickerHarness(
        runs_dir=runs_dir,
        store=store,
        fetchers=fetchers,
        years=years,
        include_intraday=include_intraday,
    )
    harness.bind(normalized, mode=mode, max_tool_calls=contract["max_tool_calls"])

    last_package = None
    try:
        for attempt in range(1, contract["max_attempts"] + 1):
            state = run_store.load_state()
            state["attempt"] = attempt
            state["phase"] = "run"
            run_store.save_state(state)
            run_store.append_trace("attempt_started", {"attempt": attempt, "mode": mode, "ticker": normalized})
            try:
                package = _execute(
                    harness, run_store, run_id, normalized, mode,
                    families=families, models=models, save_choice=save_choice,
                )
            except ToolError as exc:
                if exc.retryable and attempt < contract["max_attempts"]:
                    work_order = {
                        "attempt": attempt,
                        "instruction": "Retry the fixed-source retrieve. Do not paste values.",
                        "defects": [exc.as_dict()],
                    }
                    run_store.write_work_order(attempt, work_order)
                    continue
                return _finish(run_store, contract, "blocked", {
                    "ticker": normalized,
                    "mode": mode,
                    "agent_collected": False,
                    "reason": exc.message,
                    "defects": [exc.as_dict()],
                }, attempt, harness)

            verdict = _verify(package, mode)
            run_store.write_verdict(attempt, verdict)
            mark_node(run_store, "verify", "complete" if verdict["passed"] else "failed")
            last_package = package
            if verdict["passed"]:
                package["terminal_state"] = "accepted"
                package["checks"] = verdict["checks"]
                package["attempts"] = attempt
                return _finish(run_store, contract, "accepted", package, attempt, harness)
            if verdict.get("blocked"):
                package["terminal_state"] = "blocked"
                package["checks"] = verdict["checks"]
                package["unresolved_defects"] = verdict["defects"]
                return _finish(run_store, contract, "blocked", package, attempt, harness)
            work_order = {
                "attempt": attempt,
                "instruction": "Repair the listed defects. Retrieve again from the fixed sources. Do not paste values.",
                "defects": verdict["defects"],
            }
            run_store.write_work_order(attempt, work_order)
        package = last_package or {"ticker": normalized, "mode": mode, "agent_collected": False}
        package["terminal_state"] = "exhausted"
        package["caveats"] = ["Attempt limit reached. Exhausted is not accepted."]
        return _finish(run_store, contract, "exhausted", package, contract["max_attempts"], harness)
    finally:
        if own_store and store is not None:
            store.close()


def _execute(harness, run_store, run_id, ticker, mode, families=None, models=None, save_choice=False):
    package = {
        "ticker": ticker,
        "mode": mode,
        "agent_collected": False,
        "refetched": mode != "valuation",
        "caveats": [
            "The program fetched fixed free sources, or read rows already stored from those sources.",
            "Missing fields stayed missing.",
            "No profit is claimed.",
        ],
    }
    if mode in ("retrieve", "statements"):
        mark_node(run_store, "retrieve", "running")
        retrieved = harness.call("retrieve_fixed_sources", {"ticker": ticker})
        version = run_store.write_artifact("retrieve.json", retrieved["data"])
        mark_node(run_store, "retrieve", "complete", version)
        mark_node(run_store, "store", "running")
        stored = harness.call("load_stored_rows", {"ticker": ticker})
        store_version = run_store.write_artifact("store.json", stored["data"])
        mark_node(run_store, "store", "complete", store_version)
        package["retrieve"] = retrieved["data"]
        package["stored"] = stored["data"]
        package["prices"] = (retrieved["data"] or {}).get("prices")
        package["fundamentals"] = (retrieved["data"] or {}).get("fundamentals")
        package["units"] = (retrieved["data"] or {}).get("units")
        package["missing"] = (retrieved["data"] or {}).get("missing") or []
    else:
        mark_node(run_store, "statements", "running")
        stored = harness.call("load_stored_rows", {"ticker": ticker})
        store_version = run_store.write_artifact("store.json", stored["data"])
        mark_node(run_store, "statements", "complete", store_version)
        package["stored"] = stored["data"]
        package["refetched"] = False

    if mode in ("statements", "valuation"):
        if mode == "statements":
            mark_node(run_store, "statements", "running")
        analyzed = harness.call("analyze_stored_statements", {"ticker": ticker})
        analysis_version = run_store.write_artifact("statements.json", {
            "analysis": analyzed["data"],
            "fundamental": analyzed.get("fundamental"),
        })
        if mode == "statements":
            mark_node(run_store, "statements", "complete", analysis_version)
        mark_node(run_store, "analyze", "running")
        mark_node(run_store, "analyze", "complete", analysis_version)
        package["statements"] = analyzed.get("fundamental")
        package["analysis"] = analyzed["data"]

    if mode == "valuation":
        mark_node(run_store, "valuation", "running")
        valued = harness.call("value_from_stored_data", {
            "ticker": ticker,
            "families": families,
            "models": models,
            "save": save_choice,
        })
        valuation_version = run_store.write_artifact("valuation.json", valued["data"])
        mark_node(run_store, "valuation", "complete", valuation_version)
        package["valuation_result"] = valued["data"]
        package["valuation"] = (valued["data"] or {}).get("valuation")
        package["price"] = (valued["data"] or {}).get("price")
        package["refetched"] = False
    return package


def _verify(package, mode):
    checks = []
    defects = []
    stored = package.get("stored") or {}
    price = stored.get("price") or package.get("price")
    fundamental = stored.get("fundamental") or package.get("statements")

    def add(name, passed, detail, blocked=False, code=None):
        checks.append({"name": name, "passed": passed, "detail": detail})
        if not passed:
            defects.append({"code": code or name, "message": detail, "blocked": blocked})

    add("not_agent_collected", package.get("agent_collected") is False, "Rows were produced by the retriever program.")
    if mode in ("retrieve", "statements"):
        add(
            "price_source_and_as_of",
            bool(price and price.get("source") and price.get("as_of") and price.get("close") is not None),
            "Stored daily close has source and as-of time." if price else "Stored daily close is missing.",
            blocked=True,
            code="missing_price",
        )
        add(
            "fundamental_source_and_as_of",
            bool(fundamental and fundamental.get("source") and fundamental.get("as_of")),
            "Stored fundamental has source and as-of time." if fundamental else "Stored fundamental is missing.",
            blocked=not bool(fundamental),
            code="missing_fundamental",
        )
    if mode == "statements":
        analysis = package.get("analysis") or {}
        add(
            "analysis_from_stored_statements",
            bool(analysis.get("available") and analysis.get("source") and analysis.get("as_of")),
            "Analysis used the stored fundamental row.",
            blocked=True,
            code="missing_analysis",
        )
    if mode == "valuation":
        add(
            "valuation_did_not_refetch",
            package.get("refetched") is False,
            "Valuation read stored rows only.",
        )
        result = package.get("valuation_result") or {}
        add(
            "stored_inputs_present",
            bool(price and fundamental),
            "Valuation used stored price and stored fundamental." if price and fundamental else (result.get("reason") or "Stored download is missing."),
            blocked=True,
            code="missing_stored_download",
        )
        valuation = package.get("valuation") or {}
        add(
            "valuation_from_store",
            bool(valuation),
            "Valuation model ran on stored inputs." if valuation else "Valuation model did not run.",
            blocked=True,
            code="valuation_missing",
        )
    blocked = any(item.get("blocked") for item in defects)
    return {"passed": not defects, "blocked": blocked, "checks": checks, "defects": defects}


def _finish(run_store, contract, terminal, package, attempts, harness):
    package = dict(package)
    package["terminal_state"] = terminal
    package["contract_job"] = contract["job"]
    package["mode"] = contract.get("mode")
    version = run_store.write_artifact("package.json", package)
    mark_node(run_store, "package", "complete", version)
    state = run_store.load_state()
    state["phase"] = "stopped"
    state["terminal_state"] = terminal
    state["attempt"] = attempts
    state["tool_calls"] = 0 if harness is None else harness.tool_calls
    state["package_version"] = version
    run_store.save_state(state)
    run_store.append_trace("run_stopped", {"terminal_state": terminal, "attempts": attempts})
    return {
        "run_id": run_store.run_id,
        "terminal_state": terminal,
        "attempts": attempts,
        "ticker": package.get("ticker"),
        "mode": contract.get("mode"),
        "package": package,
    }
