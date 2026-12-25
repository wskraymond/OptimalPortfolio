#!/usr/bin/env python3
"""Secure web version of the OptimalPortfolio Qt dashboard.

The web app is an authenticating gateway in front of the existing Flask + Socket.IO
backend (backend/Server.py, default http://127.0.0.1:5000). The backend itself has no
authentication, so it must stay bound to localhost / a private network and never be
exposed publicly. Every page, API route and Socket.IO connection on this app requires
a logged-in session.

Configuration (environment):
  OP_WEB_SECRETS_DIR   directory holding secret_key and password_hash (default /workspace/op-run/web-secrets)
  OP_WEB_SECRET_KEY    signing key (overrides the file)
  OP_WEB_PASSWORD_HASH scrypt password hash (overrides the file)
  OP_WEB_USERNAME      login name (default raymond)
  OP_BACKEND_URL       backend base URL (default http://127.0.0.1:5000)
  OP_WEB_HTTPS         1 when served over HTTPS (directly or via TLS proxy): Secure cookies + HSTS
  OP_WEB_TRUST_PROXY   1 when behind a reverse proxy (trust one hop of X-Forwarded-For/-Proto)
  OP_WEB_ORIGINS       comma-separated extra allowed Origins, e.g. https://portfolio.example.com
  OP_WEB_HOST/PORT     bind address (default 127.0.0.1:8080)
  OP_WEB_ALLOW_IBDATA  1 to allow the Config tab's 'ibdata' script (off by default: it logs in to IB)
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from urllib.parse import urlsplit

import sys

import requests
import socketio as sio_client
from flask import (Flask, abort, jsonify, make_response, redirect, render_template,
                  request, session, url_for)
from flask_socketio import SocketIO, emit
from werkzeug.middleware.proxy_fix import ProxyFix

log = logging.getLogger("op_web")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

# Valuation runs inside this web app so it stays behind the same login gate.
# It uses public Yahoo / SEC data and does not call the unauthenticated backend.
from valuation.engine import value_ticker  # noqa: E402

SECRETS_DIR = os.environ.get("OP_WEB_SECRETS_DIR", "/workspace/op-run/web-secrets")
BACKEND_URL = os.environ.get("OP_BACKEND_URL", "http://127.0.0.1:5000").rstrip("/")
USERNAME = os.environ.get("OP_WEB_USERNAME", "raymond")
HTTPS = os.environ.get("OP_WEB_HTTPS", "0") == "1"
TRUST_PROXY = os.environ.get("OP_WEB_TRUST_PROXY", "0") == "1"
ALLOW_IBDATA = os.environ.get("OP_WEB_ALLOW_IBDATA", "0") == "1"
EXTRA_ORIGINS = {o.strip().rstrip("/") for o in os.environ.get("OP_WEB_ORIGINS", "").split(",") if o.strip()}

SESSION_IDLE_SECONDS = 30 * 60          # logged out after 30 min without requests
SESSION_ABSOLUTE_SECONDS = 8 * 60 * 60  # and at most 8 h after login
LOGIN_WINDOW = 15 * 60
LOGIN_MAX_FAILS_PER_IP = 5
LOGIN_MAX_FAILS_PER_ACCOUNT = 10
GENERAL_LIMIT_PER_MIN = 240
LOGIN_POST_LIMIT_PER_MIN = 20
HEAVY_LIMIT_PER_MIN = 30               # analysis runs / script runs per session


def _read_secret(env_name, filename):
    val = os.environ.get(env_name)
    if val:
        return val.strip()
    path = os.path.join(SECRETS_DIR, filename)
    if os.path.exists(path):
        with open(path) as f:
            return f.read().strip()
    return None


SECRET_KEY = _read_secret("OP_WEB_SECRET_KEY", "secret_key")
PASSWORD_HASH = _read_secret("OP_WEB_PASSWORD_HASH", "password_hash")
if not SECRET_KEY or len(SECRET_KEY) < 32:
    raise SystemExit("Missing signing key: run web/make_credentials.py or set OP_WEB_SECRET_KEY")
if not PASSWORD_HASH or not PASSWORD_HASH.startswith("scrypt$"):
    raise SystemExit("Missing scrypt password hash: run web/make_credentials.py or set OP_WEB_PASSWORD_HASH")

app = Flask(__name__, static_folder="static", template_folder="templates")
app.config.update(
    SECRET_KEY=SECRET_KEY,
    SESSION_COOKIE_NAME="__Host-op_session" if HTTPS else "op_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=HTTPS,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_PATH="/",
    MAX_CONTENT_LENGTH=64 * 1024,
    PROPAGATE_EXCEPTIONS=False,
)
if TRUST_PROXY:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

socketio = SocketIO(app, async_mode="threading", cors_allowed_origins=[],
                    max_http_buffer_size=64 * 1024, ping_timeout=30, ping_interval=25)


# ---------------------------------------------------------------- helpers
def client_ip():
    return request.remote_addr or "unknown"


def is_https():
    return HTTPS or request.is_secure


class SlidingWindow:
    def __init__(self):
        self.lock = threading.Lock()
        self.events = defaultdict(deque)

    def _trim(self, key, window, now):
        dq = self.events[key]
        while dq and dq[0] <= now - window:
            dq.popleft()
        return dq

    def count(self, key, window):
        with self.lock:
            return len(self._trim(key, window, time.time()))

    def add(self, key):
        with self.lock:
            self.events[key].append(time.time())

    def hit(self, key, limit, window):
        """Record a request; return True if it is within the limit."""
        with self.lock:
            now = time.time()
            dq = self._trim(key, window, now)
            if len(dq) >= limit:
                return False
            dq.append(now)
            return True

    def clear(self, key):
        with self.lock:
            self.events.pop(key, None)


login_failures = SlidingWindow()
request_rates = SlidingWindow()
heavy_rates = SlidingWindow()

# Server-side sessions: the cookie only carries a random id, so logout really revokes it.
sessions_lock = threading.Lock()
server_sessions = {}


def new_server_session(user):
    sid = secrets.token_urlsafe(32)
    now = time.time()
    with sessions_lock:
        for k in [k for k, v in server_sessions.items() if now - v["created"] > SESSION_ABSOLUTE_SECONDS]:
            server_sessions.pop(k, None)
        server_sessions[sid] = {"user": user, "csrf": secrets.token_urlsafe(32),
                                "created": now, "seen": now}
    return sid


def current_session(touch=True):
    sid = session.get("sid")
    if not sid:
        return None
    now = time.time()
    with sessions_lock:
        s = server_sessions.get(sid)
        if not s:
            return None
        if now - s["seen"] > SESSION_IDLE_SECONDS or now - s["created"] > SESSION_ABSOLUTE_SECONDS:
            server_sessions.pop(sid, None)
            return None
        if touch:
            s["seen"] = now
        return dict(s, sid=sid)


def drop_session(sid):
    with sessions_lock:
        server_sessions.pop(sid, None)


def verify_password(password, stored):
    try:
        scheme, n, r, p, salt, dk = stored.split("$")
        if scheme != "scrypt":
            return False
        n, r, p = int(n), int(r), int(p)
        calc = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=n, r=r, p=p,
                              maxmem=128 * n * r * 2)
        return hmac.compare_digest(calc, base64.b64decode(dk))
    except Exception:
        return False


# A dummy hash so unknown usernames cost the same time as a wrong password.
_DUMMY_HASH = None


def dummy_check(password):
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        salt = secrets.token_bytes(16)
        dk = hashlib.scrypt(b"x", salt=salt, n=2 ** 15, r=8, p=1, maxmem=128 * 2 ** 15 * 8 * 2)
        _DUMMY_HASH = "scrypt$32768$8$1$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()
    verify_password(password, _DUMMY_HASH)


def allowed_origins():
    host = request.host
    origins = {f"http://{host}", f"https://{host}"} | EXTRA_ORIGINS
    return origins


def origin_ok():
    """Reject cross-site browser requests. Same-origin requests carry our Origin (or none for
    plain navigations / non-browser clients, which cannot read the session cookie anyway)."""
    origin = request.headers.get("Origin")
    if origin is None:
        ref = request.headers.get("Referer")
        if ref:
            u = urlsplit(ref)
            origin = f"{u.scheme}://{u.netloc}"
        else:
            return True
    return origin.rstrip("/") in allowed_origins()


def wants_json():
    return request.path.startswith("/api/") or request.path.startswith("/socket.io") or \
        "application/json" in request.headers.get("Accept", "")


def csrf_ok(sess):
    token = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
    return bool(token) and hmac.compare_digest(token, sess["csrf"])


# ---------------------------------------------------------------- request gate
PUBLIC_PATHS = {"/login", "/healthz", "/favicon.ico"}


def _deny_unauth():
    if wants_json():
        return jsonify({"error": "authentication required"}), 401
    return redirect(url_for("login"))


@app.before_request
def gate():
    ip = client_ip()
    if not request_rates.hit("ip:" + ip, GENERAL_LIMIT_PER_MIN, 60):
        return make_response("Too many requests. Please slow down.\n", 429,
                             {"Retry-After": "60", "Content-Type": "text/plain"})

    path = request.path
    if path.startswith("/static/") or path in PUBLIC_PATHS:
        return None
    if path.startswith("/socket.io"):
        return None  # checked in the Socket.IO connect handler and per event

    sess = current_session()
    if sess is None:
        session.pop("sid", None)  # keep the pre-login CSRF token
        return _deny_unauth()

    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        if not origin_ok() or not csrf_ok(sess):
            if wants_json():
                return jsonify({"error": "invalid CSRF token"}), 403
            abort(403)
    request.environ["op_session"] = sess
    return None


@app.after_request
def security_headers(resp):
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'")
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "same-origin"  # no-referrer makes Chrome send Origin: null on form posts
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
    resp.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    resp.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    if is_https():
        resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if not request.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


def _error_page(code, message):
    if wants_json():
        return jsonify({"error": message}), code
    return render_template("error.html", code=code, message=message), code


for _code, _msg in [(400, "Bad request."), (403, "Forbidden."), (404, "Page not found."),
                    (405, "Method not allowed."), (413, "Request too large."),
                    (429, "Too many requests."), (500, "Internal server error.")]:
    app.register_error_handler(_code, (lambda c, m: (lambda e: _error_page(c, m)))(_code, _msg))


# ---------------------------------------------------------------- login / logout
def _login_csrf():
    if "login_csrf" not in session:
        session["login_csrf"] = secrets.token_urlsafe(32)
    return session["login_csrf"]


@app.get("/favicon.ico")
def favicon():
    return "", 204


@app.get("/healthz")
def healthz():
    return jsonify({"status": "ok"})


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        if current_session(touch=False):
            return redirect(url_for("dashboard"))
        return render_template("login.html", csrf_token=_login_csrf(), error=None)

    ip = client_ip()
    if not request_rates.hit("login:" + ip, LOGIN_POST_LIMIT_PER_MIN, 60):
        return render_template("login.html", csrf_token=_login_csrf(),
                               error="Too many attempts. Please wait a minute."), 429

    form_token = request.form.get("csrf_token", "")
    if not origin_ok() or not form_token or not hmac.compare_digest(form_token, session.get("login_csrf", "-")):
        session.pop("login_csrf", None)
        return render_template("login.html", csrf_token=_login_csrf(),
                               error="Your login form expired. Please try again."), 400

    username = request.form.get("username", "")[:128]
    password = request.form.get("password", "")[:512]
    acct_key = "acct:" + username.strip().lower()
    ip_key = "ip:" + ip
    if (login_failures.count(ip_key, LOGIN_WINDOW) >= LOGIN_MAX_FAILS_PER_IP or
            login_failures.count(acct_key, LOGIN_WINDOW) >= LOGIN_MAX_FAILS_PER_ACCOUNT):
        log.warning("login blocked by rate limit ip=%s", ip)
        resp = make_response(render_template("login.html", csrf_token=_login_csrf(),
                                             error="Too many failed attempts. Try again later."), 429)
        resp.headers["Retry-After"] = str(LOGIN_WINDOW)
        return resp

    user_ok = hmac.compare_digest(username.strip().encode(), USERNAME.encode())
    if user_ok:
        pw_ok = verify_password(password, PASSWORD_HASH)
    else:
        dummy_check(password)
        pw_ok = False

    if not (user_ok and pw_ok):
        login_failures.add(ip_key)
        login_failures.add(acct_key)
        log.warning("failed login ip=%s", ip)
        time.sleep(0.5)
        return render_template("login.html", csrf_token=_login_csrf(),
                               error="Invalid username or password."), 401

    login_failures.clear(ip_key)
    old = session.get("sid")
    if old:
        drop_session(old)
    session.clear()
    session["sid"] = new_server_session(USERNAME)
    log.info("login ok ip=%s", ip)
    return redirect(url_for("dashboard"))


@app.post("/logout")
def logout():
    sess = request.environ.get("op_session")
    if sess:
        drop_session(sess["sid"])
        disconnect_sockets_for(sess["sid"])
    session.clear()
    return redirect(url_for("login"))


@app.get("/")
def dashboard():
    sess = request.environ["op_session"]
    return render_template("dashboard.html", csrf_token=sess["csrf"], username=sess["user"],
                           allow_ibdata=ALLOW_IBDATA)


# ---------------------------------------------------------------- valuation (local, login required)
@app.get("/api/valuation")
def api_valuation():
    sess = request.environ.get("op_session") or {}
    sid = sess.get("sid") or client_ip()
    if not heavy_rates.hit("val:" + sid, HEAVY_LIMIT_PER_MIN, 60):
        return jsonify({"error": "Too many valuation requests. Please wait."}), 429
    ticker = request.args.get("ticker", "")
    try:
        result = value_ticker(ticker)
    except Exception:
        log.exception("valuation failed")
        return jsonify({"error": "Valuation failed. See the server log for details."}), 500
    # Handled misses stay HTTP 200 with ok=false so the tab can show the gap.
    return jsonify(result)


# ---------------------------------------------------------------- backend API proxy
backend_http = requests.Session()
GET_ENDPOINTS = {"positions", "covariance", "betas", "tangent", "risk"}
POST_ENDPOINTS = {"update_input", "update_params"}


def _proxy(method, endpoint):
    try:
        if method == "GET":
            r = backend_http.get(f"{BACKEND_URL}/api/{endpoint}", timeout=180)
        else:
            body = request.get_json(silent=True)
            if not isinstance(body, dict):
                return jsonify({"error": "JSON object required"}), 400
            r = backend_http.post(f"{BACKEND_URL}/api/{endpoint}", json=body, timeout=180)
    except requests.RequestException:
        log.exception("backend unreachable")
        return jsonify({"error": "backend unavailable"}), 502
    ctype = r.headers.get("Content-Type", "")
    if "application/json" not in ctype:
        return jsonify({"error": "backend error"}), 502
    resp = make_response(r.content, r.status_code if r.status_code < 500 else 502)
    resp.headers["Content-Type"] = "application/json"
    if r.status_code >= 500:
        # do not pass backend exception text to the browser
        log.error("backend %s returned %s", endpoint, r.status_code)
        return jsonify({"error": "backend error"}), 502
    return resp


@app.get("/api/<endpoint>")
def api_get(endpoint):
    if endpoint not in GET_ENDPOINTS:
        abort(404)
    return _proxy("GET", endpoint)


@app.post("/api/<endpoint>")
def api_post(endpoint):
    if endpoint not in POST_ENDPOINTS:
        abort(404)
    return _proxy("POST", endpoint)


# ---------------------------------------------------------------- Socket.IO bridge
# Each browser socket gets its own backend socket, so results go back to the right browser.
bridges = {}          # browser sid -> python-socketio Client
bridge_owner = {}     # browser sid -> server session id
bridges_lock = threading.Lock()
ANALYSIS_CMDS = {"div", "tangent", "o", "o_avg", "corr", "corr_3d", "ewm_corr_avg", "alpha",
                 "alpha_avg", "beta_avg", "var", "ewm_var", "std", "std_avg"}
SCRIPTS = {"stock", "div", "ibdata"}


def disconnect_sockets_for(server_sid):
    with bridges_lock:
        targets = [b for b, owner in bridge_owner.items() if owner == server_sid]
    for b in targets:
        try:
            socketio.server.disconnect(b)
        except Exception:
            pass


def _socket_session_ok(browser_sid):
    """Per-event check: the owning login session must still be valid."""
    with bridges_lock:
        owner = bridge_owner.get(browser_sid)
    if not owner:
        return False
    now = time.time()
    with sessions_lock:
        s = server_sessions.get(owner)
        if not s or now - s["seen"] > SESSION_IDLE_SECONDS or now - s["created"] > SESSION_ABSOLUTE_SECONDS:
            return False
        s["seen"] = now
    return True


def _make_bridge(browser_sid):
    c = sio_client.Client(reconnection=False, request_timeout=20)

    def forward(event):
        def handler(data=None):
            if event == "load_data_result" and isinstance(data, dict) and data.get("status") != "success":
                # script stderr may contain paths or tokens; keep details in the server log only
                log.error("load script failed: %s", str(data.get("error"))[:2000])
                data = {"status": "error", "script": data.get("script"),
                        "error": "Script failed. See the server log for details."}
            if event == "stocks_list" and isinstance(data, dict) and data.get("error"):
                data = {"stocks": data.get("stocks", []), "error": "Could not load stock list."}
            socketio.emit(event, data, to=browser_sid)
        return handler

    for ev in ("analysis_result", "stocks_list", "stocks_selected", "load_data_result"):
        c.on(ev, forward(ev))

    @c.on("disconnect")
    def _backend_gone():
        socketio.emit("backend_status", {"connected": False}, to=browser_sid)

    c.connect(BACKEND_URL, transports=["websocket", "polling"], wait_timeout=20)
    return c


@socketio.on("connect")
def sio_connect(auth=None):
    sess = current_session()
    if sess is None:
        log.info("socket refused: not logged in ip=%s", client_ip())
        return False
    origin = request.headers.get("Origin")
    if origin is not None and origin.rstrip("/") not in allowed_origins():
        log.info("socket refused: bad origin")
        return False
    token = (auth or {}).get("csrf") if isinstance(auth, dict) else None
    if not token or not hmac.compare_digest(str(token), sess["csrf"]):
        log.info("socket refused: bad csrf")
        return False
    browser_sid = request.sid
    try:
        bridge = _make_bridge(browser_sid)
    except Exception:
        log.exception("cannot connect to backend socket")
        return False
    with bridges_lock:
        bridges[browser_sid] = bridge
        bridge_owner[browser_sid] = sess["sid"]
    emit("backend_status", {"connected": True})


@socketio.on("disconnect")
def sio_disconnect():
    with bridges_lock:
        bridge = bridges.pop(request.sid, None)
        bridge_owner.pop(request.sid, None)
    if bridge:
        try:
            bridge.disconnect()
        except Exception:
            pass


def _relay(event, data=None, heavy=False):
    browser_sid = request.sid
    if not _socket_session_ok(browser_sid):
        emit("auth_expired", {"error": "session expired"})
        socketio.server.disconnect(browser_sid)
        return
    if heavy and not heavy_rates.hit(browser_sid, HEAVY_LIMIT_PER_MIN, 60):
        emit("analysis_result" if event == "run_analysis" else "load_data_result",
             {"error": "Too many requests, please wait.", "status": "error"})
        return
    with bridges_lock:
        bridge = bridges.get(browser_sid)
    if not bridge or not bridge.connected:
        emit("backend_status", {"connected": False})
        return
    try:
        if data is None:
            bridge.emit(event)
        else:
            bridge.emit(event, data)
    except Exception:
        log.exception("relay failed")
        emit("backend_status", {"connected": False})


@socketio.on("get_stocks")
def sio_get_stocks(data=None):
    _relay("get_stocks")


@socketio.on("set_selected_stocks")
def sio_set_selected(data=None):
    selected = (data or {}).get("selected", []) if isinstance(data, dict) else []
    if not isinstance(selected, list) or len(selected) > 5000 or not all(isinstance(t, str) and len(t) <= 32 for t in selected):
        emit("stocks_selected", {"selected": [], "error": "invalid selection"})
        return
    _relay("set_selected_stocks", {"selected": selected})


@socketio.on("run_analysis")
def sio_run_analysis(data=None):
    data = data if isinstance(data, dict) else {}
    cmd = data.get("cmd")
    if cmd not in ANALYSIS_CMDS:
        emit("analysis_result", {"error": "Unsupported command"})
        return
    args_in = data.get("args") if isinstance(data.get("args"), dict) else {}
    args = {k: str(args_in.get(k, d))[:32] for k, d in
            (("startdate", "01/05/2015"), ("holdingPeriodYear", "0.25"),
             ("rollingYr", "5"), ("divTaxRate", "0.3"))}
    _relay("run_analysis", {"cmd": cmd, "args": args}, heavy=True)


@socketio.on("loadData")
def sio_load_data(data=None):
    script = (data or {}).get("script", "stock") if isinstance(data, dict) else "stock"
    if script not in SCRIPTS:
        emit("load_data_result", {"status": "error", "script": script, "error": "Unknown script"})
        return
    if script == "ibdata" and not ALLOW_IBDATA:
        emit("load_data_result", {"status": "error", "script": script,
                                  "error": "The ibdata script is disabled in the web app."})
        return
    _relay("loadData", {"script": script}, heavy=True)


def main():
    host = os.environ.get("OP_WEB_HOST", "127.0.0.1")
    port = int(os.environ.get("OP_WEB_PORT", "8080"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    socketio.run(app, host=host, port=port, debug=False, allow_unsafe_werkzeug=True)


if __name__ == "__main__":
    main()
