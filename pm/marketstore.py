"""Cassandra market-data store with provenance and non-destructive writes."""
import json
import os
from datetime import datetime, timezone

from cassandra.cluster import Cluster
from cassandra.query import SimpleStatement


_CACHED_HOST = None


def _cassandra_accepts(host):
    cluster = None
    try:
        cluster = Cluster(
            [host],
            port=int(os.environ.get("OP_CASSANDRA_PORT", "9042")),
            connect_timeout=3,
        )
        cluster.connect()
        return True
    except Exception:
        return False
    finally:
        if cluster is not None:
            cluster.shutdown()


def cassandra_host():
    """Return the Cassandra host used by retrieve, statements, valuation, and paper trading.

    OP_CASSANDRA_HOST wins when set. Otherwise prefer host.docker.internal, which is
    how the Docker dashboard reaches Cassandra published on the Mac. Fall back to
    127.0.0.1 when that gateway does not accept a Cassandra connection.
    """
    global _CACHED_HOST
    explicit = (os.environ.get("OP_CASSANDRA_HOST") or "").strip()
    if explicit:
        return explicit
    if _CACHED_HOST:
        return _CACHED_HOST
    for host in ("host.docker.internal", "127.0.0.1"):
        if _cassandra_accepts(host):
            _CACHED_HOST = host
            return host
    _CACHED_HOST = "host.docker.internal"
    return _CACHED_HOST


def utcnow():
    return datetime.now(timezone.utc)


def ensure_python_paths():
    import sys
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for path in (
        os.path.join(root, "src"),
        os.path.join(root, "twsapi_macunix", "IBJts", "source", "pythonclient"),
        root,
    ):
        if path not in sys.path:
            sys.path.insert(0, path)


