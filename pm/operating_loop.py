"""Second loop: virtual manager paper-trades using platform outputs.

Reads Cassandra prices, valuations, and the decision producer. Writes paper
fills, marks, and a quarterly review. Does not send broker orders.
"""
import json
import math
import os
from datetime import datetime, timezone

from pm.live_inputs import historical_cagr, load_live_bundle
from pm.marketstore import MarketStore
from pm.paper import (
    PaperBook,
    clear_paper_history,
    ensure_paper_tables,
    latest_prices_as_of,
    load_paper_history,
    mark_book_from_cassandra,
    persist_paper_state,
)
from pm.producer import produce_decision

BENCHMARK = "SPY"
START_CASH = 100000.0
LAG_RETURN = 0.02
VERSION_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_version.json")
LEGACY_RULES = {
    "use_unreliable_stock_valuation": True,
    "weekly_step": 0.5,
}
IMPROVED_RULES = {
    "use_unreliable_stock_valuation": False,
    "use_growth_valuation": False,
    "weekly_step": 0.5,
}
GROWTH_RULES = {
    "use_unreliable_stock_valuation": False,
    "use_growth_valuation": True,
    "require_workbook_reconciliation": True,
    "weekly_step": 0.5,
}
REGRESSED_RULES = {
    "use_unreliable_stock_valuation": False,
    "use_growth_valuation": True,
    "require_workbook_reconciliation": False,
    "weekly_step": 0.5,
}


def current_version():
    if os.path.isfile(VERSION_PATH):
        with open(VERSION_PATH, encoding="utf-8") as f:
            payload = json.load(f)
    else:
        payload = {"version_id": "platform-0.1.0", "notes": "Initial platform version for the paper operating loop."}
    payload.setdefault("rules", dict(LEGACY_RULES))
    return payload


