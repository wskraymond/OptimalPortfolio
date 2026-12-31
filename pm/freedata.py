"""Free web sources for fundamentals, filings, news, and rates.

Missing fields stay missing. This module does not invent substitute numbers.
"""
import json
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from xml.etree import ElementTree

USER_AGENT = "OptimalPortfolio research bot (educational; contact: portfolio-research)"
SEC_HEADERS = {"User-Agent": USER_AGENT, "Accept": "application/json"}
GENERIC_HEADERS = {"User-Agent": USER_AGENT}


def _get(url, headers=None, timeout=30):
    req = urllib.request.Request(url, headers=headers or GENERIC_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def load_sec_ticker_map():
    raw = _get("https://www.sec.gov/files/company_tickers.json", SEC_HEADERS)
    data = json.loads(raw.decode("utf-8"))
    mapping = {}
    for row in data.values():
        mapping[str(row["ticker"]).upper()] = {
            "cik": int(row["cik_str"]),
            "title": row.get("title"),
        }
    return mapping


def _latest_fact(units_map, prefer_forms=("10-K", "10-Q", "20-F", "40-F"), prefer_fp=None):
    best = None
    for unit, rows in (units_map or {}).items():
        for row in rows or []:
            form = row.get("form")
            if prefer_forms and form not in prefer_forms:
                continue
            if prefer_fp and row.get("fp") not in prefer_fp:
                continue
            if row.get("val") is None or not row.get("end"):
                continue
            candidate = {
                "value": row["val"],
                "unit": unit,
                "end": row.get("end"),
                "fy": row.get("fy"),
                "fp": row.get("fp"),
                "form": form,
                "filed": row.get("filed"),
            }
            if best is None or (candidate["end"], candidate.get("filed") or "") > (best["end"], best.get("filed") or ""):
                best = candidate
    return best


def _fy_series(units_map, prefer_forms=("10-K", "20-F", "10-K/A")):
    by_end = {}
    for unit, rows in (units_map or {}).items():
        for row in rows or []:
            if prefer_forms and row.get("form") not in prefer_forms:
                continue
            if row.get("fp") != "FY" or row.get("val") is None or not row.get("end"):
                continue
            start = row.get("start")
            if start:
                try:
                    span = (datetime.fromisoformat(row["end"]) - datetime.fromisoformat(start)).days
                except ValueError:
                    span = 0
                if span < 300:
                    continue
            else:
                continue
            current = by_end.get(row["end"])
            candidate = {
                "value": row["val"],
                "unit": unit,
                "start": start,
                "end": row.get("end"),
                "fy": row.get("fy"),
                "fp": row.get("fp"),
                "form": row.get("form"),
                "filed": row.get("filed"),
            }
            if current is None or (candidate.get("filed") or "") >= (current.get("filed") or ""):
                by_end[row["end"]] = candidate
    return [by_end[end] for end in sorted(by_end)]


def _fy_instant_series(units_map, prefer_forms=("10-K", "20-F", "10-K/A")):
    by_end = {}
    for unit, rows in (units_map or {}).items():
        for row in rows or []:
            if prefer_forms and row.get("form") not in prefer_forms:
                continue
            if row.get("fp") not in (None, "FY") or row.get("val") is None or not row.get("end"):
                continue
            current = by_end.get(row["end"])
            candidate = {
                "value": row["val"],
                "unit": unit,
                "end": row.get("end"),
                "fy": row.get("fy"),
                "fp": row.get("fp"),
                "form": row.get("form"),
                "filed": row.get("filed"),
            }
            if current is None or (candidate.get("filed") or "") >= (current.get("filed") or ""):
                by_end[row["end"]] = candidate
    return [by_end[end] for end in sorted(by_end)]


def _first_instant_series(usgaap, names):
    best_name, best_series = None, []
    for name in names:
        series = _fy_instant_series((usgaap.get(name) or {}).get("units") or {})
        if not series:
            continue
        if not best_series or series[-1]["end"] > best_series[-1]["end"]:
            best_name, best_series = name, series
    return best_name, best_series


def fetch_sec_profile(cik):
    cik_str = f"{int(cik):010d}"
    raw = _get(f"https://data.sec.gov/submissions/CIK{cik_str}.json", SEC_HEADERS)
    data = json.loads(raw.decode("utf-8"))
    return {
        "cik": int(cik),
        "sic": data.get("sic"),
        "sic_description": data.get("sicDescription"),
        "entity": data.get("name"),
        "source": "sec_submissions",
        "source_url": f"https://data.sec.gov/submissions/CIK{cik_str}.json",
        "as_of": utc_now(),
    }


def _first_fy_series(usgaap, names):
    best_name, best_series = None, []
    for name in names:
        series = _fy_series((usgaap.get(name) or {}).get("units") or {})
        if not series:
            continue
        if not best_series or series[-1]["end"] > best_series[-1]["end"]:
            best_name, best_series = name, series
    return best_name, best_series


def fetch_sec_fundamentals(ticker, cik):
    cik_str = f"{int(cik):010d}"
    raw = _get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik_str}.json", SEC_HEADERS)
    data = json.loads(raw.decode("utf-8"))
    usgaap = (data.get("facts") or {}).get("us-gaap") or {}
    dei = (data.get("facts") or {}).get("dei") or {}

    def gaap(name):
        item = usgaap.get(name) or {}
        return _latest_fact(item.get("units") or {})

    def latest_of(names, prefer_fp=None):
        best = None
        best_name = None
        for name in names:
            item = usgaap.get(name) or {}
            fact = _latest_fact(item.get("units") or {}, prefer_fp=prefer_fp)
            if not fact:
                continue
            if best is None or (fact.get("end") or "", fact.get("filed") or "") > (best.get("end") or "", best.get("filed") or ""):
                best = dict(fact)
                best_name = name
        if best is not None:
            best["concept"] = best_name
        return best

    def dei_fact(name):
        item = dei.get(name) or {}
        return _latest_fact(item.get("units") or {}, prefer_forms=())

    fields = {
        "eps_diluted": _latest_fact((usgaap.get("EarningsPerShareDiluted") or {}).get("units") or {}, prefer_fp=("FY",))
        or gaap("EarningsPerShareDiluted"),
        "eps_diluted_latest_any_period": gaap("EarningsPerShareDiluted"),
        "net_income": gaap("NetIncomeLoss"),
        "equity": gaap("StockholdersEquity"),
        "assets": gaap("Assets"),
        "operating_cash_flow": gaap("NetCashProvidedByUsedInOperatingActivities"),
        "revenue": gaap("Revenues") or gaap("RevenueFromContractWithCustomerExcludingAssessedTax"),
        "shares_outstanding": dei_fact("EntityCommonStockSharesOutstanding"),
        "cash": latest_of([
            "CashAndCashEquivalentsAtCarryingValue",
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
        ]),
        "marketable_securities": latest_of([
            "MarketableSecuritiesCurrent",
            "ShortTermInvestments",
            "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
        ]),
        "debt": latest_of([
            "LongTermDebt",
            "LongTermDebtNoncurrent",
            "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
        ]),
        "capex": latest_of([
            "PaymentsToAcquirePropertyPlantAndEquipment",
            "PaymentsToAcquireProductiveAssets",
        ], prefer_fp=("FY",)),
    }
    revenue_name, revenue_fy = _first_fy_series(
        usgaap,
        ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"],
    )
    ocf_name, ocf_fy = _first_fy_series(usgaap, ["NetCashProvidedByUsedInOperatingActivities"])
    capex_name, capex_fy = _first_fy_series(
        usgaap,
        ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
    )
    fields["revenue_fy"] = {"value": revenue_fy, "concept": revenue_name}
    fields["operating_cash_flow_fy"] = {"value": ocf_fy, "concept": ocf_name}
    fields["capex_fy"] = {"value": capex_fy, "concept": capex_name}
    ni_name, ni_fy = _first_fy_series(usgaap, ["NetIncomeLoss"])
    eps_name, eps_fy = _first_fy_series(usgaap, ["EarningsPerShareDiluted"])
    op_name, op_fy = _first_fy_series(usgaap, ["OperatingIncomeLoss"])
    equity_name, equity_fy = _first_instant_series(usgaap, ["StockholdersEquity"])
    assets_name, assets_fy = _first_instant_series(usgaap, ["Assets"])
    cash_name, cash_fy = _first_instant_series(
        usgaap,
        ["CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"],
    )
    debt_name, debt_fy = _first_instant_series(
        usgaap,
        ["LongTermDebt", "LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities"],
    )
    fields["net_income_fy"] = {"value": ni_fy, "concept": ni_name}
    fields["eps_diluted_fy"] = {"value": eps_fy, "concept": eps_name}
    fields["operating_income_fy"] = {"value": op_fy, "concept": op_name}
    fields["equity_fy"] = {"value": equity_fy, "concept": equity_name}
    fields["assets_fy"] = {"value": assets_fy, "concept": assets_name}
    fields["cash_fy"] = {"value": cash_fy, "concept": cash_name}
    fields["debt_fy"] = {"value": debt_fy, "concept": debt_name}
    optional = {
        "marketable_securities", "revenue_fy", "operating_cash_flow_fy", "capex_fy",
        "eps_diluted_latest_any_period", "net_income_fy", "eps_diluted_fy", "operating_income_fy",
        "equity_fy", "assets_fy", "cash_fy", "debt_fy",
    }
    missing = [name for name, value in fields.items() if value is None and name not in optional]
    debt_concepts = [
        "LongTermDebt",
        "LongTermDebtNoncurrent",
        "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
    ]
    fields["debt_search"] = {
        "value": None if fields.get("debt") is None else fields["debt"].get("value"),
        "suitable": fields.get("debt") is not None,
        "concepts_checked": debt_concepts,
        "residual_income_uses_debt": False,
        "reason": (
            None if fields.get("debt") is not None else
            "No annual USD debt figure matching the code debt concepts was present. Residual income uses equity, net income, shares, and cost of equity, and does not use debt."
        ),
        "source": "sec_companyfacts",
    }
    return {
        "ticker": ticker,
        "cik": int(cik),
        "entity": data.get("entityName"),
        "source": "sec_companyfacts",
        "as_of": utc_now(),
        "fields": fields,
        "missing_fields": missing,
    }


