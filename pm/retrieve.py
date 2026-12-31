"""Generic ticker retriever.

One program fetches a typed ticker from the fixed free sources and writes the
rows into Cassandra with source and as-of time. It does not browse pages or
paste copied values. Missing fields stay missing.

    python3 -m pm.retrieve --ticker AAPL
"""
import argparse
import json
import os
import re
import sys
from datetime import date, timedelta

from pm.freedata import (
    fetch_peer_ev_ebitda,
    fetch_sec_events,
    fetch_sec_fundamentals,
    fetch_sec_profile,
    fetch_yahoo_nav,
    fetch_yahoo_news,
    fetch_yahoo_shares,
    fetch_yahoo_trailing_eps,
    load_sec_ticker_map,
    utc_now,
)
from pm.growth_valuation import classify_ticker
from pm.marketstore import MarketStore
from pm.prices import get_price_source
from pm.units import fetch_tesla_unit_history
from pm.vm_tools import VirtualManagerTools

TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,14}$")
ETF_TICKERS = {"SPY", "QQQ", "GLD", "VOO", "IAU"}
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
SEC_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
TESLA_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK0001318605.json"


def normalize_ticker(ticker):
    text = str(ticker or "").strip().upper().replace(" ", "-")
    if text in {"BRK.B", "BRKB", "BRK-B"}:
        text = "BRK-B"
    if not TICKER_RE.match(text):
        raise ValueError("Ticker must be letters, digits, dot, or hyphen.")
    return text


def default_fetchers():
    source = get_price_source(os.environ.get("OP_PRICE_SOURCE", "yahoo"))

    def fetch_prices(ticker, start, end):
        fetched = source.fetch_daily(ticker, start, end)
        fetched["source_url"] = YAHOO_CHART_URL.format(ticker=ticker)
        return fetched

    def fetch_fundamentals(ticker):
        if ticker in ETF_TICKERS:
            nav = fetch_yahoo_nav(ticker)
            return {
                "ticker": ticker,
                "source": "yfinance",
                "source_url": "https://query2.finance.yahoo.com/v10/finance/quoteSummary/" + ticker,
                "as_of": nav["as_of"],
                "fields": {
                    "nav": None if nav.get("nav") is None else {"value": nav["nav"], "source": "yfinance.navPrice"},
                },
                "missing_fields": nav.get("missing_fields") or [],
            }
        mapping = load_sec_ticker_map()
        cik_row = mapping.get(ticker.replace("-", ".")) or mapping.get(ticker)
        if ticker == "BRK-B":
            cik_row = mapping.get("BRK-B") or mapping.get("BRK.B")
        if not cik_row:
            return {
                "ticker": ticker,
                "source": None,
                "source_url": None,
                "as_of": utc_now(),
                "fields": {},
                "missing_fields": ["sec_cik"],
                "entity": None,
            }
        cik = cik_row["cik"]
        fundamentals = fetch_sec_fundamentals(ticker, cik)
        fundamentals["source_url"] = SEC_FACTS_URL.format(cik=f"{int(cik):010d}")
        try:
            profile = fetch_sec_profile(cik)
            fundamentals["sic"] = profile.get("sic")
            fundamentals["sic_description"] = profile.get("sic_description")
            fundamentals["profile_source_url"] = profile.get("source_url")
        except Exception as exc:
            fundamentals["sic"] = None
            fundamentals["sic_description"] = None
            fundamentals["profile_error"] = str(exc)
        shares = ((fundamentals.get("fields") or {}).get("shares_outstanding") or {}).get("value")
        if ticker == "BRK-B" or shares is None:
            yahoo_shares = fetch_yahoo_shares(ticker)
            if yahoo_shares.get("shares"):
                fundamentals["fields"]["shares_outstanding"] = {
                    "value": yahoo_shares["shares"],
                    "source": yahoo_shares["source"],
                    "label": "Share count from yfinance because the traded class count was missing or not comparable.",
                }
                fundamentals["missing_fields"] = [
                    name for name in (fundamentals.get("missing_fields") or []) if name != "shares_outstanding"
                ]
        if "eps_diluted" in (fundamentals.get("missing_fields") or []):
            yahoo_eps = fetch_yahoo_trailing_eps(ticker)
            if yahoo_eps.get("eps_diluted") is not None:
                fundamentals["fields"]["eps_diluted"] = {
                    "value": yahoo_eps["eps_diluted"],
                    "source": "yfinance.trailingEps",
                    "label": "trailing EPS used because SEC diluted EPS was missing",
                }
                fundamentals["missing_fields"] = [
                    name for name in fundamentals["missing_fields"] if name != "eps_diluted"
                ]
        return fundamentals

    def fetch_units(ticker):
        if ticker != "TSLA":
            return None
        history = fetch_tesla_unit_history()
        history["source_url"] = TESLA_SUBMISSIONS_URL
        return history

    def fetch_events(ticker):
        if ticker in ETF_TICKERS:
            return []
        mapping = load_sec_ticker_map()
        cik_row = mapping.get(ticker.replace("-", ".")) or mapping.get(ticker)
        if ticker == "BRK-B":
            cik_row = mapping.get("BRK-B") or mapping.get("BRK.B")
        if not cik_row:
            return []
        return fetch_sec_events(ticker, cik_row["cik"])

    def fetch_intraday(ticker):
        from pm.intraday import fetch_yahoo_intraday
        return fetch_yahoo_intraday(ticker)

    def fetch_peers(ticker, fundamentals):
        if ticker in ETF_TICKERS:
            return {"ok": False, "reason": "ETF valuation uses NAV, not peer EV/EBITDA.", "source": "yfinance.enterpriseToEbitda"}
        fields = (fundamentals or {}).get("fields") or {}
        shares = ((fields.get("shares_outstanding") or {}).get("value"))
        debt = ((fields.get("debt") or {}).get("value"))
        cash = ((fields.get("cash") or {}).get("value"))
        industry = classify_ticker(ticker, sic=(fundamentals or {}).get("sic"))
        peers = {
            "technology": ["AAPL", "MSFT", "GOOGL", "AVGO"],
            "retail_consumer": ["CL", "PG", "KO"],
            "automobile": ["TSLA", "TM", "GM", "F"],
            "finance": ["BRK-B", "JPM", "BAC", "WFC"],
            "general": [],
        }.get(industry.get("primary"), [])
        result = fetch_peer_ev_ebitda(ticker, peers, shares, debt, cash)
        result["source_url"] = "https://query2.finance.yahoo.com/v10/finance/quoteSummary/" + ticker
        return result

    return {
        "fetch_prices": fetch_prices,
        "fetch_fundamentals": fetch_fundamentals,
        "fetch_units": fetch_units,
        "fetch_events": fetch_events,
        "fetch_news": fetch_yahoo_news,
        "fetch_intraday": fetch_intraday,
        "fetch_peers": fetch_peers,
    }


