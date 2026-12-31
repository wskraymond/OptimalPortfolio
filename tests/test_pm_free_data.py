"""Tests for free-data plumbing that does not invent numbers or log in to IB."""
import unittest
from datetime import date

from pm.freedata import _latest_fact
from pm.live_inputs import compute_valuation
from pm.prices import IbHistoricalPriceSource, PriceSourceError, get_price_source


class PriceSourceTests(unittest.TestCase):
    def test_default_source_is_free_yahoo(self):
        source = get_price_source("yahoo")
        self.assertEqual(source.name, "yahoo_chart")

    def test_ib_source_does_not_login(self):
        source = IbHistoricalPriceSource()
        with self.assertRaises(PriceSourceError) as ctx:
            source.fetch_daily("AAPL", date(2024, 1, 1), date(2024, 1, 5))
        self.assertEqual(ctx.exception.code, "ib_not_enabled")
        self.assertIn("No IB login", ctx.exception.message)


class AnnualEpsTests(unittest.TestCase):
    def test_fy_eps_is_preferred_over_a_later_quarter(self):
        units = {
            "USD/shares": [
                {"val": 17.95, "end": "2026-06-30", "fp": "FY", "form": "10-K", "filed": "2026-07-29"},
                {"val": 4.92, "end": "2026-09-30", "fp": "Q1", "form": "10-Q", "filed": "2026-10-28"},
            ]
        }
        latest_any = _latest_fact(units)
        annual = _latest_fact(units, prefer_fp=("FY",))
        self.assertEqual(latest_any["value"], 4.92)
        self.assertEqual(annual["value"], 17.95)
        self.assertEqual(annual["fp"], "FY")


class ValuationTests(unittest.TestCase):
    def test_missing_eps_does_not_invent_fair_value(self):
        result = compute_valuation(
            "AAPL",
            190.0,
            {"source": "sec_companyfacts", "as_of": "2026-12-27T00:00:00+00:00", "fields": {}},
            4.2,
        )
        self.assertFalse(result["available"])
        self.assertIn("eps_diluted", result["missing_fields"])
        self.assertNotIn("fair_value", result)

    def test_etf_valuation_stays_unavailable_without_a_free_source(self):
        result = compute_valuation("SPY", 500.0, None, 4.2)
        self.assertFalse(result["available"])
        self.assertIn("NAV", result["reason"])

    def test_etf_nav_is_used_when_yfinance_nav_exists(self):
        result = compute_valuation(
            "SPY",
            740.0,
            {"source": "yfinance", "as_of": "2026-12-27T00:00:00+00:00", "fields": {"nav": {"value": 739.85}}},
            4.2,
        )
        self.assertTrue(result["available"])
        self.assertTrue(result["reliable_for_trade"])
        self.assertEqual(result["method"], "etf_nav_from_yfinance")
        self.assertAlmostEqual(result["fair_value"], 739.85)

    def test_quarterly_eps_is_not_capitalized_as_annual(self):
        result = compute_valuation(
            "MSFT",
            466.63,
            {
                "source": "sec_companyfacts",
                "as_of": "2026-12-27T00:00:00+00:00",
                "fields": {"eps_diluted": {"value": 4.92, "fp": "Q1", "form": "10-Q", "end": "2026-09-30"}},
            },
            5.02,
        )
        self.assertFalse(result["available"])
        self.assertFalse(result["reliable_for_trade"])
        self.assertIsNone(result["fair_value"])
        self.assertAlmostEqual(result["diagnostic_fair_value"], 4.92 / 0.0952, places=2)
        self.assertIn("Q1", result["reason"])

    def test_zero_growth_annual_eps_is_not_a_sell_signal(self):
        result = compute_valuation(
            "AAPL",
            345.67,
            {
                "source": "sec_companyfacts",
                "as_of": "2026-12-27T00:00:00+00:00",
                "fields": {"eps_diluted": {"value": 8.98, "fp": "FY", "form": "10-K", "end": "2026-09-26"}},
            },
            5.02,
        )
        self.assertFalse(result["available"])
        self.assertFalse(result["reliable_for_trade"])
        self.assertIsNone(result["fair_value"])
        self.assertAlmostEqual(result["diagnostic_fair_value"], 8.98 / 0.0952, places=2)
        self.assertIn("not comparable", result["reason"])
        self.assertAlmostEqual(result["inputs"]["implied_fair_pe"], 10.50, places=1)
        self.assertGreater(result["inputs"]["market_pe"], 30)

    def test_legacy_rule_still_exposes_the_old_unreliable_fair_value(self):
        result = compute_valuation(
            "AAPL",
            345.67,
            {
                "source": "sec_companyfacts",
                "as_of": "2026-12-27T00:00:00+00:00",
                "fields": {"eps_diluted": {"value": 8.98, "fp": "FY", "form": "10-K"}},
            },
            5.02,
            rules={"use_unreliable_stock_valuation": True},
        )
        self.assertTrue(result["available"])
        self.assertAlmostEqual(result["fair_value"], 8.98 / 0.0952, places=2)


class ScheduleTests(unittest.TestCase):
    def test_print_cron_does_not_seed_paper_holdings(self):
        from pm.daily_job import main
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["--print-cron"])
        self.assertEqual(rc, 0)
        line = buf.getvalue()
        self.assertIn("python3 -m pm.daily_job", line.replace("/usr/bin/python3", "python3"))
        self.assertNotIn("--seed-paper-if-empty", line)


if __name__ == "__main__":
    unittest.main()