def fetch_sec_events(ticker, cik, limit=12):
    cik_str = f"{int(cik):010d}"
    raw = _get(f"https://data.sec.gov/submissions/CIK{cik_str}.json", SEC_HEADERS)
    data = json.loads(raw.decode("utf-8"))
    recent = (data.get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    dates = recent.get("filingDate") or []
    accessions = recent.get("accessionNumber") or []
    primaries = recent.get("primaryDocument") or []
    wanted = {"8-K", "10-Q", "10-K", "6-K", "20-F"}
    events = []
    as_of = utc_now()
    for i, form in enumerate(forms):
        if form not in wanted:
            continue
        filed = dates[i] if i < len(dates) else None
        accession = accessions[i] if i < len(accessions) else None
        primary = primaries[i] if i < len(primaries) else None
        events.append({
            "id": f"sec-{ticker}-{accession or i}",
            "ticker": ticker,
            "date": filed,
            "form": form,
            "severity": "high" if form == "8-K" else "medium",
            "thesis_changed": form == "8-K",
            "thesis_broken": False,
            "text": f"SEC filing {form} filed {filed} accession {accession} document {primary}.",
            "source": "sec_submissions",
            "as_of": as_of,
            "url": (
                f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
                f"{(accession or '').replace('-', '')}/{primary}"
                if accession and primary else None
            ),
        })
        if len(events) >= limit:
            break
    return events


def fetch_yahoo_news(ticker, limit=8):
    q = urllib.parse.quote(ticker)
    url = f"https://query1.finance.yahoo.com/v1/finance/search?q={q}&newsCount={limit}&quotesCount=0"
    raw = _get(url, GENERIC_HEADERS)
    data = json.loads(raw.decode("utf-8"))
    as_of = utc_now()
    items = []
    for row in data.get("news") or []:
        title = row.get("title")
        if not title:
            continue
        published = row.get("providerPublishTime")
        date = None
        if published:
            date = datetime.fromtimestamp(int(published), tz=timezone.utc).date().isoformat()
        items.append({
            "id": f"yahoo-news-{ticker}-{row.get('uuid') or title[:40]}",
            "ticker": ticker,
            "date": date,
            "title": title,
            "publisher": row.get("publisher"),
            "url": row.get("link"),
            "text": title,
            "source": "yahoo_news_search",
            "as_of": as_of,
            "thesis_changed": False,
            "thesis_broken": False,
            "severity": "low",
        })
    return items


def fetch_fred_series(series_id="DGS10"):
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={urllib.parse.quote(series_id)}"
    raw = _get(url, GENERIC_HEADERS).decode("utf-8")
    rows = []
    for line in raw.splitlines()[1:]:
        if "," not in line:
            continue
        date, value = line.split(",", 1)
        value = value.strip()
        if not value or value == ".":
            continue
        rows.append({"date": date, "value": float(value)})
    if not rows:
        raise RuntimeError(f"FRED series {series_id} returned no observations")
    last = rows[-1]
    return {
        "series_id": series_id,
        "source": "fred",
        "as_of": utc_now(),
        "last_date": last["date"],
        "last_value": last["value"],
        "observations": len(rows),
    }


def fetch_yahoo_ev_ebitda(ticker):
    as_of = utc_now()
    try:
        import yfinance as yf
        info = yf.Ticker(ticker).info or {}
    except Exception as exc:
        return {"ticker": ticker, "ok": False, "source": "yfinance", "as_of": as_of, "reason": str(exc)}
    multiple = info.get("enterpriseToEbitda")
    ebitda = info.get("ebitda")
    if multiple is None or ebitda is None or float(ebitda) <= 0 or float(multiple) <= 0:
        return {
            "ticker": ticker,
            "ok": False,
            "source": "yfinance.enterpriseToEbitda",
            "as_of": as_of,
            "reason": "Yahoo enterpriseToEbitda or EBITDA is missing.",
        }
    return {
        "ticker": ticker,
        "ok": True,
        "enterprise_to_ebitda": float(multiple),
        "ebitda": float(ebitda),
        "enterprise_value": info.get("enterpriseValue"),
        "source": "yfinance.enterpriseToEbitda",
        "as_of": as_of,
    }


def fetch_peer_ev_ebitda(ticker, peers, shares, debt, cash):
    own = fetch_yahoo_ev_ebitda(ticker)
    peer_rows = []
    for peer in peers:
        if peer == ticker:
            continue
        row = fetch_yahoo_ev_ebitda(peer)
        if row.get("ok"):
            peer_rows.append(row)
    if not own.get("ok") or not peer_rows or not shares:
        return {
            "ok": False,
            "reason": "Peer EV/EBITDA could not be fetched from Yahoo.",
            "source": "yfinance.enterpriseToEbitda",
            "as_of": own.get("as_of"),
            "peers": peer_rows,
        }
    multiples = sorted(row["enterprise_to_ebitda"] for row in peer_rows)
    mid = multiples[len(multiples) // 2]
    enterprise = mid * own["ebitda"]
    equity = enterprise - (debt or 0.0) + (cash or 0.0)
    price = equity / float(shares)
    if price <= 0:
        return {"ok": False, "reason": "Peer EV/EBITDA implied a non-positive equity value.", "source": "yfinance.enterpriseToEbitda", "as_of": own.get("as_of")}
    return {
        "ok": True,
        "price_per_share": price,
        "peer_median_multiple": mid,
        "company_ebitda": own["ebitda"],
        "peers": [{"ticker": row["ticker"], "enterprise_to_ebitda": row["enterprise_to_ebitda"]} for row in peer_rows],
        "source": "yfinance.enterpriseToEbitda",
        "as_of": own.get("as_of"),
    }


def fetch_yahoo_shares(ticker):
    """Free share count when SEC Class A counts are not the traded share class."""
    as_of = utc_now()
    try:
        import yfinance as yf
        info = yf.Ticker(ticker).info or {}
    except Exception as exc:
        return {"ticker": ticker, "shares": None, "source": "yfinance", "as_of": as_of, "error": str(exc)}
    shares = info.get("sharesOutstanding") or info.get("impliedSharesOutstanding")
    return {
        "ticker": ticker,
        "shares": None if shares is None else float(shares),
        "source": "yfinance.sharesOutstanding",
        "as_of": as_of,
    }


def fetch_yahoo_nav(ticker):
    """Free ETF NAV from yfinance. Missing NAV stays missing."""
    as_of = utc_now()
    try:
        import yfinance as yf
        info = yf.Ticker(ticker).info or {}
    except Exception as exc:
        return {
            "ticker": ticker,
            "source": "yfinance",
            "as_of": as_of,
            "nav": None,
            "missing_fields": ["navPrice"],
            "error": str(exc),
        }
    nav = info.get("navPrice")
    return {
        "ticker": ticker,
        "source": "yfinance",
        "as_of": as_of,
        "nav": None if nav is None else float(nav),
        "price": info.get("regularMarketPrice") or info.get("previousClose"),
        "missing_fields": [] if nav is not None else ["navPrice"],
        "tried": ["yfinance.info.navPrice", "yahoo_chart_meta_has_no_nav"],
    }


def fetch_yahoo_trailing_eps(ticker):
    as_of = utc_now()
    try:
        import yfinance as yf
        info = yf.Ticker(ticker).info or {}
    except Exception as exc:
        return {
            "ticker": ticker,
            "source": "yfinance",
            "as_of": as_of,
            "eps_diluted": None,
            "missing_fields": ["trailingEps"],
            "error": str(exc),
        }
    eps = info.get("trailingEps")
    if eps is None:
        eps = info.get("epsTrailingTwelveMonths")
    return {
        "ticker": ticker,
        "source": "yfinance",
        "as_of": as_of,
        "eps_diluted": None if eps is None else float(eps),
        "label": "trailingEps",
        "missing_fields": [] if eps is not None else ["trailingEps"],
        "tried": ["sec_EarningsPerShareDiluted", "yfinance.trailingEps"],
    }


def fetch_yahoo_financials_fallback(ticker):
    """Optional Yahoo financials via yfinance. Returns missing fields rather than guesses."""
    try:
        import yfinance as yf
    except ImportError:
        return {"ticker": ticker, "source": "yfinance", "as_of": utc_now(), "fields": {}, "missing_fields": ["yfinance_unavailable"]}
    t = yf.Ticker(ticker)
    fields = {}
    missing = []
    try:
        info = t.fast_info
        last = getattr(info, "last_price", None)
        if last is not None:
            fields["last_price"] = {"value": float(last), "source": "yfinance_fast_info"}
        else:
            missing.append("last_price")
    except Exception:
        missing.append("last_price")
    try:
        financials = t.financials
        if financials is not None and not financials.empty and "Diluted EPS" in financials.index:
            series = financials.loc["Diluted EPS"].dropna()
            if not series.empty:
                fields["eps_diluted"] = {"value": float(series.iloc[0]), "end": str(series.index[0].date()), "source": "yfinance"}
            else:
                missing.append("eps_diluted")
        else:
            missing.append("eps_diluted")
    except Exception:
        missing.append("eps_diluted")
    return {
        "ticker": ticker,
        "source": "yfinance",
        "as_of": utc_now(),
        "fields": fields,
        "missing_fields": missing,
    }
