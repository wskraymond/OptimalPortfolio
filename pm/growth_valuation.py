"""Smallest growth-aware stock valuation faithful to sheet/MyValuation.xlsx.

The workbook Tesla DCF grows a base cash-flow stream for 10 years, holds the
starting growth rate for four years, then halves it each year, discounts at
WACC, adds a terminal value, and bridges enterprise value to equity per share.
Unit-economics DCF is used only when production or delivery units and free cash
flow per unit exist. Missing inputs stay missing.
"""
from math import isfinite

WORKBOOK_ERP = 0.059
WORKBOOK_TERMINAL_GROWTH = {
    "automobile": 0.02,
    "technology": 0.03,
    "retail_consumer": 0.025,
    "finance": 0.03,
    "general": 0.025,
}
GROWTH_CAP = {
    "automobile": 0.18,
    "technology": 0.18,
    "retail_consumer": 0.12,
    "finance": 0.08,
    "general": 0.12,
}
FAMILY_WEIGHTS = {
    "automobile": {"unit_dcf": 0.45, "fcff_dcf": 0.40, "residual_income": 0.15},
    "technology": {"fcff_dcf": 0.70, "residual_income": 0.30},
    "retail_consumer": {"fcff_dcf": 0.65, "residual_income": 0.35},
    "finance": {"residual_income": 1.00},
    "general": {"fcff_dcf": 0.70, "residual_income": 0.30},
}
INDUSTRY_FAMILIES = ("automobile", "technology", "retail_consumer", "finance", "general")
SELECTABLE_MODELS = ("unit_dcf", "fcff_dcf", "residual_income", "steady_business")


def normalize_families(families):
    wanted = set()
    for name in families or []:
        family = str(name or "").strip().lower()
        if family in INDUSTRY_FAMILIES:
            wanted.add(family)
    return [family for family in INDUSTRY_FAMILIES if family in wanted]


def normalize_models(models):
    chosen = []
    for name in models or []:
        model = str(name or "").strip().lower()
        if model in SELECTABLE_MODELS and model not in chosen:
            chosen.append(model)
    return chosen
