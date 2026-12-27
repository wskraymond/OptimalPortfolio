"""Intraday prices and risk, kept separate from daily closes.

Yahoo chart 5-minute bars are free and need no login. Daily closes are not
expanded into fake intraday bars.
"""
import json
import math
import urllib.parse
import urllib.request
from datetime import datetime, timezone

USER_AGENT = "OptimalPortfolio/1.0 (educational portfolio research)"


def fetch_yahoo_intraday(ticker, interval="5m", range_="5d"):
    symbol = urllib.parse.quote(ticker)
    url = (
        "https://query1.finance.yahoo.com/v8/finance/chart/"
        f"{symbol}?interval={interval}&range={range_}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    result = ((payload.get("chart") or {}).get("result") or [None])[0]
    if not result:
        return {"ticker": ticker, "bars": [], "source": f"yahoo_chart_{interval}", "as_of": datetime.now(timezone.utc).isoformat()}
    timestamps = result.get("timestamp") or []
    quote = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    closes = quote.get("close") or []
    as_of = datetime.now(timezone.utc).isoformat()
    bars = []
    for i, ts in enumerate(timestamps):
        close = closes[i] if i < len(closes) else None
        if close is None:
            continue
        bars.append({
            "ticker": ticker,
            "ts": datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(),
            "close": float(close),
            "source": f"yahoo_chart_{interval}",
            "as_of": as_of,
        })
    return {"ticker": ticker, "bars": bars, "source": f"yahoo_chart_{interval}", "as_of": as_of}


def intraday_risk_from_bars(ticker, bars):
    if not bars or any("ts" not in bar or "date" in bar for bar in bars):
        return {
            "ticker": ticker,
            "available": False,
            "reason": "Intraday risk needs timestamped intraday bars. Daily closes are not used.",
        }
    closes = [float(bar["close"]) for bar in bars if bar.get("close")]
    if len(closes) < 3:
        return {"ticker": ticker, "available": False, "reason": "Not enough intraday bars.", "bar_count": len(closes)}
    rets = []
    for i in range(1, len(closes)):
        if closes[i - 1] > 0:
            rets.append(closes[i] / closes[i - 1] - 1.0)
    if len(rets) < 2:
        return {"ticker": ticker, "available": False, "reason": "Not enough intraday returns."}
    mean = sum(rets) / len(rets)
    var = sum((x - mean) ** 2 for x in rets) / (len(rets) - 1)
    vol = math.sqrt(var) if var > 0 else 0.0
    source = bars[-1].get("source")
    return {
        "ticker": ticker,
        "available": True,
        "bar_count": len(closes),
        "last_close": closes[-1],
        "last_ts": bars[-1].get("ts"),
        "realized_vol_pct": round(vol * 100.0, 4),
        "session_move_pct": round((closes[-1] / closes[0] - 1.0) * 100.0, 4),
        "source": source,
        "as_of": bars[-1].get("as_of"),
        "note": "Realized volatility of free 5-minute returns. Separate from daily risk.",
    }
