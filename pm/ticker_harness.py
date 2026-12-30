"""Harness for one typed ticker: fixed-source retrieve, stored statements, stored valuation."""
import os

from pm.errors import PermissionDenied, ToolError
from pm.retrieve import normalize_ticker, retrieve_and_store, stored_snapshot
from pm.statements import analyze_statements
from pm.store import RunStore
from pm.ticker_contract import ALLOWED_TOOLS, FORBIDDEN_TOOLS
from pm.ticker_valuation import value_from_store


class TickerHarness:
    def __init__(self, runs_dir, store=None, fetchers=None, years=6, include_intraday=False):
        self.runs_dir = os.path.abspath(runs_dir)
        os.makedirs(self.runs_dir, exist_ok=True)
        self.store = store
        self.fetchers = fetchers
        self.years = years
        self.include_intraday = include_intraday
        self.tool_calls = 0
        self.max_tool_calls = 20
        self.ticker = None
        self.mode = "retrieve"
        self.last_retrieve = None

    def bind(self, ticker, mode="retrieve", max_tool_calls=20):
        self.ticker = ticker
        self.mode = mode
        self.max_tool_calls = int(max_tool_calls)
        self.tool_calls = 0
        self.last_retrieve = None

    def call(self, name, args=None):
        args = args or {}
        if name in FORBIDDEN_TOOLS:
            raise PermissionDenied(name)
        if name not in ALLOWED_TOOLS:
            raise ToolError(
                "unknown_tool",
                f"Unknown tool '{name}'.",
                retryable=False,
                recovery="Call only tools listed in the ticker contract.",
                details={"tool": name, "allowed_tools": list(ALLOWED_TOOLS)},
            )
        self.tool_calls += 1
        if self.tool_calls > self.max_tool_calls:
            raise ToolError(
                "tool_limit",
                "Tool call limit reached.",
                retryable=False,
                recovery="Stop the run as exhausted; do not keep calling tools.",
            )
        return getattr(self, "_tool_" + name)(args)

    def _store_dir(self, run_id):
        if not run_id or run_id != os.path.basename(str(run_id)):
            raise PermissionDenied("write_artifact", "Invalid run id.")
        return RunStore(self.runs_dir, run_id)

    def _tool_retrieve_fixed_sources(self, args):
        if self.mode == "valuation":
            raise PermissionDenied("retrieve_fixed_sources", "Valuation mode reads stored rows and does not refetch.")
        ticker = normalize_ticker(args.get("ticker") or self.ticker)
        report = retrieve_and_store(
            ticker,
            self.store,
            years=self.years,
            fetchers=self.fetchers,
            include_intraday=self.include_intraday,
        )
        self.last_retrieve = report
        return {"ok": True, "data": report}

    def _tool_load_stored_rows(self, args):
        ticker = normalize_ticker(args.get("ticker") or self.ticker)
        snapshot = stored_snapshot(self.store, ticker)
        return {"ok": True, "data": snapshot}

    def _tool_analyze_stored_statements(self, args):
        ticker = normalize_ticker(args.get("ticker") or self.ticker)
        fundamental = self.store.latest_fundamental(ticker)
        analysis = analyze_statements(fundamental)
        return {"ok": True, "data": analysis, "fundamental": fundamental}

    def _tool_value_from_stored_data(self, args):
        ticker = normalize_ticker(args.get("ticker") or self.ticker)
        result = value_from_store(
            ticker,
            self.store,
            families=args.get("families"),
            models=args.get("models"),
            save=bool(args.get("save")),
        )
        return {"ok": True, "data": result}

    def _tool_write_artifact(self, args):
        store = self._store_dir(args.get("run_id"))
        try:
            version = store.write_artifact(args.get("name"), args.get("payload"))
        except ValueError as exc:
            raise PermissionDenied("write_artifact", str(exc))
        return {"ok": True, "name": args.get("name"), "version": version}

    def _tool_read_artifact(self, args):
        store = self._store_dir(args.get("run_id"))
        try:
            record = store.read_artifact(args.get("name"))
        except (ValueError, FileNotFoundError) as exc:
            raise ToolError("artifact_missing", str(exc), recovery="Recompute the missing artifact.")
        return {"ok": True, "record": record}