def write_version(payload):
    with open(VERSION_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
        f.write("\n")


def _week_ends(dates):
    weeks = []
    last_key = None
    for day in dates:
        key = datetime.fromisoformat(day).isocalendar()[:2]
        if last_key is None:
            last_key = key
            weeks.append(day)
            continue
        if key != last_key:
            weeks.append(day)
            last_key = key
        else:
            weeks[-1] = day
    return weeks


def _sharpe(navs):
    if len(navs) < 3:
        return None
    rets = []
    for i in range(1, len(navs)):
        if navs[i - 1] > 0:
            rets.append(navs[i] / navs[i - 1] - 1.0)
    if len(rets) < 2:
        return None
    mean = sum(rets) / len(rets)
    var = sum((x - mean) ** 2 for x in rets) / (len(rets) - 1)
    if var <= 0:
        return None
    return (mean / math.sqrt(var)) * math.sqrt(52)


def _target_weights_as_of(store, bundle, as_of):
    holdings = []
    prices = []
    valuations = {}
    risk = {}
    for row in bundle["holdings"]["holdings"]:
        ticker = row["ticker"]
        series = [p for p in store.load_prices(ticker) if p["date"] <= as_of]
        if len(series) < 22:
            continue
        prices.extend(series)
        last = float(series[-1]["close"])
        holdings.append({
            "ticker": ticker,
            "qty": 1,
            "price": last,
            "avg_cost": last,
            "market_value": last,
            "target_weight_pct": row.get("target_weight_pct"),
            "position": "Long",
        })
        valuations[ticker] = dict((bundle["valuations"]["valuations"] or {}).get(ticker) or {})
        if ticker not in {"SPY", "QQQ", "GLD", "VOO", "IAU"} and (bundle.get("rules") or {}).get("use_growth_valuation", True):
            from pm.growth_valuation import value_stock
            from pm.live_inputs import fundamentals_as_of, growth_inputs_from_store
            fundamental = fundamentals_as_of(store.latest_fundamental(ticker), as_of)
            spy_series = [p for p in store.load_prices("SPY") if p["date"] <= as_of]
            rf = None if not store.latest_macro("DGS10") else store.latest_macro("DGS10")["value"]
            inputs = growth_inputs_from_store(ticker, last, fundamental, rf, series, spy_series)
            inputs["require_workbook_reconciliation"] = (bundle.get("rules") or {}).get("require_workbook_reconciliation", True)
            growth = value_stock(inputs)
            reliable = bool(growth.get("reliable_for_trade") and growth.get("available"))
            valuations[ticker] = {
                "fair_value": growth.get("fair_value") if reliable else None,
                "diagnostic_fair_value": growth.get("diagnostic_fair_value"),
                "gap_pct": growth.get("gap_pct") if reliable else None,
                "reliable_for_trade": reliable,
                "available": reliable,
                "method": growth.get("method") if reliable else "unavailable",
                "as_of_fundamentals": as_of,
            }
        valuations[ticker]["long_term_return_pct"] = historical_cagr(series)
        closes = [p["close"] for p in series]
        rets = []
        for i in range(1, len(closes)):
            if closes[i - 1] > 0:
                rets.append(math.log(closes[i] / closes[i - 1]))
        sample = rets[-21:]
        if len(sample) >= 5:
            mean = sum(sample) / len(sample)
            var = sum((x - mean) ** 2 for x in sample) / (len(sample) - 1)
            risk[ticker] = {"monthly_risk_pct": math.sqrt(var) * math.sqrt(21) * 100.0}
    if not holdings:
        return {}
    inputs = {
        "holdings": {"holdings": holdings, "as_of": as_of},
        "valuations": {"valuations": valuations, "source": "computed_from_cassandra_free_data"},
        "events": {"events": []},
        "risk": risk,
        "policy": bundle["policy"],
        "data_source": "cassandra_free_data",
    }
    draft = produce_decision("evidence_draft", inputs)
    return {card["ticker"]: card["suggested_weight_pct"] / 100.0 for card in draft["decision_cards"]}


def _rebalance(book, targets, prices, as_of, reason, full, weekly_step):
    nav = book.market_value(prices)
    if nav <= 0 or not targets:
        return
    # Weekly trades move partway to target. Quarterly rebalance goes all the way.
    step = 1.0 if full else float(weekly_step)
    current_values = {}
    for ticker, px in prices.items():
        qty = (book.positions.get(ticker) or {}).get("qty") or 0
        current_values[ticker] = qty * px
    for ticker, target_w in targets.items():
        px = prices.get(ticker)
        if not px:
            continue
        desired = nav * float(target_w)
        current = current_values.get(ticker, 0.0)
        delta = (desired - current) * step
        qty = int(abs(delta) // px)
        if qty <= 0:
            continue
        side = "buy" if delta > 0 else "sell"
        book.fill(ticker, side, qty, px, as_of, reason)


def _period_returns(navs):
    out = []
    for i in range(1, len(navs)):
        if navs[i - 1]:
            out.append(navs[i] / navs[i - 1] - 1.0)
    return out


def _volatility(navs):
    rets = _period_returns(navs)
    if len(rets) < 2:
        return None
    mean = sum(rets) / len(rets)
    var = sum((x - mean) ** 2 for x in rets) / (len(rets) - 1)
    return math.sqrt(var)


def _max_drawdown(navs):
    if not navs:
        return None
    peak = navs[0]
    worst = 0.0
    for nav in navs:
        if nav > peak:
            peak = nav
        if peak:
            worst = min(worst, nav / peak - 1.0)
    return worst


def _active_stats(paper_navs, spy_navs):
    paper = _period_returns(paper_navs)
    market = _period_returns(spy_navs)
    n = min(len(paper), len(market))
    if n < 2:
        return None, None, None
    active = [paper[i] - market[i] for i in range(n)]
    mean = sum(active) / n
    var = sum((x - mean) ** 2 for x in active) / (n - 1)
    tracking = math.sqrt(var)
    info = None if tracking == 0 else mean / tracking
    active_return = None
    if paper_navs and spy_navs and paper_navs[0] and spy_navs[0]:
        active_return = (paper_navs[-1] / paper_navs[0] - 1.0) - (spy_navs[-1] / spy_navs[0] - 1.0)
    return active_return, tracking, info


def _review_from_marks(week_dates, marks, spy_navs, book, version, rules):
    paper_navs = [m["nav"] for m in marks]
    paper_return = (paper_navs[-1] / paper_navs[0] - 1.0) if paper_navs and paper_navs[0] else None
    market_return = (spy_navs[-1] / spy_navs[0] - 1.0) if spy_navs and spy_navs[0] else None
    paper_sharpe = _sharpe(paper_navs)
    market_sharpe = _sharpe(spy_navs)
    active_return, tracking_error, information_ratio = _active_stats(paper_navs, spy_navs)
    paper_volatility = _volatility(paper_navs)
    paper_drawdown = _max_drawdown(paper_navs)
    lagged = False
    reasons = []
    if paper_return is not None and market_return is not None and paper_return < market_return - LAG_RETURN:
        lagged = True
        reasons.append(
            f"Paper return {paper_return:.4f} lagged {BENCHMARK} return {market_return:.4f} by more than {LAG_RETURN:.2%}."
        )
    if paper_sharpe is not None and market_sharpe is not None and paper_sharpe < market_sharpe:
        lagged = True
        reasons.append(
            f"Paper Sharpe {paper_sharpe:.4f} was below {BENCHMARK} Sharpe {market_sharpe:.4f}."
        )
    return {
        "quarter_end": week_dates[-1],
        "weeks": len(week_dates),
        "paper_start_nav": paper_navs[0] if paper_navs else None,
        "paper_end_nav": paper_navs[-1] if paper_navs else None,
        "paper_return": paper_return,
        "paper_sharpe": paper_sharpe,
        "market_benchmark": BENCHMARK,
        "market_return": market_return,
        "market_sharpe": market_sharpe,
        "active_return": active_return,
        "tracking_error": tracking_error,
        "information_ratio": information_ratio,
        "paper_volatility": paper_volatility,
        "paper_max_drawdown": paper_drawdown,
        "beat_market": None if paper_return is None or market_return is None else paper_return > market_return,
        "improvement_triggered": lagged,
        "findings": reasons,
        "platform_version": version["version_id"],
        "rules": dict(rules),
        "fill_count": len(book.fills),
        "notes": [
            "Paper execution only. No broker orders were sent.",
            "No profit is claimed.",
            "Valuations used in weekly targets use fundamentals filed on or before that paper week.",
        ],
    }


def run_paper_quarter(store, version, weeks=13):
    rules = dict(version.get("rules") or LEGACY_RULES)
    bundle = load_live_bundle(store, rules=rules)
    tickers = [row["ticker"] for row in bundle["holdings"]["holdings"]]
    if BENCHMARK not in tickers:
        tickers.append(BENCHMARK)
    spy = store.load_prices(BENCHMARK)
    if len(spy) < 80:
        raise RuntimeError("Not enough Cassandra prices for a quarterly paper review")
    from pm.price_qc import review_price_qc
    qc = review_price_qc(store, list(dict.fromkeys(tickers)))
    if not qc.get("passed"):
        book = PaperBook(cash=START_CASH)
        review = {
            "quarter_end": None,
            "weeks": 0,
            "paper_return": None,
            "paper_sharpe": None,
            "market_benchmark": BENCHMARK,
            "market_return": None,
            "market_sharpe": None,
            "improvement_triggered": False,
            "review_trusted": False,
            "price_qc": qc,
            "fill_count": 0,
            "findings": ["Price QC failed before any paper trade. Untrusted prices were not used for fills."],
            "platform_version": version["version_id"],
            "rules": dict(rules),
            "notes": [
                "Paper execution only. No broker orders were sent.",
                "No profit is claimed.",
                "Paper fills from untrusted prices are not a result.",
            ],
        }
        return {"bundle": bundle, "book": book, "marks": [], "review": review, "week_dates": []}
    dates = [row["date"] for row in spy]
    week_dates = _week_ends(dates)[-weeks:]
    book = PaperBook(cash=START_CASH)
    marks = []
    spy_navs = []
    spy_start = None
    weekly_step = float(rules.get("weekly_step") or 0.5)
    for i, as_of in enumerate(week_dates):
        prices = latest_prices_as_of(store, tickers, as_of)
        targets = _target_weights_as_of(store, bundle, as_of)
        quarterly = (i == 0) or (i == len(week_dates) - 1) or (i % 13 == 0)
        reason = "quarterly_rebalance" if quarterly else "weekly_trade"
        _rebalance(book, targets, prices, as_of, reason, full=quarterly, weekly_step=weekly_step)
        mark = mark_book_from_cassandra(store, book, as_of)
        mark["targets"] = targets
        mark["platform_version"] = version["version_id"]
        marks.append(mark)
        spy_px = prices.get(BENCHMARK)
        if spy_px:
            if spy_start is None:
                spy_start = spy_px
            spy_navs.append(START_CASH * (spy_px / spy_start))
    review = _review_from_marks(week_dates, marks, spy_navs, book, version, rules)
    unreliable = [
        ticker
        for ticker, val in (bundle["valuations"]["valuations"] or {}).items()
        if ticker not in {"SPY", "QQQ", "GLD", "VOO", "IAU"} and not (val or {}).get("reliable_for_trade")
    ]
    # Legacy scoring marks the old fair value as tradeable. Detect the same names
    # from the diagnostic method so the improvement diagnosis can still name them.
    if rules.get("use_unreliable_stock_valuation"):
        unreliable = [
            ticker
            for ticker, val in (bundle["valuations"]["valuations"] or {}).items()
            if (val or {}).get("method") == "eps_capitalized_with_fred_dgs10_plus_4_5pct_premium"
            or ((val or {}).get("inputs") or {}).get("eps_diluted") is not None
        ]
    review["unreliable_stock_tickers"] = unreliable
    review["first_targets"] = (marks[0] or {}).get("targets") if marks else {}
    review["price_qc"] = qc
    review["review_trusted"] = True
    return {"bundle": bundle, "book": book, "marks": marks, "review": review, "week_dates": week_dates}


def next_version_id(version_id):
    text = str(version_id or "platform-0.0.0")
    parts = text.split(".")
    if len(parts) >= 3 and parts[-2].isdigit():
        parts[-2] = str(int(parts[-2]) + 1)
        parts[-1] = "0"
        return ".".join(parts)
    return text + ".1"


def version_is_worse(candidate_review, previous_review):
    if candidate_review.get("review_trusted") is False or previous_review.get("review_trusted") is False:
        return False
    cand_ret = candidate_review.get("paper_return")
    prev_ret = previous_review.get("paper_return")
    cand_sharpe = candidate_review.get("paper_sharpe")
    prev_sharpe = previous_review.get("paper_sharpe")
    worse_return = cand_ret is not None and prev_ret is not None and cand_ret < prev_ret
    worse_sharpe = cand_sharpe is not None and prev_sharpe is not None and cand_sharpe < prev_sharpe
    return bool(worse_return or worse_sharpe)


def choose_active_version(previous, previous_review, candidate, candidate_review):
    if previous_review.get("review_trusted") is False or candidate_review.get("review_trusted") is False:
        return {
            "regressed": False,
            "restored": False,
            "trusted": False,
            "version": dict(previous),
            "cause": "Price QC failed, so the previous platform version was kept and no new version id was written.",
            "applied_change": None,
        }
    if version_is_worse(candidate_review, previous_review):
        restored = {
            "version_id": next_version_id(previous.get("version_id")),
            "previous": previous.get("version_id"),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "rules": dict(previous.get("rules") or {}),
            "notes": "Restored the previous rule set after the candidate version was worse.",
        }
        return {
            "regressed": True,
            "restored": True,
            "version": restored,
            "cause": (
                "The new platform version was worse than the previous one: "
                f"paper return {candidate_review.get('paper_return')} versus {previous_review.get('paper_return')}, "
                f"Sharpe {candidate_review.get('paper_sharpe')} versus {previous_review.get('paper_sharpe')}."
            ),
            "applied_change": "Restore the previous rule set and save it under a new version id.",
        }
    kept = dict(candidate)
    if kept.get("version_id") == previous.get("version_id") or kept.get("rules") != previous.get("rules"):
        kept["version_id"] = next_version_id(previous.get("version_id"))
        kept["previous"] = previous.get("version_id")
    return {
        "regressed": False,
        "restored": False,
        "version": kept,
        "cause": "The new platform version was not worse than the previous one.",
        "applied_change": None,
    }


def diagnose_and_improve(review, version, unreliable_stock_tickers=None):
    rules = dict(version.get("rules") or LEGACY_RULES)
    unreliable = list(unreliable_stock_tickers or review.get("unreliable_stock_tickers") or [])
    if review.get("review_trusted") is False:
        return {
            "changed": False,
            "cause": "Price QC failed, so Sharpe was not used to change the platform version.",
            "human_wait": False,
            "version": version,
        }
    if not review.get("improvement_triggered"):
        return {
            "changed": False,
            "cause": "Quarter did not lag the market enough to trigger a platform change.",
            "human_wait": False,
            "version": version,
        }
    if rules.get("use_unreliable_stock_valuation") and unreliable:
        new_rules = dict(rules)
        new_rules["use_unreliable_stock_valuation"] = False
        cause = (
            "Unreliable stock fair values from zero-growth EPS capitalization, and in some cases quarterly EPS, "
            "were far below market and were used as sell signals. That pushed the paper book out of "
            + ", ".join(unreliable)
            + " and into ETFs whose NAV matched price."
        )
        new_version = {
            "version_id": "platform-0.2.0",
            "previous": version.get("version_id"),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "rules": new_rules,
            "notes": "Ignore unreliable stock fair values as trade signals. Prefer annual EPS for diagnostics.",
        }
        return {
            "changed": True,
            "cause": cause,
            "applied_change": "Set use_unreliable_stock_valuation to false so a broken fair value cannot force a reduce.",
            "human_wait": False,
            "version": new_version,
        }
    return {
        "changed": False,
        "cause": "The quarter lagged, but no remaining bounded rule change is defined.",
        "human_wait": False,
        "version": version,
    }


def _persist_version(store, version):
    write_version(version)
    store.session.execute(
        "INSERT INTO platform_version (version_id, created_at, payload) VALUES (%s,%s,%s)",
        (version["version_id"], datetime.now(timezone.utc), json.dumps(version)),
    )


def run_operating_loop(weeks=13, store=None):
    own = store is None
    store = store or MarketStore()
    try:
        ensure_paper_tables(store)
        version = current_version()
        from pm.price_qc import review_price_qc
        portfolio = store.load_portfolio() if hasattr(store, "load_portfolio") else []
        qc_tickers = []
        for row in portfolio:
            try:
                from pm.retrieve import normalize_ticker
                qc_tickers.append(normalize_ticker(row.get("ticker")))
            except ValueError:
                qc_tickers.append(row.get("ticker"))
        if BENCHMARK not in qc_tickers:
            qc_tickers.append(BENCHMARK)
        qc = review_price_qc(store, qc_tickers)
        if not qc.get("passed"):
            review = {
                "review_trusted": False,
                "price_qc": qc,
                "platform_version": version.get("version_id"),
                "fill_count": 0,
                "findings": ["Price QC failed. The previous platform version was kept, and no paper fills were recorded."],
                "notes": ["Paper fills from untrusted prices are not a result.", "No broker orders were sent."],
            }
            return {
                "version": version,
                "fills": [],
                "marks": [],
                "review": review,
                "history": load_paper_history(store),
            }
        clear_paper_history(store)
        previous_version = {
            "version_id": "platform-0.3.0",
            "rules": dict(GROWTH_RULES),
            "notes": "Previous accepted rules: growth valuation stays diagnostic unless reconciled with the workbook.",
        }
        candidate_version = {
            "version_id": "platform-0.3.0",
            "previous": "platform-0.3.0",
            "rules": dict(REGRESSED_RULES),
            "notes": "Candidate that treated a complete cash-flow model as a trade input.",
        }
        previous = run_paper_quarter(store, previous_version, weeks=weeks)
        previous_review = previous["review"]
        candidate = run_paper_quarter(store, candidate_version, weeks=weeks)
        candidate_review = candidate["review"]
        choice = choose_active_version(previous_version, previous_review, candidate_version, candidate_review)
        after_version = choice["version"]
        if choice.get("trusted") is False:
            return {
                "version": version,
                "fills": [],
                "marks": [],
                "review": {
                    "review_trusted": False,
                    "platform_version": version.get("version_id"),
                    "fill_count": 0,
                    "findings": [choice["cause"]],
                },
                "history": load_paper_history(store),
            }
        _persist_version(store, after_version)
        if choice["restored"]:
            after = run_paper_quarter(store, after_version, weeks=weeks)
        else:
            after = candidate
        improvement = {
            "changed": True,
            "cause": choice["cause"],
            "applied_change": choice["applied_change"],
            "human_wait": False,
            "regressed": choice["regressed"],
            "restored": choice["restored"],
            "version": after_version,
            "candidate": {
                "platform_version": candidate_version["version_id"],
                "paper_return": candidate_review.get("paper_return"),
                "paper_sharpe": candidate_review.get("paper_sharpe"),
            },
        }
        review = dict(after["review"])
        review["before"] = {
            "platform_version": previous_version["version_id"],
            "paper_return": previous_review.get("paper_return"),
            "paper_sharpe": previous_review.get("paper_sharpe"),
            "market_return": previous_review.get("market_return"),
            "market_sharpe": previous_review.get("market_sharpe"),
            "fill_count": previous_review.get("fill_count"),
            "first_targets": previous_review.get("first_targets"),
        }
        review["candidate"] = {
            "platform_version": candidate_version["version_id"],
            "paper_return": candidate_review.get("paper_return"),
            "paper_sharpe": candidate_review.get("paper_sharpe"),
            "market_return": candidate_review.get("market_return"),
            "market_sharpe": candidate_review.get("market_sharpe"),
        }
        review["after"] = {
            "platform_version": after_version["version_id"],
            "paper_return": after["review"].get("paper_return"),
            "paper_sharpe": after["review"].get("paper_sharpe"),
            "market_return": after["review"].get("market_return"),
            "market_sharpe": after["review"].get("market_sharpe"),
            "fill_count": after["review"].get("fill_count"),
            "first_targets": after["review"].get("first_targets"),
        }
        review["improvement"] = improvement
        review["improvement_triggered"] = bool(choice["regressed"] or previous_review.get("improvement_triggered"))
        review["regressed_versus_previous"] = choice["regressed"]
        persist_paper_state(store, after["book"], after["marks"], [review], after_version["version_id"])
        return {
            "version": after_version,
            "fills": after["book"].fills,
            "marks": after["marks"],
            "review": review,
            "before_review": previous_review,
            "history": load_paper_history(store),
        }
    finally:
        if own:
            store.close()


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Run the paper operating loop.")
    parser.add_argument("--weeks", type=int, default=13)
    args = parser.parse_args(argv)
    result = run_operating_loop(weeks=args.weeks)
    summary = {
        "fill_count": len(result["fills"]),
        "mark_count": len(result["marks"]),
        "review": result["review"],
        "sample_fills": result["fills"][:5],
    }
    print(json.dumps(summary, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
