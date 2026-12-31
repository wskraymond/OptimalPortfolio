"""Paper book records fills and mark-to-market without broker orders."""
import unittest

from pm.paper import PaperBook


class PaperBookTests(unittest.TestCase):
    def test_fill_records_price_qty_time_and_mark_to_market(self):
        book = PaperBook(cash=10000)
        fill = book.fill("AAPL", "buy", 10, 100.0, "2026-09-01", "weekly_trade")
        self.assertEqual(fill["qty"], 10)
        self.assertEqual(fill["price"], 100.0)
        self.assertEqual(fill["filled_at"], "2026-09-01")
        snap = book.snapshot({"AAPL": 110.0}, "2026-09-08")
        self.assertAlmostEqual(fill["trading_cost"], 0.5)
        self.assertAlmostEqual(snap["nav"], 10000 - 1000 - 0.5 + 1100)
        self.assertEqual(snap["holdings"][0]["qty"], 10)

    def test_sell_cannot_exceed_position(self):
        book = PaperBook(cash=10000)
        book.fill("MSFT", "buy", 5, 200.0, "2026-09-01", "quarterly_rebalance")
        fill = book.fill("MSFT", "sell", 50, 210.0, "2026-09-08", "weekly_trade")
        self.assertEqual(fill["qty"], 5)
        self.assertEqual(book.positions["MSFT"]["qty"], 0)


