"""Free production and delivery units.

Tesla publishes quarterly production and deliveries in SEC 8-K exhibit 99.1.
Current holdings do not have a free standardized unit series. Missing units stay
missing. This module does not invent unit counts.
"""
import json
import re
import time
from datetime import datetime, timezone
from html import unescape

from pm.freedata import SEC_HEADERS, _get, utc_now

TESLA_CIK = "0001318605"


def parse_tesla_delivery_release(text):
    plain = unescape(re.sub(r"<[^>]+>", " ", text or ""))
    plain = re.sub(r"\s+", " ", plain)
    if "Production" not in plain or "Deliveries" not in plain:
        return None
    quarter = re.search(r"(Q[1-4]\s+20\d\d)", plain)
    total = re.search(r"Total\s+([0-9]{1,3}(?:,[0-9]{3})+)\s+([0-9]{1,3}(?:,[0-9]{3})+)", plain)
    if not quarter or not total:
        return None
    production = int(total.group(1).replace(",", ""))
    deliveries = int(total.group(2).replace(",", ""))
    if production < 10000 or deliveries < 10000:
        return None
    return {
        "quarter": quarter.group(1),
        "production": production,
        "deliveries": deliveries,
    }


def parse_tesla_annual_totals(text):
    plain = unescape(re.sub(r"<[^>]+>", " ", text or ""))
    plain = re.sub(r"\s+", " ", plain)
    headers = [
        match for match in re.finditer(r"(20\d\d) Production Deliveries", plain)
        if not re.search(r"Q[1-4]\s+$", plain[max(0, match.start() - 4):match.start()])
    ]
    if not headers:
        return None
    header = headers[-1]
    tail = plain[header.end():]
    total = re.search(r"Total\s+([0-9]{1,3}(?:,[0-9]{3})+)\s+([0-9]{1,3}(?:,[0-9]{3})+)", tail)
    if not total:
        return None
    production = int(total.group(1).replace(",", ""))
    deliveries = int(total.group(2).replace(",", ""))
    quarter = parse_tesla_delivery_release(plain)
    if production < 200000 or deliveries < 200000:
        return None
    if quarter and production <= quarter["production"]:
        return None
    return {"year": int(header.group(1)), "production": production, "deliveries": deliveries}


def _quarter_end(quarter):
    label, year = quarter.split()
    month_day = {"Q1": "03-31", "Q2": "06-30", "Q3": "09-30", "Q4": "12-31"}[label]
    return f"{year}-{month_day}"


def fetch_tesla_unit_history(max_filings=220):
    as_of = utc_now()
    submissions = json.loads(_get(f"https://data.sec.gov/submissions/CIK{TESLA_CIK}.json", SEC_HEADERS).decode("utf-8"))
    recent = submissions.get("filings", {}).get("recent", {})
    quarters = {}
    annuals = {}
    checked = 0
    for i, form in enumerate(recent.get("form") or []):
        if form != "8-K":
            continue
        filed = recent["filingDate"][i]
        if filed < "2018-01-01" or checked >= max_filings:
            break
        checked += 1
        accession = recent["accessionNumber"][i].replace("-", "")
        index = None
        for _attempt in range(3):
            try:
                index = json.loads(_get(
                    f"https://www.sec.gov/Archives/edgar/data/1318605/{accession}/index.json",
                    SEC_HEADERS,
                ).decode("utf-8"))
                break
            except Exception:
                time.sleep(0.4)
        if not index:
            continue
        names = []
        for item in index.get("directory", {}).get("item", []):
            name = str(item.get("name", ""))
            low = name.lower()
            if not low.endswith((".htm", ".html")):
                continue
            if "exhibit" in low or low.startswith("ex") or "-ex" in low or "_ex" in low:
                names.append(name)
        for name in names:
            url = f"https://www.sec.gov/Archives/edgar/data/1318605/{accession}/{name}"
            try:
                text = _get(url, SEC_HEADERS).decode("utf-8", "replace")
            except Exception:
                continue
            annual = parse_tesla_annual_totals(text)
            if annual:
                annuals[annual["year"]] = {
                    "end": f"{annual['year']}-12-31",
                    "production": annual["production"],
                    "deliveries": annual["deliveries"],
                    "filed": filed,
                    "source": url,
                    "as_of": as_of,
                }
            parsed = parse_tesla_delivery_release(text)
            if not parsed:
                continue
            end = _quarter_end(parsed["quarter"])
            quarters[end] = {
                "end": end,
                "quarter": parsed["quarter"],
                "production": parsed["production"],
                "deliveries": parsed["deliveries"],
                "filed": filed,
                "source": url,
                "as_of": as_of,
            }
            break
        time.sleep(0.12)
    rows = [quarters[end] for end in sorted(quarters)]
    return {
        "ticker": "TSLA",
        "source": "sec_8k_exhibit_99_1",
        "as_of": as_of,
        "quarters": rows,
        "production_fy": _prefer_annual(annuals, rows, "production"),
        "delivery_fy": _prefer_annual(annuals, rows, "deliveries"),
        "annual_source": "sec_8k_q4_annual_total",
    }


def _prefer_annual(annuals, rows, field):
    summed = {row["end"][:4]: row for row in _annual_sum(rows, field)}
    out = []
    years = sorted(set(summed) | {str(year) for year in annuals})
    for year in years:
        annual = annuals.get(int(year))
        if annual:
            out.append({
                "end": annual["end"],
                "value": annual[field],
                "filed": annual["filed"],
                "source": annual["source"],
            })
        elif year in summed:
            out.append(summed[year])
    return out


def _annual_sum(rows, field):
    by_year = {}
    for row in rows:
        year = row["end"][:4]
        by_year.setdefault(year, []).append(row)
    annual = []
    for year in sorted(by_year):
        items = by_year[year]
        if len(items) < 4:
            continue
        annual.append({
            "end": f"{year}-12-31",
            "value": sum(item[field] for item in items),
            "filed": max(item["filed"] for item in items),
            "source": "sec_8k_exhibit_99_1",
        })
    return annual


def production_growth_average(production_fy, years=4):
    rows = [row for row in production_fy or [] if row.get("value") and row.get("end")]
    rows.sort(key=lambda row: row["end"])
    if len(rows) < 2:
        return None
    growth = []
    for i in range(1, len(rows)):
        prev_year = int(str(rows[i - 1]["end"])[:4])
        year = int(str(rows[i]["end"])[:4])
        if year != prev_year + 1 or rows[i - 1]["value"] <= 0:
            continue
        growth.append(rows[i]["value"] / rows[i - 1]["value"] - 1.0)
    window = growth[-years:]
    if not window:
        return None
    return sum(window) / len(window)


def fcf_per_delivery(fcf, deliveries):
    if fcf is None or deliveries is None or deliveries <= 0:
        return None
    return float(fcf) / float(deliveries)
