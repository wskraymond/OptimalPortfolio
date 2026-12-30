"""Portfolio math must pair each weight, return, expense, and covariance entry by ticker."""
import unittest
from types import SimpleNamespace

import numpy as np
import pandas as pd

from analytics.Allocation import Allocation
from analytics.Stats import Stats
from analytics.expense_ratio import expense_ratio_fraction


class ExpenseRatioUnitTests(unittest.TestCase):
    def test_yfinance_percent_is_converted_to_a_fraction(self):
        self.assertAlmostEqual(expense_ratio_fraction(0.40, source="yfinance"), 0.004)
        self.assertAlmostEqual(expense_ratio_fraction(0.03, source="yfinance"), 0.0003)
        self.assertAlmostEqual(expense_ratio_fraction(0.0945, source="yfinance"), 0.000945)

    def test_yfinance_source_divides_a_small_percent_quote(self):
        self.assertAlmostEqual(expense_ratio_fraction(0.015, source="yfinance"), 0.00015)

    def test_yahooquery_fraction_is_left_as_a_fraction(self):
        self.assertAlmostEqual(expense_ratio_fraction(0.004, source="yahooquery"), 0.004)
        self.assertAlmostEqual(expense_ratio_fraction(0.0003, source="yahooquery"), 0.0003)
        self.assertAlmostEqual(expense_ratio_fraction(0.000945, source="yahooquery"), 0.000945)

    def test_unknown_fraction_is_not_divided(self):
        self.assertAlmostEqual(expense_ratio_fraction(0.004), 0.004)
        self.assertAlmostEqual(expense_ratio_fraction(0.0003), 0.0003)

    def test_unknown_percent_style_value_is_not_treated_as_a_forty_percent_fee(self):
        # Existing GLD row stores yfinance netExpenseRatio 0.40, meaning 0.40%.
        self.assertAlmostEqual(expense_ratio_fraction(0.40), 0.004)
        self.assertAlmostEqual(expense_ratio_fraction(0.18), 0.0018)


class _Fund:
    def __init__(self, expense_ratio):
        self.expense_ratio = expense_ratio


class _Store:
    def __init__(self, expenses, sources):
        self.expenses = expenses
        self.sources = sources

    def select_dividends_in_pd_by_range(self, ticker, fromDate, toDate):
        return pd.DataFrame(columns=["amount"])

    def select_fund(self, ticker):
        if ticker not in self.expenses:
            return None
        return _Fund(self.expenses[ticker])

    def expense_ratio_source(self, ticker):
        return self.sources.get(ticker)


class StatsExpenseLoadTests(unittest.TestCase):
    def _stats(self, expenses, sources):
        tickers = ["VOO", "GLD", "TLT"]
        contracts = [SimpleNamespace(symbol=t) for t in tickers]
        stats = Stats.__new__(Stats)
        stats.portf_list = contracts
        stats.fromDate = pd.Timestamp("2024-01-02").date()
        stats.recvTickers = list(tickers)
        stats.Closeprice = pd.DataFrame(
            {t: [100.0, 101.0] for t in tickers},
            index=pd.to_datetime(["2024-01-02", "2024-01-03"]),
        )
        stats.store = _Store(expenses, sources)
        stats.expense_ratio = pd.Series(dtype=float)
        stats.div = pd.DataFrame()
        return stats

    def test_yfinance_stored_percent_is_applied_as_a_fraction(self):
        stats = self._stats(
            {"VOO": 0.03, "GLD": 0.40},
            {"VOO": "yfinance", "GLD": "yfinance"},
        )
        stats.load_div_expense()
        stats.pre_log_expense()
        self.assertAlmostEqual(float(stats.expense_ratio["GLD"]), 0.004)
        self.assertAlmostEqual(float(stats.expense_ratio["VOO"]), 0.0003)
        self.assertAlmostEqual(float(stats.log_expense["GLD"]), float(np.log(1 - 0.004)))
        self.assertEqual(list(stats.expense_ratio.index), ["VOO", "GLD", "TLT"])

    def test_yahooquery_stored_fraction_is_not_divided_again(self):
        stats = self._stats(
            {"VOO": 0.0003, "GLD": 0.004},
            {"VOO": "yahooquery", "GLD": "yahooquery"},
        )
        stats.load_div_expense()
        self.assertAlmostEqual(float(stats.expense_ratio["GLD"]), 0.004)
        self.assertAlmostEqual(float(stats.expense_ratio["VOO"]), 0.0003)


