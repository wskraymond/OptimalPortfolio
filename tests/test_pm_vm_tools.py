"""Virtual-manager write tools and Cassandra mark-to-market."""
import unittest
from datetime import date, datetime, timezone

from pm.paper import PaperBook, mark_book_from_cassandra
from pm.vm_tools import VirtualManagerTools


class FakeStore:
    def __init__(self):
        self.prices = {}
        self.provenance = {}
        self.fundamentals = []
        self.macros = []
        self.other_writes = []

    def load_close(self, ticker, day):
        return self.prices.get((ticker, day))

    def load_price_provenance(self, ticker, day):
        return self.provenance.get((ticker, day))

    def write_close_row(self, ticker, day, close, source, as_of, high=None, low=None):
        key = (ticker, day)
        existing = self.prices.get(key)
        prov = self.provenance.get(key)
        if existing and prov and prov.get("source") not in (source, None):
            return "skipped_foreign_source"
        if existing and not prov:
            return "skipped_existing_unprovenanced"
        self.prices[key] = {
            "ticker": ticker,
            "date": day,
            "close": float(close),
            "high": high,
            "low": low,
        }
        self.provenance[key] = {"source": source, "as_of": as_of}
        return "updated" if existing else "inserted"

    def insert_fundamental(self, payload):
        self.fundamentals.append(payload)

    def insert_unit_observation(self, row):
        self.other_writes.append(("unit", row))

    def insert_intraday_bar(self, bar):
        self.other_writes.append(("intraday", bar))

    def insert_macro_row(self, series_id, obs_date, value, source, as_of):
        self.macros.append({
            "series_id": series_id,
            "obs_date": obs_date,
            "value": value,
            "source": source,
            "as_of": as_of,
        })

    def latest_prices_as_of(self, tickers, as_of):
        out = {}
        for ticker in tickers:
            rows = [row for (t, day), row in self.prices.items() if t == ticker and day <= as_of]
            if rows:
                rows.sort(key=lambda r: r["date"])
                out[ticker] = rows[-1]
        return out


class WriteToolTests(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.tools = VirtualManagerTools(self.store)
        self.as_of = "2026-12-27T14:00:00+00:00"

    def test_write_daily_close_records_source_and_as_of(self):
        result = self.tools.call("write_daily_close", {
            "ticker": "AAPL",
            "date": "2026-12-24",
            "close": 345.67,
            "source": "yahoo_chart",
            "as_of": self.as_of,
        })
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "inserted")
        row = self.store.load_close("AAPL", "2026-12-24")
        self.assertAlmostEqual(row["close"], 345.67)
        prov = self.store.load_price_provenance("AAPL", "2026-12-24")
        self.assertEqual(prov["source"], "yahoo_chart")
        self.assertEqual(prov["as_of"], self.as_of)

    def test_write_daily_close_does_not_touch_another_ticker_or_date(self):
        self.tools.call("write_daily_close", {
            "ticker": "MSFT",
            "date": "2026-12-23",
            "close": 400.0,
            "source": "yahoo_chart",
            "as_of": self.as_of,
        })
        self.tools.call("write_daily_close", {
            "ticker": "AAPL",
            "date": "2026-12-24",
            "close": 345.67,
            "source": "yahoo_chart",
            "as_of": self.as_of,
        })
        other = self.store.load_close("MSFT", "2026-12-23")
        self.assertAlmostEqual(other["close"], 400.0)
        self.assertIsNone(self.store.load_close("MSFT", "2026-12-24"))
        self.assertIsNone(self.store.load_close("AAPL", "2026-12-23"))

    def test_write_daily_close_does_not_overwrite_a_foreign_source(self):
        self.store.write_close_row("AAPL", "2026-12-24", 340.0, "ib_historical", self.as_of)
        result = self.tools.call("write_daily_close", {
            "ticker": "AAPL",
            "date": "2026-12-24",
            "close": 345.67,
            "source": "yahoo_chart",
            "as_of": self.as_of,
        })
        self.assertEqual(result["status"], "skipped_foreign_source")
        self.assertAlmostEqual(self.store.load_close("AAPL", "2026-12-24")["close"], 340.0)

    def test_write_fundamental_fields_records_source_and_as_of(self):
        result = self.tools.call("write_fundamental_fields", {
            "ticker": "AAPL",
            "fields": {"eps_diluted": {"value": 8.98, "fp": "FY"}},
            "source": "sec_companyfacts",
            "as_of": self.as_of,
        })
        self.assertTrue(result["ok"])
        self.assertEqual(len(self.store.fundamentals), 1)
        payload = self.store.fundamentals[0]
        self.assertEqual(payload["ticker"], "AAPL")
        self.assertEqual(payload["source"], "sec_companyfacts")
        self.assertEqual(payload["as_of"], self.as_of)
        self.assertEqual(payload["fields"]["eps_diluted"]["value"], 8.98)

    def test_write_unit_and_intraday_tools_record_source_and_as_of(self):
        unit = self.tools.call("write_unit_observation", {
            "ticker": "TSLA",
            "period_end": "2026-09-30",
            "production": 464391,
            "deliveries": 486532,
            "source": "sec_8k_exhibit_99_1",
            "as_of": self.as_of,
        })
        bar = self.tools.call("write_intraday_bar", {
            "ticker": "AAPL",
            "ts": "2026-12-24T18:00:00+00:00",
            "close": 345.60,
            "source": "yahoo_chart_5m",
            "as_of": self.as_of,
        })
        self.assertTrue(unit["ok"])
        self.assertTrue(bar["ok"])
        self.assertEqual(self.store.other_writes[0][1]["source"], "sec_8k_exhibit_99_1")
        self.assertEqual(self.store.other_writes[1][1]["source"], "yahoo_chart_5m")
        self.assertEqual(self.store.other_writes[1][1]["as_of"], self.as_of)

    def test_unknown_write_tool_is_rejected(self):
        with self.assertRaises(Exception) as ctx:
            self.tools.call("overwrite_holdings", {"ticker": "AAPL"})
        self.assertIn("forbidden", str(ctx.exception).lower())
        with self.assertRaises(Exception) as ctx:
            self.tools.call("invent_close", {"ticker": "AAPL"})
        self.assertIn("not allowed", str(ctx.exception).lower())


class MarkToMarketTests(unittest.TestCase):
    def test_mark_uses_the_close_written_through_the_tool(self):
        store = FakeStore()
        tools = VirtualManagerTools(store)
        as_of = datetime(2026, 12, 27, 14, 0, tzinfo=timezone.utc).isoformat()
        tools.call("write_daily_close", {
            "ticker": "PMTEST",
            "date": "2026-12-26",
            "close": 123.45,
            "source": "virtual_manager_tool",
            "as_of": as_of,
        })
        book = PaperBook(cash=10000)
        book.fill("PMTEST", "buy", 10, 100.0, "2026-12-26", "proof")
        mark = mark_book_from_cassandra(store, book, "2026-12-26")
        self.assertEqual(mark["price_source"], "cassandra_daily_close")
        self.assertAlmostEqual(mark["holdings"][0]["price"], 123.45)
        self.assertAlmostEqual(mark["nav"], 10000 - 1000 - 0.5 + 1234.5)
        self.assertEqual(mark["holdings"][0]["close_source"], "virtual_manager_tool")
        self.assertEqual(mark["holdings"][0]["close_date"], "2026-12-26")


if __name__ == "__main__":
    unittest.main()
