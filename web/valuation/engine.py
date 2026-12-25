"""Combine industry models into one equity value and a 10-year forward return."""

import logging
from datetime import datetime, timezone

from .classify import classify
from .excel_reference import tesla_workbook_reference
from .fetch import (
    fetch_filing_narrative,
    fetch_peer_multiples,
    fetch_risk_free,
    fetch_sec_facts,
    fetch_yahoo,
    fetch_yahooquery_fallback,
    median,
    normalize_ticker,
)
from .models import (
    cagr,
    clamp,
    cost_of_capital,
    fade_forecast,
    fcff_dcf,
    gordon_ddm,
    justified_pb,
    multiple_price,
    residual_income,
    steady_state_value,
    ten_year_return,
    unit_dcf,
    yoy_growth,
)


def fade_forecast_earnings(base, start_growth):
    return fade_forecast(base, start_growth, years=10, high_growth_years=4)

log = logging.getLogger("op_web.valuation")

ERP = 0.05  # long-run US equity risk premium used when a live ERP is unavailable
TERMINAL_GROWTH = {
    "finance": 0.03,
    "utilities": 0.02,
    "retail_consumer": 0.025,
    "automobile": 0.02,
    "technology": 0.03,
    "general": 0.025,
}

# Weights are visible in the UI. Missing models drop out and the rest are renormalized.
FAMILY_WEIGHTS = {
    "automobile": {
        "unit_dcf": 0.30, "fcff_dcf": 0.30, "ev_ebitda": 0.20, "pe": 0.10, "residual_income": 0.10,
    },
    "technology": {
        "fcff_dcf": 0.40, "ev_ebitda": 0.20, "pe": 0.20, "residual_income": 0.10, "pb": 0.10,
    },
    "retail_consumer": {
        "fcff_dcf": 0.35, "pe": 0.25, "ev_ebitda": 0.20, "ddm": 0.10, "residual_income": 0.10,
    },
    "finance": {
        "residual_income": 0.40, "justified_pb": 0.30, "pe": 0.15, "ddm": 0.15,
    },
    "energy": {
        "fcff_dcf": 0.40, "ev_ebitda": 0.30, "pe": 0.15, "residual_income": 0.15,
    },
    "healthcare": {
        "fcff_dcf": 0.35, "pe": 0.25, "ev_ebitda": 0.20, "residual_income": 0.20,
    },
    "utilities": {
        "ddm": 0.30, "fcff_dcf": 0.25, "pe": 0.20, "residual_income": 0.15, "pb": 0.10,
    },
    "real_estate": {
        "pb": 0.30, "ddm": 0.25, "pe": 0.20, "residual_income": 0.25,
    },
    "industrials": {
        "fcff_dcf": 0.35, "ev_ebitda": 0.25, "pe": 0.20, "residual_income": 0.20,
    },
    "general": {
        "fcff_dcf": 0.35, "pe": 0.20, "ev_ebitda": 0.20, "residual_income": 0.15, "ddm": 0.10,
    },
}

PEERS = {
    "automobile": ["TM", "GM", "F", "TSLA"],
    "technology": ["AAPL", "MSFT", "GOOGL", "AVGO"],
    "retail_consumer": ["WMT", "COST", "TGT", "HD"],
    "finance": ["JPM", "BAC", "WFC", "GS"],
    "energy": ["XOM", "CVX", "COP"],
    "healthcare": ["JNJ", "UNH", "MRK"],
    "utilities": ["NEE", "DUK", "SO"],
    "real_estate": ["PLD", "AMT", "SPG"],
    "industrials": ["CAT", "HON", "UNP"],
    "general": ["SPY"],
}

MODEL_LABELS = {
    "unit_dcf": "Unit-economics DCF (workbook method)",
    "fcff_dcf": "Free-cash-flow DCF with fading growth",
    "ev_ebitda": "EV / EBITDA versus peers",
    "pe": "P / E versus peers",
    "pb": "P / B versus peers",
    "residual_income": "Residual income",
    "justified_pb": "Justified price-to-book",
    "ddm": "Dividend discount",
}


def _latest(points):
    return points[-1]["value"] if points else None


def _values(points):
    return [p["value"] for p in points or []]


def _merge_weights(families):
    acc = {}
    for family in families:
        weights = FAMILY_WEIGHTS.get(family) or FAMILY_WEIGHTS["general"]
        for key, weight in weights.items():
            acc[key] = acc.get(key, 0.0) + weight
    total = sum(acc.values()) or 1.0
    return {k: v / total for k, v in acc.items()}


