"""Generic ticker retriever: harness, loop, graph, stored statements, stored valuation."""
import inspect
import os
import tempfile
import unittest
from datetime import date, datetime, timezone

from pm.errors import PermissionDenied, ToolError
from pm.statements import analyze_statements
from pm.ticker_harness import TickerHarness
from pm.ticker_loop import run_ticker_job
from pm.ticker_valuation import value_from_store


AS_OF = "2026-12-29T12:00:00+00:00"


class FakeStore:
    def __init__(self):
        self.prices = {}
        self.provenance = {}
        self.fundamentals = {}
        self.units = {}
        self.choices = {}
        self.macros = {"DGS10": {"date": "2026-12-26", "value": 4.2, "source": "fred", "as_of": AS_OF}}
        self.valuations = []
        self.events = []
        self.news = []
        self.intraday = []
        self.stocks = set()
        self.fetch_calls = []

    def close(self):
        return None

    def ensure_stock(self, ticker, bucket="Portfolio"):
        self.stocks.add(ticker)
        return "inserted"

    def write_close_row(self, ticker, day, close, source, as_of, high=None, low=None):
        key = (ticker, day)
        existing = self.prices.get(key)
        self.prices[key] = {
            "ticker": ticker,
            "date": day,
            "close": float(close),
            "high": high,
            "low": low,
        }
        self.provenance[key] = {"source": source, "as_of": as_of}
        return "updated" if existing else "inserted"

    def load_close(self, ticker, day):
        return self.prices.get((ticker, day))

    def load_price_provenance(self, ticker, day):
        return self.provenance.get((ticker, day))

    def latest_close(self, ticker):
        rows = [row for (t, _day), row in self.prices.items() if t == ticker]
        if not rows:
            return None
        row = sorted(rows, key=lambda item: item["date"])[-1]
        return {"date": row["date"], "close": row["close"]}

    def load_prices(self, ticker, limit=1600):
        rows = [
            {"date": row["date"], "ticker": ticker, "close": row["close"]}
            for (t, _day), row in self.prices.items()
            if t == ticker
        ]
        rows.sort(key=lambda item: item["date"])
        return rows[-limit:]

    def insert_fundamental(self, payload):
        self.fundamentals[payload["ticker"]] = payload

    def latest_fundamental(self, ticker):
        return self.fundamentals.get(ticker)

    def insert_unit_observation(self, row):
        self.units.setdefault(row["ticker"], []).append(row)

    def load_unit_observations(self, ticker):
        return list(self.units.get(ticker) or [])

    def save_valuation_choice(self, ticker, families, models):
        self.choices[ticker] = {"ticker": ticker, "families": list(families or []), "models": list(models or [])}
        return self.choices[ticker]

    def load_valuation_choice(self, ticker):
        return self.choices.get(ticker)

    def latest_macro(self, series_id="DGS10"):
        return self.macros.get(series_id)

    def insert_model_valuation(self, payload):
        self.valuations.append(payload)

    def latest_model_valuation(self, ticker):
        rows = [row for row in self.valuations if row.get("ticker") == ticker]
        return None if not rows else rows[-1]

    def insert_event(self, event):
        self.events.append(event)

    def insert_news(self, item):
        self.news.append(item)

    def insert_intraday_bar(self, bar):
        self.intraday.append(bar)

    def upsert_dividend(self, row):
        return "inserted"

    def record_provenance(self, dataset, ticker, source, as_of, detail):
        return None


def _fundamental(ticker="AAPL", missing=None):
    return {
        "ticker": ticker,
        "cik": 320193,
        "entity": "Apple Inc.",
        "source": "sec_companyfacts",
        "source_url": "https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json",
        "as_of": AS_OF,
        "fields": {
            "revenue": {"value": 400.0, "end": "2025-09-27", "form": "10-K"},
            "net_income": {"value": 100.0, "end": "2025-09-27", "form": "10-K"},
            "equity": {"value": 70.0, "end": "2025-09-27"},
            "assets": {"value": 350.0, "end": "2025-09-27"},
            "operating_cash_flow": {"value": 110.0, "end": "2025-09-27"},
            "eps_diluted": {"value": 6.0, "fp": "FY", "end": "2025-09-27"},
            "shares_outstanding": {"value": 15.0},
            "cash": {"value": 30.0},
            "debt": None,
            "revenue_fy": {"value": [
                {"value": 360.0, "end": "2024-09-28", "filed": "2024-11-01"},
                {"value": 400.0, "end": "2025-09-27", "filed": "2025-10-31"},
            ]},
            "operating_cash_flow_fy": {"value": [
                {"value": 110.0, "end": "2025-09-27", "filed": "2025-10-31"},
            ]},
            "capex_fy": {"value": [
                {"value": 10.0, "end": "2025-09-27", "filed": "2025-10-31"},
            ]},
        },
        "missing_fields": list(missing or ["debt"]),
    }


