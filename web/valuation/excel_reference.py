"""Reproduce the Tesla DCF on the Valuation sheet of sheet/MyValuation.xlsx.

Inputs and cached results below were read from that workbook. The live
valuation tab uses current public data; this block lets a reviewer confirm
the same 10-year fade, terminal growth, WACC bridge, and share count.
"""

WORKBOOK_INPUTS = {
    "source": "sheet/MyValuation.xlsx · Valuation sheet · Tesla DCF (2022 base year)",
    "base_year": 2022,
    "production_units": 1_369_611,
    "delivery_units_for_fcf": 1_369_611,  # forecast sets delivery equal to production
    "avg_production_growth_2019_2022": 0.53197888911821944,
    "fcf_per_delivered_unit_usd": 5747.9881660858036,
    "explicit_years": 10,
    "high_growth_years": 4,
    "terminal_growth": 0.02,
    "wacc": 0.1125,
    "wacc_source": "WACC!B154 Selected WACC",
    "long_term_debt_musd": 1597.0,
    "short_term_debt_musd": 1502.0,
    "cash_musd": 16253.0,
    "shares_millions": 3164.0,
    "fcf_definition": "Free cash flow = operating cash flow + capital expenditure (capex stored negative).",
}


def fade_growth_path(start_growth, years=10, high_growth_years=4):
    """Excel rule: hold the starting growth rate, then halve it each year."""
    rates = []
    g = float(start_growth)
    for year in range(1, years + 1):
        if year > high_growth_years:
            g = g / 2.0
        rates.append(g)
    return rates


def project_units(base_units, growth_rates):
    units = float(base_units)
    out = []
    for g in growth_rates:
        units *= 1.0 + g
        out.append(units)
    return out


def dcf_enterprise_value(fcf_millions, wacc, terminal_growth):
    """Discount explicit FCF and a Gordon terminal value. Year-1 is one year out."""
    if wacc <= terminal_growth:
        raise ValueError("WACC must exceed terminal growth")
    pv_fcf = []
    for t, fcf in enumerate(fcf_millions, start=1):
        pv_fcf.append(fcf / ((1.0 + wacc) ** t))
    last = fcf_millions[-1]
    terminal = last * (1.0 + terminal_growth) / (wacc - terminal_growth)
    pv_terminal = terminal / ((1.0 + wacc) ** len(fcf_millions))
    enterprise = sum(pv_fcf) + pv_terminal
    return {
        "pv_fcf": pv_fcf,
        "terminal_value": terminal,
        "pv_terminal": pv_terminal,
        "enterprise_value": enterprise,
    }


def equity_bridge(enterprise_value, long_term_debt, short_term_debt, cash, shares_millions):
    equity = enterprise_value - long_term_debt - short_term_debt + cash
    price = equity / shares_millions
    return equity, price


def tesla_workbook_reference():
    """Return the workbook DCF, including the ±1% WACC cases cached in Excel."""
    inp = WORKBOOK_INPUTS
    growth = fade_growth_path(inp["avg_production_growth_2019_2022"])
    units = project_units(inp["production_units"], growth)
    fcf = [inp["fcf_per_delivered_unit_usd"] * u / 1_000_000.0 for u in units]
    years = []
    prev_fcf = None
    for i, (g, u, f) in enumerate(zip(growth, units, fcf), start=1):
        years.append({
            "year": i,
            "growth": g,
            "units": u,
            "fcf_per_unit": inp["fcf_per_delivered_unit_usd"],
            "fcf_musd": f,
            "fcf_growth": None if prev_fcf in (None, 0) else (f / prev_fcf - 1.0),
        })
        prev_fcf = f

    cases = []
    for label, wacc in (
        ("WACC 10.25%", 0.1025),
        ("Base WACC 11.25%", 0.1125),
        ("WACC 12.25%", 0.1225),
    ):
        dcf = dcf_enterprise_value(fcf, wacc, inp["terminal_growth"])
        equity, price = equity_bridge(
            dcf["enterprise_value"],
            inp["long_term_debt_musd"],
            inp["short_term_debt_musd"],
            inp["cash_musd"],
            inp["shares_millions"],
        )
        cases.append({
            "label": label,
            "wacc": wacc,
            "enterprise_value_musd": dcf["enterprise_value"],
            "terminal_value_musd": dcf["terminal_value"],
            "equity_value_musd": equity,
            "price_per_share": price,
        })

    return {
        "inputs": inp,
        "years": years,
        "cases": cases,
        "cached_excel_prices": {
            "base": 167.8720777326098,
            "wacc_10_25": 191.47505654710926,
            "wacc_12_25": 148.99516368862186,
        },
        "method": (
            "Start from 2022 production of 1,369,611 units. Grow units at the "
            "2019-2022 average production growth of about 53.2% for four years, "
            "then halve that growth rate each year. Forecast free cash flow equals "
            "2022 free cash flow per delivered unit (about $5,748) times forecast units. "
            "Discount 10 explicit years at WACC, add a terminal value at 2% growth, "
            "subtract long-term debt 1,597 and short-term debt 1,502, add cash 16,253, "
            "and divide by 3,164 million shares. Figures in millions of USD except per-share price."
        ),
    }
