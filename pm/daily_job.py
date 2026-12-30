"""Daily free-data job: fetch from the web and write into Cassandra.

Schedule example (host cron, once a day after the US close):
    15 22 * * 1-5 cd /path/to/OptimalPortfolio && OP_CASSANDRA_HOST=127.0.0.1 /usr/bin/python3 -m pm.daily_job

The job records source and as-of time. It does not truncate tables, does not
overwrite unrelated existing rows, and does not log in to Interactive Brokers.
"""
import argparse
import json
import os
import sys
import uuid
from datetime import datetime, timezone

from pm.freedata import fetch_fred_series
from pm.marketstore import MarketStore
from pm.prices import IbHistoricalPriceSource, get_price_source
from pm.ticker_loop import run_ticker_job

DEFAULT_TICKERS = ["AAPL", "MSFT", "SPY", "QQQ", "GLD", "BRK-B", "VOO", "CL"]
ETF_TICKERS = {"SPY", "QQQ", "GLD", "VOO"}
PAPER_TARGETS = {
    "AAPL": 16.0,
    "MSFT": 14.0,
    "SPY": 16.0,
    "QQQ": 12.0,
    "GLD": 12.0,
    "BRK-B": 12.0,
    "CL": 10.0,
    "VOO": 8.0,
}
PAPER_QTY = {
    "AAPL": 20,
    "MSFT": 12,
    "SPY": 10,
    "QQQ": 8,
    "GLD": 15,
    "BRK-B": 8,
    "CL": 12,
    "VOO": 5,
}


def _job_lock_path():
    return os.environ.get("OP_DAILY_JOB_LOCK", "/tmp/op-daily-job.lock")


