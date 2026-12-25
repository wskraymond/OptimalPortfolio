"""Valuation models used by the dashboard engine."""

from math import isfinite

from .excel_reference import dcf_enterprise_value, fade_growth_path


def _finite(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def clamp(value, lo, hi):
    return max(lo, min(hi, value))


def cagr(series):
    """series is oldest -> newest, values must be positive."""
    vals = [v for v in series if v is not None and v > 0]
    if len(vals) < 2:
        return None
    years = len(vals) - 1
    return (vals[-1] / vals[0]) ** (1.0 / years) - 1.0


def yoy_growth(series):
    out = []
    for prev, cur in zip(series, series[1:]):
        if prev and prev != 0 and cur is not None:
            out.append(cur / prev - 1.0)
    return out


def cost_of_capital(risk_free, beta, equity_risk_premium, debt, equity_value,
                    interest_expense, tax_rate):
    rf = _finite(risk_free) if _finite(risk_free) is not None else 0.04
    b = _finite(beta) if _finite(beta) is not None else 1.0
    b = clamp(b, 0.4, 2.5)
    erp = equity_risk_premium
    cost_equity = rf + b * erp
    pretax_debt = rf + 0.015
    if debt and debt > 0 and interest_expense and interest_expense > 0:
        implied = interest_expense / debt
        if 0.005 <= implied <= 0.15:
            pretax_debt = implied
    tax = clamp(tax_rate if tax_rate is not None else 0.21, 0.0, 0.35)
    after_tax_debt = pretax_debt * (1.0 - tax)
    equity_value = max(_finite(equity_value) or 0.0, 0.0)
    debt = max(_finite(debt) or 0.0, 0.0)
    capital = equity_value + debt
    if capital <= 0:
        wacc = cost_equity
        weight_e, weight_d = 1.0, 0.0
    else:
        weight_e = equity_value / capital
        weight_d = debt / capital
        wacc = weight_e * cost_equity + weight_d * after_tax_debt
    wacc = clamp(wacc, 0.06, 0.18)
    return {
        "risk_free": rf,
        "beta": b,
        "equity_risk_premium": erp,
        "cost_of_equity": cost_equity,
        "pretax_cost_of_debt": pretax_debt,
        "tax_rate": tax,
        "after_tax_cost_of_debt": after_tax_debt,
        "weight_equity": weight_e,
        "weight_debt": weight_d,
        "wacc": wacc,
    }


def fade_forecast(base, start_growth, years=10, high_growth_years=4, floor=None):
    """Project a level with the workbook fade: hold growth, then halve it."""
    rates = fade_growth_path(start_growth, years=years, high_growth_years=high_growth_years)
    if floor is not None:
        rates = [max(g, floor) if i >= high_growth_years else g for i, g in enumerate(rates)]
    level = float(base)
    rows = []
    prev = level
    for year, g in enumerate(rates, start=1):
        level = level * (1.0 + g)
        rows.append({
            "year": year,
            "growth": g,
            "value": level,
            "yoy": None if prev == 0 else level / prev - 1.0,
        })
        prev = level
    return rows


def fcff_dcf(base_fcf, start_growth, wacc, terminal_growth, shares, debt, cash,
             high_growth_years=4, years=10):
    if base_fcf is None or shares is None or shares <= 0:
        return {"ok": False, "reason": "Free cash flow or share count is missing."}
    if base_fcf <= 0:
        return {"ok": False, "reason": "Latest free cash flow is not positive, so a growth DCF is not meaningful."}
    if wacc <= terminal_growth:
        return {"ok": False, "reason": "WACC does not exceed terminal growth."}
    forecast = fade_forecast(base_fcf, start_growth, years=years, high_growth_years=high_growth_years)
    fcf = [row["value"] for row in forecast]
    dcf = dcf_enterprise_value(fcf, wacc, terminal_growth)
    equity = dcf["enterprise_value"] - (debt or 0.0) + (cash or 0.0)
    price = equity / shares
    yearly = []
    prev = base_fcf
    for row, pv in zip(forecast, dcf["pv_fcf"]):
        yearly.append({
            "year": row["year"],
            "growth": row["growth"],
            "fcf": row["value"],
            "fcf_growth": row["value"] / prev - 1.0 if prev else None,
            "pv_fcf": pv,
        })
        prev = row["value"]
    return {
        "ok": True,
        "price_per_share": price,
        "enterprise_value": dcf["enterprise_value"],
        "equity_value": equity,
        "terminal_value": dcf["terminal_value"],
        "pv_terminal": dcf["pv_terminal"],
        "years": yearly,
        "base_fcf": base_fcf,
        "start_growth": start_growth,
        "wacc": wacc,
        "terminal_growth": terminal_growth,
    }


def unit_dcf(base_units, fcf_per_unit, start_growth, wacc, terminal_growth, shares,
             debt, cash, high_growth_years=4, years=10):
    if not base_units or not fcf_per_unit or fcf_per_unit <= 0 or not shares:
        return {"ok": False, "reason": "Unit volume or free cash flow per unit is missing."}
    forecast_units = fade_forecast(base_units, start_growth, years=years,
                                   high_growth_years=high_growth_years)
    fcf = [row["value"] * fcf_per_unit for row in forecast_units]
    dcf = dcf_enterprise_value(fcf, wacc, terminal_growth)
    equity = dcf["enterprise_value"] - (debt or 0.0) + (cash or 0.0)
    price = equity / shares
    yearly = []
    prev_fcf = base_units * fcf_per_unit
    prev_units = base_units
    for urow, f, pv in zip(forecast_units, fcf, dcf["pv_fcf"]):
        yearly.append({
            "year": urow["year"],
            "growth": urow["growth"],
            "units": urow["value"],
            "unit_growth": urow["value"] / prev_units - 1.0 if prev_units else None,
            "fcf_per_unit": fcf_per_unit,
            "fcf": f,
            "fcf_growth": f / prev_fcf - 1.0 if prev_fcf else None,
            "pv_fcf": pv,
        })
        prev_fcf = f
        prev_units = urow["value"]
    return {
        "ok": True,
        "price_per_share": price,
        "enterprise_value": dcf["enterprise_value"],
        "equity_value": equity,
        "terminal_value": dcf["terminal_value"],
        "years": yearly,
        "base_units": base_units,
        "fcf_per_unit": fcf_per_unit,
        "start_growth": start_growth,
    }


def residual_income(book_equity, net_income, roe, cost_equity, growth, shares, years=10):
    """Edwards-Bell-Ohlson residual income with fade of excess ROE."""
    if not book_equity or book_equity <= 0 or not shares or shares <= 0:
        return {"ok": False, "reason": "Book equity or share count is missing."}
    if cost_equity is None:
        return {"ok": False, "reason": "Cost of equity is missing."}
    roe = _finite(roe)
    if roe is None and net_income is not None:
        roe = net_income / book_equity
    if roe is None:
        return {"ok": False, "reason": "Return on equity is missing."}
    g = clamp(growth if growth is not None else 0.03, -0.02, 0.08)
    book = book_equity
    pv = 0.0
    rows = []
    fade_roe = roe
    for t in range(1, years + 1):
        # Excess return fades toward the cost of equity.
        fade_roe = cost_equity + (fade_roe - cost_equity) * 0.85
        earnings = fade_roe * book
        residual = earnings - cost_equity * book
        pv += residual / ((1.0 + cost_equity) ** t)
        rows.append({
            "year": t,
            "book": book,
            "roe": fade_roe,
            "earnings": earnings,
            "residual_income": residual,
        })
        book = book + earnings * (1.0 - clamp(g / max(fade_roe, 0.01), 0.0, 0.8))
    # Conservative terminal: residual income fades out (no perpetual excess ROE).
    equity = book_equity + pv
    return {
        "ok": True,
        "price_per_share": equity / shares,
        "equity_value": equity,
        "book_equity": book_equity,
        "starting_roe": roe,
        "cost_of_equity": cost_equity,
        "years": rows,
    }


def justified_pb(roe, cost_equity, growth):
    if roe is None or cost_equity is None or cost_equity <= growth:
        return {"ok": False, "reason": "Need ROE and a cost of equity above growth."}
    pb = (roe - growth) / (cost_equity - growth)
    if pb <= 0:
        return {"ok": False, "reason": "Justified price-to-book is not positive."}
    return {"ok": True, "justified_pb": pb, "roe": roe, "cost_of_equity": cost_equity, "growth": growth}


def gordon_ddm(dividend_per_share, cost_equity, growth):
    if not dividend_per_share or dividend_per_share <= 0:
        return {"ok": False, "reason": "No cash dividend is reported."}
    if cost_equity <= growth:
        return {"ok": False, "reason": "Cost of equity does not exceed dividend growth."}
    price = dividend_per_share * (1.0 + growth) / (cost_equity - growth)
    return {
        "ok": True,
        "price_per_share": price,
        "dividend_per_share": dividend_per_share,
        "growth": growth,
        "cost_of_equity": cost_equity,
    }


def multiple_price(metric, multiple, shares, debt=0.0, cash=0.0, per_share_metric=False):
    """Apply a multiple to a firm-level metric, or to a per-share metric such as EPS."""
    if metric is None or multiple is None or not shares or shares <= 0:
        return {"ok": False, "reason": "Metric, multiple, or shares missing."}
    if metric <= 0 or multiple <= 0:
        return {"ok": False, "reason": "Metric or multiple is not positive."}
    if per_share_metric:
        price = metric * multiple
        equity = price * shares
    else:
        enterprise = metric * multiple
        equity = enterprise - (debt or 0.0) + (cash or 0.0)
        price = equity / shares
    if price <= 0:
        return {"ok": False, "reason": "The multiple implies a non-positive equity value."}
    return {"ok": True, "price_per_share": price, "equity_value": equity, "multiple": multiple}


def steady_state_value(base_fcf, wacc, terminal_growth, shares, debt, cash):
    """Capitalize the existing business at terminal growth only."""
    if base_fcf is None or base_fcf <= 0 or not shares or wacc <= terminal_growth:
        return {"ok": False, "reason": "Steady-state free cash flow cannot be capitalized."}
    fcf1 = base_fcf * (1.0 + terminal_growth)
    enterprise = fcf1 / (wacc - terminal_growth)
    equity = enterprise - (debt or 0.0) + (cash or 0.0)
    return {
        "ok": True,
        "price_per_share": equity / shares,
        "enterprise_value": enterprise,
        "equity_value": equity,
        "fcf_next_year": fcf1,
    }


def ten_year_return(market_price, fair_price, dividend_yield):
    if not market_price or market_price <= 0 or fair_price is None or fair_price <= 0:
        return {"ok": False, "reason": "Need a market price and a positive fair value."}
    dy = max(dividend_yield or 0.0, 0.0)
    yearly = []
    prev = market_price
    for year in range(1, 11):
        price_t = market_price * ((fair_price / market_price) ** (year / 10.0))
        capital = price_t / prev - 1.0
        total = capital + dy
        yearly.append({
            "year": year,
            "price": price_t,
            "capital_return": capital,
            "dividend_yield": dy,
            "total_return": total,
        })
        prev = price_t
    total_10y = (fair_price / market_price) * ((1.0 + dy) ** 10) - 1.0
    annualized = (1.0 + total_10y) ** 0.1 - 1.0
    return {
        "ok": True,
        "assumption": (
            "The market price is assumed to converge geometrically to the combined "
            "fair value over 10 years. Each year also earns the current dividend yield. "
            "This forward return is the input later compared with forward risk for a Sharpe ratio."
        ),
        "yearly": yearly,
        "total_return_10y": total_10y,
        "annualized_return": annualized,
        "market_price": market_price,
        "fair_price": fair_price,
        "dividend_yield": dy,
    }
