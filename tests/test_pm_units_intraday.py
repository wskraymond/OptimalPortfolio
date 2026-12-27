"""Unit-path and intraday-risk tests. Missing source data stays missing."""
import unittest

from pm.growth_valuation import value_stock
from pm.units import parse_tesla_delivery_release


SAMPLE_RELEASE = """
Tesla Third Quarter 2026 Production, Deliveries & Deployments
Q3 2026 Production Deliveries Subject to operating lease accounting
Model 3/Y 457,387 478,237 1%
Other Models 7,004 8,295 4%
Total 464,391 486,532 1%
"""


class TeslaUnitParseTests(unittest.TestCase):
    def test_delivery_release_totals_are_read_without_inventing_units(self):
        parsed = parse_tesla_delivery_release(SAMPLE_RELEASE)
        self.assertEqual(parsed["quarter"], "Q3 2026")
        self.assertEqual(parsed["production"], 464391)
        self.assertEqual(parsed["deliveries"], 486532)

    def test_q4_release_annual_total_is_read_separately_from_the_quarter(self):
        from pm.units import parse_tesla_annual_totals
        text = (
            "Q4 2022 Production Deliveries Total 439,701 405,278 4% "
            "2022 Production Deliveries Model S/X 71,177 66,705 Model 3/Y 1,298,434 1,247,146 "
            "Total 1,369,611 1,313,851"
        )
        parsed = parse_tesla_annual_totals(text)
        self.assertEqual(parsed["year"], 2022)
        self.assertEqual(parsed["production"], 1369611)
        self.assertEqual(parsed["deliveries"], 1313851)

    def test_quarter_header_is_not_read_as_an_annual_total(self):
        from pm.units import parse_tesla_annual_totals
        parsed = parse_tesla_annual_totals(
            "Q1 2025 Production Deliveries Total 362,615 336,681"
        )
        self.assertIsNone(parsed)

    def test_broken_total_digits_are_not_stored_as_units(self):
        parsed = parse_tesla_delivery_release("Q2 2022 Production Deliveries Total 258,5 8 0 254,695")
        self.assertIsNone(parsed)

    def test_earnings_text_without_a_total_row_is_not_treated_as_units(self):
        parsed = parse_tesla_delivery_release("Q3 2026 financial results. Deliveries remained strong.")
        self.assertIsNone(parsed)


class ProductionGrowthTests(unittest.TestCase):
    def test_growth_average_does_not_jump_over_a_missing_year(self):
        from pm.units import production_growth_average
        growth = production_growth_average([
            {"end": "2020-12-31", "value": 509737},
            {"end": "2023-12-31", "value": 1845985},
            {"end": "2024-12-31", "value": 1773443},
            {"end": "2025-12-31", "value": 1654667},
        ])
        self.assertLess(growth, 0)
        self.assertGreater(growth, -0.08)

    def test_workbook_growth_average_uses_the_last_four_annual_rates(self):
        from pm.units import production_growth_average
        growth = production_growth_average([
            {"end": "2018-12-31", "value": 254530},
            {"end": "2019-12-31", "value": 365284},
            {"end": "2020-12-31", "value": 509737},
            {"end": "2021-12-31", "value": 930422},
            {"end": "2022-12-31", "value": 1369611},
        ])
        self.assertAlmostEqual(growth, 0.5319788891182194, places=6)


class UnitPathTests(unittest.TestCase):
    def _auto_inputs(self):
        return {
            "ticker": "TSLA",
            "price": 400.0,
            "risk_free_pct": 5.02,
            "beta": 1.6,
            "revenue_fy": [
                {"end": "2023-12-31", "value": 96773000000},
                {"end": "2024-12-31", "value": 97690000000},
                {"end": "2025-12-31", "value": 94827000000},
            ],
            "operating_cash_flow_fy": [
                {"end": "2024-12-31", "value": 14923000000},
                {"end": "2025-12-31", "value": 14747000000},
            ],
            "capex_fy": [
                {"end": "2024-12-31", "value": 11342000000},
                {"end": "2025-12-31", "value": 8527000000},
            ],
            "cash": 16000000000,
            "debt": 5000000000,
            "shares": 3200000000,
            "unit_volume_fy": [
                {"end": "2022-12-31", "value": 1369611},
                {"end": "2023-12-31", "value": 1845875},
                {"end": "2024-12-31", "value": 1773443},
                {"end": "2025-12-31", "value": 1654667},
            ],
            "fcf_per_unit": 4000.0,
            "production_growth": 0.08,
        }

    def test_missing_units_keep_the_workbook_path_unavailable(self):
        inputs = self._auto_inputs()
        inputs["unit_volume_fy"] = None
        inputs["fcf_per_unit"] = None
        result = value_stock(inputs)
        self.assertFalse(result["models"]["unit_dcf"]["ok"])
        self.assertFalse(result["reliable_for_trade"])

    def test_sourced_units_reproduce_the_workbook_unit_path(self):
        result = value_stock(self._auto_inputs())
        unit = result["models"]["unit_dcf"]
        self.assertTrue(unit["ok"])
        self.assertEqual(unit["base_units"], 1654667)
        self.assertEqual(unit["fcf_per_unit"], 4000.0)
        self.assertTrue(result["workbook_reconciled"])
        self.assertEqual(result["realizable_growth"]["start_growth"], 0.08)

    def test_unit_path_keeps_negative_workbook_average_without_the_floor(self):
        inputs = self._auto_inputs()
        inputs["production_growth"] = -0.053135991446565445
        result = value_stock(inputs)
        self.assertAlmostEqual(result["models"]["unit_dcf"]["start_growth"], -0.053135991446565445)
        self.assertEqual(result["models"]["unit_dcf"]["base_units"], 1654667)

    def test_unit_path_without_production_growth_stays_diagnostic(self):
        inputs = self._auto_inputs()
        inputs["production_growth"] = None
        result = value_stock(inputs)
        self.assertTrue(result["models"]["unit_dcf"]["ok"])
        self.assertFalse(result["reliable_for_trade"])
        self.assertFalse(result["workbook_reconciled"])


