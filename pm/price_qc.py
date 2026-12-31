"""Flag stored closes that cannot support a trusted paper review.

This check does not overwrite stored prices. A close fails when source or
as-of is missing, or when a fetched market close for the same date differs.
"""
from datetime import date, timedelta

from pm.prices import get_price_source
from pm.retrieve import normalize_ticker

MATCH_TOLERANCE = 0.02


def _day(value):
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)[:10]


def check_ticker_close(store, ticker, market_closes=None):
    try:
        symbol = normalize_ticker(ticker)
    except ValueError:
        symbol = str(ticker or "").strip().upper()
    last = store.latest_close(symbol) or store.latest_close(ticker)
    fundamental = store.latest_fundamental(symbol) if hasattr(store, "latest_fundamental") else None
    result = {
        "ticker": symbol,
        "stored_ticker": ticker,
        "passed": False,
        "reasons": [],
    }
    if not last:
        result["reasons"].append("stored close is missing")
        if not fundamental:
            result["reasons"].append("stored fundamental is missing")
        return result
    day = _day(last["date"])
    provenance = store.load_price_provenance(last.get("ticker") or symbol, day) if hasattr(store, "load_price_provenance") else None
    result["date"] = day
    result["stored_close"] = last.get("close")
    result["source"] = None if not provenance else provenance.get("source")
    result["as_of"] = None if not provenance else provenance.get("as_of")
    if not result["source"] or not result["as_of"]:
        result["reasons"].append("stored close is missing source or as-of")
    market = None
    if market_closes is not None:
        market = market_closes.get(symbol) or market_closes.get(ticker)
    else:
        market = _fetch_market_close(symbol, day)
    result["market_close"] = market
    if market is None:
        result["reasons"].append("market close for the stored date was not available")
    elif last.get("close") is None or abs(float(last["close"]) - float(market)) > MATCH_TOLERANCE:
        result["reasons"].append(
            f"stored close {last.get('close')} does not match market close {market} on {day}"
        )
    if not fundamental:
        result["reasons"].append("stored fundamental is missing")
    result["passed"] = not result["reasons"]
    return result


def _fetch_market_close(ticker, day):
    source = get_price_source("yahoo")
    end = date.fromisoformat(day)
    start = end - timedelta(days=7)
    fetched = source.fetch_daily(ticker, start, end)
    for bar in fetched.get("bars") or []:
        bar_day = _day(bar.get("date"))
        if bar_day == day and bar.get("close") is not None:
            return float(bar["close"])
    return None


def review_price_qc(store, tickers, market_closes=None):
    rows = [check_ticker_close(store, ticker, market_closes=market_closes) for ticker in tickers]
    failed = [row for row in rows if not row["passed"]]
    return {
        "passed": not failed,
        "checked": len(rows),
        "failed": failed,
        "rows": rows,
        "note": "Stored prices were not overwritten. A failed check means the paper Sharpe is not trusted.",
    }
