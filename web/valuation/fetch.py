"""Fetch public financial data. Missing sources are reported, never invented."""

import html
import logging
import re
import time
from datetime import datetime

import requests

log = logging.getLogger("op_web.valuation")

SEC_HEADERS = {
    "User-Agent": "OptimalPortfolio/1.0 (valuation research; contact: research@optimalportfolio.local)",
    "Accept": "application/json,text/html",
}
TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,11}$")

_cache = {}
_CACHE_TTL = 15 * 60


def normalize_ticker(raw):
    ticker = (raw or "").strip().upper()
    if not TICKER_RE.match(ticker):
        return None
    return ticker


def _cached(key, loader):
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < _CACHE_TTL:
        return hit[1]
    value = loader()
    _cache[key] = (now, value)
    return value


def _num(value):
    try:
        if value is None:
            return None
        number = float(value)
        if number != number:  # NaN
            return None
        return number
    except (TypeError, ValueError):
        return None


def _series_from_frame(frame, names):
    if frame is None or getattr(frame, "empty", True):
        return []
    row = None
    for name in names:
        if name in frame.index:
            row = frame.loc[name]
            break
    if row is None:
        return []
    points = []
    for col in frame.columns:
        value = _num(row[col] if hasattr(row, "__getitem__") else None)
        try:
            year = int(getattr(col, "year", str(col)[:4]))
        except (TypeError, ValueError):
            continue
        if value is None:
            continue
        points.append({"year": year, "value": value, "period": str(col)[:10]})
    points.sort(key=lambda p: p["year"])
    return points


def _latest(points):
    return points[-1]["value"] if points else None