class WorkbookReconciliationTests(unittest.TestCase):
    def test_workbook_window_and_v65_match_cached_cells(self):
        from pm.workbook_check import reconcile_workbook
        result = reconcile_workbook()
        self.assertAlmostEqual(result["workbook_growth"], 0.5319788891182194, places=6)
        self.assertAlmostEqual(result["reproduced_v65"], 167.8720777326098, places=4)
        self.assertAlmostEqual(result["cached_v65"], 167.8720777326098, places=4)
        self.assertEqual(result["label"], "workbook inputs")
        self.assertFalse(result["wacc_cap_applied"])

    def test_live_wacc_is_not_capped_at_18_percent(self):
        from pm.growth_valuation import value_stock
        inputs = {
            "ticker": "TSLA",
            "price": 393.52,
            "risk_free_pct": 5.02,
            "beta": 2.1353286284360182,
            "revenue_fy": [
                {"end": "2023-12-31", "value": 96773000000},
                {"end": "2024-12-31", "value": 97690000000},
                {"end": "2025-12-31", "value": 94827000000},
            ],
            "operating_cash_flow_fy": [{"end": "2025-12-31", "value": 14747000000}],
            "capex_fy": [{"end": "2025-12-31", "value": 8527000000}],
            "cash": 45447000000,
            "debt": 7956000000,
            "shares": 3952757946,
            "unit_volume_fy": [{"end": "2025-12-31", "value": 1654667}],
            "fcf_per_unit": 3801.656226373348,
            "production_growth": 0.17839426766892752,
        }
        result = value_stock(inputs)
        self.assertGreater(result["wacc"]["wacc"], 0.17)
        self.assertLess(result["wacc"]["wacc"], 0.18)
        high = dict(inputs)
        high["beta"] = 3.0
        high_result = value_stock(high)
        self.assertGreater(high_result["wacc"]["wacc"], 0.18)


class StoredReadTests(unittest.TestCase):
    def test_dashboard_unit_and_intraday_reads_do_not_refetch_when_refresh_is_off(self):
        import inspect
        from pm import intraday_view, unit_path
        unit_src = inspect.getsource(unit_path.load_unit_path)
        intra_src = inspect.getsource(intraday_view.load_intraday_risk)
        self.assertIn("refresh", unit_src)
        self.assertIn("load_unit_observations", unit_src)
        self.assertIn("if refresh", intra_src)
        self.assertIn("load_intraday_bars", intra_src)


class IntradayRiskTests(unittest.TestCase):
    def test_intraday_risk_uses_intraday_bars_and_rejects_daily_closes(self):
        from pm.intraday import intraday_risk_from_bars

        bars = [
            {"ts": "2026-12-24T14:30:00+00:00", "close": 100.0, "source": "yahoo_chart_5m"},
            {"ts": "2026-12-24T14:35:00+00:00", "close": 101.0, "source": "yahoo_chart_5m"},
            {"ts": "2026-12-24T14:40:00+00:00", "close": 99.5, "source": "yahoo_chart_5m"},
            {"ts": "2026-12-24T14:45:00+00:00", "close": 100.5, "source": "yahoo_chart_5m"},
        ]
        risk = intraday_risk_from_bars("AAPL", bars)
        self.assertTrue(risk["available"])
        self.assertEqual(risk["bar_count"], 4)
        self.assertEqual(risk["source"], "yahoo_chart_5m")
        self.assertGreater(risk["realized_vol_pct"], 0)

        daily = [
            {"date": "2026-12-23", "close": 100.0, "source": "yahoo_chart"},
            {"date": "2026-12-24", "close": 101.0, "source": "yahoo_chart"},
        ]
        rejected = intraday_risk_from_bars("AAPL", daily)
        self.assertFalse(rejected["available"])
        self.assertIn("intraday", rejected["reason"].lower())


if __name__ == "__main__":
    unittest.main()
