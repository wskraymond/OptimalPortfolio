# OptimalPortfolio web dashboard

Web version of `ui/Dashboard.py` (same tabs: Allocation, Beta, covariance, Analyzer, Config).
It is an authenticating gateway in front of the existing Flask + Socket.IO backend
(`backend/Server.py`). The backend has **no authentication of its own**, so it must stay
bound to 127.0.0.1 or a private network. Only this web app should be reachable.

## Run locally

```bash
python web/make_credentials.py          # creates secrets outside the repo (default /workspace/op-run/web-secrets)
python web/app.py                      # http://127.0.0.1:8080
```

The dashboard talks only to this web app. The web app forwards `/api/*` and Socket.IO to the backend. Start Cassandra and the backend first:

```bash
export OP_CASSANDRA_HOST=127.0.0.1
python3 -m pm.daily_job
# First-time paper book only, and only if Portfolio is empty:
# python3 -m pm.daily_job --seed-paper-if-empty
PYTHONPATH=src:backend:twsapi_macunix/IBJts/source/pythonclient:. python backend/Server.py
```

The daily job calls the same generic retriever as `python3 -m pm.retrieve --ticker AAPL`. That program fetches free Yahoo historical prices, Yahoo news, SEC company facts and filings, ETF NAV, Tesla SEC 8-K exhibits when the ticker is TSLA, and the daily job also stores the FRED 10-year yield. Rows are written into Cassandra with source and as-of time. Schedule it with:

```bash
15 22 * * 1-5 cd /path/to/OptimalPortfolio && OP_CASSANDRA_HOST=127.0.0.1 /usr/bin/python3 -m pm.daily_job
```

The scheduled command does not pass `--seed-paper-if-empty`, so it will not insert paper holdings over an existing book. Interactive Brokers is not used. A later IB feed may supply historical prices only.

The Decisions tab runs the portfolio-manager harness against that Cassandra data. The same tab has a ticker retrieve button. The Financial statements tab downloads one ticker, stores the statements, and shows the analysis. The Valuation tab values that ticker from the stored downloaded rows and does not refetch.

Login name defaults to `raymond`. The generated password is in
`$OP_WEB_SECRETS_DIR/login_password` (mode 600). `python web/make_credentials.py --rotate` changes it.

## Production / public HTTPS

- Put a TLS reverse proxy (Caddy, nginx, Cloudflare Tunnel) in front and set
  `OP_WEB_HTTPS=1` (Secure + `__Host-` cookie, HSTS) and `OP_WEB_TRUST_PROXY=1`
  (client IP from one proxy hop, used for per-IP rate limits).
- Set `OP_WEB_ORIGINS=https://your.domain` if the public host differs from the Host header.
- Provide `OP_WEB_SECRET_KEY` and `OP_WEB_PASSWORD_HASH` from a secret manager, or mount the secrets dir.
- Keep the backend on localhost. Bind the web app to 127.0.0.1 behind the proxy.
- The built-in Werkzeug server is fine for testing; for production use a single process that
  supports Socket.IO (sessions and rate-limit counters are held in memory, so one worker only).
- The Config tab's `ibdata` script (logs in to Interactive Brokers) is disabled unless
  `OP_WEB_ALLOW_IBDATA=1`.

## Security controls

- Every page, `/api/*` route and Socket.IO connection requires a logged-in session.
- Password stored only as a scrypt hash (N=2^15, r=8, p=1).
- Server-side sessions; cookie HttpOnly, SameSite=Lax, Secure under HTTPS; 30 min idle /
  8 h absolute expiry; logout revokes the session and drops its sockets.
- Login CSRF token, CSRF header on state-changing API calls, Origin checks.
- Failed logins: 5 per IP and 10 per account per 15 min; general 240 requests/min per IP;
  30 heavy socket actions/min per connection.
- CSP, X-Frame-Options DENY, nosniff, Referrer-Policy, Permissions-Policy; safe error pages.
