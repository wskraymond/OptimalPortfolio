"""Load or refresh the workbook unit path from free sources."""
from datetime import date

from pm.freedata import fetch_sec_fundamentals, load_sec_ticker_map
from pm.growth_valuation import value_stock
from pm.live_inputs import growth_inputs_from_store, price_beta
from pm.marketstore import MarketStore
from pm.prices import get_price_source
from pm.units import fetch_tesla_unit_history, fcf_per_delivery, production_growth_average

HOLDINGS = ["AAPL", "MSFT", "CL", "BRK-B", "SPY", "QQQ", "GLD", "VOO"]


def _latest_fcf(fundamental):
    fields = (fundamental or {}).get("fields") or {}
    ocf = ((fields.get("operating_cash_flow_fy") or {}).get("value") or [])
    capex = ((fields.get("capex_fy") or {}).get("value") or [])
    if not ocf or not capex:
        return None
    capex_by_end = {row.get("end"): row.get("value") for row in capex}
    for row in reversed(ocf):
        cap = capex_by_end.get(row.get("end"))
        if row.get("value") is not None and cap is not None:
            return float(row["value"]) - abs(float(cap))
    return None


def refresh_unit_path(store):
    history = fetch_tesla_unit_history()
    from pm.vm_tools import VirtualManagerTools
    tools = VirtualManagerTools(store)
    store.clear_unit_observations("TSLA")
    for row in history["quarters"]:
        tools.call("write_unit_observation", {
            "ticker": "TSLA",
            "period_end": row["end"],
            "production": row["production"],
            "deliveries": row["deliveries"],
            "source": row["source"],
            "as_of": row["as_of"],
            "filed": row["filed"],
        })
    for row in history["production_fy"]:
        delivery = next((item for item in history["delivery_fy"] if item["end"] == row["end"]), None)
        tools.call("write_unit_observation", {
            "ticker": "TSLA",
            "period_end": row["end"][:4] + "-FY",
            "production": row["value"],
            "deliveries": None if not delivery else delivery["value"],
            "source": row.get("source") or history["source"],
            "as_of": history["as_of"],
            "filed": row.get("filed"),
        })
    mapping = load_sec_ticker_map()
    cik = (mapping.get("TSLA") or {}).get("cik")
    fundamental = fetch_sec_fundamentals("TSLA", cik) if cik else None
    if fundamental:
        store.insert_fundamental(fundamental)
    source = get_price_source("yahoo")
    end = date.today()
    start = date(end.year - 2, end.month, end.day)
    fetched = source.fetch_daily("TSLA", start, end)
    price = fetched["bars"][-1]["close"] if fetched.get("bars") else None
    spy = store.load_prices("SPY")
    tsla_series = [
        {"date": bar["date"].isoformat() if hasattr(bar["date"], "isoformat") else str(bar["date"]), "close": bar["close"]}
        for bar in fetched.get("bars") or []
    ]
    rf = None if not store.latest_macro("DGS10") else store.latest_macro("DGS10")["value"]
    inputs = growth_inputs_from_store("TSLA", price, fundamental, rf, tsla_series, spy)
    inputs["unit_volume_fy"] = history["production_fy"]
    latest_delivery = history["delivery_fy"][-1]["value"] if history["delivery_fy"] else None
    inputs["fcf_per_unit"] = fcf_per_delivery(_latest_fcf(fundamental), latest_delivery)
    inputs["production_growth"] = production_growth_average(history["production_fy"])
    inputs["require_workbook_reconciliation"] = True
    valuation = value_stock(inputs) if price else {"models": {"unit_dcf": {"ok": False, "reason": "TSLA price missing"}}}
    store.insert_model_valuation({
        "ticker": "TSLA",
        "as_of": history["as_of"],
        "source": history["source"],
        "method": valuation.get("method"),
        "fair_value": valuation.get("fair_value"),
        "reliable_for_trade": valuation.get("reliable_for_trade"),
        "payload": valuation,
    })
    return history, valuation, inputs, price


