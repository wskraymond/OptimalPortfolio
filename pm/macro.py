"""Store the free FRED 10-year yield used as the valuation risk-free rate.

A missing rate is left missing. The fetched observation is stored with its
FRED source and as-of time. No rate is invented.
"""
from pm.freedata import fetch_fred_series


def ensure_dgs10(store, fetcher=None):
    existing = store.latest_macro("DGS10") if hasattr(store, "latest_macro") else None
    if existing and existing.get("value") is not None:
        return existing
    fetcher = fetcher or fetch_fred_series
    series = fetcher("DGS10")
    if not series or series.get("last_value") is None:
        return None
    if hasattr(store, "insert_macro"):
        store.insert_macro(series)
    stored = store.latest_macro("DGS10") if hasattr(store, "latest_macro") else None
    if stored and stored.get("value") is not None:
        return stored
    return {
        "date": series.get("last_date"),
        "value": series.get("last_value"),
        "source": series.get("source") or "fred",
        "as_of": series.get("as_of"),
    }
