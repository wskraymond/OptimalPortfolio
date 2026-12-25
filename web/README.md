# OptimalPortfolio web dashboard

Web version of `ui/Dashboard.py` (same tabs: Allocation, Beta, covariance, Analyzer, Config) plus a Valuation tab.
It is an authenticating gateway in front of the existing Flask + Socket.IO backend
(`backend/Server.py`). The backend has **no authentication of its own**, so it must stay
bound to 127.0.0.1 or a private network. Only this web app should be reachable.

## Run locally

```bash
python web/make_credentials.py          # creates secrets outside the repo (default /workspace/op-run/web-secrets)
python web/app.py                      # http://127.0.0.1:8080
```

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

## Valuation tab

`GET /api/valuation?ticker=TSLA` is served by this web app after login. It does not use the
portfolio backend, Interactive Brokers, or any brokerage account.

The engine follows the Tesla workbook in `sheet/MyValuation.xlsx`: free cash flow is operating
cash flow plus capital expenditure, growth is held and then halved, and a 10-year DCF uses a
terminal growth rate and WACC. Live values come from Yahoo Finance (`yfinance`, with
`yahooquery` as a fallback) and SEC EDGAR filings. If a filing cannot be fetched, the tab says so.

Several models are shown separately and combined with visible industry weights. Hybrids such as
Tesla (automobile and technology) average those weight sets. The tab also splits steady business,
confidence-adjusted growth, and unproven potential, and reports a 10-year forward return for later
Sharpe work.

## Security controls

- Every page, `/api/*` route and Socket.IO connection requires a logged-in session.
- Password stored only as a scrypt hash (N=2^15, r=8, p=1).
- Server-side sessions; cookie HttpOnly, SameSite=Lax, Secure under HTTPS; 30 min idle /
  8 h absolute expiry; logout revokes the session and drops its sockets.
- Login CSRF token, CSRF header on state-changing API calls, Origin checks.
- Failed logins: 5 per IP and 10 per account per 15 min; general 240 requests/min per IP;
  30 heavy socket actions/min per connection.
- CSP, X-Frame-Options DENY, nosniff, Referrer-Policy, Permissions-Policy; safe error pages.
