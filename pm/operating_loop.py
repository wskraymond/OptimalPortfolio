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
from pm.paper import PaperBook, ensure_paper_tables, latest_prices_as_of, load_paper_history, persist_paper_state
from pm.producer import produce_decision

BENCHMARK = "SPY"
START_CASH = 100000.0
LAG_RETURN = 0.02
VERSION_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_version.json")


def current_version():
    if os.path.isfile(VERSION_PATH):
        with open(VERSION_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {"version_id": "platform-0.1.0", "notes": "Initial platform version for the paper operating loop."}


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


def _rebalance(book, targets, prices, as_of, reason, full):
    nav = book.market_value(prices)
    if nav <= 0 or not targets:
        return
    # Weekly trades move halfway to target. Quarterly rebalance goes all the way.
    step = 1.0 if full else 0.5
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


def run_operating_loop(weeks=13, store=None):
    own = store is None
    store = store or MarketStore()
    try:
        ensure_paper_tables(store)
        version = current_version()
        bundle = load_live_bundle(store)
        tickers = [row["ticker"] for row in bundle["holdings"]["holdings"]]
        if BENCHMARK not in tickers:
            tickers.append(BENCHMARK)
        spy = store.load_prices(BENCHMARK)
        if len(spy) < 80:
            raise RuntimeError("Not enough Cassandra prices for a quarterly paper review")
        dates = [row["date"] for row in spy]
        week_dates = _week_ends(dates)[-weeks:]
        book = PaperBook(cash=START_CASH)
        marks = []
        spy_navs = []
        spy_start = None
        for i, as_of in enumerate(week_dates):
            prices = latest_prices_as_of(store, tickers, as_of)
            targets = _target_weights_as_of(store, bundle, as_of)
            quarterly = (i == 0) or (i == len(week_dates) - 1) or (i % 13 == 0)
            reason = "quarterly_rebalance" if quarterly else "weekly_trade"
            _rebalance(book, targets, prices, as_of, reason, full=quarterly)
            mark = book.snapshot(prices, as_of)
            mark["targets"] = targets
            mark["platform_version"] = version["version_id"]
            marks.append(mark)
            spy_px = prices.get(BENCHMARK)
            if spy_px:
                if spy_start is None:
                    spy_start = spy_px
                spy_navs.append(START_CASH * (spy_px / spy_start))
        paper_navs = [m["nav"] for m in marks]
        paper_return = (paper_navs[-1] / paper_navs[0] - 1.0) if paper_navs and paper_navs[0] else None
        market_return = (spy_navs[-1] / spy_navs[0] - 1.0) if spy_navs and spy_navs[0] else None
        paper_sharpe = _sharpe(paper_navs)
        market_sharpe = _sharpe(spy_navs)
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
        improvement = None
        if lagged:
            improvement = {
                "triggered": True,
                "quarter_end": week_dates[-1],
                "findings": reasons,
                "proposed_fixes": [
                    "Review valuation coverage for names whose fair value is unavailable.",
                    "Review whether weekly step size and quarterly rebalance rules are too slow or too concentrated.",
                    "Keep using free Cassandra prices; plug IB historical prices in later through the price-source interface.",
                ],
                "human_wait": False,
            }
            version = {
                "version_id": version["version_id"] + "+improve",
                "previous": version["version_id"],
                "created_at": datetime.now(timezone.utc).isoformat(),
                "trigger": improvement,
            }
            write_version(version)
            store.session.execute(
                "INSERT INTO platform_version (version_id, created_at, payload) VALUES (%s,%s,%s)",
                (version["version_id"], datetime.now(timezone.utc), json.dumps(version)),
            )
        review = {
            "quarter_end": week_dates[-1],
            "weeks": len(week_dates),
            "paper_start_nav": paper_navs[0] if paper_navs else None,
            "paper_end_nav": paper_navs[-1] if paper_navs else None,
            "paper_return": paper_return,
            "paper_sharpe": paper_sharpe,
            "market_benchmark": BENCHMARK,
            "market_return": market_return,
            "market_sharpe": market_sharpe,
            "beat_market": None if paper_return is None or market_return is None else paper_return > market_return,
            "improvement_triggered": lagged,
            "improvement": improvement,
            "platform_version": version["version_id"],
            "fill_count": len(book.fills),
            "notes": [
                "Paper execution only. No broker orders were sent.",
                "No profit is claimed.",
                "Valuations used in weekly targets are the latest stored free-data valuations, not a reconstructed historical filing set.",
            ],
        }
        persist_paper_state(store, book, marks, [review], version["version_id"])
        return {
            "version": version,
            "fills": book.fills,
            "marks": marks,
            "review": review,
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
