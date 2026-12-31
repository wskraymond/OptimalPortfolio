"""Paper execution against Cassandra prices.

This module never sends broker orders and never writes the live Portfolio table.
Each fill records price, quantity, and time. Mark-to-market uses later closes.
"""
import json
import os
import uuid
from datetime import datetime, timezone

from pm.marketstore import MarketStore


def utcnow():
    return datetime.now(timezone.utc)


# Paper assumption only. No broker commission feed is connected.
PAPER_COST_BPS = 5.0


class PaperBook:
    def __init__(self, cash=100000.0, positions=None, cost_bps=PAPER_COST_BPS):
        self.cash = float(cash)
        self.positions = positions or {}  # ticker -> {qty, avg_cost}
        self.fills = []
        self.cost_bps = float(cost_bps)

    def _cost(self, qty, price):
        return qty * price * self.cost_bps / 10000.0

    def fill(self, ticker, side, qty, price, filled_at, reason):
        qty = int(qty)
        price = float(price)
        if qty <= 0 or price <= 0:
            raise ValueError("paper fill needs a positive quantity and price")
        side = side.lower()
        pos = self.positions.get(ticker) or {"qty": 0, "avg_cost": 0.0}
        if side == "buy":
            trade_cost = self._cost(qty, price)
            cost = qty * price + trade_cost
            if cost > self.cash + 1e-6:
                affordable = self.cash / (price * (1.0 + self.cost_bps / 10000.0))
                qty = int(affordable)
                trade_cost = self._cost(qty, price)
                cost = qty * price + trade_cost
            if qty <= 0:
                return None
            new_qty = pos["qty"] + qty
            pos["avg_cost"] = ((pos["qty"] * pos["avg_cost"]) + cost) / new_qty
            pos["qty"] = new_qty
            self.cash -= cost
        elif side == "sell":
            qty = min(qty, int(pos["qty"]))
            if qty <= 0:
                return None
            trade_cost = self._cost(qty, price)
            pos["qty"] -= qty
            self.cash += qty * price - trade_cost
            if pos["qty"] == 0:
                pos["avg_cost"] = 0.0
        else:
            raise ValueError("side must be buy or sell")
        self.positions[ticker] = pos
        record = {
            "fill_id": uuid.uuid4().hex[:12],
            "ticker": ticker,
            "side": side,
            "qty": qty,
            "price": price,
            "filled_at": filled_at,
            "reason": reason,
            "trading_cost": round(trade_cost, 4),
            "cost_bps": self.cost_bps,
            "cost_note": "Paper assumption of 5 bps. No broker commission feed is connected.",
            "cash_after": round(self.cash, 4),
        }
        self.fills.append(record)
        return record

    def market_value(self, prices):
        value = self.cash
        for ticker, pos in self.positions.items():
            px = prices.get(ticker)
            if px is None:
                continue
            value += pos["qty"] * float(px)
        return value

    def snapshot(self, prices, as_of):
        holdings = []
        for ticker, pos in sorted(self.positions.items()):
            px = prices.get(ticker)
            mv = None if px is None else pos["qty"] * float(px)
            holdings.append({
                "ticker": ticker,
                "qty": pos["qty"],
                "avg_cost": pos["avg_cost"],
                "price": px,
                "market_value": mv,
            })
        nav = self.market_value(prices)
        return {
            "as_of": as_of,
            "cash": round(self.cash, 4),
            "nav": round(nav, 4),
            "holdings": holdings,
        }


def latest_prices_as_of(store, tickers, as_of):
    """Return Cassandra closes on or before as_of. Mark-to-market uses these closes."""
    prices = {}
    for ticker in tickers:
        close_row = None
        if hasattr(store, "load_close"):
            close_row = store.load_close(ticker, as_of)
        if close_row and close_row.get("close") is not None:
            prices[ticker] = float(close_row["close"])
            continue
        series = store.load_prices(ticker)
        eligible = [row for row in series if row["date"] <= as_of]
        if eligible:
            prices[ticker] = float(eligible[-1]["close"])
    return prices