def _allocation():
    tickers = ["VOO", "GLD", "TLT"]
    index = pd.bdate_range("2024-01-02", periods=8)
    returns = pd.DataFrame(
        {
            "VOO": [0.010, 0.002, 0.008, 0.001, 0.009, 0.000, 0.007, 0.003],
            "GLD": [0.001, 0.000, 0.001, -0.001, 0.000, 0.001, 0.000, 0.000],
            "TLT": [-0.006, -0.002, -0.004, -0.001, -0.005, 0.000, -0.003, -0.002],
        },
        index=index,
    )
    # Dividend columns arrive in a different order than prices, which is what
    # previously made holding-period returns sort away from covariance columns.
    div_return = pd.DataFrame(
        {
            "GLD": [0.0] * len(index),
            "TLT": [0.0] * len(index),
            "VOO": [0.0004] * len(index),
        },
        index=index,
    )
    stat = SimpleNamespace(
        recvTickers=list(tickers),
        holdingPeriodYear=1,
        rollingYr=1,
        no_of_days=len(index),
        yc=pd.DataFrame({"1yr": [4.0]}, index=[index[0]]),
        log_expense=pd.Series(
            {"VOO": float(np.log(1 - 0.0003)), "GLD": float(np.log(1 - 0.004)), "TLT": 0.0}
        ),
    )
    alloc = Allocation(stat, returns, div_return)
    alloc.preload()
    return alloc


class TickerAlignmentTests(unittest.TestCase):
    def test_holding_period_return_stays_on_the_same_ticker_as_covariance(self):
        alloc = _allocation()
        self.assertEqual(list(alloc.cov.columns), ["VOO", "GLD", "TLT"])
        hpr = pd.Series(alloc.hpr)
        self.assertEqual(set(hpr.index), {"VOO", "GLD", "TLT"})
        self.assertGreater(float(hpr["VOO"]), float(hpr["GLD"]))
        self.assertGreater(float(hpr["GLD"]), float(hpr["TLT"]))

    def test_portfolio_return_matches_weights_summed_by_ticker(self):
        alloc = _allocation()
        weights = pd.Series({"TLT": 0.20, "VOO": 0.50, "GLD": 0.30})
        hpr = pd.Series(alloc.hpr).reindex(["VOO", "GLD", "TLT"])
        expected = float((hpr * weights.reindex(hpr.index)).sum())
        ordered = weights.reindex(alloc.cov.columns).fillna(0.0).values
        ret, vol, sharpe = alloc.gen_ret_vol_sr_func()(ordered)
        self.assertAlmostEqual(float(ret), expected, places=10)
        labeled_ret, _, _ = alloc.gen_ret_vol_sr_func()(weights)
        self.assertAlmostEqual(float(labeled_ret), expected, places=10)
        self.assertGreater(float(vol), 0.0)
        self.assertTrue(np.isfinite(sharpe))

    def test_m2_uses_the_named_benchmark_after_a_permuted_weight_vector(self):
        alloc = _allocation()
        weights = pd.Series({"GLD": 0.30, "TLT": 0.20, "VOO": 0.50})
        # /api/risk passes covariance-ordered weights as a bare array.
        ordered = weights.reindex(alloc.cov.columns).fillna(0.0).values
        m2, alpha = alloc.calc_period_m2_alpha(ordered, benchmark="VOO")
        hpr = pd.Series(alloc.hpr).reindex(alloc.cov.columns)
        aligned_weights = weights.reindex(alloc.cov.columns)
        expected_ret = float((hpr * aligned_weights).sum())
        _, vol, _ = alloc.gen_ret_vol_sr_func()(ordered)
        sigma_m = float(pd.Series(alloc.std).reindex(alloc.cov.columns)["VOO"])
        expected = alloc.single_period_margin_rate + (expected_ret - alloc.single_period_margin_rate) / vol * sigma_m
        self.assertAlmostEqual(float(m2), float(expected), places=10)
        self.assertAlmostEqual(float(alpha), float(m2 - float(hpr["VOO"])), places=10)

    def test_optimizer_pairs_each_weight_with_that_ticker_return(self):
        alloc = _allocation()
        alloc.optimize()
        weights = alloc.get_allocation()
        self.assertEqual(set(weights), {"VOO", "GLD", "TLT"})
        # VOO has the clearly stronger holding-period return in this fixture.
        self.assertGreater(weights["VOO"], weights["TLT"])
        detail = alloc.optimize_detail
        self.assertAlmostEqual(detail["hpr"]["VOO"], float(pd.Series(alloc.hpr)["VOO"]), places=10)
        ordered = pd.Series(weights).reindex(alloc.cov.columns).values
        ret, _, _ = alloc.gen_ret_vol_sr_func()(ordered)
        expected = float((pd.Series(alloc.hpr).reindex(alloc.cov.columns) * pd.Series(weights).reindex(alloc.cov.columns)).sum())
        self.assertAlmostEqual(float(ret), expected, places=8)