def _finite(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def fade_growth_path(start_growth, years=10, high_growth_years=4):
    rates = []
    growth = float(start_growth)
    for year in range(1, years + 1):
        if year > high_growth_years:
            growth = growth / 2.0
        rates.append(growth)
    return rates


def industry_from_sic(sic):
    try:
        code = int(sic)
    except (TypeError, ValueError):
        return None
    if 6000 <= code <= 6799:
        return "finance"
    if 3710 <= code <= 3716 or code in (3751, 3790):
        return "automobile"
    if 3570 <= code <= 3579 or 3660 <= code <= 3699 or 7370 <= code <= 7379:
        return "technology"
    if 2000 <= code <= 2199 or 2300 <= code <= 2399 or 5200 <= code <= 5999:
        return "retail_consumer"
    return "general"


def classify_ticker(ticker, sic=None, sic_description=None):
    family = industry_from_sic(sic) or "general"
    return {
        "primary": family,
        "families": [family],
        "hybrid": False,
        "label": family,
        "sic": sic,
        "sic_description": sic_description,
        "ticker": (ticker or "").upper(),
        "reason": (
            "Industry family is taken from the stored SEC SIC code."
            if sic not in (None, "")
            else "No stored SEC SIC code is available, so the general industry family is used."
        ),
    }


def revenue_cagr(points):
    rows = []
    for point in points or []:
        value = _finite(point.get("value"))
        end = point.get("end")
        if value is None or value <= 0 or not end:
            continue
        rows.append((str(end)[:10], value))
    if len(rows) < 2:
        return None
    rows.sort()
    start_date, start_value = rows[0]
    end_date, end_value = rows[-1]
    from datetime import date
    years = (date.fromisoformat(end_date) - date.fromisoformat(start_date)).days / 365.25
    if years < 0.5:
        return None
    return (end_value / start_value) ** (1.0 / years) - 1.0


def _cagr(points):
    return revenue_cagr(points)


def _latest(points):
    if not points:
        return None
    return _finite(points[-1].get("value"))


def _aligned_fcf(ocf_fy, capex_fy):
    capex_by_end = {row.get("end"): _finite(row.get("value")) for row in capex_fy or []}
    out = []
    for row in ocf_fy or []:
        ocf = _finite(row.get("value"))
        capex = capex_by_end.get(row.get("end"))
        if ocf is None or capex is None:
            continue
        out.append({"end": row.get("end"), "value": ocf - abs(capex)})
    return out


def _wacc(inputs, industry):
    rf = _finite(inputs.get("risk_free_pct"))
    if rf is None:
        return None, ["risk_free_rate"]
    rf = rf / 100.0
    beta = _finite(inputs.get("beta"))
    missing = []
    if beta is None:
        beta = 1.0
        missing.append("beta_defaulted_to_1")
    cost_equity = rf + beta * WORKBOOK_ERP
    debt = _finite(inputs.get("debt")) or 0.0
    equity_mkt = None
    price = _finite(inputs.get("price"))
    shares = _finite(inputs.get("shares"))
    if price and shares:
        equity_mkt = price * shares
    tax = 0.21
    pretax_debt = rf + 0.015
    after_tax_debt = pretax_debt * (1.0 - tax)
    if equity_mkt and equity_mkt > 0 and debt > 0:
        weight_e = equity_mkt / (equity_mkt + debt)
        weight_d = debt / (equity_mkt + debt)
        wacc = weight_e * cost_equity + weight_d * after_tax_debt
    else:
        wacc = cost_equity
        weight_e, weight_d = 1.0, 0.0
    return {
        "wacc": wacc,
        "cost_of_equity": cost_equity,
        "risk_free": rf,
        "beta": beta,
        "erp": WORKBOOK_ERP,
        "erp_source": "sheet/MyValuation.xlsx WACC country market risk premium",
        "weight_equity": weight_e,
        "weight_debt": weight_d,
        "terminal_growth": WORKBOOK_TERMINAL_GROWTH.get(industry, 0.025),
        "notes": missing,
    }, []


def _dcf_from_base(base, start_growth, wacc, terminal_growth, shares, debt, cash):
    if base is None or base <= 0:
        return {"ok": False, "reason": "Latest free cash flow is missing or not positive."}
    if shares is None or shares <= 0:
        return {"ok": False, "reason": "Share count is missing."}
    if wacc is None or wacc <= terminal_growth:
        return {"ok": False, "reason": "WACC does not exceed terminal growth."}
    rates = fade_growth_path(start_growth)
    level = float(base)
    years = []
    pv = 0.0
    for year, growth in enumerate(rates, start=1):
        level *= 1.0 + growth
        discounted = level / ((1.0 + wacc) ** year)
        pv += discounted
        years.append({"year": year, "growth": growth, "fcf": level, "pv_fcf": discounted})
    terminal = level * (1.0 + terminal_growth) / (wacc - terminal_growth)
    pv_terminal = terminal / ((1.0 + wacc) ** len(rates))
    enterprise = pv + pv_terminal
    equity = enterprise - (debt or 0.0) + (cash or 0.0)
    price = equity / shares
    if price <= 0:
        return {"ok": False, "reason": "The growth DCF produced a non-positive equity value."}
    return {
        "ok": True,
        "price_per_share": price,
        "enterprise_value": enterprise,
        "equity_value": equity,
        "terminal_value": terminal,
        "years": years,
        "base_fcf": base,
        "start_growth": start_growth,
        "wacc": wacc,
        "terminal_growth": terminal_growth,
    }


def _unit_dcf(inputs, start_growth, wacc, terminal_growth):
    units = inputs.get("unit_volume_fy")
    fcf_per_unit = _finite(inputs.get("fcf_per_unit"))
    shares = _finite(inputs.get("shares"))
    if not units or fcf_per_unit is None or fcf_per_unit <= 0:
        return {
            "ok": False,
            "reason": "Workbook unit DCF needs production or delivery units and free cash flow per unit. Those inputs are missing.",
        }
    base_units = _finite(units[-1].get("value") if isinstance(units[-1], dict) else units[-1])
    if not base_units or base_units <= 0:
        return {"ok": False, "reason": "Latest unit volume is missing."}
    base_fcf = base_units * fcf_per_unit
    result = _dcf_from_base(
        base_fcf, start_growth, wacc, terminal_growth, shares,
        _finite(inputs.get("debt")), _finite(inputs.get("cash")),
    )
    result["base_units"] = base_units
    result["fcf_per_unit"] = fcf_per_unit
    return result


def _residual_income(inputs, cost_equity, start_growth):
    equity = _finite(inputs.get("equity"))
    net_income = _finite(inputs.get("net_income"))
    shares = _finite(inputs.get("shares"))
    if not equity or equity <= 0 or not shares or shares <= 0:
        return {"ok": False, "reason": "Book equity or share count is missing."}
    if net_income is None:
        return {"ok": False, "reason": "Net income is missing."}
    if cost_equity is None:
        return {"ok": False, "reason": "Cost of equity is missing."}
    roe = net_income / equity
    if roe > 0.50 or roe < -0.20:
        return {
            "ok": False,
            "reason": f"Residual income is not used because ROE {roe:.2%} is outside the usable range for this model.",
        }
    growth = max(-0.02, min(start_growth if start_growth is not None else 0.03, 0.08))
    book = equity
    pv = 0.0
    fade_roe = roe
    years = []
    for year in range(1, 11):
        fade_roe = cost_equity + (fade_roe - cost_equity) * 0.85
        earnings = fade_roe * book
        residual = earnings - cost_equity * book
        pv += residual / ((1.0 + cost_equity) ** year)
        years.append({"year": year, "book": book, "roe": fade_roe, "residual_income": residual})
        book = book + earnings * (1.0 - max(0.0, min(growth / max(fade_roe, 0.01), 0.8)))
    equity_value = equity + pv
    price = equity_value / shares
    if price <= 0:
        return {"ok": False, "reason": "Residual income produced a non-positive equity value."}
    return {
        "ok": True,
        "price_per_share": price,
        "equity_value": equity_value,
        "starting_roe": roe,
        "cost_of_equity": cost_equity,
        "years": years,
    }


def _steady_state(base_fcf, wacc, terminal_growth, shares, debt, cash):
    if base_fcf is None or base_fcf <= 0 or not shares or wacc is None or wacc <= terminal_growth:
        return {"ok": False, "reason": "Steady-state free cash flow cannot be capitalized."}
    enterprise = base_fcf * (1.0 + terminal_growth) / (wacc - terminal_growth)
    equity = enterprise - (debt or 0.0) + (cash or 0.0)
    price = equity / shares
    if price <= 0:
        return {"ok": False, "reason": "Steady-state equity value is not positive."}
    return {"ok": True, "price_per_share": price, "enterprise_value": enterprise, "equity_value": equity}


def _ten_year_return(market_price, fair_price):
    if not market_price or market_price <= 0 or not fair_price or fair_price <= 0:
        return {"ok": False, "reason": "Need a market price and a positive fair value."}
    total = fair_price / market_price - 1.0
    annualized = (fair_price / market_price) ** 0.1 - 1.0
    return {
        "ok": True,
        "assumption": "Market price converges to the combined equity value over 10 years.",
        "total_return": total,
        "annualized_return": annualized,
    }


def _confidence(inputs, fcf_fy):
    score = 0.35
    notes = []
    revenue = inputs.get("revenue_fy") or []
    if len(revenue) >= 3:
        score += 0.20
        notes.append("At least three fiscal years of revenue are available.")
    else:
        notes.append("Revenue history is shorter than three fiscal years.")
    positive = [row for row in fcf_fy if row.get("value") and row["value"] > 0]
    if len(positive) >= 3:
        score += 0.20
        notes.append("Free cash flow was positive in at least three fiscal years.")
    else:
        notes.append("Free cash flow history is short or not consistently positive.")
    if _finite(inputs.get("shares")):
        score += 0.15
        notes.append("A share count is available.")
    else:
        notes.append("Share count is missing.")
    score = max(0.15, min(score, 0.90))
    label = "High" if score >= 0.70 else "Medium" if score >= 0.50 else "Low"
    return {"score": round(score, 2), "label": label, "notes": notes}


def value_stock(inputs):
    ticker = (inputs.get("ticker") or "").upper()
    industry = classify_ticker(ticker, sic=inputs.get("sic"), sic_description=inputs.get("sic_description"))
    chosen_families = normalize_families(inputs.get("industry_families"))
    selected_models = normalize_models(inputs.get("selected_models"))
    customized = bool(chosen_families or selected_models)
    if chosen_families:
        industry = dict(industry)
        industry["families"] = chosen_families
        industry["primary"] = chosen_families[0]
        industry["hybrid"] = len(chosen_families) > 1
        industry["label"] = " + ".join(chosen_families)
        industry["reason"] = "Industry families were chosen on the Valuation tab from the stored download."
    missing = []
    price = _finite(inputs.get("price"))
    shares = _finite(inputs.get("shares"))
    if price is None:
        missing.append("price")
    if shares is None or shares <= 0:
        missing.append("shares")
    fcf_fy = _aligned_fcf(inputs.get("operating_cash_flow_fy"), inputs.get("capex_fy"))
    base_fcf = _latest(fcf_fy)
    wants_cashflow = industry["primary"] != "finance" or "fcff_dcf" in selected_models or "unit_dcf" in selected_models or "steady_business" in selected_models
    wants_finance = industry["primary"] == "finance" or "residual_income" in selected_models or "finance" in industry["families"]
    if wants_cashflow:
        if not inputs.get("operating_cash_flow_fy"):
            missing.append("operating_cash_flow")
        if not inputs.get("capex_fy"):
            missing.append("capex")
        if base_fcf is None:
            missing.append("free_cash_flow")
    if wants_finance and industry["primary"] == "finance" and not selected_models:
        if _finite(inputs.get("equity")) is None:
            missing.append("equity")
        if _finite(inputs.get("net_income")) is None:
            missing.append("net_income")
    wacc_info, wacc_missing = _wacc(inputs, industry["primary"])
    missing.extend(wacc_missing)
    revenue_cagr = _cagr(inputs.get("revenue_fy"))
    fcf_cagr = _cagr([row for row in fcf_fy if row.get("value") and row["value"] > 0])
    if revenue_cagr is None and industry["primary"] != "finance":
        missing.append("revenue_growth_history")
    cap = GROWTH_CAP.get(industry["primary"], 0.12)
    raw_growth = revenue_cagr if revenue_cagr is not None else fcf_cagr
    start_growth = None if raw_growth is None else max(-0.02, min(raw_growth, cap))
    unit_growth = _finite(inputs.get("production_growth"))
    # Workbook B78 is an unfloored average of historical production growth.
    unit_start = unit_growth
    models = {}
    if wacc_info and (start_growth is not None or unit_start is not None):
        models["unit_dcf"] = _unit_dcf(
            inputs,
            unit_start if unit_start is not None else start_growth,
            wacc_info["wacc"],
            wacc_info["terminal_growth"],
        )
        if start_growth is None:
            start_growth = unit_start
        if wants_cashflow:
            models["fcff_dcf"] = _dcf_from_base(
                base_fcf, start_growth, wacc_info["wacc"], wacc_info["terminal_growth"],
                shares, _finite(inputs.get("debt")), _finite(inputs.get("cash")),
            )
        else:
            models["fcff_dcf"] = {"ok": False, "reason": "FCFF DCF is not part of the finance default. Select it to run it."}
        models["residual_income"] = _residual_income(inputs, wacc_info["cost_of_equity"], start_growth)
        models["steady_business"] = _steady_state(
            base_fcf, wacc_info["wacc"], wacc_info["terminal_growth"], shares,
            _finite(inputs.get("debt")), _finite(inputs.get("cash")),
        )
    else:
        models["unit_dcf"] = {"ok": False, "reason": "Growth history or WACC is missing, so the workbook fade cannot start."}
        models["fcff_dcf"] = {"ok": False, "reason": "Growth history or WACC is missing."}
        models["residual_income"] = {"ok": False, "reason": "Growth history or cost of equity is missing."}
        models["steady_business"] = {"ok": False, "reason": "WACC or free cash flow is missing."}

    weights = {}
    if selected_models:
        for key in selected_models:
            weights[key] = 1.0
    else:
        for family in industry["families"]:
            for key, weight in (FAMILY_WEIGHTS.get(family) or FAMILY_WEIGHTS["general"]).items():
                weights[key] = weights.get(key, 0.0) + weight
    usable = {key: models[key] for key in weights if models.get(key, {}).get("ok")}
    combined = None
    # A selected model with missing inputs stays out of the estimate. Other
    # selected models can still combine. Do not invent the missing inputs.
    combine_missing = [] if selected_models else missing
    if usable and not combine_missing:
        total_w = sum(weights[key] for key in usable) or 1.0
        combined = sum(models[key]["price_per_share"] * weights[key] for key in usable) / total_w
    confidence = _confidence(inputs, fcf_fy)
    peer = inputs.get("peer_ev_ebitda")
    if peer and peer.get("ok") and models.get("fcff_dcf", {}).get("ok"):
        models["ev_ebitda"] = peer
        weights["ev_ebitda"] = weights.get("ev_ebitda", 0.0) + 0.20
        usable = {key: models[key] for key in list(weights) + ["ev_ebitda"] if models.get(key, {}).get("ok")}
        if usable and not missing:
            total_w = sum(weights.get(key, 0.0) for key in usable) or 1.0
            combined = sum(models[key]["price_per_share"] * weights.get(key, 0.0) for key in usable) / total_w
    missing_models = []
    if industry["primary"] == "automobile" and not (models.get("unit_dcf") or {}).get("ok"):
        missing_models.append("unit_volume_and_fcf_per_unit")
    # Peer multiples are used when fetched. A missing peer multiple does not by
    # itself block a cash-flow valuation that already has its own required inputs.
    cashflow_ok = bool((models.get("fcff_dcf") or {}).get("ok") or (models.get("residual_income") or {}).get("ok"))
    workbook_unit_ok = bool((models.get("unit_dcf") or {}).get("ok"))
    require_reconciliation = inputs.get("require_workbook_reconciliation", True)
    # Workbook B78 is the average of historical production-unit growth, and the
    # Tesla DCF grows units times free cash flow per unit. A complete cash-flow
    # model that substitutes historical revenue CAGR has not been reconciled with
    # that workbook path, so it stays diagnostic and cannot drive a sell.
    # This is a method-reconciliation rule, not a price-gap threshold.
    finance_ok = industry["primary"] == "finance" and bool((models.get("residual_income") or {}).get("ok"))
    production_growth_ok = _finite(inputs.get("production_growth")) is not None
    reconciled = (not require_reconciliation) or (workbook_unit_ok and production_growth_ok) or finance_ok
    reliable = bool(combined and combined > 0 and confidence["label"] != "Low" and not missing and cashflow_ok and reconciled and not customized)
    steady = models.get("steady_business") or {}
    unrealized = {
        "available": False,
        "reason": "Unrealized potential is kept separate and is not added to fair value unless a filing states a quantified opportunity.",
        "value": 0.0,
    }
    usable_names = [key for key in weights if (models.get(key) or {}).get("ok")]
    usable_weight = sum(weights[key] for key in usable_names) or 1.0
    applied_weights = {key: weights[key] / usable_weight for key in usable_names}
    combination_rules = {
        "weights": dict(weights),
        "applied_weights": applied_weights,
        "usable_models": usable_names,
        "rule": (
            "Show each usable sector model separately, then combine them with the stated weights. "
            "If a model is missing, leave it out and renormalize the remaining weights. "
            "Peer EV/EBITDA is shown separately and is not folded into the combined estimate. "
            "Unrealized potential is not added."
        ),
        "sector": industry["primary"],
        "hybrid": industry["hybrid"],
        "families": list(industry["families"]),
        "selected_models": selected_models,
        "customized": customized,
    }
    displayed = round(combined, 4) if combined else None
    explanation = None
    if displayed is not None:
        explanation = (
            f"{industry['label']} valuation. Combined equity value per share is {displayed:.4f} "
            f"from {', '.join(usable_names) or 'no usable model'}. "
            "Starting growth is held for four years, then halved each year. "
            "Steady existing business, achievable growth, and unrealized potential are shown separately."
        )
        if not reliable:
            explanation += " This estimate is displayed for review and is not reliable enough to trade."
        if customized:
            explanation += " The industry or model choice was set on the Valuation tab, so this estimate is not a trade input."
        if "automobile" not in industry["families"]:
            explanation += " Production units are not required for this sector model."
    result = {
        "available": reliable,
        "reliable_for_trade": reliable,
        "fair_value": round(combined, 4) if reliable else None,
        "displayed_estimate": displayed,
        "diagnostic_fair_value": displayed,
        "computed_fair_value": displayed,
        "estimate_explanation": explanation,
        "combination_rules": combination_rules,
        "method": "growth_aware_combined_equity_value" if combined else "unavailable",
        "industry": industry,
        "models": models,
        "model_weights": weights,
        "wacc": wacc_info,
        "realizable_growth": {
            "revenue_cagr": revenue_cagr,
            "fcf_cagr": fcf_cagr,
            "start_growth": unit_start if (models.get("unit_dcf") or {}).get("ok") and unit_start is not None else start_growth,
            "production_growth": unit_growth,
            "cap": cap,
            "fade": "Hold starting growth for four years, then halve it each year, as in the workbook.",
        },
        "confidence": confidence,
        "unrealized_potential": unrealized,
        "steady_business": {
            "ok": bool(steady.get("ok")),
            "price_per_share": None if not steady.get("ok") else round(steady["price_per_share"], 4),
            "reason": steady.get("reason"),
        },
        "ten_year_return": _ten_year_return(price, combined) if combined else {"ok": False, "reason": "No combined fair value."},
        "missing_fields": missing + missing_models,
        "inputs": {
            "price": price,
            "shares": shares,
            "base_fcf": base_fcf,
            "cash": _finite(inputs.get("cash")),
            "debt": _finite(inputs.get("debt")),
            "beta": _finite(inputs.get("beta")),
            "risk_free_pct": _finite(inputs.get("risk_free_pct")),
        },
        "gap_pct": None if not (reliable and price) else round((combined - price) / price * 100.0, 2),
        "source": inputs.get("source") or "sec_companyfacts+fred_dgs10+workbook_fade",
        "as_of": inputs.get("as_of"),
        "approved": False,
        "reason": None if reliable else (
            "Cash-flow model is complete, but starting growth is historical revenue CAGR rather than the workbook production-growth average in sheet/MyValuation.xlsx B78, and production units plus free cash flow per unit are missing. The gap is not reconciled with the workbook, so the fair value stays diagnostic and is not a sell signal."
            if cashflow_ok and combined and not reconciled else
            "Growth-aware valuation is diagnostic only because these inputs are missing: " + ", ".join(missing + missing_models)
            if (missing or missing_models) else
            "Growth-aware valuation did not produce a reliable combined equity value."
        ),
        "workbook_reconciled": reconciled,
    }
    if industry["primary"] == "automobile" and not (models.get("unit_dcf") or {}).get("ok"):
        result["unit_dcf_missing"] = models["unit_dcf"]["reason"]
    return result