class StatementAnalysisTests(unittest.TestCase):
    def test_missing_debt_stays_missing_and_is_not_invented(self):
        result = analyze_statements(_fundamental())
        self.assertIsNone(result["debt"])
        self.assertIn("debt", result["missing_fields"])
        self.assertEqual(result["source"], "sec_companyfacts")
        self.assertEqual(result["as_of"], AS_OF)
        self.assertEqual(result["free_cash_flow"], 100.0)
        self.assertAlmostEqual(result["fcf_margin"], 0.25)
        self.assertAlmostEqual(result["revenue_growth"], 400.0 / 360.0 - 1.0)

    def test_statements_are_organized_by_income_balance_and_cash_flow(self):
        payload = _fundamental()
        payload["fields"]["net_income_fy"] = {"value": [
            {"value": 90.0, "end": "2024-09-28", "form": "10-K", "filed": "2024-11-01"},
            {"value": 100.0, "end": "2025-09-27", "form": "10-K", "filed": "2025-10-31"},
        ]}
        payload["fields"]["equity_fy"] = {"value": [
            {"value": 70.0, "end": "2025-09-27", "form": "10-K", "filed": "2025-10-31"},
        ]}
        payload["fields"]["assets_fy"] = {"value": [
            {"value": 350.0, "end": "2025-09-27", "form": "10-K", "filed": "2025-10-31"},
        ]}
        result = analyze_statements(payload)
        self.assertIn("income_statement", result["statements"])
        self.assertIn("balance_sheet", result["statements"])
        self.assertIn("cash_flow", result["statements"])
        income_ends = [row["end"] for row in result["statements"]["income_statement"]["periods"]]
        self.assertIn("2025-09-27", income_ends)
        self.assertEqual(result["statements"]["income_statement"]["periods"][-1]["revenue"], 400.0)
        self.assertEqual(result["revenue"], 400.0)
        self.assertEqual(result["net_income"], 100.0)
        self.assertEqual(result["statements"]["cash_flow"]["periods"][-1]["free_cash_flow"], 100.0)
        self.assertIsNone(result["statements"]["balance_sheet"]["latest"].get("debt"))

    def test_missing_cash_flow_does_not_invent_free_cash_flow(self):
        payload = _fundamental(missing=["debt", "operating_cash_flow"])
        payload["fields"]["operating_cash_flow"] = None
        payload["fields"]["operating_cash_flow_fy"] = {"value": []}
        payload["fields"]["capex_fy"] = {"value": []}
        result = analyze_statements(payload)
        self.assertIsNone(result["free_cash_flow"])
        self.assertIsNone(result["fcf_margin"])
        self.assertIn("free_cash_flow", result["missing_fields"])


class TickerHarnessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.harness = TickerHarness(runs_dir=self.tmp.name, store=FakeStore())

    def tearDown(self):
        self.tmp.cleanup()

    def test_forbidden_tools_are_rejected(self):
        for name in ("place_trade", "ib_login", "invent_valuation", "paste_market_values", "browse_and_copy"):
            with self.assertRaises(PermissionDenied):
                self.harness.call(name, {"ticker": "AAPL"})

    def test_unknown_tool_is_rejected(self):
        with self.assertRaises(ToolError) as ctx:
            self.harness.call("copy_from_browser", {"ticker": "AAPL"})
        self.assertEqual(ctx.exception.code, "unknown_tool")


class RetrieveLoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = FakeStore()
        self.fetches = {"prices": 0, "fundamentals": 0, "units": 0, "peers": 0}

    def tearDown(self):
        self.tmp.cleanup()

    def _fetchers(self):
        def fetch_prices(ticker, start, end):
            self.fetches["prices"] += 1
            return {
                "source": "yahoo_chart",
                "source_url": f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}",
                "as_of": AS_OF,
                "bars": [
                    {"ticker": ticker, "date": date(2026, 12, 26), "close": 190.0, "high": 191.0, "low": 189.0, "source": "yahoo_chart", "as_of": AS_OF},
                    {"ticker": ticker, "date": date(2026, 12, 29), "close": 191.5, "high": 192.0, "low": 190.0, "source": "yahoo_chart", "as_of": AS_OF},
                ],
                "dividends": [],
            }

        def fetch_fundamentals(ticker):
            self.fetches["fundamentals"] += 1
            payload = _fundamental(ticker)
            payload["ticker"] = ticker
            payload["sic"] = 6021 if ticker == "JPM" else 3571
            payload["sic_description"] = "National Commercial Banks" if ticker == "JPM" else "Electronic Computers"
            return payload

        def fetch_peers(ticker, fundamentals):
            self.fetches["peers"] = self.fetches.get("peers", 0) + 1
            return {
                "ok": True,
                "price_per_share": 210.0,
                "peer_median_multiple": 18.0,
                "company_ebitda": 12.0,
                "peers": [{"ticker": "MSFT", "enterprise_to_ebitda": 18.0}],
                "source": "yfinance.enterpriseToEbitda",
                "source_url": "https://query2.finance.yahoo.com/v10/finance/quoteSummary/" + ticker,
                "as_of": AS_OF,
            }

        def fetch_units(ticker):
            self.fetches["units"] += 1
            if ticker != "TSLA":
                return None
            return {
                "ticker": "TSLA",
                "source": "sec_8k_exhibit_99_1",
                "source_url": "https://www.sec.gov/Archives/edgar/data/1318605/",
                "as_of": AS_OF,
                "quarters": [{
                    "end": "2026-09-30",
                    "production": 10,
                    "deliveries": 11,
                    "source": "https://www.sec.gov/Archives/edgar/data/1318605/example.htm",
                    "as_of": AS_OF,
                    "filed": "2026-10-02",
                }],
                "production_fy": [{"end": "2025-12-31", "value": 20, "source": "sec_8k_exhibit_99_1"}],
                "delivery_fy": [{"end": "2025-12-31", "value": 21, "source": "sec_8k_exhibit_99_1"}],
            }

        return {
            "fetch_prices": fetch_prices,
            "fetch_fundamentals": fetch_fundamentals,
            "fetch_units": fetch_units,
            "fetch_events": lambda ticker: [],
            "fetch_news": lambda ticker: [],
            "fetch_intraday": lambda ticker: {"bars": [], "source": "yahoo_chart", "as_of": AS_OF},
            "fetch_peers": fetch_peers,
        }

    def test_retrieve_writes_source_and_as_of_from_fixed_fetchers(self):
        result = run_ticker_job(
            "aapl",
            mode="retrieve",
            store=self.store,
            runs_dir=self.tmp.name,
            fetchers=self._fetchers(),
        )
        self.assertEqual(result["terminal_state"], "accepted")
        self.assertEqual(result["ticker"], "AAPL")
        stored = self.store.latest_fundamental("AAPL")
        self.assertEqual(stored["source"], "sec_companyfacts")
        self.assertEqual(stored["as_of"], AS_OF)
        self.assertIn("data.sec.gov", stored["source_url"])
        close = self.store.latest_close("AAPL")
        self.assertEqual(close["close"], 191.5)
        prov = self.store.load_price_provenance("AAPL", "2026-12-29")
        self.assertEqual(prov["source"], "yahoo_chart")
        self.assertEqual(prov["as_of"], AS_OF)
        self.assertEqual(self.fetches["units"], 0)
        self.assertEqual(self.fetches["peers"], 1)
        self.assertTrue((stored.get("peer_ev_ebitda") or {}).get("ok"))
        self.assertEqual(stored["peer_ev_ebitda"]["source"], "yfinance.enterpriseToEbitda")
        self.assertEqual(stored["peer_ev_ebitda"]["as_of"], AS_OF)
        package = result["package"]
        self.assertEqual(package["prices"]["source"], "yahoo_chart")
        self.assertEqual(package["fundamentals"]["source"], "sec_companyfacts")
        self.assertFalse(package.get("agent_collected"))

    def test_tsla_retrieve_uses_the_same_program_and_unit_path(self):
        result = run_ticker_job(
            "TSLA",
            mode="retrieve",
            store=self.store,
            runs_dir=self.tmp.name,
            fetchers=self._fetchers(),
        )
        self.assertEqual(result["terminal_state"], "accepted")
        self.assertEqual(self.fetches["units"], 1)
        units = self.store.load_unit_observations("TSLA")
        self.assertTrue(units)
        self.assertEqual(units[0]["source"], "https://www.sec.gov/Archives/edgar/data/1318605/example.htm")
        self.assertEqual(units[0]["as_of"], AS_OF)

    def test_statements_mode_returns_analysis_from_stored_rows(self):
        result = run_ticker_job(
            "AAPL",
            mode="statements",
            store=self.store,
            runs_dir=self.tmp.name,
            fetchers=self._fetchers(),
        )
        self.assertEqual(result["terminal_state"], "accepted")
        analysis = result["package"]["analysis"]
        self.assertEqual(analysis["source"], "sec_companyfacts")
        self.assertEqual(analysis["as_of"], AS_OF)
        self.assertIsNone(analysis["debt"])
        self.assertEqual(analysis["free_cash_flow"], 100.0)
        self.assertEqual(result["package"]["statements"]["entity"], "Apple Inc.")

    def test_valuation_mode_uses_stored_rows_and_does_not_refetch(self):
        run_ticker_job(
            "AAPL",
            mode="statements",
            store=self.store,
            runs_dir=self.tmp.name,
            fetchers=self._fetchers(),
        )
        before = dict(self.fetches)
        result = run_ticker_job(
            "AAPL",
            mode="valuation",
            store=self.store,
            runs_dir=self.tmp.name,
            fetchers=self._fetchers(),
        )
        self.assertEqual(self.fetches, before)
        self.assertEqual(result["package"]["valuation"]["source"], "sec_companyfacts")
        self.assertEqual(result["package"]["price"]["close"], 191.5)
        self.assertEqual(result["package"]["price"]["source"], "yahoo_chart")
        self.assertFalse(result["package"].get("refetched"))
        self.assertNotEqual(result["package"]["valuation"].get("method"), "sample")
        self.assertEqual(self.fetches.get("peers"), 1)
        valuation = result["package"]["valuation"]
        self.assertIsNotNone(valuation.get("displayed_estimate"))
        self.assertFalse(valuation.get("reliable_for_trade"))
        self.assertTrue((valuation.get("models") or {}).get("ev_ebitda", {}).get("ok") or (valuation.get("peer_comparison") or {}).get("ok"))

    def test_valuation_without_stored_download_is_blocked(self):
        result = run_ticker_job(
            "AAPL",
            mode="valuation",
            store=self.store,
            runs_dir=self.tmp.name,
            fetchers=self._fetchers(),
        )
        self.assertEqual(result["terminal_state"], "blocked")
        self.assertEqual(self.fetches["prices"], 0)
        self.assertEqual(self.fetches["fundamentals"], 0)

    def test_invalid_ticker_is_blocked_without_fetching(self):
        result = run_ticker_job(
            "AAPL;DROP",
            mode="retrieve",
            store=self.store,
            runs_dir=self.tmp.name,
            fetchers=self._fetchers(),
        )
        self.assertEqual(result["terminal_state"], "blocked")
        self.assertEqual(self.fetches["prices"], 0)