def run_daily_job(tickers=None, years=6, seed_paper_if_empty=False, price_source_name=None):
    tickers = tickers or DEFAULT_TICKERS
    started = datetime.now(timezone.utc)
    job_id = started.strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    lock_path = _job_lock_path()
    try:
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(lock_fd, str(os.getpid()).encode())
    except FileExistsError:
        return {"job_id": job_id, "status": "blocked", "detail": {"error": "daily job already running", "lock": lock_path}}
    store = MarketStore()
    source = get_price_source(price_source_name)
    if isinstance(source, IbHistoricalPriceSource):
        detail = {"error": "IB historical source is not enabled; no login attempted"}
        store.record_job(job_id, started, datetime.now(timezone.utc), "blocked", detail)
        store.close()
        return {"job_id": job_id, "status": "blocked", "detail": detail}

    report = {
        "job_id": job_id,
        "price_source": source.name,
        "tickers": tickers,
        "prices": {},
        "dividends": {},
        "fundamentals": {},
        "events": {},
        "news": {},
        "macro": None,
        "paper_portfolio": None,
        "missing": [],
        "errors": [],
    }

    try:
        try:
            fred = fetch_fred_series("DGS10")
            store.insert_macro(fred)
            report["macro"] = {"series": "DGS10", "date": fred["last_date"], "value": fred["last_value"], "source": "fred"}
        except Exception as exc:
            report["errors"].append({"step": "fred_dgs10", "error": str(exc)})
            report["missing"].append("fred_dgs10")

        retrieve_tickers = list(tickers)
        if "TSLA" not in retrieve_tickers:
            retrieve_tickers.append("TSLA")
        report["retriever"] = "pm.retrieve"
        for ticker in retrieve_tickers:
            try:
                result = run_ticker_job(
                    ticker,
                    mode="retrieve",
                    store=store,
                    years=years,
                    include_intraday=True,
                )
                package = result.get("package") or {}
                retrieved = package.get("retrieve") or {}
                report["prices"][ticker] = retrieved.get("prices")
                report["fundamentals"][ticker] = retrieved.get("fundamentals")
                report["events"][ticker] = retrieved.get("events")
                report["news"][ticker] = retrieved.get("news")
                report.setdefault("intraday", {})[ticker] = retrieved.get("intraday")
                if ticker == "TSLA":
                    report["tesla_units"] = retrieved.get("units")
                if result.get("terminal_state") != "accepted":
                    report["errors"].append({
                        "step": "retrieve",
                        "ticker": ticker,
                        "error": package.get("reason") or result.get("terminal_state"),
                    })
                for item in retrieved.get("missing") or []:
                    report["missing"].append(f"{item}:{ticker}" if ":" not in str(item) else item)
                for err in retrieved.get("errors") or []:
                    report["errors"].append({"step": err.get("step"), "ticker": ticker, "error": err.get("error")})
            except Exception as exc:
                report["errors"].append({"step": "retrieve", "ticker": ticker, "error": str(exc)})
                report["missing"].append(f"retrieve:{ticker}")

            if ticker in ETF_TICKERS:
                try:
                    import yfinance as yf
                    info = yf.Ticker(ticker).info or {}
                    expense = info.get("netExpenseRatio")
                    if expense is None:
                        report["missing"].append(f"expense_ratio:{ticker}")
                    else:
                        existing = store.session.execute("SELECT ticker FROM fund WHERE ticker=%s", (ticker,)).one()
                        if existing:
                            report.setdefault("expense_ratios", {})[ticker] = {"status": "skipped_existing", "source": "yfinance"}
                        else:
                            now = datetime.now(timezone.utc)
                            store.session.execute(
                                "INSERT INTO fund (ticker, expense_ratio, created_at, updated_at) VALUES (%s,%s,%s,%s)",
                                (ticker, float(expense), now, now),
                            )
                            store.record_provenance(
                                "expense_ratio",
                                ticker,
                                "yfinance",
                                now,
                                {"expense_ratio": float(expense), "unit": "percent"},
                            )
                            report.setdefault("expense_ratios", {})[ticker] = {
                                "status": "inserted",
                                "expense_ratio": float(expense),
                                "source": "yfinance",
                                "as_of": now.isoformat(),
                            }
                except Exception as exc:
                    report["errors"].append({"step": "expense_ratio", "ticker": ticker, "error": str(exc)})
                    report["missing"].append(f"expense_ratio:{ticker}")

        if seed_paper_if_empty:
            holdings = []
            for ticker, qty in PAPER_QTY.items():
                last = store.latest_close(ticker)
                if not last:
                    report["missing"].append(f"paper_price:{ticker}")
                    continue
                price = float(last["close"])
                holdings.append({
                    "ticker": ticker,
                    "qty": qty,
                    "price": price,
                    "avg_cost": price,
                    "market_value": price * qty,
                    "target_weight": PAPER_TARGETS[ticker],
                    "account_id": "PAPER-CLOUD",
                })
            report["paper_portfolio"] = store.seed_paper_portfolio_if_empty(holdings)
            report["paper_portfolio"]["note"] = (
                "Paper holdings were inserted only because the Portfolio table was empty. "
                "Existing holdings were not overwritten. This is not a live account."
            )

        status = "ok" if not report["errors"] else "partial"
        store.record_job(job_id, started, datetime.now(timezone.utc), status, report)
        report["status"] = status
        report["cassandra"] = store.status()
        return report
    finally:
        store.close()
        try:
            os.close(lock_fd)
        except Exception:
            pass
        try:
            os.remove(lock_path)
        except OSError:
            pass


def main(argv=None):
    parser = argparse.ArgumentParser(description="Fetch free market data into Cassandra.")
    parser.add_argument("--tickers", default=",".join(DEFAULT_TICKERS))
    parser.add_argument("--years", type=int, default=6)
    parser.add_argument("--seed-paper-if-empty", action="store_true")
    parser.add_argument("--price-source", default=os.environ.get("OP_PRICE_SOURCE", "yahoo"))
    parser.add_argument("--print-cron", action="store_true")
    args = parser.parse_args(argv)
    if args.print_cron:
        print("15 22 * * 1-5 cd $PWD && OP_CASSANDRA_HOST=${OP_CASSANDRA_HOST:-127.0.0.1} /usr/bin/python3 -m pm.daily_job")
        return 0
    tickers = [t.strip() for t in args.tickers.split(",") if t.strip()]
    report = run_daily_job(
        tickers=tickers,
        years=args.years,
        seed_paper_if_empty=args.seed_paper_if_empty,
        price_source_name=args.price_source,
    )
    print(json.dumps(report, indent=2, default=str))
    return 0 if report.get("status") in ("ok", "partial") else 1


if __name__ == "__main__":
    sys.exit(main())