def _growth_confidence(revenue, fcf, units, filing_ok, finance=False):
    score = 0.35
    notes = []
    rev_g = yoy_growth(_values(revenue))
    fcf_g = yoy_growth(_values(fcf))
    if len(revenue or []) >= 3:
        score += 0.15
        notes.append("At least three years of revenue history are available.")
    else:
        notes.append("Revenue history is short, so growth is less reliable.")
    if rev_g:
        vol = max(rev_g) - min(rev_g)
        if vol < 0.25:
            score += 0.15
            notes.append("Revenue growth has been relatively stable.")
        else:
            notes.append("Revenue growth has been volatile.")
    positive_fcf = [p for p in (fcf or []) if p["value"] > 0]
    if finance:
        score += 0.10
        notes.append("For financial firms, growth confidence is based on earnings and book value, not free cash flow.")
    elif len(positive_fcf) >= 3:
        score += 0.15
        notes.append("Free cash flow has been positive in most reported years.")
    else:
        notes.append("Free cash flow is missing or often negative.")
    if units and len(units) >= 3:
        score += 0.10
        notes.append("Unit volumes were read from annual reports.")
    if filing_ok:
        score += 0.10
        notes.append("The latest annual report was fetched.")
    else:
        notes.append("The annual report could not be fetched, so company direction is incomplete.")
    score = clamp(score, 0.15, 0.90)
    if score >= 0.70:
        label = "High"
    elif score >= 0.50:
        label = "Medium"
    else:
        label = "Low"
    return {"score": score, "label": label, "notes": notes}


def _start_growth(revenue, fcf, units, family):
    candidates = []
    unit_series = []
    for row in units or []:
        units_val = row.get("produced") or row.get("delivered")
        if units_val:
            unit_series.append(units_val)
    unit_cagr = cagr(unit_series) if len(unit_series) >= 2 else None
    rev_cagr = cagr(_values(revenue))
    fcf_cagr = cagr([v for v in _values(fcf) if v and v > 0])
    if unit_cagr is not None:
        candidates.append(("unit volume CAGR from annual reports", unit_cagr))
    if rev_cagr is not None:
        candidates.append(("revenue CAGR", rev_cagr))
    if fcf_cagr is not None and family != "finance":
        candidates.append(("positive free-cash-flow CAGR", fcf_cagr))

    if not candidates:
        return 0.03, "No growth history was available; a 3% starting growth rate is used.", candidates

    # Prefer units for autos, otherwise revenue. Cap the starting rate so a
    # hyper-growth burst is not treated as a 10-year certainty.
    preferred = None
    if family == "automobile" and unit_cagr is not None:
        preferred = unit_cagr
        source = "unit volume CAGR from annual reports"
    elif rev_cagr is not None:
        preferred = rev_cagr
        source = "revenue CAGR"
    else:
        preferred = candidates[0][1]
        source = candidates[0][0]

    cap = 0.18 if family in ("technology", "automobile") else 0.12
    if family == "finance":
        cap = 0.08
    floored = clamp(preferred, -0.02, cap)
    note = (
        f"Starting growth uses {source} ({preferred:.1%}), capped at {cap:.0%} "
        "and then faded with the workbook rule: hold for four years, then halve each year."
    )
    return floored, note, candidates


def _potential_from_text(text):
    blob = (text or "").lower()
    themes = []
    mapping = [
        ("robotaxi", "Robotaxi / autonomous ride-hailing"),
        ("optimus", "Humanoid robots (Optimus)"),
        ("full self-driving", "Full Self-Driving software"),
        ("fsd", "Full Self-Driving software"),
        ("artificial intelligence", "AI products and services"),
        ("energy storage", "Energy storage"),
        ("cybercab", "Purpose-built autonomous vehicle (Cybercab)"),
    ]
    for needle, label in mapping:
        if needle in blob and label not in themes:
            themes.append(label)
    return themes


def _peer_set(families, ticker):
    tickers = []
    for family in families:
        for peer in PEERS.get(family, []):
            if peer not in tickers and peer != ticker:
                tickers.append(peer)
    return tickers[:6]


