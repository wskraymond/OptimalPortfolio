"""Financial-statement analysis from rows already stored in Cassandra.

Missing fields stay missing. This module does not fetch the web and does not
invent substitute numbers.
"""


def _field_value(fields, name):
    item = (fields or {}).get(name)
    if not item:
        return None
    if isinstance(item, dict) and "value" in item:
        return item.get("value")
    return item


def _series(fields, name):
    value = _field_value(fields, name)
    return value if isinstance(value, list) else []


def _latest_aligned_fcf(ocf_fy, capex_fy):
    capex_by_end = {row.get("end"): row.get("value") for row in capex_fy if row.get("end")}
    for row in reversed(ocf_fy or []):
        capex = capex_by_end.get(row.get("end"))
        if row.get("value") is None or capex is None:
            continue
        return float(row["value"]) - abs(float(capex)), row.get("end")
    return None, None


def _revenue_growth(revenue_fy):
    rows = [row for row in revenue_fy or [] if row.get("value") is not None and row.get("end")]
    rows.sort(key=lambda row: row["end"])
    if len(rows) < 2:
        return None
    prev = float(rows[-2]["value"])
    last = float(rows[-1]["value"])
    if prev == 0:
        return None
    return last / prev - 1.0


def analyze_statements(fundamental):
    if not fundamental:
        return {
            "available": False,
            "reason": "No stored fundamental row. Download the ticker first.",
            "missing_fields": ["fundamental"],
            "source": None,
            "as_of": None,
        }
    fields = fundamental.get("fields") or {}
    missing = list(fundamental.get("missing_fields") or [])
    revenue = _field_value(fields, "revenue")
    revenue_fy_preview = _series(fields, "revenue_fy")
    if revenue_fy_preview:
        latest_fy = revenue_fy_preview[-1]
        revenue_end = None if not isinstance(fields.get("revenue"), dict) else (fields.get("revenue") or {}).get("end")
        if latest_fy.get("value") is not None and (not revenue_end or str(latest_fy.get("end") or "") > str(revenue_end)):
            revenue = latest_fy.get("value")
    net_income = _field_value(fields, "net_income")
    equity = _field_value(fields, "equity")
    assets = _field_value(fields, "assets")
    cash = _field_value(fields, "cash")
    debt = _field_value(fields, "debt")
    eps = _field_value(fields, "eps_diluted")
    shares = _field_value(fields, "shares_outstanding")
    ocf = _field_value(fields, "operating_cash_flow")
    ocf_fy_preview = _series(fields, "operating_cash_flow_fy")
    if ocf_fy_preview:
        latest_ocf = ocf_fy_preview[-1]
        ocf_end = None if not isinstance(fields.get("operating_cash_flow"), dict) else (fields.get("operating_cash_flow") or {}).get("end")
        if latest_ocf.get("value") is not None and (not ocf_end or str(latest_ocf.get("end") or "") > str(ocf_end)):
            ocf = latest_ocf.get("value")
    revenue_fy = _series(fields, "revenue_fy")
    ocf_fy = _series(fields, "operating_cash_flow_fy")
    capex_fy = _series(fields, "capex_fy")
    fcf, fcf_end = _latest_aligned_fcf(ocf_fy, capex_fy)
    latest_revenue_fy = None
    if revenue_fy:
        latest_revenue_fy = revenue_fy[-1].get("value")
    fcf_margin = None
    if fcf is not None and latest_revenue_fy not in (None, 0):
        fcf_margin = float(fcf) / float(latest_revenue_fy)
    growth = _revenue_growth(revenue_fy)
    if debt is None and "debt" not in missing:
        missing.append("debt")
    if fcf is None:
        missing.append("free_cash_flow")
    if growth is None:
        missing.append("revenue_growth")
    rows = []
    for name, value in (
        ("revenue", revenue),
        ("net_income", net_income),
        ("equity", equity),
        ("assets", assets),
        ("cash", cash),
        ("debt", debt),
        ("operating_cash_flow", ocf),
        ("eps_diluted", eps),
        ("shares_outstanding", shares),
        ("free_cash_flow", fcf),
        ("fcf_margin", fcf_margin),
        ("revenue_growth", growth),
    ):
        item = fields.get(name) if isinstance(fields.get(name), dict) else {}
        rows.append({
            "field": name,
            "value": value,
            "end": fcf_end if name == "free_cash_flow" else (None if not item else item.get("end")),
            "form": None if not item else item.get("form"),
            "concept": None if not item else item.get("concept"),
            "missing": value is None,
        })
    return {
        "available": True,
        "ticker": fundamental.get("ticker"),
        "entity": fundamental.get("entity"),
        "source": fundamental.get("source"),
        "source_url": fundamental.get("source_url"),
        "as_of": fundamental.get("as_of"),
        "revenue": revenue,
        "net_income": net_income,
        "equity": equity,
        "assets": assets,
        "cash": cash,
        "debt": debt,
        "operating_cash_flow": ocf,
        "eps_diluted": eps,
        "shares_outstanding": shares,
        "free_cash_flow": fcf,
        "fcf_end": fcf_end,
        "fcf_margin": fcf_margin,
        "revenue_growth": growth,
        "revenue_fy": revenue_fy,
        "operating_cash_flow_fy": ocf_fy,
        "capex_fy": capex_fy,
        "rows": rows,
        "missing_fields": missing,
        "debt_search": fields.get("debt_search"),
    }