class ImprovementRuleTests(unittest.TestCase):
    def test_unreliable_valuation_does_not_force_a_reduce(self):
        from pm.producer import produce_decision

        inputs = {
            "data_source": "cassandra_free_data",
            "holdings": {
                "as_of": "2026-12-24",
                "holdings": [
                    {"ticker": "AAPL", "qty": 10, "price": 345.67, "avg_cost": 300, "market_value": 3456.7, "target_weight_pct": 16, "position": "Long"},
                    {"ticker": "SPY", "qty": 10, "price": 740.23, "avg_cost": 700, "market_value": 7402.3, "target_weight_pct": 16, "position": "Long"},
                ],
            },
            "valuations": {
                "source": "computed_from_cassandra_free_data",
                "valuations": {
                    "AAPL": {
                        "fair_value": None,
                        "diagnostic_fair_value": 94.33,
                        "method": "unavailable",
                        "reason": "Zero-growth capitalization is not comparable to market price.",
                        "gap_pct": None,
                        "long_term_return_pct": 18.0,
                        "reliable_for_trade": False,
                        "available": False,
                    },
                    "SPY": {
                        "fair_value": 739.85,
                        "method": "etf_nav_from_yfinance",
                        "gap_pct": -0.05,
                        "long_term_return_pct": 12.0,
                        "reliable_for_trade": True,
                        "available": True,
                    },
                },
            },
            "events": {"events": []},
            "risk": {"AAPL": {"monthly_risk_pct": 5.0}, "SPY": {"monthly_risk_pct": 3.0}},
            "policy": {
                "max_weight_pct": 25.0,
                "monthly_risk_high_pct": 8.0,
                "portfolio_monthly_risk_large_pct": 4.5,
                "rebalance_band_pct": 2.0,
            },
        }
        draft = produce_decision("evidence_draft", inputs)
        aapl = next(card for card in draft["decision_cards"] if card["ticker"] == "AAPL")
        self.assertNotEqual(aapl["action"], "reduce")
        self.assertIn("not reliable", aapl["rationale"].lower() + " " + " ".join(aapl.get("valuation", {}).get("reason") or "").lower() + aapl["rationale"].lower())
        self.assertIsNone(aapl["valuation"]["fair_value"])

    def test_improvement_applies_a_named_rule_change(self):
        from pm.operating_loop import diagnose_and_improve

        before = {
            "paper_return": -0.0708,
            "market_return": -0.0382,
            "paper_sharpe": -1.139,
            "market_sharpe": -0.519,
            "improvement_triggered": True,
        }
        version = {
            "version_id": "platform-0.1.0",
            "rules": {"use_unreliable_stock_valuation": True, "weekly_step": 0.5},
        }
        diagnosis = diagnose_and_improve(before, version, unreliable_stock_tickers=["AAPL", "MSFT", "CL", "BRK-B"])
        self.assertTrue(diagnosis["changed"])
        self.assertIn("unreliable", diagnosis["cause"].lower())
        self.assertFalse(diagnosis["version"]["rules"]["use_unreliable_stock_valuation"])
        self.assertNotEqual(diagnosis["version"]["version_id"], version["version_id"])
        self.assertFalse(diagnosis["human_wait"])

    def test_unreconciled_stock_fair_value_does_not_force_a_reduce(self):
        from pm.producer import produce_decision

        inputs = {
            "data_source": "cassandra_free_data",
            "holdings": {
                "as_of": "2026-12-24",
                "holdings": [
                    {"ticker": "AAPL", "qty": 10, "price": 345.67, "avg_cost": 300, "market_value": 3456.7, "target_weight_pct": 16, "position": "Long"},
                    {"ticker": "SPY", "qty": 10, "price": 740.23, "avg_cost": 700, "market_value": 7402.3, "target_weight_pct": 16, "position": "Long"},
                ],
            },
            "valuations": {
                "source": "computed_from_cassandra_free_data",
                "valuations": {
                    "AAPL": {
                        "fair_value": None,
                        "diagnostic_fair_value": 147.99,
                        "method": "unavailable",
                        "reason": "Cash-flow model is complete, but starting growth is historical revenue CAGR rather than the workbook production-growth average, so the gap is not reconciled with the workbook.",
                        "gap_pct": None,
                        "long_term_return_pct": 18.0,
                        "reliable_for_trade": False,
                        "available": False,
                    },
                    "SPY": {
                        "fair_value": 739.85,
                        "method": "etf_nav_from_yfinance",
                        "gap_pct": -0.05,
                        "long_term_return_pct": 12.0,
                        "reliable_for_trade": True,
                        "available": True,
                    },
                },
            },
            "events": {"events": []},
            "risk": {"AAPL": {"monthly_risk_pct": 5.0}, "SPY": {"monthly_risk_pct": 3.0}},
            "policy": {
                "max_weight_pct": 25.0,
                "monthly_risk_high_pct": 8.0,
                "portfolio_monthly_risk_large_pct": 4.5,
                "rebalance_band_pct": 2.0,
            },
        }
        draft = produce_decision("evidence_draft", inputs)
        aapl = next(card for card in draft["decision_cards"] if card["ticker"] == "AAPL")
        self.assertNotEqual(aapl["action"], "reduce")
        self.assertIsNone(aapl["valuation"]["fair_value"])
        self.assertEqual(aapl["valuation"]["diagnostic_fair_value"], 147.99)

    def test_worse_platform_version_is_restored_under_a_new_id(self):
        from pm.operating_loop import choose_active_version

        previous = {
            "version_id": "platform-0.3.0",
            "rules": {"use_growth_valuation": True, "require_workbook_reconciliation": True, "weekly_step": 0.5},
        }
        candidate = {
            "version_id": "platform-0.3.0",
            "rules": {"use_growth_valuation": True, "require_workbook_reconciliation": False, "weekly_step": 0.5},
        }
        previous_review = {"paper_return": -0.0110, "paper_sharpe": -0.138}
        candidate_review = {"paper_return": -0.0201, "paper_sharpe": -0.265}
        choice = choose_active_version(previous, previous_review, candidate, candidate_review)
        self.assertTrue(choice["regressed"])
        self.assertTrue(choice["restored"])
        self.assertEqual(choice["version"]["rules"], previous["rules"])
        self.assertNotEqual(choice["version"]["version_id"], "platform-0.3.0")
        self.assertNotEqual(choice["version"]["version_id"], previous["version_id"])
        self.assertIn("worse", choice["cause"].lower())


if __name__ == "__main__":
    unittest.main()