def value_ticker(raw_ticker):
    ticker = normalize_ticker(raw_ticker)
    if not ticker:
        return {"ok": False, "error": "Enter a valid ticker, for example TSLA or JPM."}

    sources = []
    gaps = []
    yahoo = fetch_yahoo(ticker)
    if yahoo.get("ok"):
        sources.append(yahoo["source"])
    else:
        gaps.append(yahoo.get("error") or "Yahoo Finance data was incomplete.")
        fallback = fetch_yahooquery_fallback(ticker)
        if fallback.get("ok"):
            sources.append(fallback["source"])
            for key, value in fallback.items():
                if yahoo.get(key) in (None, "", [], {}) and value not in (None, "", []):
                    yahoo[key] = value
            yahoo["ok"] = yahoo.get("price") is not None
        else:
            gaps.append(fallback.get("error") or "yahooquery fallback failed.")

    sec = fetch_sec_facts(ticker)
    if sec.get("ok"):
        sources.append(sec["source"])
    else:
        gaps.append(sec.get("error") or "SEC company facts were unavailable.")

    filing = fetch_filing_narrative(ticker, sec) if sec.get("ok") else {
        "ok": False, "error": "Annual report text was not requested because SEC lookup failed."
    }
    if filing.get("ok"):
        sources.append(filing["source"])
    else:
        gaps.append(filing.get("error") or "Annual report text could not be fetched.")
        for item in filing.get("errors") or []:
            gaps.append(item)

    if not yahoo.get("price"):
        return {
            "ok": False,
            "error": f"No public market price was available for {ticker}.",
            "gaps": gaps,
            "sources": sources,
        }

    business_text = " ".join(filter(None, [
        yahoo.get("summary") or "",
        ((filing.get("narrative") or {}).get("overview") or ""),
    ]))
    industry = classify(ticker, yahoo.get("sector"), yahoo.get("industry"), business_text)
    families = industry["families"]
    finance = "finance" in families and industry["primary"] == "finance"
    terminal_growth = TERMINAL_GROWTH.get(industry["primary"], 0.025)

    # Prefer Yahoo statements; fill holes from SEC facts. Do not invent missing years.
    fcf = yahoo.get("fcf") or sec.get("fcf") or []
    revenue = yahoo.get("revenue") or sec.get("revenue") or []
    net_income = yahoo.get("net_income") or sec.get("net_income") or []
    ebitda = yahoo.get("ebitda") or []
    equity_hist = yahoo.get("equity") or sec.get("equity") or []
    cash = _latest(yahoo.get("cash") or [])
    if cash is None:
        cash = _latest(sec.get("cash") or [])
    debt = _latest(yahoo.get("debt") or [])
    if debt is None:
        debt = _latest(sec.get("debt_lt") or [])
    shares = yahoo.get("shares")
    book = _latest(equity_hist)
    ni = _latest(net_income)
    ebitda_latest = _latest(ebitda)
    fcf_latest = _latest(fcf)
    interest = _latest(yahoo.get("interest") or [])
    if interest is not None:
        interest = abs(interest)

    rf = fetch_risk_free()
    if rf is None:
        rf = 0.04
        gaps.append("The 10-year Treasury yield could not be fetched; 4.0% was used as the risk-free rate.")
    else:
        sources.append("Yahoo Finance ^TNX 10-year Treasury yield")

    tax_rate = 0.21
    market_cap = yahoo.get("market_cap") or ((yahoo["price"] * shares) if shares else None)
    capital = cost_of_capital(rf, yahoo.get("beta"), ERP, debt, market_cap, interest, tax_rate)

    units = filing.get("units_history") or []
    start_growth, growth_note, growth_candidates = _start_growth(
        revenue, fcf, units, industry["primary"] if not industry["hybrid"] else (
            "automobile" if "automobile" in families else industry["primary"]
        ),
    )
    confidence = _growth_confidence(revenue, fcf, units, filing.get("ok"), finance=finance)

    models = {}
    yearly_fcf = []

    # Unit DCF when annual reports disclose vehicle volumes.
    latest_units = None
    if units:
        last = units[-1]
        latest_units = last.get("delivered") or last.get("produced")
    fcf_per_unit = None
    if latest_units and fcf_latest and fcf_latest > 0:
        fcf_per_unit = fcf_latest / latest_units
    if latest_units and fcf_per_unit:
        unit_growth = start_growth
        models["unit_dcf"] = unit_dcf(
            latest_units, fcf_per_unit, unit_growth, capital["wacc"], terminal_growth,
            shares, debt, cash,
        )
        models["unit_dcf"]["label"] = MODEL_LABELS["unit_dcf"]
        if models["unit_dcf"].get("ok"):
            yearly_fcf = [{
                "year": row["year"],
                "growth": row["growth"],
                "units": row["units"],
                "fcf": row["fcf"],
                "fcf_growth": row["fcf_growth"],
                "fcf_per_unit": row["fcf_per_unit"],
                "basis": "unit volume × latest free cash flow per delivered unit",
            } for row in models["unit_dcf"]["years"]]
    else:
        reason = "Vehicle production or delivery counts were not found in the fetched annual reports."
        if industry["primary"] != "automobile" and "automobile" not in families:
            reason = "Unit-economics DCF is used when annual reports disclose physical volumes, such as vehicle deliveries."
        models["unit_dcf"] = {"ok": False, "reason": reason, "label": MODEL_LABELS["unit_dcf"]}

    if finance:
        models["fcff_dcf"] = {
            "ok": False,
            "reason": "Free cash flow is not a reliable value driver for banks and similar financial firms; residual income and book value are used instead.",
            "label": MODEL_LABELS["fcff_dcf"],
        }
        if ni and ni > 0:
            earn_path = fade_forecast_earnings(ni, start_growth)
            yearly_fcf = [{
                "year": row["year"],
                "growth": row["growth"],
                "fcf": row["value"],
                "fcf_growth": row["yoy"],
                "basis": "Projected net income, used because bank free cash flow is not a value driver",
            } for row in earn_path]
    else:
        models["fcff_dcf"] = fcff_dcf(
            fcf_latest, start_growth, capital["wacc"], terminal_growth, shares, debt, cash,
        )
        models["fcff_dcf"]["label"] = MODEL_LABELS["fcff_dcf"]
        if models["fcff_dcf"].get("ok") and not yearly_fcf:
            yearly_fcf = [{
                "year": row["year"],
                "growth": row["growth"],
                "fcf": row["fcf"],
                "fcf_growth": row["fcf_growth"],
                "basis": "latest free cash flow grown with the fade schedule",
            } for row in models["fcff_dcf"]["years"]]

    peers = fetch_peer_multiples(_peer_set(families, ticker))
    peer_ev = median([p.get("ev_ebitda") for p in peers])
    peer_pe = median([p.get("trailing_pe") for p in peers])
    peer_pb = median([p.get("price_to_book") for p in peers])

    models["ev_ebitda"] = multiple_price(ebitda_latest, peer_ev, shares, debt, cash)
    models["ev_ebitda"]["label"] = MODEL_LABELS["ev_ebitda"]
    models["ev_ebitda"]["peer_median"] = peer_ev
    models["ev_ebitda"]["metric"] = ebitda_latest

    eps = (ni / shares) if ni and shares else None
    models["pe"] = multiple_price(eps, peer_pe, shares, per_share_metric=True)
    models["pe"]["label"] = MODEL_LABELS["pe"]
    models["pe"]["peer_median"] = peer_pe
    models["pe"]["metric"] = eps

    bvps = (book / shares) if book and shares else yahoo.get("book_value_per_share")
    models["pb"] = multiple_price(bvps, peer_pb, shares, per_share_metric=True)
    models["pb"]["label"] = MODEL_LABELS["pb"]
    models["pb"]["peer_median"] = peer_pb
    models["pb"]["metric"] = bvps

    roe = yahoo.get("roe")
    if roe is None and ni and book:
        roe = ni / book
    models["residual_income"] = residual_income(
        book, ni, roe, capital["cost_of_equity"], min(start_growth, 0.06), shares,
    )
    models["residual_income"]["label"] = MODEL_LABELS["residual_income"]

    jp = justified_pb(roe, capital["cost_of_equity"], min(max(terminal_growth, 0.02), 0.04))
    if jp.get("ok") and bvps:
        models["justified_pb"] = {
            "ok": True,
            "price_per_share": jp["justified_pb"] * bvps,
            "justified_pb": jp["justified_pb"],
            "book_value_per_share": bvps,
            "label": MODEL_LABELS["justified_pb"],
        }
    else:
        models["justified_pb"] = {
            "ok": False,
            "reason": jp.get("reason") or "Book value per share is missing.",
            "label": MODEL_LABELS["justified_pb"],
        }

    ddm_growth = min(max(terminal_growth, 0.02), 0.04)
    models["ddm"] = gordon_ddm(yahoo.get("dividend_rate"), capital["cost_of_equity"], ddm_growth)
    models["ddm"]["label"] = MODEL_LABELS["ddm"]

    raw_weights = _merge_weights(families)
    usable = {}
    for key, weight in raw_weights.items():
        model = models.get(key) or {}
        price = model.get("price_per_share")
        if model.get("ok") and price is not None and price > 0:
            usable[key] = weight
    weight_sum = sum(usable.values())
    combined = None
    combination = []
    if weight_sum > 0:
        combined = 0.0
        for key, weight in usable.items():
            norm = weight / weight_sum
            price = models[key]["price_per_share"]
            combined += norm * price
            combination.append({
                "model": key,
                "label": MODEL_LABELS.get(key, key),
                "weight": norm,
                "raw_weight": raw_weights.get(key),
                "price_per_share": price,
                "contribution": norm * price,
            })
    else:
        gaps.append("No valuation model produced a usable equity price.")

    # Three pieces: steady business, realistic growth, unproven potential.
    steady = None
    if finance and book and shares:
        steady = {
            "ok": True,
            "price_per_share": book / shares,
            "method": "Book equity per share, the capital already in the financial firm.",
        }
    else:
        steady_raw = steady_state_value(fcf_latest, capital["wacc"], terminal_growth, shares, debt, cash)
        if steady_raw.get("ok"):
            steady = {
                "ok": True,
                "price_per_share": max(steady_raw["price_per_share"], 0.0),
                "method": "Current free cash flow capitalized at terminal growth only, after debt and cash.",
            }
        else:
            steady = {"ok": False, "reason": steady_raw.get("reason")}

    growth_piece = None
    if combined is not None and steady.get("ok"):
        raw_growth = combined - steady["price_per_share"]
        growth_piece = {
            "unadjusted_per_share": raw_growth,
            "confidence": confidence["score"],
            "realistic_per_share": raw_growth * confidence["score"],
            "method": (
                "Combined model value minus the steady existing business, then scaled by the "
                "growth confidence score so uncertain growth is not counted in full."
            ),
        }

    overview = ((filing.get("narrative") or {}).get("overview") or yahoo.get("summary") or "")
    themes = _potential_from_text(overview)
    potential = {
        "capitalized": False,
        "themes": themes,
        "note": (
            "Potential that has not produced cash flow is shown separately and is not added "
            "into the combined equity price. Filings describe the direction, but they do not "
            "provide cash flows for unproven businesses."
            if themes else
            "No unproven product line was identified in the fetched filing text. Potential is left at zero rather than invented."
        ),
    }

    forward = ten_year_return(yahoo["price"], combined, yahoo.get("dividend_yield") or 0.0) if combined else {
        "ok": False, "reason": "A combined fair value is required for the 10-year return."
    }

    history = {
        "fcf": fcf,
        "revenue": revenue,
        "net_income": net_income,
        "units": units,
        "fcf_definition": "Free cash flow = operating cash flow + capital expenditure, with capex stored as a negative number, matching the workbook.",
    }

    result = {
        "ok": True,
        "ticker": ticker,
        "name": yahoo.get("name") or sec.get("name") or ticker,
        "as_of": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "market": {
            "price": yahoo.get("price"),
            "currency": yahoo.get("currency") or "USD",
            "shares": shares,
            "market_cap": market_cap,
            "beta": yahoo.get("beta"),
            "dividend_yield": yahoo.get("dividend_yield"),
            "dividend_rate": yahoo.get("dividend_rate"),
            "trailing_pe": yahoo.get("trailing_pe"),
            "price_to_book": yahoo.get("price_to_book"),
        },
        "industry": industry,
        "capital": capital,
        "terminal_growth": terminal_growth,
        "growth": {
            "start_growth": start_growth,
            "note": growth_note,
            "candidates": [{"name": n, "value": v} for n, v in growth_candidates],
            "confidence": confidence,
            "fade_rule": "Hold the starting growth rate for four years, then halve it each year, as in the workbook.",
        },
        "history": history,
        "projected_fcf": yearly_fcf,
        "models": models,
        "combination": {
            "rule": (
                "Industry weights are averaged when the company is a hybrid, then renormalized "
                "over the models that produced a positive price. The combined figure is that weighted average."
            ),
            "weights_before_dropout": raw_weights,
            "rows": combination,
            "price_per_share": combined,
        },
        "pieces": {
            "steady": steady,
            "realistic_growth": growth_piece,
            "potential": potential,
        },
        "forward_return": forward,
        "peers": peers,
        "filings": {
            "sec_ok": bool(sec.get("ok")),
            "narrative_ok": bool(filing.get("ok")),
            "latest": (filing.get("narrative") or {}),
            "units_history": units,
            "sic": sec.get("sic_description"),
        },
        "company_direction": overview[:1200] if overview else None,
        "sources": sources,
        "gaps": gaps,
        "limitations": [
            "This is a public-data estimate, not a recommendation and not a substitute for a full filing review.",
            "Yahoo Finance and SEC figures can differ by restatement, fiscal calendar, or definition.",
            "Peer multiples are a small live sample, not a complete industry census.",
            "The 10-year return assumes convergence to the combined fair value; it is not a forecast of the market path.",
            "Sharpe optimization is not computed on this tab. The 10-year return is the forward-return input for that later step.",
        ],
    }
    if ticker == "TSLA":
        result["workbook_reference"] = tesla_workbook_reference()
    return result
