import time
import pandas as pd
import numpy as np
import pandas_datareader as pdr
import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d import Axes3D
from matplotlib import cm
import datetime as dt
import seaborn as sns
from pandas.core.window import Window
from scipy.optimize import minimize
from argparse import ArgumentParser
import math
from pandas_datareader.data import DataReader as dr
import traceback
from data.store import Store
from analytics.Stats import Stats
from datetime import datetime
import mplcursors
import yfinance as yf
from yahooquery import Ticker
from ibapi.contract import Contract
from scipy import stats as ss

store_host = 'host.docker.internal'


class Allocation():
    def __init__(self, stat: Stats, returns, div_return):
        self.stat = stat
        self.corr = None
        self.cov = None
        self.hpr = None
        self.df = {}
        self.sr_data = None

        self.returns = returns
        self.div_return = div_return
        self.startDate = returns.iloc[0].name
        self.endDate = returns.iloc[-1].name
        self.single_period_margin_rate, self.single_period_expense_series = self.load_holding_period_data(
            self.startDate)

    def load_holding_period_data(self, date):
        single_period_expense_series = self.stat.log_expense
        try:
            if self.stat.rollingYr < self.stat.holdingPeriodYear:
                raise Exception(f"{self.stat.rollingYr} < {self.stat.holdingPeriodYear}")
            if self.stat.rollingYr == 0.25:
                single_period_margin_rate = self.stat.yc.loc[date]['3m'] * self.stat.holdingPeriodYear / 100
            elif self.stat.rollingYr == 1:
                single_period_margin_rate = math.pow(1 + self.stat.yc.loc[date]['1yr'] / 100,
                                                     self.stat.holdingPeriodYear) - 1
            elif self.stat.rollingYr == 2:
                single_period_margin_rate = math.pow(1 + self.stat.yc.loc[date]['2yr'] / 100,
                                                     self.stat.holdingPeriodYear) - 1
            elif self.stat.rollingYr == 5:
                single_period_margin_rate = math.pow(1 + self.stat.yc.loc[date]['5yr'] / 100,
                                                     self.stat.holdingPeriodYear) - 1
            elif self.stat.rollingYr == 10:
                single_period_margin_rate = math.pow(1 + self.stat.yc.loc[date]['10yr'] / 100,
                                                     self.stat.holdingPeriodYear) - 1
            else:
                raise Exception("unsupported rollingYr")
        except Exception as error:
            print("An error occurred:", error)
            traceback.print_exc()

        single_period_expense_series = np.multiply(single_period_expense_series, self.stat.holdingPeriodYear)
        tickers = list(getattr(self.stat, "recvTickers", []) or [])
        if tickers:
            single_period_expense_series = pd.Series(single_period_expense_series).reindex(tickers).fillna(0.0)
        # print("single_period_margin_rate=", single_period_margin_rate)
        # print("single_period_expense_series=", single_period_expense_series)
        return single_period_margin_rate, single_period_expense_series

    def _tickers(self):
        recv = list(getattr(self.stat, "recvTickers", []) or [])
        cols = list(self.returns.columns)
        if recv and set(recv) == set(cols):
            return recv
        return cols

    def _align_inputs(self):
        tickers = self._tickers()
        self.returns = self.returns.reindex(columns=tickers)
        self.div_return = self.div_return.reindex(columns=tickers)
        self.single_period_expense_series = (
            pd.Series(self.single_period_expense_series).reindex(tickers).fillna(0.0)
        )
        return tickers

    def _weight_series(self, weights):
        tickers = list(self.cov.columns)
        if isinstance(weights, pd.Series):
            return weights.reindex(tickers).fillna(0.0).astype(float)
        if isinstance(weights, dict):
            return pd.Series(weights, dtype=float).reindex(tickers).fillna(0.0)
        values = np.asarray(weights, dtype=float).reshape(-1)
        if values.size != len(tickers):
            raise ValueError("weight vector length does not match covariance tickers")
        # A bare array is the covariance column order used by the optimizer and /api/risk.
        return pd.Series(values, index=tickers)

    def preload(self):
        tickers = self._align_inputs()
        HPR_1 = np.exp(self.returns.mean() * self.stat.no_of_days)
        # total return => captial gain + tax adjusted dividend gain - etf expense
        # total_HPR_1 = np.exp(self.returns.sum(axis=0) + self.div_return.sum(axis=0) + self.single_period_expense_series)
        # if window size == self.stat.no_of_days, then actually we don't need to calculate mean and multiply
        total_HPR_1 = np.exp(
            (self.returns.mean() + self.div_return.mean()) * self.stat.no_of_days + self.single_period_expense_series)
        total_HPR_1 = pd.Series(total_HPR_1).reindex(tickers)
        HPR_1 = pd.Series(HPR_1).reindex(tickers)
        log_var = self.returns.var(skipna=True) * self.stat.no_of_days
        log_var = pd.Series(log_var).reindex(tickers)
        diff = np.exp(-1 * np.sqrt(log_var))
        std = np.subtract(diff * HPR_1, HPR_1)
        std = pd.Series(std).reindex(tickers)
        var = pd.DataFrame(index=tickers, columns=tickers, dtype=float)
        for ticker in tickers:
            var[ticker] = std * float(std.loc[ticker])

        self.std = std
        self.var = var
        self.corr = self.returns.corr().reindex(index=tickers, columns=tickers)
        self.cov = (self.corr * self.var).reindex(index=tickers, columns=tickers)
        self.hpr = pd.Series(np.subtract(total_HPR_1, 1)).reindex(tickers)

    def weighted_cov(self, weights: pd.Series) -> pd.DataFrame:
        """
        Return Excel-style weighted covariance matrix:
        Cov(i,j) = σ_i * σ_j * ρ_ij * w_i * w_j
        """
        weights = weights.reindex(self.cov.columns).fillna(0)
        w_outer = np.outer(weights, weights)
        return self.cov * w_outer

    def gen_ret_vol_sr_func(self):
        def get_ret_vol_sr(weights):
            weights = self._weight_series(weights)
            hpr = pd.Series(self.hpr).reindex(weights.index)
            ret = float((hpr * weights).sum())
            cov = self.cov.reindex(index=weights.index, columns=weights.index)
            vol = float(np.sqrt(weights.values.T @ cov.values @ weights.values))
            sr = (ret - self.single_period_margin_rate) / vol
            return np.array([ret, vol, sr])

        return get_ret_vol_sr

    def gen_neg_sharpe_func(self):
        def neg_sharpe(weights):
            # the number 2 is the sharpe ratio index from the get_ret_vol_sr
            return self.gen_ret_vol_sr_func()(weights)[2] * -1

        return neg_sharpe

    def gen_check_sum_func(self):
        def check_sum(weights):
            # return 0 if sum of the weights is 1
            return np.sum(weights) - 1

        return check_sum

    def to_csv(self):
        print("generate csv file")
        self.df.to_csv(r'ui/output/optimal.csv', index=True, header=True)

    def optimize(self):
        # Our initial guess will be 25% for each stock (or 0.25), and the bounds will be a tuple (0,1) for each stock,
        # print("The number of stocks retrieved=", len(self.stat.recvTickers))
        cons = ({'type': 'eq', 'fun': self.gen_check_sum_func()})
        # Independent bounds. The previous [[0]*2]*n form shared one list, so a
        # later mutation changed every asset's bounds together.
        bounds = [(0.0, 1.0) for _ in self.stat.recvTickers]
        equal_size = 1 / len(self.stat.recvTickers)
        init_guess = [equal_size] * len(self.stat.recvTickers)

        hpr = pd.Series(self.hpr).reindex(self.stat.recvTickers)
        finite = hpr.replace([np.inf, -np.inf], np.nan).dropna()
        self.optimize_detail = {
            "method": "SLSQP max Sharpe, long-only, weights sum to 1, each weight in [0, 1]",
            "holding_period_years": self.stat.holdingPeriodYear,
            "hpr": {t: (None if pd.isna(hpr.get(t)) else float(hpr.get(t))) for t in self.stat.recvTickers},
            "success": False,
            "message": None,
            "concentrated": False,
            "reason": None,
        }
        if len(finite) < len(self.stat.recvTickers):
            missing = [t for t in self.stat.recvTickers if t not in finite.index]
            self.optimize_detail["message"] = "Holding-period return is missing for: " + ", ".join(missing)
            self.optimize_detail["reason"] = (
                "Optimizer was not given a complete return vector. Missing returns are not replaced with zeros."
            )
            equal = {t: equal_size for t in self.stat.recvTickers}
            self.df = pd.DataFrame(equal, index=[0]).transpose()
            self.sr_data = self.gen_ret_vol_sr_func()([equal_size] * len(self.stat.recvTickers))
            return

        opt_result = minimize(self.gen_neg_sharpe_func(), init_guess, method='SLSQP', bounds=bounds, constraints=cons)
        self.df = {}
        j = 0
        for i in self.stat.recvTickers:
            self.df[i] = opt_result.x[j]
            j += 1

        self.df = pd.DataFrame(self.df, index=[0]).transpose()
        self.sr_data = self.gen_ret_vol_sr_func()(opt_result.x)
        weights = self.get_allocation()
        top = max(weights, key=weights.get)
        concentrated = weights[top] >= 0.99
        sharpes = {}
        for t in self.stat.recvTickers:
            vol = float(self.std[t]) if t in self.std.index else None
            ret = float(hpr[t])
            sharpes[t] = None if not vol else (ret - self.single_period_margin_rate) / abs(vol)
        self.optimize_detail.update({
            "success": bool(opt_result.success),
            "message": str(opt_result.message),
            "weights": weights,
            "asset_sharpe": sharpes,
            "concentrated": concentrated,
            "reason": (
                f"Max-Sharpe optimizer placed {weights[top]*100:.1f}% in {top}. "
                f"That name had holding-period return {float(hpr[top]):.4f} and the highest usable Sharpe among the loaded assets."
                if concentrated else
                "Max-Sharpe optimizer returned a diversified long-only portfolio."
            ),
        })

    def get_result(self):
        return {
            'ret_percent': self.sr_data[0] * 100,
            'vol_percent': self.sr_data[1] * 100,
            'sr_ratio': self.sr_data[2] * 100,
            'margin_rate': self.single_period_margin_rate * 100
        }

    def get_allocation(self):
        return self.df.to_dict()[0]

    def to_dict(self):
        r = self.get_result()
        a = self.get_allocation()
        dict = {}
        dict.update(r)
        dict.update(a)
        return dict
    
    def calc_period_m2_alpha(self,
                           weights,
                           benchmark: str = 'VOO') -> float:
        """
        Compute M² Alpha over the holding period (no annualization):
        M² Alpha = Rf + (R_p − Rf) / σ_p * σ_m − R_m
        """
        ret, vol, sr = self.gen_ret_vol_sr_func()(weights)
        R_p = ret
        σ_p = vol
        Rf = self.single_period_margin_rate

        # Market’s realized return over the holding period
        Rm = float(pd.Series(self.hpr).loc[benchmark])

        # Market volatility
        sigma_m = float(pd.Series(self.std).loc[benchmark])

        # M² Alpha calculation
        if σ_p > 0:
            M2 = Rf + (R_p - Rf) / σ_p * sigma_m
            M2_alpha = M2 - Rm
            return M2, M2_alpha
        else:
            return None, None
    
    def calc_period_alpha_capm(self,
                           betas: pd.DataFrame,
                           benchmark: str = 'VOO') -> pd.Series:
        """
        Compute CAPM alpha over the holding period (no annualization):
        α_period = R_i,period − [ r_f,period + β_i * (R_m,period − r_f,period) ]

        Uses:
        - self.hpr: 1‐period total return for each ticker (e.g. 3-month or 1-year)
        - self.single_period_margin_rate: matching risk‐free return over that period
        - betas: DataFrame indexed by ticker, with column=benchmark holding β_i
        """
        tickers = self.stat.recvTickers

        # 1. Realized period return (array of holding‐period returns)
        R_period = pd.Series(self.hpr).reindex(tickers)

        # 2. Risk‐free return over the same holding period
        rf_period = self.single_period_margin_rate

        # 3. Market’s realized return over the holding period
        Rm_period = R_period[benchmark]

        # 4. CAPM‐expected period return per ticker
        beta_series = betas[benchmark]
        #print("rf_period=", rf_period, " Rm_period=", Rm_period, " beta_series=", beta_series)
        E_period = rf_period + beta_series * (Rm_period - rf_period)

        # 5. Period CAPM alpha
        alpha_period = R_period - E_period

        return alpha_period, E_period