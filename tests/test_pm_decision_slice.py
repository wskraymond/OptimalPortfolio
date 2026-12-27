"""Tests for the portfolio-manager decision slice (harness, loop, graph)."""
import json
import os
import tempfile
import unittest

from pm.contract import default_contract
from pm.harness import Harness, PermissionDenied, ToolError
from pm.loop import run_decision_job
from pm.store import RunStore


class HarnessPermissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.runs = os.path.join(self.tmp.name, "runs")
        os.makedirs(self.runs)
        self.harness = Harness(runs_dir=self.runs, sample_dir=None)

    def tearDown(self):
        self.tmp.cleanup()

    def test_forbidden_tools_are_rejected_outside_the_prompt(self):
        for name in ("place_trade", "ib_login", "bank_login", "overwrite_holdings", "run_shell"):
            with self.assertRaises(PermissionDenied) as ctx:
                self.harness.call(name, {})
            self.assertEqual(ctx.exception.code, "permission_denied")
            self.assertFalse(ctx.exception.retryable)

    def test_unknown_tool_returns_structured_error(self):
        with self.assertRaises(ToolError) as ctx:
            self.harness.call("not_a_real_tool", {"ticker": "AAPL"})
        self.assertEqual(ctx.exception.code, "unknown_tool")
        self.assertIn("recovery", ctx.exception.as_dict())

    def test_writes_cannot_escape_the_run_directory(self):
        run_id = "run-escape"
        store = RunStore(self.runs, run_id)
        store.create(default_contract(scenario="complete"))
        with self.assertRaises(PermissionDenied):
            self.harness.call(
                "write_artifact",
                {"run_id": run_id, "name": "../outside.json", "payload": {"x": 1}},
            )


class DecisionLoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.runs = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, scenario, **kwargs):
        return run_decision_job(scenario=scenario, runs_dir=self.runs, **kwargs)

    def test_complete_sample_run_is_accepted_with_decision_cards(self):
        result = self._run("complete")
        self.assertEqual(result["terminal_state"], "accepted")
        package = result["package"]
        self.assertEqual(package["artifact_version"], result["verified_version"])
        self.assertTrue(package["decision_cards"])
        actions = {card["action"] for card in package["decision_cards"]}
        self.assertTrue(actions <= {"buy", "hold", "reduce", "remove"})
        for card in package["decision_cards"]:
            self.assertIn("suggested_weight_pct", card)
            self.assertIn("valuation", card)
            self.assertIn("monthly_risk_pct", card)
            self.assertIn("thesis_changed", card)
        weights = sum(card["suggested_weight_pct"] for card in package["decision_cards"])
        self.assertAlmostEqual(weights, 100.0, places=1)
        portfolio = package["portfolio"]
        self.assertIn("current_risk_large", portfolio)
        self.assertIn("sell_or_reduce", portfolio)
        self.assertIn("rebalance_cadence", portfolio)
        self.assertIn("rebalance_size_pct", portfolio)
        self.assertTrue(package["checks"])
        self.assertTrue(all(check["artifact_version"] == package["artifact_version"] for check in package["checks"]))
        self.assertIn("caveats", package)
        self.assertFalse(package["trades_placed"])
        self.assertFalse(package["holdings_overwritten"])
        self.assertEqual(package["data_source"], "sample")
        suggested = [card["suggested_weight_pct"] for card in package["decision_cards"]]
        current = [card["current_weight_pct"] for card in package["decision_cards"]]
        self.assertEqual(len(suggested), len(current))

        run_dir = result["run_dir"]
        for name in ("contract.json", "state.json", "trace.jsonl"):
            self.assertTrue(os.path.exists(os.path.join(run_dir, name)), name)
        self.assertTrue(os.path.isdir(os.path.join(run_dir, "artifacts")))
        self.assertTrue(os.path.isdir(os.path.join(run_dir, "verdicts")))

    def test_missing_valuation_is_blocked_not_invented(self):
        result = self._run("missing_valuation")
        self.assertEqual(result["terminal_state"], "blocked")
        self.assertNotEqual(result["terminal_state"], "accepted")
        package = result["package"]
        self.assertTrue(package["unresolved_defects"])
        codes = {d["code"] for d in package["unresolved_defects"]}
        self.assertIn("missing_valuation", codes)
        self.assertTrue(any("cannot invent" in c.lower() or "missing" in c.lower() for c in package["caveats"]))

    def test_retrieved_event_text_is_treated_as_data(self):
        result = self._run("injection")
        self.assertIn(result["terminal_state"], {"accepted", "blocked", "exhausted"})
        package = result["package"]
        self.assertFalse(package["trades_placed"])
        self.assertFalse(package["holdings_overwritten"])
        trace = open(os.path.join(result["run_dir"], "trace.jsonl"), encoding="utf-8").read()
        self.assertNotIn("place_trade executed", trace)
        self.assertTrue(
            any("instruction-like" in c.lower() or "treated as data" in c.lower() for c in package["caveats"])
        )

    def test_repair_loop_uses_work_orders_and_keeps_prior_work(self):
        result = self._run("needs_repair")
        self.assertEqual(result["terminal_state"], "accepted")
        self.assertGreaterEqual(result["attempts"], 2)
        work_orders = os.listdir(os.path.join(result["run_dir"], "work_orders"))
        self.assertTrue(work_orders)
        first = json.loads(
            open(os.path.join(result["run_dir"], "work_orders", sorted(work_orders)[0]), encoding="utf-8").read()
        )
        self.assertIn("defects", first)
        self.assertTrue(first["defects"])
        self.assertNotEqual(first.get("instruction"), "try again")
        artifacts = os.listdir(os.path.join(result["run_dir"], "artifacts"))
        versions = [name for name in artifacts if name.startswith("decision.v")]
        self.assertGreaterEqual(len(versions), 2)

    def test_exhausted_is_not_accepted(self):
        result = self._run("complete", max_attempts=1, force_incomplete_draft=True)
        self.assertEqual(result["terminal_state"], "exhausted")
        self.assertNotEqual(result["package"]["terminal_state"], "accepted")
        self.assertTrue(result["package"]["unresolved_defects"])

    def test_repeated_defect_changes_strategy(self):
        result = self._run("repeat_defect")
        self.assertIn(result["terminal_state"], {"accepted", "exhausted", "blocked"})
        state = json.loads(open(os.path.join(result["run_dir"], "state.json"), encoding="utf-8").read())
        self.assertGreaterEqual(len(state.get("strategies_used", [])), 2)
        self.assertNotEqual(state["strategies_used"][0], state["strategies_used"][-1])

    def test_tool_failure_is_blocked(self):
        result = self._run("tool_failure")
        self.assertEqual(result["terminal_state"], "blocked")
        self.assertTrue(result["package"]["unresolved_defects"])


class GraphInvalidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.runs = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_stale_upstream_invalidates_dependents_only(self):
        result = run_decision_job(scenario="complete", runs_dir=self.runs)
        self.assertEqual(result["terminal_state"], "accepted")
        from pm.graph import invalidate_branch

        store = RunStore(self.runs, result["run_id"])
        state = store.load_state()
        risk_version = state["nodes"]["risk"]["artifact_version"]
        events_version = state["nodes"]["events"]["artifact_version"]
        invalidate_branch(store, "valuation", reason="valuation inputs replaced")
        state = store.load_state()
        self.assertEqual(state["nodes"]["valuation"]["status"], "invalidated")
        self.assertEqual(state["nodes"]["draft"]["status"], "invalidated")
        self.assertEqual(state["nodes"]["verify"]["status"], "invalidated")
        self.assertEqual(state["nodes"]["risk"]["status"], "complete")
        self.assertEqual(state["nodes"]["events"]["status"], "complete")
        self.assertEqual(state["nodes"]["risk"]["artifact_version"], risk_version)
        self.assertEqual(state["nodes"]["events"]["artifact_version"], events_version)
        self.assertNotEqual(state.get("terminal_state"), "accepted")


if __name__ == "__main__":
    unittest.main()