def mark_book_from_cassandra(store, book, as_of):
    """Mark the paper book using the closing price stored in Cassandra."""
    holdings_prices = {}
    close_meta = {}
    for ticker in book.positions:
        row = store.load_close(ticker, as_of) if hasattr(store, "load_close") else None
        provenance = store.load_price_provenance(ticker, as_of) if hasattr(store, "load_price_provenance") else None
        if row is None:
            series = store.load_prices(ticker) if hasattr(store, "load_prices") else []
            eligible = [item for item in series if item["date"] <= as_of]
            if eligible:
                last = eligible[-1]
                row = {"ticker": ticker, "date": last["date"], "close": last["close"]}
                if hasattr(store, "load_price_provenance"):
                    provenance = store.load_price_provenance(ticker, last["date"])
        if row and row.get("close") is not None:
            holdings_prices[ticker] = float(row["close"])
            close_meta[ticker] = {
                "close_date": row.get("date"),
                "close_source": None if not provenance else provenance.get("source"),
                "close_as_of": None if not provenance else provenance.get("as_of"),
            }
    snap = book.snapshot(holdings_prices, as_of)
    snap["price_source"] = "cassandra_daily_close"
    for holding in snap["holdings"]:
        meta = close_meta.get(holding["ticker"]) or {}
        holding["close_date"] = meta.get("close_date")
        holding["close_source"] = meta.get("close_source")
        holding["close_as_of"] = meta.get("close_as_of")
    return snap


def persist_paper_state(store, book, marks, reviews, version):
    now = utcnow()
    store.session.execute(
        "INSERT INTO paper_account (account_id, updated_at, cash, payload) VALUES (%s,%s,%s,%s)",
        ("PAPER-VM", now, book.cash, json.dumps({"positions": book.positions, "version": version})),
    )
    for fill in book.fills:
        store.session.execute(
            "INSERT INTO paper_fill (account_id, fill_id, filled_at, ticker, side, qty, price, reason) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                "PAPER-VM",
                fill["fill_id"],
                fill["filled_at"],
                fill["ticker"],
                fill["side"],
                fill["qty"],
                fill["price"],
                fill["reason"],
            ),
        )
    for mark in marks:
        store.session.execute(
            "INSERT INTO paper_mark (account_id, as_of, nav, cash, payload) VALUES (%s,%s,%s,%s,%s)",
            ("PAPER-VM", mark["as_of"], mark["nav"], mark["cash"], json.dumps(mark)),
        )
    for review in reviews:
        store.session.execute(
            "INSERT INTO paper_review (account_id, quarter_end, payload) VALUES (%s,%s,%s)",
            ("PAPER-VM", review["quarter_end"], json.dumps(review)),
        )


def ensure_paper_tables(store):
    statements = [
        """
        CREATE TABLE IF NOT EXISTS paper_account (
            account_id text PRIMARY KEY,
            updated_at timestamp,
            cash double,
            payload text
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS paper_fill (
            account_id text,
            fill_id text,
            filled_at text,
            ticker text,
            side text,
            qty int,
            price double,
            reason text,
            PRIMARY KEY (account_id, fill_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS paper_mark (
            account_id text,
            as_of text,
            nav double,
            cash double,
            payload text,
            PRIMARY KEY (account_id, as_of)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS paper_review (
            account_id text,
            quarter_end text,
            payload text,
            PRIMARY KEY (account_id, quarter_end)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS platform_version (
            version_id text PRIMARY KEY,
            created_at timestamp,
            payload text
        )
        """,
    ]
    for stmt in statements:
        store.session.execute(stmt)


def clear_paper_history(store):
    ensure_paper_tables(store)
    store.session.execute("DELETE FROM paper_fill WHERE account_id=%s", ("PAPER-VM",))
    store.session.execute("DELETE FROM paper_mark WHERE account_id=%s", ("PAPER-VM",))
    store.session.execute("DELETE FROM paper_review WHERE account_id=%s", ("PAPER-VM",))


def load_paper_history(store):
    ensure_paper_tables(store)
    fills = [
        {
            "fill_id": r.fill_id,
            "filled_at": r.filled_at,
            "ticker": r.ticker,
            "side": r.side,
            "qty": r.qty,
            "price": r.price,
            "reason": r.reason,
        }
        for r in store.session.execute("SELECT fill_id, filled_at, ticker, side, qty, price, reason FROM paper_fill WHERE account_id=%s", ("PAPER-VM",))
    ]
    fills.sort(key=lambda x: (x["filled_at"], x["fill_id"]))
    marks = [
        json.loads(r.payload)
        for r in store.session.execute("SELECT payload FROM paper_mark WHERE account_id=%s", ("PAPER-VM",))
    ]
    marks.sort(key=lambda x: x.get("as_of") or "")
    reviews = [
        json.loads(r.payload)
        for r in store.session.execute("SELECT payload FROM paper_review WHERE account_id=%s", ("PAPER-VM",))
    ]
    reviews.sort(key=lambda x: x.get("quarter_end") or "")
    return {"fills": fills, "marks": marks, "reviews": reviews}
