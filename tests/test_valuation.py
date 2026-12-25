"""Unit tests for the workbook DCF and valuation helpers. No network required."""

import os
import sys
import unittest

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
if WEB not in sys.path:
    sys.path.insert(0, WEB)

from valuation.classify import classify
from valuation.excel_reference import tesla_workbook_reference
from valuation.fetch import normalize_ticker, parse_vehicle_units
from valuation.models import fade_forecast, multiple_price, ten_year_return


class WorkbookDcfTests(unittest.TestCase):
    def test_tesla_workbook_prices_match_excel_cache(self):
        ref = tesla_workbook_reference()
        prices = {c["label"]: c["price_per_share"] for c in ref["cases"]}
        self.assertAlmostEqual(prices["Base WACC 11.25%"], 167.8720777326098, places=6)
        self.assertAlmostEqual(prices["WACC 10.25%"], 191.47505654710926, places=6)
        self.assertAlmostEqual(prices["WACC 12.25%"], 148.99516368862186, places=6)

    def test_workbook_year_path(self):
        years = tesla_workbook_reference()["years"]
        self.assertEqual(len(years), 10)
        self.assertAlmostEqual(years[0]["growth"], 0.53197888911821944, places=8)
        self.assertAlmostEqual(years[3]["growth"], 0.53197888911821944, places=8)
        self.assertAlmostEqual(years[4]["growth"], 0.53197888911821944 / 2, places=8)
        self.assertAlmostEqual(years[0]["fcf_musd"], 12060.51578487402, places=4)


class HelperTests(unittest.TestCase):
    def test_ticker_validation(self):
        self.assertEqual(normalize_ticker(" tsla "), "TSLA")
        self.assertIsNone(normalize_ticker("../etc"))
        self.assertIsNone(normalize_ticker(""))

    def test_parse_vehicle_units(self):
        produced, delivered = parse_vehicle_units(
            "In 2025, we produced approximately 1.66 million consumer vehicles and delivered approximately 1.64 million consumer vehicles."
        )
        self.assertAlmostEqual(produced, 1_660_000)
        self.assertAlmostEqual(delivered, 1_640_000)
        produced, delivered = parse_vehicle_units(
            "In 2022, we produced 1,369,611 consumer vehicles and delivered 1,313,851 consumer vehicles"
        )
        self.assertEqual(produced, 1_369_611)
        self.assertEqual(delivered, 1_313_851)

    def test_tesla_is_hybrid(self):
        info = classify("TSLA", "Consumer Cyclical", "Auto Manufacturers",
                        "artificial intelligence robotaxi energy storage")
        self.assertTrue(info["hybrid"])
        self.assertIn("automobile", info["families"])
        self.assertIn("technology", info["families"])

    def test_bank_is_finance(self):
        info = classify("JPM", "Financial Services", "Banks - Diversified", "")
        self.assertEqual(info["primary"], "finance")

    def test_walmart_stays_retail_without_two_tech_signals(self):
        info = classify("WMT", "Consumer Defensive", "Discount Stores",
                        "Walmart uses software in its stores.")
        self.assertEqual(info["primary"], "retail_consumer")
        self.assertFalse(info["hybrid"])

    def test_fade_and_forward_return(self):
        rows = fade_forecast(100.0, 0.20, years=6, high_growth_years=4)
        self.assertAlmostEqual(rows[0]["growth"], 0.20)
        self.assertAlmostEqual(rows[4]["growth"], 0.10)
        fwd = ten_year_return(100.0, 200.0, 0.02)
        self.assertTrue(fwd["ok"])
        self.assertEqual(len(fwd["yearly"]), 10)
        self.assertGreater(fwd["total_return_10y"], 1.0)

    def test_pe_multiple_uses_eps_not_firm_earnings(self):
        # EPS $2 × peer P/E 15 = $30 per share. Dividing by shares again would be wrong.
        result = multiple_price(2.0, 15.0, shares=1_000_000_000, per_share_metric=True)
        self.assertTrue(result["ok"])
        self.assertAlmostEqual(result["price_per_share"], 30.0)


if __name__ == "__main__":
    unittest.main()
