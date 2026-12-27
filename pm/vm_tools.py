"""Narrow Cassandra write tools for the virtual portfolio manager.

Interactive Brokers, when connected later, supplies historical stock prices only.
Everything else the manager needs is written through these tools from free
sources or from data the manager fetched. The tools do not log in to IB, do not
place trades, and do not overwrite unrelated rows.
"""
from datetime import datetime, timezone

from pm.errors import PermissionDenied, ToolError
from pm.marketstore import MarketStore

ALLOWED_WRITE_TOOLS = (
    "write_daily_close",
    "write_fundamental_fields",
    "write_macro_observation",
    "write_company_event",
    "write_news_item",
    "write_unit_observation",
    "write_intraday_bar",
)
FORBIDDEN_WRITE_TOOLS = (
    "place_trade",
    "ib_login",
    "bank_login",
    "overwrite_holdings",
    "run_shell",
)


def _require(args, names):
    missing = [name for name in names if args.get(name) in (None, "")]
    if missing:
        raise ToolError(
            "missing_argument",
            "Missing required fields: " + ", ".join(missing),
            recovery="Call the tool again with ticker/date/value, source, and as-of time.",
        )


class VirtualManagerTools:
    def __init__(self, store=None):
        self.store = store
        self._own_store = store is None

    def _store(self):
        if self.store is None:
            self.store = MarketStore()
        return self.store

    def close(self):
        if self._own_store and self.store is not None:
            self.store.close()
            self.store = None

    def call(self, name, args=None):
        args = args or {}
        if name in FORBIDDEN_WRITE_TOOLS:
            raise PermissionDenied(name)
        if name not in ALLOWED_WRITE_TOOLS:
            raise ToolError(
                "unknown_tool",
                f"Tool '{name}' is not allowed.",
                recovery="Call only the virtual-manager write tools.",
                details={"tool": name, "allowed_tools": list(ALLOWED_WRITE_TOOLS)},
            )
        return getattr(self, "_tool_" + name)(args)

    def _tool_write_daily_close(self, args):
        _require(args, ("ticker", "date", "close", "source", "as_of"))
        close = float(args["close"])
        if close <= 0:
            raise ToolError("invalid_close", "Daily close must be positive.", recovery="Write a real fetched close.")
        status = self._store().write_close_row(
            ticker=str(args["ticker"]).upper(),
            day=str(args["date"])[:10],
            close=close,
            source=str(args["source"]),
            as_of=args["as_of"],
            high=args.get("high"),
            low=args.get("low"),
        )
        stored = self._store().load_close(str(args["ticker"]).upper(), str(args["date"])[:10])
        provenance = self._store().load_price_provenance(str(args["ticker"]).upper(), str(args["date"])[:10])
        return {
            "ok": True,
            "tool": "write_daily_close",
            "status": status,
            "ticker": str(args["ticker"]).upper(),
            "date": str(args["date"])[:10],
            "close": None if not stored else stored["close"],
            "source": None if not provenance else provenance.get("source"),
            "as_of": None if not provenance else provenance.get("as_of"),
        }

    def _tool_write_fundamental_fields(self, args):
        _require(args, ("ticker", "fields", "source", "as_of"))
        payload = {
            "ticker": str(args["ticker"]).upper(),
            "source": str(args["source"]),
            "as_of": args["as_of"],
            "fields": dict(args["fields"] or {}),
            "missing_fields": list(args.get("missing_fields") or []),
        }
        self._store().insert_fundamental(payload)
        return {
            "ok": True,
            "tool": "write_fundamental_fields",
            "ticker": payload["ticker"],
            "source": payload["source"],
            "as_of": payload["as_of"],
            "fields": sorted(payload["fields"]),
        }

    def _tool_write_macro_observation(self, args):
        _require(args, ("series_id", "obs_date", "value", "source", "as_of"))
        self._store().insert_macro_row(
            str(args["series_id"]),
            str(args["obs_date"]),
            float(args["value"]),
            str(args["source"]),
            args["as_of"],
        )
        return {
            "ok": True,
            "tool": "write_macro_observation",
            "series_id": str(args["series_id"]),
            "obs_date": str(args["obs_date"]),
            "value": float(args["value"]),
            "source": str(args["source"]),
            "as_of": args["as_of"],
        }

    def _tool_write_company_event(self, args):
        _require(args, ("ticker", "id", "source", "as_of"))
        event = dict(args)
        event["ticker"] = str(args["ticker"]).upper()
        self._store().insert_event(event)
        return {"ok": True, "tool": "write_company_event", "ticker": event["ticker"], "id": event["id"]}

    def _tool_write_unit_observation(self, args):
        _require(args, ("ticker", "period_end", "production", "deliveries", "source", "as_of"))
        row = {
            "ticker": str(args["ticker"]).upper(),
            "period_end": str(args["period_end"]),
            "production": float(args["production"]),
            "deliveries": float(args["deliveries"]),
            "source": str(args["source"]),
            "as_of": args["as_of"],
            "filed": args.get("filed"),
        }
        self._store().insert_unit_observation(row)
        return {"ok": True, "tool": "write_unit_observation", "ticker": row["ticker"], "period_end": row["period_end"], "source": row["source"], "as_of": row["as_of"]}

    def _tool_write_intraday_bar(self, args):
        _require(args, ("ticker", "ts", "close", "source", "as_of"))
        bar = {
            "ticker": str(args["ticker"]).upper(),
            "ts": str(args["ts"]),
            "close": float(args["close"]),
            "source": str(args["source"]),
            "as_of": args["as_of"],
        }
        self._store().insert_intraday_bar(bar)
        return {"ok": True, "tool": "write_intraday_bar", "ticker": bar["ticker"], "ts": bar["ts"], "source": bar["source"], "as_of": bar["as_of"]}

    def _tool_write_news_item(self, args):
        _require(args, ("ticker", "id", "source", "as_of"))
        item = dict(args)
        item["ticker"] = str(args["ticker"]).upper()
        self._store().insert_news(item)
        return {"ok": True, "tool": "write_news_item", "ticker": item["ticker"], "id": item["id"]}


def main(argv=None):
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Virtual-manager Cassandra write tools.")
    parser.add_argument("tool", choices=ALLOWED_WRITE_TOOLS)
    parser.add_argument("--period-end", dest="period_end")
    parser.add_argument("--production", type=float)
    parser.add_argument("--deliveries", type=float)
    parser.add_argument("--ts")
    parser.add_argument("--ticker")
    parser.add_argument("--date")
    parser.add_argument("--close", type=float)
    parser.add_argument("--source", required=True)
    parser.add_argument("--as-of", dest="as_of", default=datetime.now(timezone.utc).isoformat())
    parser.add_argument("--fields-json")
    parser.add_argument("--series-id")
    parser.add_argument("--obs-date")
    parser.add_argument("--value", type=float)
    parser.add_argument("--id")
    parser.add_argument("--text")
    args = parser.parse_args(argv)
    payload = {
        "ticker": args.ticker,
        "date": args.date,
        "close": args.close,
        "source": args.source,
        "as_of": args.as_of,
        "series_id": args.series_id,
        "obs_date": args.obs_date,
        "value": args.value,
        "id": args.id,
        "text": args.text,
        "period_end": args.period_end,
        "production": args.production,
        "deliveries": args.deliveries,
        "ts": args.ts,
    }
    if args.fields_json:
        payload["fields"] = json.loads(args.fields_json)
    tools = VirtualManagerTools()
    try:
        print(json.dumps(tools.call(args.tool, payload), indent=2, default=str))
    finally:
        tools.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