def load_unit_path(refresh=False):
    store = MarketStore()
    try:
        history = None
        valuation = None
        inputs = None
        price = None
        if refresh or not store.load_unit_observations("TSLA"):
            history, valuation, inputs, price = refresh_unit_path(store)
        else:
            valuation = store.latest_model_valuation("TSLA") or {}
            observations = store.load_unit_observations("TSLA")
            quarters = [row for row in observations if not str(row["period_end"]).endswith("-FY")]
            annuals = [row for row in observations if str(row["period_end"]).endswith("-FY")]
            history = {
                "as_of": observations[-1]["as_of"] if observations else None,
                "source": "sec_8k_exhibit_99_1",
                "quarters": quarters,
                "production_fy": [{"end": row["period_end"][:4] + "-12-31", "value": row["production"]} for row in annuals],
                "delivery_fy": [{"end": row["period_end"][:4] + "-12-31", "value": row["deliveries"]} for row in annuals],
            }
            inputs = {
                "fcf_per_unit": ((valuation.get("models") or {}).get("unit_dcf") or {}).get("fcf_per_unit"),
                "production_growth": (valuation.get("realizable_growth") or {}).get("production_growth"),
            }
            price_row = store.latest_close("TSLA")
            price = None if not price_row else price_row.get("close")
        rows = []
        for ticker in HOLDINGS:
            rows.append({
                "ticker": ticker,
                "production": None,
                "deliveries": None,
                "fcf_per_unit": None,
                "unit_fair_value": None,
                "status": "missing production or delivery units and free cash flow per unit",
                "source": "sec_companyfacts_checked",
                "as_of": None,
            })
        unit = ((valuation or {}).get("models") or {}).get("unit_dcf") or {}
        latest_q = (history.get("quarters") or [None])[-1] if history else None
        rows.append({
            "ticker": "TSLA",
            "production": None if not latest_q else latest_q.get("production"),
            "deliveries": None if not latest_q else latest_q.get("deliveries"),
            "period_end": None if not latest_q else latest_q.get("period_end") or latest_q.get("end"),
            "annual_base_units": None if not unit.get("ok") else unit.get("base_units"),
            "annual_base_year": None if not history.get("production_fy") else history["production_fy"][-1]["end"],
            "fcf_per_unit": None if not inputs else inputs.get("fcf_per_unit"),
            "unit_fair_value": None if not unit.get("ok") else round(unit.get("price_per_share"), 4),
            "status": (
                "workbook unit path reproduced; production growth "
                + str(None if not inputs else inputs.get("production_growth"))
                if unit.get("ok") else (unit.get("reason") or "unit path unavailable")
            ),
            "source": None if not latest_q else latest_q.get("source"),
            "as_of": None if not history else history.get("as_of"),
            "price": price,
            "production_growth": None if not inputs else inputs.get("production_growth"),
            "reliable_for_trade": (valuation or {}).get("reliable_for_trade"),
        })
        missing = [row["ticker"] for row in rows if row["ticker"] != "TSLA"]
        summary = (
            "Current holdings have no free production or delivery unit series: "
            + ", ".join(missing)
            + ". Tesla units come from SEC 8-K delivery exhibits. Units were not invented."
        )
        from pm.workbook_check import reconcile_workbook
        workbook = reconcile_workbook()
        live_wacc = ((valuation or {}).get("wacc") or {})
        return {
            "summary": summary,
            "rows": rows,
            "tesla_valuation": valuation,
            "workbook_reconciliation": workbook,
            "live_window": {
                "label": "live sourced window",
                "production_growth": None if not inputs else inputs.get("production_growth"),
                "wacc": live_wacc.get("wacc"),
                "beta": live_wacc.get("beta"),
                "risk_free": live_wacc.get("risk_free"),
                "equity_premium": live_wacc.get("erp"),
            },
        }
    finally:
        store.close()
