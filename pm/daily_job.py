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
from datetime import date, datetime, timedelta, timezone

from pm.freedata import (
    fetch_fred_series,
    fetch_sec_events,
    fetch_sec_fundamentals,
    fetch_yahoo_financials_fallback,
    fetch_yahoo_nav,
    fetch_yahoo_news,
    fetch_yahoo_shares,
    fetch_yahoo_trailing_eps,
    load_sec_ticker_map,
)
from pm.marketstore import MarketStore
from pm.prices import IbHistoricalPriceSource, get_price_source
from pm.vm_tools import VirtualManagerTools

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

    end = date.today()
    start = end - timedelta(days=int(years * 365) + 10)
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
        mapping = {}
        try:
            mapping = load_sec_ticker_map()
        except Exception as exc:
            report["errors"].append({"step": "sec_ticker_map", "error": str(exc)})
            report["missing"].append("sec_ticker_map")

        try:
            fred = fetch_fred_series("DGS10")
            store.insert_macro(fred)
            report["macro"] = {"series": "DGS10", "date": fred["last_date"], "value": fred["last_value"], "source": "fred"}
        except Exception as exc:
            report["errors"].append({"step": "fred_dgs10", "error": str(exc)})
            report["missing"].append("fred_dgs10")

        for ticker in tickers:
            store.ensure_stock(ticker)
            try:
                fetched = source.fetch_daily(ticker, start, end)
                inserted = updated = skipped = 0
                tools = VirtualManagerTools(store)
                for bar in fetched["bars"]:
                    written = tools.call("write_daily_close", {
                        "ticker": ticker,
                        "date": bar["date"].isoformat() if hasattr(bar["date"], "isoformat") else str(bar["date"]),
                        "close": bar["close"],
                        "high": bar.get("high"),
                        "low": bar.get("low"),
                        "source": bar.get("source") or fetched["source"],
                        "as_of": bar.get("as_of") or fetched["as_of"],
                    })
                    result = written["status"]
                    if result == "inserted":
                        inserted += 1
                    elif result == "updated":
                        updated += 1
                    else:
                        skipped += 1
                div_ins = 0
                for div in fetched.get("dividends") or []:
                    if store.upsert_dividend(div) == "inserted":
                        div_ins += 1
                report["prices"][ticker] = {
                    "bars": len(fetched["bars"]),
                    "inserted": inserted,
                    "updated": updated,
                    "skipped": skipped,
                    "source": fetched["source"],
                    "as_of": fetched["as_of"],
                    "first": fetched["bars"][0]["date"].isoformat(),
                    "last": fetched["bars"][-1]["date"].isoformat(),
                    "last_close": fetched["bars"][-1]["close"],
                }
                report["dividends"][ticker] = {"inserted": div_ins, "source": fetched["source"]}
                store.record_provenance("daily_price", ticker, fetched["source"], datetime.fromisoformat(fetched["as_of"]), report["prices"][ticker])
            except Exception as exc:
                report["errors"].append({"step": "prices", "ticker": ticker, "error": str(exc)})
                report["missing"].append(f"prices:{ticker}")

            if ticker in ETF_TICKERS:
                nav = fetch_yahoo_nav(ticker)
                payload = {
                    "ticker": ticker,
                    "source": "yfinance",
                    "as_of": nav["as_of"],
                    "fields": {
                        "nav": None if nav.get("nav") is None else {"value": nav["nav"], "source": "yfinance.navPrice"},
                    },
                    "missing_fields": nav.get("missing_fields") or [],
                    "tried": nav.get("tried") or ["yfinance.info.navPrice"],
                }
                store.insert_fundamental(payload)
                report["fundamentals"][ticker] = {
                    "source": "yfinance",
                    "as_of": nav["as_of"],
                    "nav": nav.get("nav"),
                    "missing_fields": payload["missing_fields"],
                    "tried": payload["tried"],
                }
                if nav.get("nav") is None:
                    report["missing"].append(f"etf_nav:{ticker}")
            else:
                cik_row = mapping.get(ticker.replace("-", ".").upper()) or mapping.get(ticker.upper())
                if ticker == "BRK-B":
                    cik_row = mapping.get("BRK-B") or mapping.get("BRK.B")
                if not cik_row:
                    report["fundamentals"][ticker] = {"missing_fields": ["sec_cik"], "source": None}
                    report["missing"].append(f"sec_cik:{ticker}")
                    fallback = fetch_yahoo_financials_fallback(ticker)
                    report["fundamentals"][ticker]["yahoo_fallback"] = fallback
                else:
                    try:
                        fundamentals = fetch_sec_fundamentals(ticker, cik_row["cik"])
                        shares = ((fundamentals.get("fields") or {}).get("shares_outstanding") or {}).get("value")
                        if ticker == "BRK-B" or shares is None:
                            yahoo_shares = fetch_yahoo_shares(ticker)
                            if yahoo_shares.get("shares"):
                                fundamentals["fields"]["shares_outstanding"] = {
                                    "value": yahoo_shares["shares"],
                                    "source": yahoo_shares["source"],
                                    "label": "Share count from yfinance because the traded class count was missing or not comparable.",
                                }
                        if "eps_diluted" in (fundamentals.get("missing_fields") or []):
                            yahoo_eps = fetch_yahoo_trailing_eps(ticker)
                            if yahoo_eps.get("eps_diluted") is not None:
                                fundamentals["fields"]["eps_diluted"] = {
                                    "value": yahoo_eps["eps_diluted"],
                                    "source": "yfinance.trailingEps",
                                    "label": "trailing EPS used because SEC diluted EPS was missing",
                                }
                                fundamentals["missing_fields"] = [f for f in fundamentals["missing_fields"] if f != "eps_diluted"]
                                fundamentals["eps_fallback"] = yahoo_eps
                            else:
                                fundamentals["eps_fallback"] = yahoo_eps
                                report["missing"].append(f"eps:{ticker}")
                        store.insert_fundamental(fundamentals)
                        report["fundamentals"][ticker] = {
                            "source": fundamentals["source"],
                            "as_of": fundamentals["as_of"],
                            "missing_fields": fundamentals["missing_fields"],
                            "entity": fundamentals.get("entity"),
                            "eps_source": ((fundamentals.get("fields") or {}).get("eps_diluted") or {}).get("source") or fundamentals["source"],
                        }
                    except Exception as exc:
                        report["errors"].append({"step": "fundamentals", "ticker": ticker, "error": str(exc)})
                        report["missing"].append(f"fundamentals:{ticker}")
                    try:
                        events = fetch_sec_events(ticker, cik_row["cik"])
                        for event in events:
                            store.insert_event(event)
                        report["events"][ticker] = {"count": len(events), "source": "sec_submissions"}
                    except Exception as exc:
                        report["errors"].append({"step": "events", "ticker": ticker, "error": str(exc)})
                        report["missing"].append(f"events:{ticker}")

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
                            store.record_provenance("expense_ratio", ticker, "yfinance", now, {"expense_ratio": float(expense)})
                            report.setdefault("expense_ratios", {})[ticker] = {
                                "status": "inserted",
                                "expense_ratio": float(expense),
                                "source": "yfinance",
                                "as_of": now.isoformat(),
                            }
                except Exception as exc:
                    report["errors"].append({"step": "expense_ratio", "ticker": ticker, "error": str(exc)})
                    report["missing"].append(f"expense_ratio:{ticker}")

            try:
                news = fetch_yahoo_news(ticker)
                for item in news:
                    store.insert_news(item)
                report["news"][ticker] = {"count": len(news), "source": "yahoo_news_search"}
            except Exception as exc:
                report["errors"].append({"step": "news", "ticker": ticker, "error": str(exc)})
                report["missing"].append(f"news:{ticker}")

        try:
            from pm.intraday import fetch_yahoo_intraday
            from pm.unit_path import refresh_unit_path
            tools = VirtualManagerTools(store)
            history, valuation, inputs, price = refresh_unit_path(store)
            report["tesla_units"] = {
                "quarters": len(history.get("quarters") or []),
                "annual_years": len(history.get("production_fy") or []),
                "source": history.get("source"),
                "as_of": history.get("as_of"),
                "latest_quarter": None if not history.get("quarters") else history["quarters"][-1]["end"],
                "unit_fair_value": ((valuation.get("models") or {}).get("unit_dcf") or {}).get("price_per_share"),
            }
            tsla_prices = source.fetch_daily("TSLA", start, end)
            for bar in tsla_prices["bars"]:
                tools.call("write_daily_close", {
                    "ticker": "TSLA",
                    "date": bar["date"].isoformat() if hasattr(bar["date"], "isoformat") else str(bar["date"]),
                    "close": bar["close"],
                    "high": bar.get("high"),
                    "low": bar.get("low"),
                    "source": bar.get("source") or tsla_prices["source"],
                    "as_of": bar.get("as_of") or tsla_prices["as_of"],
                })
            report["prices"]["TSLA"] = {
                "bars": len(tsla_prices["bars"]),
                "source": tsla_prices["source"],
                "as_of": tsla_prices["as_of"],
                "last_close": None if not tsla_prices["bars"] else tsla_prices["bars"][-1]["close"],
            }
            report["intraday"] = {}
            for ticker in tickers:
                fetched = fetch_yahoo_intraday(ticker)
                written = 0
                for bar in fetched["bars"]:
                    tools.call("write_intraday_bar", bar)
                    written += 1
                report["intraday"][ticker] = {
                    "bars": written,
                    "source": fetched.get("source"),
                    "as_of": fetched.get("as_of"),
                }
        except Exception as exc:
            report["errors"].append({"step": "units_or_intraday", "error": str(exc)})
            report["missing"].append("units_or_intraday")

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
