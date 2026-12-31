"""Growth-aware valuation faithful to the workbook fade, without invented inputs."""
import unittest

from pm.growth_valuation import (
    classify_ticker,
    fade_growth_path,
    value_stock,
)


class AnnualHistoryTests(unittest.TestCase):
    def test_quarter_length_10k_facts_are_not_treated_as_annual(self):
        from pm.freedata import _fy_series
        units = {"USD": [
            {"val": 88293000000, "start": "2017-10-01", "end": "2017-12-30", "fp": "FY", "form": "10-K", "filed": "2019-10-31"},
            {"val": 265595000000, "start": "2017-10-01", "end": "2018-09-29", "fp": "FY", "form": "10-K", "filed": "2019-10-31"},
            {"val": 260174000000, "start": "2018-09-30", "end": "2019-09-28", "fp": "FY", "form": "10-K", "filed": "2021-10-29"},
        ]}
        series = _fy_series(units)
        self.assertEqual([row["end"] for row in series], ["2018-09-29", "2019-09-28"])

    def test_cagr_uses_dates_not_row_count(self):
        from pm.growth_valuation import revenue_cagr
        points = [
            {"end": "2023-09-30", "value": 383285000000},
            {"end": "2024-09-28", "value": 391035000000},
            {"end": "2025-09-27", "value": 416161000000},
            {"end": "2026-09-26", "value": 478834000000},
        ]
        growth = revenue_cagr(points)
        self.assertGreater(growth, 0.07)
        self.assertLess(growth, 0.09)


class SummaryAgreementTests(unittest.TestCase):
    def test_sell_list_matches_final_card_actions(self):
        from pm.producer import produce_decision
        inputs = {
            "data_source": "cassandra_free_data",
            "holdings": {"as_of": "2026-12-24", "holdings": [
                {"ticker": "BRK-B", "qty": 8, "price": 587.84, "avg_cost": 500, "market_value": 4702.72, "target_weight_pct": 12, "position": "Long"},
                {"ticker": "SPY", "qty": 10, "price": 740.23, "avg_cost": 700, "market_value": 7402.3, "target_weight_pct": 16, "position": "Long"},
            ]},
            "valuations": {"source": "computed_from_cassandra_free_data", "valuations": {
                "BRK-B": {"fair_value": 527.0, "method": "growth_aware_combined_equity_value", "gap_pct": -10.35, "long_term_return_pct": 18.0, "reliable_for_trade": True, "available": True},
                "SPY": {"fair_value": 739.85, "method": "etf_nav_from_yfinance", "gap_pct": -0.05, "long_term_return_pct": 12.0, "reliable_for_trade": True, "available": True},
            }},
            "events": {"events": []},
            "risk": {"BRK-B": {"monthly_risk_pct": 4.1}, "SPY": {"monthly_risk_pct": 3.0}},
            "policy": {"max_weight_pct": 25.0, "monthly_risk_high_pct": 8.0, "portfolio_monthly_risk_large_pct": 4.5, "rebalance_band_pct": 2.0},
        }
        draft = produce_decision("evidence_draft", inputs)
        sell = set(draft["portfolio"]["sell_or_reduce"])
        card_sell = {c["ticker"] for c in draft["decision_cards"] if c["action"] in ("reduce", "remove")}
        self.assertEqual(sell, card_sell)


