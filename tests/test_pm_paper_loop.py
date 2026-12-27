"""Paper book records fills and mark-to-market without broker orders."""
import unittest

from pm.paper import PaperBook


class PaperBookTests(unittest.TestCase):
    def test_fill_records_price_qty_time_and_mark_to_market(self):
        book = PaperBook(cash=10000)
        fill = book.fill("AAPL", "buy", 10, 100.0, "2026-09-01", "weekly_trade")
        self.assertEqual(fill["qty"], 10)
        self.assertEqual(fill["price"], 100.0)
        self.assertEqual(fill["filled_at"], "2026-09-01")
        snap = book.snapshot({"AAPL": 110.0}, "2026-09-08")
        self.assertAlmostEqual(snap["nav"], 10000 - 1000 + 1100)
        self.assertEqual(snap["holdings"][0]["qty"], 10)

    def test_sell_cannot_exceed_position(self):
        book = PaperBook(cash=10000)
        book.fill("MSFT", "buy", 5, 200.0, "2026-09-01", "quarterly_rebalance")
        fill = book.fill("MSFT", "sell", 50, 210.0, "2026-09-08", "weekly_trade")
        self.assertEqual(fill["qty"], 5)
        self.assertEqual(book.positions["MSFT"]["qty"], 0)


if __name__ == "__main__":
    unittest.main()
