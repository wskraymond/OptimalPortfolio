"""Historical price sources.

Free Yahoo chart data is used now. Interactive Brokers is reserved for a later
historical-price feed that Raymond will supply himself. This module never logs
in to IB and never asks for IB credentials.
"""
import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timezone


USER_AGENT = "OptimalPortfolio/1.0 (educational portfolio research)"


class PriceSourceError(Exception):
    def __init__(self, code, message, source):
        super().__init__(message)
        self.code = code
        self.message = message
        self.source = source


class HistoricalPriceSource:
    name = "base"

    def fetch_daily(self, ticker, start, end):
        raise NotImplementedError


class YahooChartPriceSource(HistoricalPriceSource):
    name = "yahoo_chart"

    def fetch_daily(self, ticker, start, end):
        period1 = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp())
        period2 = int(datetime(end.year, end.month, end.day, 23, 59, tzinfo=timezone.utc).timestamp())
        symbol = urllib.parse.quote(ticker)
        url = (
            "https://query1.finance.yahoo.com/v8/finance/chart/"
            f"{symbol}?period1={period1}&period2={period2}&interval=1d&events=div%7Csplit"
        )
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            raise PriceSourceError("price_fetch_failed", str(exc), self.name)
        result = ((payload.get("chart") or {}).get("result") or [None])[0]
        if not result:
            raise PriceSourceError("price_fetch_failed", f"No Yahoo chart result for {ticker}", self.name)
        timestamps = result.get("timestamp") or []
        quote = ((result.get("indicators") or {}).get("quote") or [{}])[0]
        closes = quote.get("close") or []
        highs = quote.get("high") or []
        lows = quote.get("low") or []
        bars = []
        as_of = datetime.now(timezone.utc).isoformat()
        for i, ts in enumerate(timestamps):
            close = closes[i] if i < len(closes) else None
            if close is None:
                continue
            day = datetime.fromtimestamp(ts, tz=timezone.utc).date()
            bars.append({
                "ticker": ticker,
                "date": day,
                "close": float(close),
                "high": float(highs[i]) if i < len(highs) and highs[i] is not None else float(close),
                "low": float(lows[i]) if i < len(lows) and lows[i] is not None else float(close),
                "source": self.name,
                "as_of": as_of,
            })
        dividends = []
        events = ((result.get("events") or {}).get("dividends") or {})
        for item in events.values():
            if not item or item.get("amount") is None or item.get("date") is None:
                continue
            dividends.append({
                "ticker": ticker,
                "date": datetime.fromtimestamp(item["date"], tz=timezone.utc).date(),
                "amount": float(item["amount"]),
                "source": self.name,
                "as_of": as_of,
            })
        if not bars:
            raise PriceSourceError("price_fetch_failed", f"Yahoo returned no daily bars for {ticker}", self.name)
        return {"bars": bars, "dividends": dividends, "source": self.name, "as_of": as_of}


class IbHistoricalPriceSource(HistoricalPriceSource):
    """Placeholder for a later IB historical-price feed.

    IB will only provide historical stock prices. This source does not log in,
    does not read credentials, and does not fetch live account data.
    """
    name = "ib_historical"

    def fetch_daily(self, ticker, start, end):
        raise PriceSourceError(
            "ib_not_enabled",
            "Interactive Brokers historical prices are not enabled in this slice. "
            "No IB login is attempted. Use the free Yahoo chart source until Raymond supplies IB history.",
            self.name,
        )


def get_price_source(name=None):
    chosen = (name or os.environ.get("OP_PRICE_SOURCE") or "yahoo").strip().lower()
    if chosen in ("yahoo", "yahoo_chart", "free"):
        return YahooChartPriceSource()
    if chosen in ("ib", "ib_historical"):
        return IbHistoricalPriceSource()
    raise PriceSourceError("unknown_price_source", f"Unknown price source '{chosen}'", chosen)