def fetch_yahoo(ticker):
    """Primary market and statement source: Yahoo Finance via yfinance."""
    notes = []
    try:
        import yfinance as yf
    except ImportError:
        return {"ok": False, "error": "yfinance is not installed.", "notes": notes}

    try:
        obj = yf.Ticker(ticker)
        info = obj.info or {}
    except Exception as exc:
        log.warning("yfinance info failed for %s: %s", ticker, exc)
        return {"ok": False, "error": "Yahoo Finance quote could not be fetched.", "notes": notes}

    price = _num(info.get("currentPrice") or info.get("regularMarketPrice") or info.get("previousClose"))
    if price is None:
        try:
            hist = obj.history(period="5d")
            if hist is not None and not hist.empty:
                price = _num(hist["Close"].iloc[-1])
        except Exception:
            price = None

    try:
        cashflow = obj.cashflow
        financials = obj.financials
        balance = obj.balance_sheet
    except Exception as exc:
        log.warning("yfinance statements failed for %s: %s", ticker, exc)
        cashflow = financials = balance = None
        notes.append("Yahoo Finance statements could not be fetched.")

    fcf = _series_from_frame(cashflow, ["Free Cash Flow"])
    ocf = _series_from_frame(cashflow, ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities"])
    capex = _series_from_frame(cashflow, ["Capital Expenditure", "Capital Expenditures"])
    if not fcf and ocf and capex:
        capex_by_year = {p["year"]: p["value"] for p in capex}
        fcf = []
        for p in ocf:
            if p["year"] in capex_by_year:
                # Capex is stored negative, matching the workbook: FCF = OCF + capex.
                fcf.append({"year": p["year"], "value": p["value"] + capex_by_year[p["year"]],
                            "period": p["period"]})

    revenue = _series_from_frame(financials, ["Total Revenue", "Operating Revenue"])
    net_income = _series_from_frame(financials, ["Net Income", "Net Income Common Stockholders"])
    ebitda = _series_from_frame(financials, ["EBITDA", "Normalized EBITDA"])
    ebit = _series_from_frame(financials, ["EBIT", "Operating Income"])
    interest = _series_from_frame(financials, ["Interest Expense"])
    equity = _series_from_frame(balance, ["Stockholders Equity", "Common Stock Equity"])
    cash = _series_from_frame(balance, [
        "Cash Cash Equivalents And Short Term Investments",
        "Cash And Cash Equivalents",
    ])
    debt = _series_from_frame(balance, ["Total Debt"])
    shares_bs = _series_from_frame(balance, ["Ordinary Shares Number", "Share Issued"])

    shares = _num(info.get("sharesOutstanding")) or _latest(shares_bs)
    # trailingAnnualDividendYield is a decimal. dividendYield is quoted in percent
    # (0.82 means 0.82%, not 82%).
    div_yield = _num(info.get("trailingAnnualDividendYield"))
    if div_yield is None:
        pct_yield = _num(info.get("dividendYield"))
        if pct_yield is not None:
            div_yield = pct_yield / 100.0
    div_rate = _num(info.get("dividendRate") or info.get("trailingAnnualDividendRate"))
    if div_yield is None and div_rate and price:
        div_yield = div_rate / price
    if div_yield is not None and div_yield > 0.20:
        # A cash yield above 20% is treated as a data error rather than a forecast input.
        div_yield = (div_rate / price) if div_rate and price else None

    ok = price is not None and (revenue or fcf or net_income)
    if not ok:
        notes.append("Yahoo Finance did not return a usable price and statements.")

    return {
        "ok": ok,
        "source": "Yahoo Finance via yfinance",
        "name": info.get("shortName") or info.get("longName") or ticker,
        "sector": info.get("sector"),
        "industry": info.get("industry"),
        "summary": info.get("longBusinessSummary") or "",
        "price": price,
        "market_cap": _num(info.get("marketCap")),
        "shares": shares,
        "beta": _num(info.get("beta")),
        "trailing_pe": _num(info.get("trailingPE")),
        "forward_pe": _num(info.get("forwardPE")),
        "price_to_book": _num(info.get("priceToBook")),
        "ev_ebitda": _num(info.get("enterpriseToEbitda")),
        "roe": _num(info.get("returnOnEquity")),
        "book_value_per_share": _num(info.get("bookValue")),
        "dividend_yield": div_yield,
        "dividend_rate": div_rate,
        "currency": info.get("currency") or "USD",
        "fcf": fcf,
        "ocf": ocf,
        "capex": capex,
        "revenue": revenue,
        "net_income": net_income,
        "ebitda": ebitda,
        "ebit": ebit,
        "interest": interest,
        "equity": equity,
        "cash": cash,
        "debt": debt,
        "notes": notes,
    }


def fetch_yahooquery_fallback(ticker):
    notes = []
    try:
        from yahooquery import Ticker
    except ImportError:
        return {"ok": False, "error": "yahooquery is not installed.", "notes": notes}
    try:
        t = Ticker(ticker)
        price_mod = t.price or {}
        summary = t.summary_detail or {}
        profile = t.asset_profile or {}
        keystats = t.key_stats or {}
    except Exception as exc:
        log.warning("yahooquery failed for %s: %s", ticker, exc)
        return {"ok": False, "error": "yahooquery could not fetch the ticker.", "notes": notes}

    p = price_mod.get(ticker) if isinstance(price_mod, dict) else None
    s = summary.get(ticker) if isinstance(summary, dict) else None
    a = profile.get(ticker) if isinstance(profile, dict) else None
    k = keystats.get(ticker) if isinstance(keystats, dict) else None
    if not isinstance(p, dict):
        return {"ok": False, "error": "yahooquery returned no quote.", "notes": notes}
    price = _num(p.get("regularMarketPrice"))
    return {
        "ok": price is not None,
        "source": "Yahoo Finance via yahooquery",
        "name": p.get("shortName") or ticker,
        "sector": (a or {}).get("sector") if isinstance(a, dict) else None,
        "industry": (a or {}).get("industry") if isinstance(a, dict) else None,
        "summary": (a or {}).get("longBusinessSummary") or "" if isinstance(a, dict) else "",
        "price": price,
        "market_cap": _num(p.get("marketCap")),
        "shares": _num((k or {}).get("sharesOutstanding")) if isinstance(k, dict) else None,
        "beta": _num((s or {}).get("beta")) if isinstance(s, dict) else None,
        "dividend_yield": _num((s or {}).get("dividendYield")) if isinstance(s, dict) else None,
        "notes": notes,
    }


def fetch_risk_free():
    def loader():
        try:
            import yfinance as yf
            hist = yf.Ticker("^TNX").history(period="10d")
            if hist is not None and not hist.empty:
                # ^TNX is quoted in percent.
                return float(hist["Close"].iloc[-1]) / 100.0
        except Exception as exc:
            log.warning("risk-free fetch failed: %s", exc)
        return None
    return _cached("rf:^TNX", loader)


def _sec_json(url):
    r = requests.get(url, headers=SEC_HEADERS, timeout=40)
    r.raise_for_status()
    return r.json()


def _sec_text(url):
    r = requests.get(url, headers=SEC_HEADERS, timeout=60)
    r.raise_for_status()
    return r.text


def lookup_cik(ticker):
    def loader():
        data = _sec_json("https://www.sec.gov/files/company_tickers.json")
        mapping = {}
        for row in data.values():
            mapping[str(row.get("ticker", "")).upper()] = {
                "cik": str(row.get("cik_str")).zfill(10),
                "title": row.get("title"),
            }
        return mapping
    try:
        mapping = _cached("sec:tickers", loader)
    except Exception as exc:
        log.warning("SEC ticker map failed: %s", exc)
        return None, "SEC company ticker list could not be fetched."
    row = mapping.get(ticker.replace(".", "-")) or mapping.get(ticker)
    if not row:
        return None, f"No SEC CIK was found for {ticker}."
    return row, None


def _annual_usd(facts, keys):
    usgaap = (facts.get("facts") or {}).get("us-gaap") or {}
    for key in keys:
        node = usgaap.get(key)
        if not node:
            continue
        units = (node.get("units") or {}).get("USD") or []
        by_year = {}
        for item in units:
            if item.get("form") not in ("10-K", "10-K/A", "20-F", "40-F"):
                continue
            if item.get("fp") not in (None, "FY"):
                continue
            fy = item.get("fy")
            val = _num(item.get("val"))
            if fy and val is not None:
                by_year[int(fy)] = val
        if by_year:
            return [{"year": y, "value": by_year[y]} for y in sorted(by_year)]
    return []


def fetch_sec_facts(ticker):
    cik_row, err = lookup_cik(ticker)
    if err:
        return {"ok": False, "error": err}
    try:
        facts = _sec_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik_row['cik']}.json")
        submissions = _sec_json(f"https://data.sec.gov/submissions/CIK{cik_row['cik']}.json")
    except Exception as exc:
        log.warning("SEC facts failed for %s: %s", ticker, exc)
        return {"ok": False, "error": "SEC company facts could not be fetched.", "cik": cik_row["cik"]}

    ocf = _annual_usd(facts, ["NetCashProvidedByUsedInOperatingActivities"])
    capex = _annual_usd(facts, ["PaymentsToAcquirePropertyPlantAndEquipment",
                                "PaymentsToAcquireProductiveAssets"])
    revenue = _annual_usd(facts, ["RevenueFromContractWithCustomerExcludingAssessedTax",
                                  "Revenues", "SalesRevenueNet"])
    net_income = _annual_usd(facts, ["NetIncomeLoss"])
    cash = _annual_usd(facts, ["CashAndCashEquivalentsAtCarryingValue",
                               "CashCashEquivalentsAndShortTermInvestments"])
    debt_lt = _annual_usd(facts, ["LongTermDebt", "LongTermDebtNoncurrent"])
    equity = _annual_usd(facts, ["StockholdersEquity"])

    fcf = []
    capex_by_year = {p["year"]: p["value"] for p in capex}
    for p in ocf:
        if p["year"] in capex_by_year:
            # XBRL capex payments are usually positive outflows.
            outflow = abs(capex_by_year[p["year"]])
            fcf.append({"year": p["year"], "value": p["value"] - outflow})

    filings = []
    recent = (submissions.get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    for i, form in enumerate(forms):
        if form in ("10-K", "10-K/A", "20-F", "S-1"):
            filings.append({
                "form": form,
                "date": recent.get("filingDate", [None])[i],
                "accession": recent.get("accessionNumber", [None])[i],
                "document": recent.get("primaryDocument", [None])[i],
            })
        if len(filings) >= 6:
            break

    return {
        "ok": True,
        "source": "SEC EDGAR company facts and submissions",
        "cik": cik_row["cik"],
        "name": cik_row.get("title") or submissions.get("name"),
        "sic": submissions.get("sic"),
        "sic_description": submissions.get("sicDescription"),
        "fcf": fcf,
        "ocf": ocf,
        "capex": capex,
        "revenue": revenue,
        "net_income": net_income,
        "cash": cash,
        "debt_lt": debt_lt,
        "equity": equity,
        "filings": filings,
    }


_UNIT_PATTERNS = [
    re.compile(
        r"produced(?: approximately)?\s+([0-9][0-9,\.]*)\s*(million)?\s+(?:consumer )?vehicles",
        re.I,
    ),
    re.compile(
        r"delivered(?: approximately)?\s+([0-9][0-9,\.]*)\s*(million)?\s+(?:consumer )?vehicles",
        re.I,
    ),
]


def _parse_unit_number(raw, million_flag):
    text = raw.replace(",", "")
    try:
        value = float(text)
    except ValueError:
        return None
    if million_flag:
        value *= 1_000_000
    return value


def parse_vehicle_units(text):
    produced = delivered = None
    if not text:
        return produced, delivered
    m = _UNIT_PATTERNS[0].search(text)
    if m:
        produced = _parse_unit_number(m.group(1), m.group(2))
    m = _UNIT_PATTERNS[1].search(text)
    if m:
        delivered = _parse_unit_number(m.group(1), m.group(2))
    return produced, delivered


def _plain_text(document_html):
    text = html.unescape(re.sub(r"<[^>]+>", " ", document_html or ""))
    return re.sub(r"\s+", " ", text)


def _business_overview(text):
    """Skip the 10-K table of contents and return the Item 1 business discussion."""
    if not text:
        return ""
    low = text.lower()
    markers = [
        "item 1. business overview",
        "item 1. business",
        "item 1. business.",
    ]
    idx = -1
    for marker in markers:
        found = low.rfind(marker)
        if found > idx:
            idx = found
    if idx < 0:
        idx = low.rfind("item 1.")
    if idx < 0:
        return text[:1800]
    excerpt = text[idx:idx + 1800]
    # If the last hit is still a contents line, fall back to a later overview sentence.
    if "item 1a" in excerpt.lower()[:240] and "overview" not in excerpt.lower()[:240]:
        ov = low.find("overview we ")
        if ov < 0:
            ov = low.find("overview")
        if ov >= 0:
            excerpt = text[ov:ov + 1800]
    return excerpt


def fetch_filing_narrative(ticker, sec):
    """Read the latest annual report for direction and, for autos, unit volumes."""
    if not sec or not sec.get("ok"):
        return {"ok": False, "error": sec.get("error") if sec else "SEC data unavailable."}
    filings = [f for f in sec.get("filings") or [] if f.get("form") in ("10-K", "20-F", "S-1")]
    if not filings:
        return {"ok": False, "error": "No annual report or IPO filing was listed on EDGAR."}

    cik_nolead = str(int(sec["cik"]))
    units_history = []
    narrative = None
    errors = []
    for filing in filings[:4]:
        acc = (filing.get("accession") or "").replace("-", "")
        doc = filing.get("document")
        if not acc or not doc:
            continue
        url = f"https://www.sec.gov/Archives/edgar/data/{cik_nolead}/{acc}/{doc}"
        try:
            raw = _sec_text(url)
        except Exception as exc:
            log.warning("SEC filing fetch failed %s: %s", url, exc)
            errors.append(f"{filing.get('form')} {filing.get('date')} could not be fetched.")
            continue
        text = _plain_text(raw)
        produced, delivered = parse_vehicle_units(text)
        year = None
        if filing.get("date"):
            try:
                year = int(filing["date"][:4]) - (1 if filing["date"][5:7] <= "03" else 0)
            except ValueError:
                year = None
        # Prefer the fiscal year stated in the filing when present.
        m = re.search(r"fiscal year ended\s+[A-Za-z]+\s+\d{1,2},\s+(\d{4})", text, re.I)
        if m:
            year = int(m.group(1))
        if produced or delivered:
            units_history.append({
                "year": year,
                "produced": produced,
                "delivered": delivered,
                "form": filing.get("form"),
                "filing_date": filing.get("date"),
                "url": url,
            })
        if narrative is None:
            overview = _business_overview(text)
            narrative = {
                "form": filing.get("form"),
                "date": filing.get("date"),
                "url": url,
                "overview": overview,
            }

    units_history.sort(key=lambda r: r.get("year") or 0)
    if narrative is None:
        return {
            "ok": False,
            "error": "Annual report text could not be fetched from EDGAR.",
            "errors": errors,
            "units_history": units_history,
        }
    return {
        "ok": True,
        "source": "SEC EDGAR annual report text",
        "narrative": narrative,
        "units_history": units_history,
        "errors": errors,
    }


def fetch_peer_multiples(tickers):
    peers = []
    for ticker in tickers:
        try:
            data = fetch_yahoo(ticker)
        except Exception:
            continue
        if not data.get("ok"):
            continue
        peers.append({
            "ticker": ticker,
            "ev_ebitda": data.get("ev_ebitda"),
            "trailing_pe": data.get("trailing_pe"),
            "price_to_book": data.get("price_to_book"),
        })
    return peers


def median(values):
    vals = sorted(v for v in values if v is not None and v > 0)
    if not vals:
        return None
    mid = len(vals) // 2
    if len(vals) % 2:
        return vals[mid]
    return 0.5 * (vals[mid - 1] + vals[mid])
