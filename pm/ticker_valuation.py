"""Value one ticker from rows already stored in Cassandra.

This path does not refetch Yahoo or SEC and does not use sample data.
Missing inputs stay missing. Fair values are not raised toward market prices.
"""
from pm.growth_valuation import normalize_families, normalize_models, value_stock
from pm.live_inputs import ETF_TICKERS, compute_valuation, growth_inputs_from_store
from pm.retrieve import normalize_ticker
from pm.units import fcf_per_delivery, production_growth_average


def _latest_fcf(fundamental):
    fields = (fundamental or {}).get("fields") or {}
    ocf = ((fields.get("operating_cash_flow_fy") or {}).get("value") or [])
    capex = ((fields.get("capex_fy") or {}).get("value") or [])
    capex_by_end = {row.get("end"): row.get("value") for row in capex}
    for row in reversed(ocf):
        cap = capex_by_end.get(row.get("end"))
        if row.get("value") is not None and cap is not None:
            return float(row["value"]) - abs(float(cap))
    return None


def _stored_unit_series(units):
    production_fy = []
    delivery_fy = []
    for row in units or []:
        period = str(row.get("period_end") or "")
        if not period.endswith("-FY"):
            continue
        end = period[:4] + "-12-31"
        if row.get("production") is not None:
            production_fy.append({"end": end, "value": row["production"], "source": row.get("source")})
        if row.get("deliveries") is not None:
            delivery_fy.append({"end": end, "value": row["deliveries"], "source": row.get("source")})
    production_fy.sort(key=lambda row: row["end"])
    delivery_fy.sort(key=lambda row: row["end"])
    return production_fy, delivery_fy


def value_from_store(ticker, store, families=None, models=None, save=False):
    ticker = normalize_ticker(ticker)
    saved = None
    last = store.latest_close(ticker)
    fundamental = store.latest_fundamental(ticker)
    missing = []
    if not last:
        missing.append("stored_price")
    if not fundamental:
        missing.append("stored_fundamental")
    price_row = None
    if last:
        day = last["date"].isoformat() if hasattr(last["date"], "isoformat") else str(last["date"])
        provenance = store.load_price_provenance(ticker, day) or {}
        price_row = {
            "date": day,
            "close": last["close"],
            "source": provenance.get("source"),
            "as_of": provenance.get("as_of"),
        }
    if missing:
        return {
            "ticker": ticker,
            "available": False,
            "refetched": False,
            "reason": "Valuation uses stored downloaded data only. Missing: " + ", ".join(missing),
            "missing_fields": missing,
            "price": price_row,
            "fundamental_source": None if not fundamental else fundamental.get("source"),
            "fundamental_as_of": None if not fundamental else fundamental.get("as_of"),
            "valuation": None,
        }

    from pm.macro import ensure_dgs10
    macro = ensure_dgs10(store)
    rf = None if not macro else macro.get("value")
    series = store.load_prices(ticker)
    spy_series = store.load_prices("SPY")
    price = float(last["close"])
    if ticker in ETF_TICKERS:
        valuation = compute_valuation(ticker, price, fundamental, rf)
    else:
        inputs = growth_inputs_from_store(ticker, price, fundamental, rf, series, spy_series)
        inputs["require_workbook_reconciliation"] = True
        inputs["sic"] = (fundamental or {}).get("sic")
        inputs["sic_description"] = (fundamental or {}).get("sic_description")
        fields = (fundamental or {}).get("fields") or {}
        ni_fy = ((fields.get("net_income_fy") or {}).get("value") or [])
        eq_fy = ((fields.get("equity_fy") or {}).get("value") or [])
        if ni_fy and ni_fy[-1].get("value") is not None:
            inputs["net_income"] = ni_fy[-1]["value"]
        if eq_fy and eq_fy[-1].get("value") is not None:
            inputs["equity"] = eq_fy[-1]["value"]
        # Peer multiples are displayed from the stored download. They are not
        # folded into the trade combination on this tab.
        inputs["peer_ev_ebitda"] = None
        saved = store.load_valuation_choice(ticker) if hasattr(store, "load_valuation_choice") else None
        if families is None and models is None and saved:
            families = saved.get("families") or None
            models = saved.get("models") or None
        families = normalize_families(families)
        models = normalize_models(models)
        if families:
            inputs["industry_families"] = families
        if models:
            inputs["selected_models"] = models
        if save and hasattr(store, "save_valuation_choice"):
            saved = store.save_valuation_choice(ticker, families, models)
        units = store.load_unit_observations(ticker) if hasattr(store, "load_unit_observations") else []
        if units:
            production_fy, delivery_fy = _stored_unit_series(units)
            inputs["unit_volume_fy"] = production_fy or None
            latest_delivery = delivery_fy[-1]["value"] if delivery_fy else None
            inputs["fcf_per_unit"] = fcf_per_delivery(_latest_fcf(fundamental), latest_delivery)
            inputs["production_growth"] = production_growth_average(production_fy)
        valuation = value_stock(inputs)
        valuation["as_of"] = fundamental.get("as_of")
        valuation["source"] = fundamental.get("source")
        peer = (fundamental or {}).get("peer_ev_ebitda")
        if peer:
            valuation.setdefault("models", {})["ev_ebitda"] = peer
            valuation["peer_comparison"] = peer
        missing = list(valuation.get("missing_fields") or [])
        if ((fundamental or {}).get("fields") or {}).get("debt") is None and "debt" not in missing:
            missing.append("debt")
        valuation["missing_fields"] = missing
        if (valuation.get("combination_rules") or {}).get("customized"):
            valuation["trade_note"] = (
                "This estimate uses the industry or model choice from the Valuation tab. "
                "It is displayed for review and is not reliable enough to trade."
            )
        elif valuation.get("industry", {}).get("primary") != "automobile" and valuation.get("reason"):
            valuation["trade_note"] = (
                "The displayed estimate is the sector model result. It is not a trade input unless reliable_for_trade is true. "
                "Production-unit reconciliation is the automobile workbook path, not a requirement for this sector display."
            )
    store.insert_model_valuation({
        "ticker": ticker,
        "as_of": (fundamental or {}).get("as_of") or price_row.get("as_of"),
        "source": (fundamental or {}).get("source"),
        "method": valuation.get("method"),
        "fair_value": valuation.get("fair_value"),
        "reliable_for_trade": valuation.get("reliable_for_trade"),
        "payload": valuation,
    })
    return {
        "ticker": ticker,
        "available": bool(valuation.get("available") or valuation.get("diagnostic_fair_value") or valuation.get("computed_fair_value")),
        "refetched": False,
        "price": price_row,
        "fundamental_source": fundamental.get("source"),
        "fundamental_source_url": fundamental.get("source_url"),
        "fundamental_as_of": fundamental.get("as_of"),
        "macro": None if not macro else {
            "series": "DGS10",
            "value": macro.get("value"),
            "source": macro.get("source"),
            "as_of": macro.get("as_of"),
        },
        "valuation": valuation,
        "choice": saved or {"ticker": ticker, "families": families or [], "models": models or []},
        "missing_fields": valuation.get("missing_fields") or [],
    }
