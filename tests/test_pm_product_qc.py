"""Product checks for ticker form, FRED rate, price QC, and paper review metrics."""
import unittest

from pm.macro import ensure_dgs10
from pm.operating_loop import _review_from_marks, diagnose_and_improve
from pm.paper import PaperBook
from pm.price_qc import check_ticker_close
from pm.producer import produce_decision
from pm.retrieve import normalize_ticker


class TickerNormalizeTests(unittest.TestCase):
    def test_stored_brk_forms_become_brk_b(self):
        self.assertEqual(normalize_ticker("BRK B"), "BRK-B")
        self.assertEqual(normalize_ticker("BRK.B"), "BRK-B")
        self.assertEqual(normalize_ticker("brk-b"), "BRK-B")


class MacroStore:
    def __init__(self):
        self.row = None

    def latest_macro(self, series_id="DGS10"):
        return self.row

    def insert_macro(self, series):
        self.row = {
            "date": series["last_date"],
            "value": series["last_value"],
            "source": series["source"],
            "as_of": series["as_of"],
        }


class FredRateTests(unittest.TestCase):
    def test_missing_rate_is_fetched_and_stored(self):
        store = MacroStore()

        def fetcher(series_id):
            self.assertEqual(series_id, "DGS10")
            return {
                "series_id": "DGS10",
                "source": "fred",
                "as_of": "2026-12-30T00:00:00+00:00",
                "last_date": "2026-12-29",
                "last_value": 4.18,
            }

        stored = ensure_dgs10(store, fetcher=fetcher)
        self.assertEqual(stored["value"], 4.18)
        self.assertEqual(stored["source"], "fred")
        self.assertEqual(store.row["value"], 4.18)

    def test_existing_rate_is_not_replaced(self):
        store = MacroStore()
        store.row = {"date": "2026-12-22", "value": 5.02, "source": "fred", "as_of": "stored"}

        def fetcher(series_id):
            raise AssertionError("existing stored rate must be reused")

        stored = ensure_dgs10(store, fetcher=fetcher)
        self.assertEqual(stored["value"], 5.02)


class PriceStore:
    def __init__(self, close):
        self.close = close
        self.writes = 0

    def latest_close(self, ticker):
        return {"date": "2026-12-23", "close": self.close, "ticker": ticker}

    def load_price_provenance(self, ticker, day):
        return {"source": "yahoo_chart", "as_of": "2026-12-30T00:00:00+00:00"}

    def latest_fundamental(self, ticker):
        return {"ticker": ticker, "source": "sec_companyfacts"}

    def write_close_row(self, *args, **kwargs):
        self.writes += 1


class PriceQcTests(unittest.TestCase):
    def test_mismatched_close_is_flagged_and_not_overwritten(self):
        store = PriceStore(20.59)
        result = check_ticker_close(store, "AAPL", market_closes={"AAPL": 342.43})
        self.assertFalse(result["passed"])
        self.assertTrue(any("does not match" in reason for reason in result["reasons"]))
        self.assertEqual(store.writes, 0)
        self.assertEqual(store.close, 20.59)


class ReviewMetricTests(unittest.TestCase):
    def test_review_reports_active_return_tracking_error_and_drawdown(self):
        marks = [{"nav": 100.0}, {"nav": 99.0}, {"nav": 101.0}]
        review = _review_from_marks(
            ["2026-10-02", "2026-10-09", "2026-10-16"],
            marks,
            [100.0, 98.0, 97.0],
            PaperBook(cash=100.0, cost_bps=0),
            {"version_id": "platform-0.4.0"},
            {"weekly_step": 0.5},
        )
        self.assertIsNotNone(review["active_return"])
        self.assertIsNotNone(review["tracking_error"])
        self.assertIsNotNone(review["information_ratio"])
        self.assertIsNotNone(review["paper_volatility"])
        self.assertLessEqual(review["paper_max_drawdown"], 0.0)

    def test_lagging_quarter_does_not_raise_weekly_step(self):
        review = {
            "improvement_triggered": True,
            "review_trusted": True,
            "unreliable_stock_tickers": [],
        }
        version = {"version_id": "platform-0.4.0", "rules": {"weekly_step": 0.5, "use_unreliable_stock_valuation": False}}
        diagnosis = diagnose_and_improve(review, version)
        self.assertFalse(diagnosis["changed"])
        self.assertEqual(diagnosis["version"]["rules"]["weekly_step"], 0.5)

    def test_failed_price_qc_does_not_change_platform_version(self):
        review = {"improvement_triggered": True, "review_trusted": False}
        version = {"version_id": "platform-0.4.0", "rules": {"weekly_step": 0.5}}
        diagnosis = diagnose_and_improve(review, version)
        self.assertFalse(diagnosis["changed"])
        self.assertIn("QC", diagnosis["cause"])

    def test_untrusted_candidate_review_keeps_the_previous_version_id(self):
        from pm.operating_loop import choose_active_version

        previous = {
            "version_id": "platform-0.4.0",
            "rules": {"require_workbook_reconciliation": True, "weekly_step": 0.5},
        }
        candidate = {
            "version_id": "platform-0.4.0",
            "rules": {"require_workbook_reconciliation": False, "weekly_step": 0.5},
        }
        previous_review = {"paper_return": -0.01, "paper_sharpe": -0.1, "review_trusted": False}
        candidate_review = {"paper_return": -0.02, "paper_sharpe": -0.2, "review_trusted": False}
        choice = choose_active_version(previous, previous_review, candidate, candidate_review)
        self.assertEqual(choice["version"]["version_id"], "platform-0.4.0")
        self.assertEqual(choice["version"]["rules"], previous["rules"])
        self.assertFalse(choice.get("trusted", True))


class ScoreFloorTests(unittest.TestCase):
    def test_missing_valuation_is_recorded_and_negative_score_is_not_lifted(self):
        inputs = {
            "data_source": "cassandra_free_data",
            "holdings": {
                "as_of": "2026-12-24",
                "holdings": [
                    {"ticker": "AAPL", "qty": 10, "price": 100.0, "avg_cost": 100.0, "market_value": 1000.0, "target_weight_pct": 50, "position": "Long"},
                    {"ticker": "SPY", "qty": 10, "price": 100.0, "avg_cost": 100.0, "market_value": 1000.0, "target_weight_pct": 50, "position": "Long"},
                ],
            },
            "valuations": {
                "source": "computed_from_cassandra_free_data",
                "valuations": {
                    "AAPL": {"fair_value": None, "reliable_for_trade": False, "available": False, "long_term_return_pct": -20.0},
                    "SPY": {"fair_value": 100.0, "reliable_for_trade": True, "available": True, "gap_pct": 0.0, "long_term_return_pct": 10.0},
                },
            },
            "events": {"events": []},
            "risk": {"AAPL": {"monthly_risk_pct": 8.0}, "SPY": {"monthly_risk_pct": 2.0}},
            "policy": {
                "max_weight_pct": 80.0,
                "monthly_risk_high_pct": 20.0,
                "portfolio_monthly_risk_large_pct": 20.0,
                "rebalance_band_pct": 2.0,
            },
        }
        draft = produce_decision("evidence_draft", inputs)
        aapl = next(card for card in draft["decision_cards"] if card["ticker"] == "AAPL")
        self.assertTrue(aapl["valuation_missing"])
        self.assertIn("Valuation was missing", aapl["rationale"])
        self.assertLess(aapl["score"], 0.1)
        self.assertNotAlmostEqual(aapl["suggested_weight_pct"], 0.65, places=1)
