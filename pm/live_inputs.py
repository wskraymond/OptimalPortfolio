"""Build decision inputs from Cassandra using free-data fundamentals.

Valuation is computed only when the required real inputs exist. Missing inputs
stay missing; they are not replaced with invented numbers.
"""
from datetime import date

from pm.marketstore import MarketStore

ETF_TICKERS = {"SPY", "QQQ", "GLD", "VOO", "IAU"}


def _field_value(fields, name):
    item = (fields or {}).get(name)
    if not item:
        return None
    return item.get("value")


def compute_valuation(ticker, price, fundamental, risk_free_pct):
    if ticker in ETF_TICKERS:
        nav = None
        source = None
        as_of = None
        if fundamental:
            fields = fundamental.get("fields") or {}
            nav = _field_value(fields, "nav")
            source = fundamental.get("source")
            as_of = fundamental.get("as_of")
        if nav is None:
            return {
                "available": False,
                "reason": "ETF NAV was not available from yfinance.info.navPrice. Yahoo chart metadata has no NAV field.",
                "source": source,
                "tried": ["yfinance.info.navPrice", "yahoo_chart_meta"],
                "approved": False,
            }
        nav = float(nav)
        return {
            "available": True,
            "fair_value": round(nav, 4),
            "method": "etf_nav_from_yfinance",
            "inputs": {"nav": nav, "price": price},
            "gap_pct": round((nav - float(price)) / float(price) * 100.0, 2) if price else None,
            "source": source or "yfinance",
            "as_of": as_of,
            "approved": False,
            "long_term_return_pct": None,
        }
    if not fundamental:
        return {"available": False, "reason": "No fundamental row in Cassandra.", "source": None, "approved": False}
    fields = fundamental.get("fields") or {}
    eps = _field_value(fields, "eps_diluted")
    equity = _field_value(fields, "equity")
    shares = _field_value(fields, "shares_outstanding")
    missing = []
    if risk_free_pct is None:
        missing.append("risk_free_rate")
    if price is None:
        missing.append("price")
    if missing:
        return {
            "available": False,
            "reason": "Missing real inputs: " + ", ".join(missing),
            "missing_fields": missing,
            "source": fundamental.get("source"),
            "as_of": fundamental.get("as_of"),
            "approved": False,
        }
    if eps is None or float(eps) <= 0:
        absent = ["eps_diluted"] if eps is None else []
        return {
            "available": False,
            "reason": "Diluted EPS is missing or not positive. Book-value fallback is not used because SEC share counts can refer to a different share class.",
            "missing_fields": absent or ["eps_diluted"],
            "source": fundamental.get("source"),
            "as_of": fundamental.get("as_of"),
            "approved": False,
        }
    eps = float(eps)
    # Earnings capitalization using FRED 10y plus a stated 4.5% equity premium.
    # This is a model output from real inputs, not an approved appraisal.
    rf = float(risk_free_pct) / 100.0
    premium = 0.045
    cap_rate = max(rf + premium, 0.06)
    fair = eps / cap_rate
    return {
        "available": True,
        "fair_value": round(fair, 4),
        "method": "eps_capitalized_with_fred_dgs10_plus_4_5pct_premium",
        "inputs": {
            "eps_diluted": eps,
            "risk_free_pct": risk_free_pct,
            "equity_premium": premium,
            "cap_rate": cap_rate,
            "price": price,
            "eps_end": (fields.get("eps_diluted") or {}).get("end"),
        },
        "gap_pct": round((fair - float(price)) / float(price) * 100.0, 2) if price else None,
        "source": fundamental.get("source"),
        "as_of": fundamental.get("as_of"),
        "approved": False,
        "long_term_return_pct": None,
    }


def historical_cagr(prices, years=3):
    if len(prices) < 2:
        return None
    last = prices[-1]
    target_days = int(years * 252)
    first = prices[-target_days] if len(prices) > target_days else prices[0]
    if not first["close"] or first["close"] <= 0 or last["close"] <= 0:
        return None
    span_years = max((date.fromisoformat(last["date"]) - date.fromisoformat(first["date"])).days / 365.25, 0.1)
    return round(((last["close"] / first["close"]) ** (1 / span_years) - 1) * 100.0, 2)


def load_live_bundle(store=None):
    own = store is None
    store = store or MarketStore()
    try:
        portfolio = store.load_portfolio()
        if not portfolio:
            raise RuntimeError("Cassandra Portfolio table is empty")
        macro = store.latest_macro("DGS10")
        rf = None if not macro else macro["value"]
        holdings = []
        prices = []
        valuations = {}
        events = []
        missing = []
        as_of_prices = []
        for row in portfolio:
            ticker = row["ticker"]
            series = store.load_prices(ticker)
            if len(series) < 30:
                missing.append(f"prices:{ticker}")
            prices.extend(series)
            last = series[-1]["close"] if series else row.get("price")
            qty = float(row.get("qty") or 0)
            market_value = float(row.get("market_value") or (qty * float(last or 0)))
            target = row.get("target_weight")
            holdings.append({
                "ticker": ticker,
                "qty": qty,
                "price": float(last or 0),
                "avg_cost": float(row.get("avg_cost") or 0),
                "market_value": market_value,
                "target_weight_pct": float(target) if target is not None else None,
                "position": row.get("position_type") or "Long",
                "account_id": row.get("account_id"),
            })
            if series:
                as_of_prices.append(series[-1]["date"])
            fundamental = store.latest_fundamental(ticker)
            valuation = compute_valuation(ticker, last, fundamental, rf)
            cagr = historical_cagr(series)
            if valuation.get("available"):
                valuation["long_term_return_pct"] = cagr
                valuations[ticker] = {
                    "fair_value": valuation["fair_value"],
                    "method": valuation["method"],
                    "long_term_return_pct": cagr,
                    "gap_pct": valuation.get("gap_pct"),
                    "source": valuation.get("source"),
                    "as_of": valuation.get("as_of"),
                    "inputs": valuation.get("inputs"),
                    "approved": False,
                }
            else:
                valuations[ticker] = {
                    "fair_value": None,
                    "method": "unavailable",
                    "reason": valuation.get("reason"),
                    "long_term_return_pct": cagr,
                    "source": valuation.get("source"),
                    "approved": False,
                    "available": False,
                }
                missing.append(f"valuation:{ticker}")
            for event in store.load_events(ticker):
                events.append(event)
            for news in store.load_news(ticker)[:5]:
                events.append(news)
        if any(h["target_weight_pct"] is None for h in holdings):
            missing.append("target_weights")
        return {
            "holdings": {
                "as_of": max(as_of_prices) if as_of_prices else None,
                "currency": "USD",
                "label": "Holdings loaded from Cassandra. Paper account if account_id is PAPER-CLOUD.",
                "holdings": holdings,
            },
            "prices": prices,
            "valuations": {
                "source": "computed_from_cassandra_free_data",
                "approved": False,
                "note": "Valuations are model outputs from free SEC/FRED/Yahoo inputs when those inputs exist. They are not approved appraisals and not a profit claim.",
                "valuations": valuations,
            },
            "events": {
                "source": "sec_submissions+yahoo_news_search",
                "events": events,
            },
            "policy": {
                "max_weight_pct": 25.0,
                "monthly_risk_high_pct": 8.0,
                "portfolio_monthly_risk_large_pct": 4.5,
                "rebalance_band_pct": 2.0,
                "weight_sum_tolerance": 0.5,
            },
            "macro": macro,
            "missing": missing,
            "data_source": "cassandra_free_data",
        }
    finally:
        if own:
            store.close()