class MarketStore:
    def __init__(self, host=None, keyspace="store"):
        self.host = host or cassandra_host()
        self.keyspace = keyspace
        self.cluster = Cluster([self.host], port=int(os.environ.get("OP_CASSANDRA_PORT", "9042")))
        self.session = self.cluster.connect()
        self.ensure_schema()
        self.session.set_keyspace(self.keyspace)

    def close(self):
        self.cluster.shutdown()

    def ensure_schema(self):
        self.session.execute(
            "CREATE KEYSPACE IF NOT EXISTS store WITH REPLICATION = "
            "{ 'class' : 'SimpleStrategy', 'replication_factor' : 1 }"
        )
        self.session.set_keyspace(self.keyspace)
        self._ensure_app_tables()
        statements = [
            """
            CREATE TABLE IF NOT EXISTS price_provenance (
                ticker text,
                date date,
                source text,
                as_of timestamp,
                fetched_at timestamp,
                PRIMARY KEY (ticker, date)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS fundamental (
                ticker text,
                as_of timestamp,
                source text,
                payload text,
                missing_fields text,
                PRIMARY KEY (ticker, as_of, source)
            ) WITH CLUSTERING ORDER BY (as_of DESC)
            """,
            """
            CREATE TABLE IF NOT EXISTS company_event (
                ticker text,
                event_id text,
                event_date text,
                source text,
                as_of timestamp,
                payload text,
                PRIMARY KEY (ticker, event_id)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS news_item (
                ticker text,
                news_id text,
                news_date text,
                source text,
                as_of timestamp,
                payload text,
                PRIMARY KEY (ticker, news_id)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS macro_series (
                series_id text,
                obs_date text,
                value double,
                source text,
                as_of timestamp,
                PRIMARY KEY (series_id, obs_date)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS data_job_run (
                job_id text PRIMARY KEY,
                started_at timestamp,
                finished_at timestamp,
                status text,
                detail text
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS model_valuation (
                ticker text,
                as_of timestamp,
                source text,
                payload text,
                PRIMARY KEY (ticker, as_of)
            ) WITH CLUSTERING ORDER BY (as_of DESC)
            """,
            """
            CREATE TABLE IF NOT EXISTS unit_observation (
                ticker text,
                period_end text,
                production double,
                deliveries double,
                source text,
                as_of timestamp,
                filed text,
                PRIMARY KEY (ticker, period_end)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS intraday_bar (
                ticker text,
                ts timestamp,
                close double,
                source text,
                as_of timestamp,
                PRIMARY KEY (ticker, ts)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS valuation_choice (
                ticker text PRIMARY KEY,
                families text,
                models text,
                updated_at timestamp
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS data_provenance (
                dataset text,
                ticker text,
                as_of timestamp,
                source text,
                fetched_at timestamp,
                detail text,
                PRIMARY KEY ((dataset, ticker), as_of)
            )
            """,
        ]
        for stmt in statements:
            self.session.execute(stmt)

    def _ensure_app_tables(self):
        """Create the existing OptimalPortfolio tables through the app Store models."""
        ensure_python_paths()
        from data.store import Store
        Store(hosts=[self.host], keyspace=self.keyspace)

    def record_job(self, job_id, started_at, finished_at, status, detail):
        self.session.execute(
            "INSERT INTO data_job_run (job_id, started_at, finished_at, status, detail) VALUES (%s,%s,%s,%s,%s)",
            (job_id, started_at, finished_at, status, json.dumps(detail)),
        )

    def record_provenance(self, dataset, ticker, source, as_of, detail):
        self.session.execute(
            "INSERT INTO data_provenance (dataset, ticker, as_of, source, fetched_at, detail) VALUES (%s,%s,%s,%s,%s,%s)",
            (dataset, ticker, as_of, source, utcnow(), json.dumps(detail)),
        )

    def _as_date(self, value):
        if hasattr(value, "year") and not isinstance(value, str):
            return value
        return datetime.fromisoformat(str(value)[:10]).date()

    def load_close(self, ticker, day):
        day = self._as_date(day)
        row = self.session.execute(
            "SELECT date, close, high, low FROM dailyprice WHERE ticker=%s AND date=%s",
            (ticker, day),
        ).one()
        if not row:
            return None
        return {
            "ticker": ticker,
            "date": row.date.isoformat() if hasattr(row.date, "isoformat") else str(row.date),
            "close": row.close,
            "high": row.high,
            "low": row.low,
        }

    def load_price_provenance(self, ticker, day):
        day = self._as_date(day)
        row = self.session.execute(
            "SELECT source, as_of FROM price_provenance WHERE ticker=%s AND date=%s",
            (ticker, day),
        ).one()
        if not row:
            return None
        return {"source": row.source, "as_of": str(row.as_of) if row.as_of else None}

    def write_close_row(self, ticker, day, close, source, as_of, high=None, low=None):
        day = self._as_date(day)
        return self.upsert_daily_price({
            "ticker": ticker,
            "date": day,
            "close": float(close),
            "high": float(high if high is not None else close),
            "low": float(low if low is not None else close),
            "source": source,
            "as_of": as_of,
        }, name=ticker)

    def upsert_daily_price(self, bar, name=None):
        """Insert a missing bar, or refresh a bar previously written by the same free source.

        Rows whose provenance is IB or unknown existing data are left unchanged.
        """
        day = self._as_date(bar["date"])
        existing = self.session.execute(
            "SELECT close FROM dailyprice WHERE ticker=%s AND date=%s",
            (bar["ticker"], day),
        ).one()
        prov = self.session.execute(
            "SELECT source FROM price_provenance WHERE ticker=%s AND date=%s",
            (bar["ticker"], day),
        ).one()
        now = utcnow()
        if existing and prov and prov.source not in (bar["source"], None):
            return "skipped_foreign_source"
        if existing and not prov:
            return "skipped_existing_unprovenanced"
        year = day.year
        self.session.execute(
            "INSERT INTO dailyprice (ticker, date, year, name, close, high, low, created_at, updated_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (bar["ticker"], day, year, name or bar["ticker"], bar["close"], bar["high"], bar["low"], now, now),
        )
        as_of = datetime.fromisoformat(bar["as_of"]) if isinstance(bar["as_of"], str) else bar["as_of"]
        self.session.execute(
            "INSERT INTO price_provenance (ticker, date, source, as_of, fetched_at) VALUES (%s,%s,%s,%s,%s)",
            (bar["ticker"], day, bar["source"], as_of, now),
        )
        return "updated" if existing else "inserted"

    def upsert_dividend(self, row):
        existing = self.session.execute(
            "SELECT amount FROM dividend WHERE ticker=%s AND date=%s",
            (row["ticker"], row["date"]),
        ).one()
        if existing:
            return "skipped_existing"
        now = utcnow()
        self.session.execute(
            "INSERT INTO dividend (ticker, date, amount, created_at, updated_at) VALUES (%s,%s,%s,%s,%s)",
            (row["ticker"], row["date"], row["amount"], now, now),
        )
        return "inserted"

    def insert_fundamental(self, payload):
        as_of = datetime.fromisoformat(payload["as_of"])
        self.session.execute(
            "INSERT INTO fundamental (ticker, as_of, source, payload, missing_fields) VALUES (%s,%s,%s,%s,%s)",
            (payload["ticker"], as_of, payload["source"], json.dumps(payload), json.dumps(payload.get("missing_fields") or [])),
        )
        self.record_provenance("fundamental", payload["ticker"], payload["source"], as_of, {
            "missing_fields": payload.get("missing_fields") or [],
        })

    def insert_event(self, event):
        as_of = datetime.fromisoformat(event["as_of"])
        self.session.execute(
            "INSERT INTO company_event (ticker, event_id, event_date, source, as_of, payload) VALUES (%s,%s,%s,%s,%s,%s)",
            (event["ticker"], event["id"], event.get("date"), event["source"], as_of, json.dumps(event)),
        )

    def insert_news(self, item):
        as_of = datetime.fromisoformat(item["as_of"])
        self.session.execute(
            "INSERT INTO news_item (ticker, news_id, news_date, source, as_of, payload) VALUES (%s,%s,%s,%s,%s,%s)",
            (item["ticker"], item["id"], item.get("date"), item["source"], as_of, json.dumps(item)),
        )

    def insert_macro_row(self, series_id, obs_date, value, source, as_of):
        as_of_dt = datetime.fromisoformat(as_of) if isinstance(as_of, str) else as_of
        self.session.execute(
            "INSERT INTO macro_series (series_id, obs_date, value, source, as_of) VALUES (%s,%s,%s,%s,%s)",
            (series_id, str(obs_date), float(value), source, as_of_dt),
        )
        self.record_provenance("macro", series_id, source, as_of_dt, {
            "obs_date": str(obs_date),
            "value": float(value),
        })

    def insert_macro(self, series):
        as_of = datetime.fromisoformat(series["as_of"])
        self.session.execute(
            "INSERT INTO macro_series (series_id, obs_date, value, source, as_of) VALUES (%s,%s,%s,%s,%s)",
            (series["series_id"], series["last_date"], series["last_value"], series["source"], as_of),
        )
        self.record_provenance("macro", series["series_id"], series["source"], as_of, {
            "last_date": series["last_date"],
            "last_value": series["last_value"],
        })

    def ensure_stock(self, ticker, bucket="Portfolio"):
        existing = self.session.execute(
            "SELECT ticker FROM stock WHERE bucket=%s AND ticker=%s",
            (bucket, ticker),
        ).one()
        if existing:
            return "exists"
        now = utcnow()
        self.session.execute(
            'INSERT INTO stock (bucket, ticker, "secType", exchange, created_at, updated_at) VALUES (%s,%s,%s,%s,%s,%s)',
            (bucket, ticker, "STK", "SMART", now, now),
        )
        return "inserted"

    def portfolio_count(self):
        row = self.session.execute("SELECT COUNT(*) FROM portfolio").one()
        return int(row[0]) if row else 0

    def seed_paper_portfolio_if_empty(self, holdings):
        if self.portfolio_count() > 0:
            return {"seeded": False, "reason": "portfolio_table_not_empty"}
        ensure_python_paths()
        from data.store import Store
        app_store = Store(hosts=[self.host], keyspace=self.keyspace)
        for row in holdings:
            app_store.insert_portfolio(
                ticker=row["ticker"],
                account_id=row.get("account_id", "PAPER-CLOUD"),
                position_type="Long",
                qty=int(row["qty"]),
                price=float(row["price"]),
                market_value=float(row["market_value"]),
                avg_cost=float(row["avg_cost"]),
                currency={"code": "USD", "country": "US"},
            )
            app_store.update_portfolio(row["ticker"], target_weight=float(row["target_weight"]), price=float(row["price"]))
            self.ensure_stock(row["ticker"])
        return {"seeded": True, "count": len(holdings), "account_id": "PAPER-CLOUD"}

    def _price_tickers(self, ticker):
        raw = str(ticker or "").strip().upper()
        aliases = []
        try:
            from pm.retrieve import normalize_ticker
            aliases.append(normalize_ticker(raw))
        except ValueError:
            pass
        for item in (raw, raw.replace(" ", "-"), raw.replace("-", " ")):
            if item and item not in aliases:
                aliases.append(item)
        return aliases or [raw]

    def latest_close(self, ticker):
        for symbol in self._price_tickers(ticker):
            row = self.session.execute(
                "SELECT date, close FROM dailyprice WHERE ticker=%s LIMIT 1",
                (symbol,),
            ).one()
            if row:
                return {"date": row.date, "close": row.close, "ticker": symbol}
        return None

    def load_prices(self, ticker, limit=1600):
        for symbol in self._price_tickers(ticker):
            rows = self.session.execute(
                "SELECT date, close, high, low FROM dailyprice WHERE ticker=%s LIMIT %s",
                (symbol, limit),
            )
            out = [{"date": r.date.isoformat() if hasattr(r.date, "isoformat") else str(r.date), "ticker": symbol, "close": r.close} for r in rows]
            if out:
                out.sort(key=lambda x: x["date"])
                return out
        return []

    def load_portfolio(self):
        rows = self.session.execute("SELECT ticker, account_id, position_type, qty, price, market_value, avg_cost, target_weight FROM portfolio")
        return [dict(r._asdict()) for r in rows]

    def insert_model_valuation(self, payload):
        raw_as_of = payload.get("as_of")
        if isinstance(raw_as_of, str):
            as_of = datetime.fromisoformat(raw_as_of.replace("Z", "+00:00"))
        else:
            as_of = raw_as_of or utcnow()
        self.session.execute(
            "INSERT INTO model_valuation (ticker, as_of, source, payload) VALUES (%s,%s,%s,%s)",
            (payload["ticker"], as_of, payload.get("source"), json.dumps(payload)),
        )
        self.record_provenance("model_valuation", payload["ticker"], payload.get("source"), as_of, {
            "method": payload.get("method"),
            "fair_value": payload.get("fair_value"),
            "reliable_for_trade": payload.get("reliable_for_trade"),
        })

    def latest_model_valuation(self, ticker):
        row = self.session.execute(
            "SELECT payload FROM model_valuation WHERE ticker=%s LIMIT 1",
            (ticker,),
        ).one()
        if not row:
            return None
        payload = json.loads(row.payload)
        stored = payload.get("payload") or payload
        if stored.get("fair_value") is None or stored.get("available") is False or stored.get("reliable_for_trade") is False:
            stored = dict(stored)
            stored["usable_for_weights"] = False
        return stored

    def save_valuation_choice(self, ticker, families, models):
        now = utcnow()
        self.session.execute(
            "INSERT INTO valuation_choice (ticker, families, models, updated_at) VALUES (%s,%s,%s,%s)",
            (ticker, json.dumps(list(families or [])), json.dumps(list(models or [])), now),
        )
        return {"ticker": ticker, "families": list(families or []), "models": list(models or []), "updated_at": now.isoformat()}

    def load_valuation_choice(self, ticker):
        row = self.session.execute(
            "SELECT families, models, updated_at FROM valuation_choice WHERE ticker=%s",
            (ticker,),
        ).one()
        if not row:
            return None
        return {
            "ticker": ticker,
            "families": json.loads(row.families or "[]"),
            "models": json.loads(row.models or "[]"),
            "updated_at": str(row.updated_at) if row.updated_at else None,
        }

    def latest_fundamental(self, ticker):
        row = self.session.execute(
            "SELECT payload FROM fundamental WHERE ticker=%s LIMIT 1",
            (ticker,),
        ).one()
        return json.loads(row.payload) if row else None

    def load_events(self, ticker):
        rows = self.session.execute("SELECT payload FROM company_event WHERE ticker=%s", (ticker,))
        return [json.loads(r.payload) for r in rows]

    def load_news(self, ticker):
        rows = self.session.execute("SELECT payload FROM news_item WHERE ticker=%s", (ticker,))
        return [json.loads(r.payload) for r in rows]

    def latest_macro(self, series_id="DGS10"):
        rows = list(self.session.execute(
            "SELECT obs_date, value, source, as_of FROM macro_series WHERE series_id=%s",
            (series_id,),
        ))
        if not rows:
            return None
        row = sorted(rows, key=lambda r: r.obs_date)[-1]
        return {"date": row.obs_date, "value": row.value, "source": row.source, "as_of": str(row.as_of)}

    def insert_unit_observation(self, row):
        as_of = datetime.fromisoformat(row["as_of"]) if isinstance(row.get("as_of"), str) else (row.get("as_of") or utcnow())
        self.session.execute(
            "INSERT INTO unit_observation (ticker, period_end, production, deliveries, source, as_of, filed) VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (row["ticker"], row["period_end"], row.get("production"), row.get("deliveries"), row.get("source"), as_of, row.get("filed")),
        )
        self.record_provenance("unit_observation", row["ticker"], row.get("source"), as_of, {
            "period_end": row["period_end"],
            "production": row.get("production"),
            "deliveries": row.get("deliveries"),
        })

    def clear_unit_observations(self, ticker):
        self.session.execute("DELETE FROM unit_observation WHERE ticker=%s", (ticker,))

    def load_unit_observations(self, ticker):
        rows = self.session.execute(
            "SELECT period_end, production, deliveries, source, as_of, filed FROM unit_observation WHERE ticker=%s",
            (ticker,),
        )
        out = [dict(r._asdict()) for r in rows]
        out.sort(key=lambda item: item["period_end"])
        for item in out:
            item["as_of"] = str(item.get("as_of"))
        return out

    def insert_intraday_bar(self, bar):
        ts = datetime.fromisoformat(bar["ts"]) if isinstance(bar.get("ts"), str) else bar["ts"]
        as_of = datetime.fromisoformat(bar["as_of"]) if isinstance(bar.get("as_of"), str) else (bar.get("as_of") or utcnow())
        self.session.execute(
            "INSERT INTO intraday_bar (ticker, ts, close, source, as_of) VALUES (%s,%s,%s,%s,%s)",
            (bar["ticker"], ts, bar["close"], bar.get("source"), as_of),
        )

    def load_intraday_bars(self, ticker):
        rows = self.session.execute(
            "SELECT ts, close, source, as_of FROM intraday_bar WHERE ticker=%s",
            (ticker,),
        )
        out = []
        for row in rows:
            out.append({
                "ticker": ticker,
                "ts": row.ts.isoformat() if hasattr(row.ts, "isoformat") else str(row.ts),
                "close": row.close,
                "source": row.source,
                "as_of": str(row.as_of),
            })
        out.sort(key=lambda item: item["ts"])
        return out

    def status(self):
        prices = self.session.execute("SELECT COUNT(*) FROM dailyprice").one()[0]
        ports = self.portfolio_count()
        funds = self.session.execute("SELECT COUNT(*) FROM fundamental").one()[0]
        events = self.session.execute("SELECT COUNT(*) FROM company_event").one()[0]
        news = self.session.execute("SELECT COUNT(*) FROM news_item").one()[0]
        jobs = list(self.session.execute("SELECT job_id, status, finished_at FROM data_job_run"))
        jobs_sorted = sorted(jobs, key=lambda r: str(r.finished_at or ""), reverse=True)
        last_job = None
        if jobs_sorted:
            last_job = {"job_id": jobs_sorted[0].job_id, "status": jobs_sorted[0].status, "finished_at": str(jobs_sorted[0].finished_at)}
        tickers = [r.ticker for r in self.session.execute("SELECT DISTINCT ticker FROM dailyprice")]
        return {
            "cassandra_host": self.host,
            "keyspace": self.keyspace,
            "daily_price_rows": int(prices),
            "portfolio_rows": int(ports),
            "fundamental_rows": int(funds),
            "event_rows": int(events),
            "news_rows": int(news),
            "unit_rows": int(self.session.execute("SELECT COUNT(*) FROM unit_observation").one()[0]),
            "intraday_rows": int(self.session.execute("SELECT COUNT(*) FROM intraday_bar").one()[0]),
            "price_tickers": sorted(tickers),
            "last_job": last_job,
        }
