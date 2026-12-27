"""Tests for free-data plumbing that does not invent numbers or log in to IB."""
import unittest
from datetime import date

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
        self.assertIn("ETF", result["reason"])


if __name__ == "__main__":
    unittest.main()