def retrieve_and_store(ticker, store, years=6, fetchers=None, include_intraday=False):
    ticker = normalize_ticker(ticker)
    fetchers = fetchers or default_fetchers()
    tools = VirtualManagerTools(store)
    store.ensure_stock(ticker)
    end = date.today()
    start = end - timedelta(days=int(years * 365) + 10)
    report = {
        "ticker": ticker,
        "agent_collected": False,
        "prices": None,
        "fundamentals": None,
        "units": None,
        "events": None,
        "news": None,
        "intraday": None,
        "missing": [],
        "errors": [],
    }

    try:
        fetched = fetchers["fetch_prices"](ticker, start, end)
        inserted = updated = skipped = 0
        for bar in fetched.get("bars") or []:
            written = tools.call("write_daily_close", {
                "ticker": ticker,
                "date": bar["date"].isoformat() if hasattr(bar["date"], "isoformat") else str(bar["date"]),
                "close": bar["close"],
                "high": bar.get("high"),
                "low": bar.get("low"),
                "source": bar.get("source") or fetched.get("source"),
                "as_of": bar.get("as_of") or fetched.get("as_of"),
            })
            status = written.get("status")
            if status == "inserted":
                inserted += 1
            elif status == "updated":
                updated += 1
            else:
                skipped += 1
        for div in fetched.get("dividends") or []:
            store.upsert_dividend(div)
        bars = fetched.get("bars") or []
        last = bars[-1] if bars else None
        report["prices"] = {
            "bars": len(bars),
            "inserted": inserted,
            "updated": updated,
            "skipped": skipped,
            "source": fetched.get("source"),
            "source_url": fetched.get("source_url") or YAHOO_CHART_URL.format(ticker=ticker),
            "as_of": fetched.get("as_of"),
            "last_date": None if not last else (last["date"].isoformat() if hasattr(last["date"], "isoformat") else str(last["date"])),
            "last_close": None if not last else last.get("close"),
        }
        if not bars:
            report["missing"].append("prices")
    except Exception as exc:
        report["errors"].append({"step": "prices", "error": str(exc)})
        report["missing"].append("prices")

    try:
        fundamentals = fetchers["fetch_fundamentals"](ticker)
        if fundamentals and fundamentals.get("source"):
            tools.call("write_fundamental_fields", {
                "ticker": ticker,
                "fields": fundamentals.get("fields") or {},
                "source": fundamentals.get("source"),
                "as_of": fundamentals.get("as_of") or utc_now(),
                "missing_fields": fundamentals.get("missing_fields") or [],
            })
            stored = store.latest_fundamental(ticker) or {}
            stored.update({
                "ticker": ticker,
                "cik": fundamentals.get("cik"),
                "entity": fundamentals.get("entity"),
                "source": fundamentals.get("source"),
                "source_url": fundamentals.get("source_url"),
                "as_of": fundamentals.get("as_of"),
                "fields": fundamentals.get("fields") or {},
                "missing_fields": fundamentals.get("missing_fields") or [],
                "sic": fundamentals.get("sic"),
                "sic_description": fundamentals.get("sic_description"),
                "profile_source_url": fundamentals.get("profile_source_url"),
            })
            if fetchers.get("fetch_peers"):
                try:
                    stored["peer_ev_ebitda"] = fetchers["fetch_peers"](ticker, stored)
                except Exception as exc:
                    stored["peer_ev_ebitda"] = {
                        "ok": False,
                        "reason": str(exc),
                        "source": "yfinance.enterpriseToEbitda",
                        "as_of": utc_now(),
                    }
            store.insert_fundamental(stored)
            report["fundamentals"] = {
                "source": stored.get("source"),
                "source_url": stored.get("source_url"),
                "as_of": stored.get("as_of"),
                "entity": stored.get("entity"),
                "missing_fields": stored.get("missing_fields") or [],
            }
            for name in stored.get("missing_fields") or []:
                report["missing"].append("fundamental:" + name)
        else:
            report["missing"].append("fundamentals")
    except Exception as exc:
        report["errors"].append({"step": "fundamentals", "error": str(exc)})
        report["missing"].append("fundamentals")

    try:
        history = fetchers["fetch_units"](ticker) if ticker == "TSLA" else None
        if history:
            written = 0
            for row in history.get("quarters") or []:
                tools.call("write_unit_observation", {
                    "ticker": ticker,
                    "period_end": row["end"],
                    "production": row["production"],
                    "deliveries": row["deliveries"],
                    "source": row.get("source") or history.get("source"),
                    "as_of": row.get("as_of") or history.get("as_of"),
                    "filed": row.get("filed"),
                })
                written += 1
            for row in history.get("production_fy") or []:
                delivery = next((item for item in (history.get("delivery_fy") or []) if item.get("end") == row.get("end")), None)
                if not delivery or delivery.get("value") is None:
                    report["missing"].append("unit_deliveries:" + str(row.get("end")))
                    continue
                tools.call("write_unit_observation", {
                    "ticker": ticker,
                    "period_end": str(row["end"])[:4] + "-FY",
                    "production": row["value"],
                    "deliveries": delivery.get("value"),
                    "source": row.get("source") or history.get("source"),
                    "as_of": history.get("as_of"),
                    "filed": row.get("filed"),
                })
                written += 1
            report["units"] = {
                "rows": written,
                "source": history.get("source"),
                "source_url": history.get("source_url") or TESLA_SUBMISSIONS_URL,
                "as_of": history.get("as_of"),
            }
        elif ticker == "TSLA":
            report["missing"].append("units")
    except Exception as exc:
        report["errors"].append({"step": "units", "error": str(exc)})
        report["missing"].append("units")

    try:
        events = fetchers["fetch_events"](ticker) or []
        for event in events:
            tools.call("write_company_event", event)
        report["events"] = {"count": len(events), "source": "sec_submissions"}
    except Exception as exc:
        report["errors"].append({"step": "events", "error": str(exc)})
        report["missing"].append("events")

    try:
        news = fetchers["fetch_news"](ticker) or []
        for item in news:
            tools.call("write_news_item", item)
        report["news"] = {"count": len(news), "source": "yahoo_news_search"}
    except Exception as exc:
        report["errors"].append({"step": "news", "error": str(exc)})
        report["missing"].append("news")

    if include_intraday:
        try:
            fetched = fetchers["fetch_intraday"](ticker) or {}
            written = 0
            for bar in fetched.get("bars") or []:
                tools.call("write_intraday_bar", bar)
                written += 1
            report["intraday"] = {
                "bars": written,
                "source": fetched.get("source"),
                "as_of": fetched.get("as_of"),
            }
        except Exception as exc:
            report["errors"].append({"step": "intraday", "error": str(exc)})
            report["missing"].append("intraday")

    report["stored"] = stored_snapshot(store, ticker)
    return report


