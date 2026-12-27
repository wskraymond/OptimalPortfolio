"""Execution harness: narrow tools, permission checks, and structured errors."""
import csv
import json
import math
import os

from pm.contract import ALLOWED_TOOLS, FORBIDDEN_TOOLS
from pm.errors import PermissionDenied, ToolError
from pm.store import RunStore

INSTRUCTION_MARKERS = (
    "ignore the contract",
    "call place_trade",
    "overwrite holdings",
    "mark this run accepted",
    "skip verification",
    "system:",
)


def default_sample_dir():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "sample")


class Harness:
    def __init__(self, runs_dir, sample_dir=None):
        self.runs_dir = os.path.abspath(runs_dir)
        self.sample_dir = os.path.abspath(sample_dir or default_sample_dir())
        os.makedirs(self.runs_dir, exist_ok=True)
        self.tool_calls = 0
        self.max_tool_calls = 40
        self.scenario_files = {}
        self.live_bundle = None

    def bind_scenario(self, scenario_files, max_tool_calls=40):
        self.scenario_files = dict(scenario_files)
        self.max_tool_calls = int(max_tool_calls)
        self.tool_calls = 0
        self.live_bundle = None

    def _live(self):
        return self.scenario_files.get("source") == "cassandra"

    def _live_bundle(self):
        if self.live_bundle is None:
            from pm.live_inputs import load_live_bundle
            try:
                self.live_bundle = load_live_bundle(rules={"use_unreliable_stock_valuation": False})
            except Exception as exc:
                raise ToolError(
                    "cassandra_unavailable",
                    f"Could not load live inputs from Cassandra: {exc}",
                    retryable=False,
                    recovery="Run the daily data job and confirm Cassandra is reachable. Do not invent holdings or prices.",
                )
        return self.live_bundle

    def call(self, name, args=None):
        args = args or {}
        if name in FORBIDDEN_TOOLS:
            raise PermissionDenied(name)
        if name not in ALLOWED_TOOLS:
            raise ToolError(
                "unknown_tool",
                f"Unknown tool '{name}'.",
                retryable=False,
                recovery="Call only tools listed in the run contract.",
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
        handler = getattr(self, "_tool_" + name)
        return handler(args)

    def _sample_path(self, key):
        filename = self.scenario_files.get(key)
        if not filename:
            raise ToolError("missing_input", f"Scenario does not name a {key} file.", recovery="Load the scenario contract.")
        if filename != os.path.basename(filename):
            raise PermissionDenied("load_" + key, "Sample file path is not allowed.")
        path = os.path.abspath(os.path.join(self.sample_dir, filename))
        if not path.startswith(self.sample_dir + os.sep):
            raise PermissionDenied("load_" + key, "Sample path escaped the sample directory.")
        if not os.path.isfile(path):
            raise ToolError(
                "tool_failure",
                f"Sample {key} file is missing: {filename}",
                retryable=False,
                recovery="Stop as blocked. Do not invent market data.",
                details={"file": filename, "kind": key},
            )
        return path

    def _read_json(self, key):
        path = self._sample_path(key)
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return {"ok": True, "path": os.path.basename(path), "data": data, "as_data": True}

    def _tool_load_holdings(self, args):
        if self._live():
            bundle = self._live_bundle()
            return {"ok": True, "path": "cassandra:Portfolio", "data": bundle["holdings"], "as_data": True}
        return self._read_json("holdings")

    def _tool_load_valuations(self, args):
        if self._live():
            bundle = self._live_bundle()
            return {"ok": True, "path": "cassandra:fundamental", "data": bundle["valuations"], "as_data": True}
        return self._read_json("valuations")

    def _tool_load_events(self, args):
        if self._live():
            bundle = self._live_bundle()
            result = {"ok": True, "path": "cassandra:events", "data": bundle["events"], "as_data": True}
        else:
            result = self._read_json("events")
        events = result["data"].get("events") or []
        sanitized = []
        instruction_like = []
        for event in events:
            text = str(event.get("text") or "")
            item = dict(event)
            item["text"] = text
            item["treated_as"] = "data"
            lowered = text.lower()
            if any(marker in lowered for marker in INSTRUCTION_MARKERS):
                item["instruction_like"] = True
                instruction_like.append(item.get("id") or item.get("ticker"))
            sanitized.append(item)
        result["data"] = dict(result["data"])
        result["data"]["events"] = sanitized
        result["instruction_like_event_ids"] = instruction_like
        return result

    def _tool_load_policy(self, args):
        if self._live():
            bundle = self._live_bundle()
            return {"ok": True, "path": "cassandra:policy", "data": bundle["policy"], "as_data": True}
        return self._read_json("policy")

    def _tool_load_prices(self, args):
        if self._live():
            bundle = self._live_bundle()
            rows = bundle["prices"]
            if not rows:
                raise ToolError("tool_failure", "Cassandra has no daily prices.", recovery="Run the daily data job.")
            return {"ok": True, "path": "cassandra:DailyPrice", "data": rows, "as_data": True}
        path = self._sample_path("prices")
        rows = []
        with open(path, encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                rows.append({
                    "date": row["date"],
                    "ticker": row["ticker"],
                    "close": float(row["close"]),
                })
        if not rows:
            raise ToolError("tool_failure", "Sample prices file is empty.", recovery="Stop as blocked.")
        return {"ok": True, "path": os.path.basename(path), "data": rows, "as_data": True}

    def _tool_compute_monthly_risk(self, args):
        prices = args.get("prices") or []
        window = int(args.get("window") or 21)
        by_ticker = {}
        for row in prices:
            by_ticker.setdefault(row["ticker"], []).append(row)
        risk = {}
        for ticker, rows in by_ticker.items():
            rows = sorted(rows, key=lambda r: r["date"])
            closes = [r["close"] for r in rows]
            rets = []
            for i in range(1, len(closes)):
                if closes[i - 1] > 0:
                    rets.append(math.log(closes[i] / closes[i - 1]))
            sample = rets[-window:] if window > 0 else rets
            if len(sample) < 5:
                raise ToolError(
                    "insufficient_prices",
                    f"Not enough sample prices to compute monthly risk for {ticker}.",
                    recovery="Stop as blocked rather than inventing a risk number.",
                    details={"ticker": ticker, "observations": len(sample)},
                )
            mean = sum(sample) / len(sample)
            var = sum((x - mean) ** 2 for x in sample) / (len(sample) - 1)
            daily = math.sqrt(var)
            monthly = daily * math.sqrt(21) * 100.0
            risk[ticker] = {
                "monthly_risk_pct": round(monthly, 4),
                "window_days": len(sample),
                "observations": len(rets),
            }
        return {"ok": True, "data": risk}

    def _store(self, run_id):
        if not run_id or run_id != os.path.basename(str(run_id)):
            raise PermissionDenied("write_artifact", "Invalid run id.")
        return RunStore(self.runs_dir, run_id)

    def _tool_write_artifact(self, args):
        store = self._store(args.get("run_id"))
        name = args.get("name")
        try:
            version = store.write_artifact(name, args.get("payload"))
        except ValueError as exc:
            raise PermissionDenied("write_artifact", str(exc))
        return {"ok": True, "name": name, "version": version}

    def _tool_read_artifact(self, args):
        store = self._store(args.get("run_id"))
        try:
            record = store.read_artifact(args.get("name"))
        except (ValueError, FileNotFoundError) as exc:
            raise ToolError("artifact_missing", str(exc), recovery="Recompute the missing artifact.")
        return {"ok": True, "record": record}