class WorkbookFadeTests(unittest.TestCase):
    def test_fade_holds_growth_then_halves(self):
        rates = fade_growth_path(0.20, years=10, high_growth_years=4)
        self.assertEqual(len(rates), 10)
        self.assertEqual(rates[:4], [0.20, 0.20, 0.20, 0.20])
        self.assertAlmostEqual(rates[4], 0.10)
        self.assertAlmostEqual(rates[5], 0.05)

    def test_industry_comes_from_stored_sic_not_the_ticker_name(self):
        apple = classify_ticker("AAPL", sic=3571, sic_description="Electronic Computers")
        self.assertEqual(apple["primary"], "technology")
        self.assertFalse(apple["hybrid"])
        self.assertIn("SIC", apple["reason"])
        tesla = classify_ticker("TSLA", sic=3711, sic_description="Motor Vehicles & Passenger Car Bodies")
        self.assertEqual(tesla["primary"], "automobile")
        self.assertEqual(tesla["families"], ["automobile"])
        self.assertFalse(tesla["hybrid"])
        unnamed = classify_ticker("AAPL")
        self.assertEqual(unnamed["primary"], "general")
        self.assertNotIn("known business", unnamed["reason"])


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
            "sic": 3571,
            "sic_description": "Electronic Computers",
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
        self.assertNotIn("peer_ev_ebitda", result["missing_fields"])
        self.assertIn("workbook", (result.get("reason") or "").lower())
        self.assertEqual(result["method"], "growth_aware_combined_equity_value")
        self.assertIn("fcff_dcf", result["models"])
        self.assertTrue(result["models"]["fcff_dcf"]["ok"])
        self.assertEqual(result["models"]["fcff_dcf"]["years"][0]["growth"], result["realizable_growth"]["start_growth"])
        self.assertIn("ten_year_return", result)
        self.assertIn("steady_business", result)
        self.assertIn("confidence", result)
        self.assertIn("unrealized_potential", result)
        self.assertEqual(result["industry"]["primary"], "technology")

    def test_technology_estimate_is_displayed_without_becoming_a_trade_input(self):
        result = value_stock(self._tech_inputs())
        self.assertIsNotNone(result.get("displayed_estimate"))
        self.assertEqual(result["displayed_estimate"], result["diagnostic_fair_value"])
        self.assertFalse(result["reliable_for_trade"])
        self.assertIsNone(result["fair_value"])
        self.assertTrue(result["models"]["fcff_dcf"]["ok"])
        self.assertGreaterEqual(len(result["models"]["fcff_dcf"]["years"]), 10)
        self.assertIn("combination_rules", result)
        self.assertIn("fcff_dcf", result["combination_rules"]["weights"])
        self.assertTrue(result["steady_business"]["ok"])
        self.assertFalse(result["unrealized_potential"]["available"])
        self.assertTrue(result["ten_year_return"]["ok"])
        self.assertIn("growth", (result.get("estimate_explanation") or "").lower())

    def test_user_hybrid_families_are_not_taken_from_the_ticker_name(self):
        inputs = self._tech_inputs()
        inputs["ticker"] = "TSLA"
        inputs["sic"] = 3711
        inputs["industry_families"] = ["automobile", "technology"]
        inputs["unit_volume_fy"] = [{"end": "2024-12-31", "value": 1000}, {"end": "2025-12-31", "value": 1100}]
        inputs["fcf_per_unit"] = 1000.0
        inputs["production_growth"] = 0.10
        result = value_stock(inputs)
        self.assertEqual(result["industry"]["families"], ["automobile", "technology"])
        self.assertTrue(result["industry"]["hybrid"])
        self.assertIn("Valuation tab", result["industry"]["reason"])
        self.assertIn("Valuation tab", result["industry"]["reason"])

    def test_selected_model_without_inputs_stays_missing(self):
        inputs = self._tech_inputs()
        inputs["selected_models"] = ["unit_dcf"]
        result = value_stock(inputs)
        unit = result["models"]["unit_dcf"]
        self.assertFalse(unit.get("ok"))
        self.assertIn("missing", (unit.get("reason") or "").lower())
        self.assertIsNone(result.get("displayed_estimate"))
        self.assertEqual(result["combination_rules"]["selected_models"], ["unit_dcf"])

    def test_finance_company_uses_residual_income_as_the_sector_model(self):
        inputs = self._tech_inputs()
        inputs["ticker"] = "JPM"
        inputs["sic"] = 6021
        inputs["equity"] = 300000000000
        inputs["net_income"] = 45000000000
        inputs["shares"] = 2800000000
        inputs["price"] = 240.0
        result = value_stock(inputs)
        self.assertEqual(result["industry"]["primary"], "finance")
        self.assertTrue(result["models"]["residual_income"]["ok"])
        self.assertIsNotNone(result.get("displayed_estimate"))
        self.assertEqual(result["combination_rules"]["weights"].get("residual_income"), 1.0)
        self.assertNotIn("fcff_dcf", result["combination_rules"]["weights"])

    def test_complete_cashflow_model_is_not_a_sell_input_without_workbook_growth_source(self):
        inputs = self._tech_inputs()
        inputs["price"] = 345.67
        result = value_stock(inputs)
        self.assertTrue(result["models"]["fcff_dcf"]["ok"])
        self.assertIsNotNone(result["diagnostic_fair_value"])
        self.assertLess(result["diagnostic_fair_value"], inputs["price"])
        self.assertFalse(result["reliable_for_trade"])
        self.assertIsNone(result["fair_value"])
        self.assertIn("production", (result.get("reason") or "").lower())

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