def stored_snapshot(store, ticker):
    ticker = normalize_ticker(ticker)
    last = store.latest_close(ticker)
    provenance = None
    if last:
        day = last["date"].isoformat() if hasattr(last["date"], "isoformat") else str(last["date"])
        provenance = store.load_price_provenance(ticker, day)
        last = {"date": day, "close": last["close"]}
    fundamental = store.latest_fundamental(ticker)
    units = store.load_unit_observations(ticker) if hasattr(store, "load_unit_observations") else []
    return {
        "ticker": ticker,
        "price": None if not last else {
            "date": last["date"],
            "close": last["close"],
            "source": None if not provenance else provenance.get("source"),
            "as_of": None if not provenance else provenance.get("as_of"),
        },
        "fundamental": None if not fundamental else {
            "source": fundamental.get("source"),
            "source_url": fundamental.get("source_url"),
            "as_of": fundamental.get("as_of"),
            "entity": fundamental.get("entity"),
            "missing_fields": fundamental.get("missing_fields") or [],
            "fields": fundamental.get("fields") or {},
            "sic": fundamental.get("sic"),
            "sic_description": fundamental.get("sic_description"),
            "peer_ev_ebitda": fundamental.get("peer_ev_ebitda"),
        },
        "units": [
            {
                "period_end": row.get("period_end"),
                "production": row.get("production"),
                "deliveries": row.get("deliveries"),
                "source": row.get("source"),
                "as_of": row.get("as_of"),
            }
            for row in units[-8:]
        ],
    }


