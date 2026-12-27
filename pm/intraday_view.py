"""Dashboard intraday risk from free 5-minute bars."""
from pm.intraday import fetch_yahoo_intraday, intraday_risk_from_bars
from pm.marketstore import MarketStore

HOLDINGS = ["AAPL", "MSFT", "CL", "BRK-B", "SPY", "QQQ", "GLD", "VOO"]


def load_intraday_risk(refresh=False):
    store = MarketStore()
    rows = []
    try:
        for ticker in HOLDINGS:
            if refresh:
                from pm.vm_tools import VirtualManagerTools
                tools = VirtualManagerTools(store)
                fetched = fetch_yahoo_intraday(ticker)
                for bar in fetched["bars"]:
                    tools.call("write_intraday_bar", bar)
            bars = store.load_intraday_bars(ticker)
            # Keep the latest session window rather than mixing older stored sessions forever.
            if bars:
                last_day = bars[-1]["ts"][:10]
                bars = [bar for bar in bars if bar["ts"][:10] == last_day]
            risk = intraday_risk_from_bars(ticker, bars)
            rows.append(risk)
        return {
            "rows": rows,
            "source": "yahoo_chart_5m",
            "note": "Intraday risk is separate from daily risk and does not use daily closes.",
        }
    finally:
        store.close()
