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


def _by_end(rows):
    return {row.get("end"): row for row in rows or [] if row.get("end")}


def _period_ends(*series_list):
    ends = set()
    for rows in series_list:
        for row in rows or []:
            if row.get("end"):
                ends.add(row["end"])
    return sorted(ends)


def organize_statements(fields):
    revenue_fy = _series(fields, "revenue_fy")
    net_income_fy = _series(fields, "net_income_fy")
    eps_fy = _series(fields, "eps_diluted_fy")
    operating_income_fy = _series(fields, "operating_income_fy")
    equity_fy = _series(fields, "equity_fy")
    assets_fy = _series(fields, "assets_fy")
    cash_fy = _series(fields, "cash_fy")
    debt_fy = _series(fields, "debt_fy")
    ocf_fy = _series(fields, "operating_cash_flow_fy")
    capex_fy = _series(fields, "capex_fy")
    revenue_map = _by_end(revenue_fy)
    ni_map = _by_end(net_income_fy)
    eps_map = _by_end(eps_fy)
    op_map = _by_end(operating_income_fy)
    equity_map = _by_end(equity_fy)
    assets_map = _by_end(assets_fy)
    cash_map = _by_end(cash_fy)
    debt_map = _by_end(debt_fy)
    ocf_map = _by_end(ocf_fy)
    capex_map = _by_end(capex_fy)

    income_periods = []
    for end in _period_ends(revenue_fy, net_income_fy, eps_fy, operating_income_fy):
        income_periods.append({
            "end": end,
            "revenue": None if end not in revenue_map else revenue_map[end].get("value"),
            "operating_income": None if end not in op_map else op_map[end].get("value"),
            "net_income": None if end not in ni_map else ni_map[end].get("value"),
            "eps_diluted": None if end not in eps_map else eps_map[end].get("value"),
            "form": (revenue_map.get(end) or ni_map.get(end) or {}).get("form"),
            "filed": (revenue_map.get(end) or ni_map.get(end) or {}).get("filed"),
        })
    balance_periods = []
    for end in _period_ends(assets_fy, equity_fy, cash_fy, debt_fy):
        balance_periods.append({
            "end": end,
            "assets": None if end not in assets_map else assets_map[end].get("value"),
            "equity": None if end not in equity_map else equity_map[end].get("value"),
            "cash": None if end not in cash_map else cash_map[end].get("value"),
            "debt": None if end not in debt_map else debt_map[end].get("value"),
            "form": (assets_map.get(end) or equity_map.get(end) or {}).get("form"),
            "filed": (assets_map.get(end) or equity_map.get(end) or {}).get("filed"),
        })
    cash_periods = []
    for end in _period_ends(ocf_fy, capex_fy):
        ocf = None if end not in ocf_map else ocf_map[end].get("value")
        capex = None if end not in capex_map else capex_map[end].get("value")
        fcf = None if ocf is None or capex is None else float(ocf) - abs(float(capex))
        cash_periods.append({
            "end": end,
            "operating_cash_flow": ocf,
            "capex": capex,
            "free_cash_flow": fcf,
            "form": (ocf_map.get(end) or capex_map.get(end) or {}).get("form"),
            "filed": (ocf_map.get(end) or capex_map.get(end) or {}).get("filed"),
        })
    latest_balance = {
        "assets": _field_value(fields, "assets"),
        "equity": _field_value(fields, "equity"),
        "cash": _field_value(fields, "cash"),
        "debt": _field_value(fields, "debt"),
        "shares_outstanding": _field_value(fields, "shares_outstanding"),
    }
    if balance_periods:
        latest_balance.update({key: balance_periods[-1].get(key) for key in ("assets", "equity", "cash", "debt") if balance_periods[-1].get(key) is not None or latest_balance.get(key) is None})
        if latest_balance.get("debt") is None:
            latest_balance["debt"] = _field_value(fields, "debt")
    return {
        "income_statement": {"periods": income_periods[-10:], "latest": None if not income_periods else income_periods[-1]},
        "balance_sheet": {"periods": balance_periods[-10:], "latest": latest_balance},
        "cash_flow": {"periods": cash_periods[-10:], "latest": None if not cash_periods else cash_periods[-1]},
    }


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
    def latest_fy_value(series_name, fallback_name):
        rows = _series(fields, series_name)
        if rows and rows[-1].get("value") is not None:
            return rows[-1].get("value")
        return _field_value(fields, fallback_name)

    revenue = latest_fy_value("revenue_fy", "revenue")
    net_income = latest_fy_value("net_income_fy", "net_income")
    equity = latest_fy_value("equity_fy", "equity")
    assets = latest_fy_value("assets_fy", "assets")
    cash = latest_fy_value("cash_fy", "cash")
    debt = latest_fy_value("debt_fy", "debt")
    eps = latest_fy_value("eps_diluted_fy", "eps_diluted")
    shares = _field_value(fields, "shares_outstanding")
    ocf = latest_fy_value("operating_cash_flow_fy", "operating_cash_flow")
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
        "statements": organize_statements(fields),
        "rows": rows,
        "missing_fields": missing,
        "debt_search": fields.get("debt_search"),
        "sic": fundamental.get("sic"),
        "sic_description": fundamental.get("sic_description"),
    }
