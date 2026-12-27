"""Growth-aware valuation faithful to the workbook fade, without invented inputs."""
import unittest

from pm.growth_valuation import (
    classify_ticker,
    fade_growth_path,
    value_stock,
)


class WorkbookFadeTests(unittest.TestCase):
    def test_fade_holds_growth_then_halves(self):
        rates = fade_growth_path(0.20, years=10, high_growth_years=4)
        self.assertEqual(len(rates), 10)
        self.assertEqual(rates[:4], [0.20, 0.20, 0.20, 0.20])
        self.assertAlmostEqual(rates[4], 0.10)
        self.assertAlmostEqual(rates[5], 0.05)

    def test_tesla_is_classified_as_automobile_plus_technology(self):
        result = classify_ticker("TSLA")
        self.assertEqual(result["families"], ["automobile", "technology"])
        self.assertTrue(result["hybrid"])


class GrowthValuationTests(unittest.TestCase):
    def _tech_inputs(self):
        return {
            "ticker": "AAPL",
            "price": 345.67,
            "risk_free_pct": 5.02,
            "beta": 1.15,
            "revenue_fy": [
                {"end": "2023-09-30", "value": 383285000000},
                {"end": "2024-09-28", "value": 391035000000},
                {"end": "2025-09-27", "value": 416161000000},
                {"end": "2026-09-26", "value": 478834000000},
            ],
            "operating_cash_flow_fy": [
                {"end": "2024-09-28", "value": 118254000000},
                {"end": "2025-09-27", "value": 111482000000},
                {"end": "2026-09-26", "value": 145097000000},
            ],
            "capex_fy": [
                {"end": "2024-09-28", "value": 9447000000},
                {"end": "2025-09-27", "value": 12715000000},
                {"end": "2026-09-26", "value": 9041000000},
            ],
            "cash": 36305000000,
            "debt": 78114000000,
            "shares": 14532182000,
            "equity": 112093000000,
            "net_income": 132175000000,
            "unit_volume_fy": None,
            "fcf_per_unit": None,
        }

    def test_missing_shares_does_not_invent_a_fair_value(self):
        inputs = self._tech_inputs()
        inputs["shares"] = None
        result = value_stock(inputs)
        self.assertFalse(result["available"])
        self.assertFalse(result["reliable_for_trade"])
        self.assertIsNone(result["fair_value"])
        self.assertIn("shares", result["missing_fields"])

    def test_unit_dcf_is_unavailable_without_workbook_unit_inputs(self):
        result = value_stock(self._tech_inputs())
        unit = (result.get("models") or {}).get("unit_dcf") or {}
        self.assertFalse(unit.get("ok"))
        self.assertIn("unit", (unit.get("reason") or "").lower())

    def test_growth_dcf_uses_workbook_fade_and_is_comparable_enough_to_store(self):
        result = value_stock(self._tech_inputs())
        self.assertFalse(result["reliable_for_trade"])
        self.assertIsNone(result["fair_value"])
        self.assertIsNotNone(result["diagnostic_fair_value"])
        self.assertGreater(result["diagnostic_fair_value"], 50)
        self.assertIn("peer_ev_ebitda", result["missing_fields"])
        self.assertEqual(result["method"], "growth_aware_combined_equity_value")
        self.assertIn("fcff_dcf", result["models"])
        self.assertTrue(result["models"]["fcff_dcf"]["ok"])
        self.assertEqual(result["models"]["fcff_dcf"]["years"][0]["growth"], result["realizable_growth"]["start_growth"])
        self.assertIn("ten_year_return", result)
        self.assertIn("steady_business", result)
        self.assertIn("confidence", result)
        self.assertIn("unrealized_potential", result)
        self.assertEqual(result["industry"]["primary"], "technology")

    def test_extreme_roe_does_not_enter_the_combined_value(self):
        inputs = self._tech_inputs()
        inputs["ticker"] = "CL"
        inputs["equity"] = 54000000
        inputs["net_income"] = 2132000000
        result = value_stock(inputs)
        residual = (result.get("models") or {}).get("residual_income") or {}
        self.assertFalse(residual.get("ok"))
        self.assertIn("ROE", residual.get("reason") or "")
        if result.get("diagnostic_fair_value") is not None:
            self.assertLess(result["diagnostic_fair_value"], 1000)

    def test_negative_fcf_is_not_forced_into_a_growth_dcf(self):
        inputs = self._tech_inputs()
        inputs["operating_cash_flow_fy"] = [{"end": "2026-09-26", "value": 100}]
        inputs["capex_fy"] = [{"end": "2026-09-26", "value": 500}]
        result = value_stock(inputs)
        self.assertFalse(result["models"]["fcff_dcf"]["ok"])
        if not result["available"]:
            self.assertIsNone(result["fair_value"])
            self.assertFalse(result["reliable_for_trade"])


if __name__ == "__main__":
    unittest.main()