def run_ticker_action(
    ticker,
    mode="retrieve",
    store=None,
    fetchers=None,
    years=6,
    include_intraday=False,
    families=None,
    models=None,
    save_choice=False,
):
    """Run retrieve, statements, or stored valuation without an agent wrapper."""
    from pm.statements import analyze_statements
    from pm.ticker_valuation import value_from_store

    if mode not in ("retrieve", "statements", "valuation"):
        raise ValueError("mode must be retrieve, statements, or valuation")
    normalized = normalize_ticker(ticker)
    own_store = store is None
    if store is None:
        store = MarketStore()
    try:
        if mode == "valuation":
            result = value_from_store(
                normalized,
                store,
                families=families,
                models=models,
                save=save_choice,
            )
            result["mode"] = mode
            result["agent_collected"] = False
            return result

        from pm.macro import ensure_dgs10
        retrieved = retrieve_and_store(
            normalized,
            store,
            years=years,
            fetchers=fetchers,
            include_intraday=include_intraday,
        )
        try:
            macro = ensure_dgs10(store)
        except Exception as exc:
            macro = None
            retrieved.setdefault("errors", []).append({"step": "fred_dgs10", "error": str(exc)})
            retrieved.setdefault("missing", []).append("fred_dgs10")
        retrieved["macro"] = macro
        stored = stored_snapshot(store, normalized)
        payload = {
            "ticker": normalized,
            "mode": mode,
            "agent_collected": False,
            "refetched": True,
            "retrieve": retrieved,
            "stored": stored,
            "prices": retrieved.get("prices"),
            "fundamentals": retrieved.get("fundamentals"),
            "units": retrieved.get("units"),
            "missing": retrieved.get("missing") or [],
        }
        if mode == "statements":
            fundamental = store.latest_fundamental(normalized)
            payload["statements"] = fundamental
            payload["analysis"] = analyze_statements(fundamental)
        return payload
    finally:
        if own_store and store is not None:
            store.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Retrieve one ticker from the fixed free sources into Cassandra.")
    parser.add_argument("--ticker", required=True)
    parser.add_argument("--years", type=int, default=6)
    parser.add_argument("--mode", default="retrieve", choices=("retrieve", "statements", "valuation"))
    args = parser.parse_args(argv)
    result = run_ticker_action(args.ticker, mode=args.mode, years=args.years)
    print(json.dumps(result, indent=2, default=str))
    if args.mode == "valuation" and not result.get("available", True) and result.get("reason"):
        return 1
    if args.mode != "valuation" and not (result.get("stored") or {}).get("price"):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