class StoredValuationTests(unittest.TestCase):
    def test_value_from_store_uses_units_when_the_ticker_has_them(self):
        store = FakeStore()
        store.prices[("GM", "2026-12-29")] = {"ticker": "GM", "date": "2026-12-29", "close": 50.0}
        store.provenance[("GM", "2026-12-29")] = {"source": "yahoo_chart", "as_of": AS_OF}
        payload = _fundamental("GM")
        payload["sic"] = 3711
        payload["sic_description"] = "Motor Vehicles & Passenger Car Bodies"
        payload["fields"]["net_income_fy"] = {"value": [{"value": 100.0, "end": "2025-09-27"}]}
        payload["fields"]["equity_fy"] = {"value": [{"value": 70.0, "end": "2025-09-27"}]}
        store.fundamentals["GM"] = payload
        store.units["GM"] = [
            {"ticker": "GM", "period_end": "2024-FY", "production": 1000.0, "deliveries": 900.0, "source": "stored", "as_of": AS_OF},
            {"ticker": "GM", "period_end": "2025-FY", "production": 1100.0, "deliveries": 1000.0, "source": "stored", "as_of": AS_OF},
        ]
        result = value_from_store("GM", store)
        valuation = result["valuation"]
        self.assertEqual(valuation["industry"]["primary"], "automobile")
        self.assertEqual(valuation["industry"]["sic"], 3711)
        self.assertTrue((valuation.get("models") or {}).get("unit_dcf", {}).get("ok") or valuation["realizable_growth"].get("production_growth") is not None)
        self.assertFalse(result["refetched"])

    def test_saved_valuation_choice_is_reused_without_refetch(self):
        store = FakeStore()
        store.prices[("TSLA", "2026-12-29")] = {"ticker": "TSLA", "date": "2026-12-29", "close": 200.0}
        store.provenance[("TSLA", "2026-12-29")] = {"source": "yahoo_chart", "as_of": AS_OF}
        payload = _fundamental("TSLA")
        payload["sic"] = 3711
        payload["fields"]["net_income_fy"] = {"value": [{"value": 20.0, "end": "2025-09-27"}]}
        payload["fields"]["equity_fy"] = {"value": [{"value": 70.0, "end": "2025-09-27"}]}
        store.fundamentals["TSLA"] = payload
        store.units["TSLA"] = [
            {"ticker": "TSLA", "period_end": "2024-FY", "production": 1000.0, "deliveries": 900.0, "source": "stored", "as_of": AS_OF},
            {"ticker": "TSLA", "period_end": "2025-FY", "production": 1100.0, "deliveries": 1000.0, "source": "stored", "as_of": AS_OF},
        ]
        first = value_from_store("TSLA", store, families=["automobile", "technology"], models=["unit_dcf", "fcff_dcf"], save=True)
        self.assertEqual(first["valuation"]["industry"]["families"], ["automobile", "technology"])
        self.assertEqual(first["choice"]["families"], ["automobile", "technology"])
        second = value_from_store("TSLA", store)
        self.assertEqual(second["valuation"]["industry"]["families"], ["automobile", "technology"])
        self.assertEqual(second["choice"]["models"], ["unit_dcf", "fcff_dcf"])
        self.assertFalse(second["refetched"])
        self.assertFalse(second["valuation"]["reliable_for_trade"])

    def test_value_from_store_reads_cassandra_rows_only(self):
        store = FakeStore()
        store.prices[("AAPL", "2026-12-29")] = {"ticker": "AAPL", "date": "2026-12-29", "close": 191.5}
        store.provenance[("AAPL", "2026-12-29")] = {"source": "yahoo_chart", "as_of": AS_OF}
        payload = _fundamental()
        payload["sic"] = 3571
        payload["peer_ev_ebitda"] = {
            "ok": True,
            "price_per_share": 210.0,
            "peer_median_multiple": 18.0,
            "source": "yfinance.enterpriseToEbitda",
            "as_of": AS_OF,
        }
        store.fundamentals["AAPL"] = payload
        result = value_from_store("AAPL", store)
        self.assertEqual(result["price"]["close"], 191.5)
        self.assertEqual(result["fundamental_source"], "sec_companyfacts")
        self.assertEqual(result["fundamental_as_of"], AS_OF)
        self.assertFalse(result["refetched"])
        self.assertIn("valuation", result)


class DailyJobUsesRetrieverTests(unittest.TestCase):
    def test_daily_job_calls_the_same_retriever(self):
        from pm import daily_job
        source = inspect.getsource(daily_job.run_daily_job)
        self.assertIn("run_ticker_job", source)
        self.assertNotIn("fetch_sec_fundamentals", source)
        self.assertNotIn("source.fetch_daily", source)


if __name__ == "__main__":
    unittest.main()
