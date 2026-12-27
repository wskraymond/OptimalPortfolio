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


def compute_valuation(ticker, price, fundamental, risk_free_pct, rules=None):
    rules = rules or {}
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
                "reliable_for_trade": False,
                "reason": "ETF NAV was not available from yfinance.info.navPrice. Yahoo chart metadata has no NAV field.",
                "source": source,
                "tried": ["yfinance.info.navPrice", "yahoo_chart_meta"],
                "approved": False,
            }
        nav = float(nav)
        return {
            "available": True,
            "reliable_for_trade": True,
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
    eps_fp = (fields.get("eps_diluted") or {}).get("fp")
    # Earnings capitalization using FRED 10y plus a stated 4.5% equity premium.
    # This is a zero-growth model: fair P/E = 1 / cap_rate. It is not comparable
    # to a market price that embeds growth, and a quarterly EPS must not be
    # capitalized as if it were annual.
    rf = float(risk_free_pct) / 100.0
    premium = 0.045
    cap_rate = max(rf + premium, 0.06)
    fair = eps / cap_rate
    implied_pe = round(1.0 / cap_rate, 2)
    market_pe = round(float(price) / eps, 2) if price and eps else None
    period_ok = eps_fp in (None, "FY") or (fields.get("eps_diluted") or {}).get("source") == "yfinance.trailingEps"
    reason = (
        f"Zero-growth capitalization fair value {fair:.2f} uses EPS {eps} and cap rate {cap_rate:.4f}, "
        f"which implies P/E {implied_pe}. Market P/E is {market_pe}. "
        f"EPS period is {eps_fp or 'trailing'}. This figure is not comparable to market price and is not a sell signal."
    )
    if not period_ok:
        reason = (
            f"EPS {eps} is period {eps_fp}, not annual. Capitalizing a quarterly or year-to-date EPS "
            f"understates annual earnings. Diagnostic fair value {fair:.2f} is not a sell signal."
        )
    inputs = {
        "eps_diluted": eps,
        "eps_fp": eps_fp,
        "risk_free_pct": risk_free_pct,
        "equity_premium": premium,
        "cap_rate": cap_rate,
        "implied_fair_pe": implied_pe,
        "market_pe": market_pe,
        "price": price,
        "eps_end": (fields.get("eps_diluted") or {}).get("end"),
    }
    if rules.get("use_unreliable_stock_valuation"):
        return {
            "available": True,
            "reliable_for_trade": True,
            "fair_value": round(fair, 4),
            "diagnostic_fair_value": round(fair, 4),
            "method": "eps_capitalized_with_fred_dgs10_plus_4_5pct_premium",
            "reason": "Legacy rule: unreliable zero-growth fair value is still used as a trade signal.",
            "inputs": inputs,
            "gap_pct": round((fair - float(price)) / float(price) * 100.0, 2) if price else None,
            "source": fundamental.get("source"),
            "as_of": fundamental.get("as_of"),
            "approved": False,
            "long_term_return_pct": None,
        }
    return {
        "available": False,
        "reliable_for_trade": False,
        "fair_value": None,
        "diagnostic_fair_value": round(fair, 4),
        "method": "eps_capitalized_with_fred_dgs10_plus_4_5pct_premium",
        "reason": reason,
        "inputs": inputs,
        "gap_pct": None,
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


def load_live_bundle(store=None, rules=None):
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
            valuation = compute_valuation(ticker, last, fundamental, rf, rules=rules)
            cagr = historical_cagr(series)
            valuation["long_term_return_pct"] = cagr
            reliable = bool(valuation.get("reliable_for_trade") and valuation.get("available"))
            valuations[ticker] = {
                "fair_value": valuation.get("fair_value") if reliable else None,
                "diagnostic_fair_value": valuation.get("diagnostic_fair_value"),
                "method": valuation.get("method") if reliable else "unavailable",
                "long_term_return_pct": cagr,
                "gap_pct": valuation.get("gap_pct") if reliable else None,
                "reason": valuation.get("reason"),
                "source": valuation.get("source"),
                "as_of": valuation.get("as_of"),
                "inputs": valuation.get("inputs"),
                "approved": False,
                "available": reliable,
                "reliable_for_trade": reliable,
            }
            if not reliable:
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
