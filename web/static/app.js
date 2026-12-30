/* Web version of ui/Dashboard.py. Talks only to this web app's own origin;
   the web app forwards to the Flask backend after checking the login session. */
(function () {
  "use strict";
  const CSRF = document.querySelector('meta[name="csrf-token"]').content;
  const $ = (id) => document.getElementById(id);

  // ------------------------------------------------------------ helpers
  function el(tag, text, cls) {
    const e = document.createElement(tag);
    if (text !== undefined && text !== null) e.textContent = String(text);
    if (cls) e.className = cls;
    return e;
  }
  const num = (v) => { const n = Number(v); return Number.isFinite(n) ? n : 0; };
  const isNum = (v) => v !== null && v !== undefined && v !== "" && Number.isFinite(Number(v));
  const f2 = (v) => num(v).toFixed(2);
  const f4 = (v) => num(v).toFixed(4);

  async function api(path, opts) {
    opts = opts || {};
    const headers = Object.assign({ "Accept": "application/json" }, opts.headers || {});
    if (opts.method && opts.method !== "GET") {
      headers["X-CSRF-Token"] = CSRF;
      headers["Content-Type"] = "application/json";
    }
    const r = await fetch("/api/" + path, Object.assign({}, opts, { headers, credentials: "same-origin" }));
    if (r.status === 401) { window.location.href = "/login"; throw new Error("session expired"); }
    if (!r.ok) throw new Error("Failed to fetch " + path + " (HTTP " + r.status + ")");
    return r.json();
  }

  function setMsg(id, text, err) {
    const m = $(id); m.textContent = text || ""; m.classList.toggle("err", !!err);
  }

  function fillTable(table, headers, rows, opts) {
    opts = opts || {};
    table.replaceChildren();
    const thead = el("thead"), hr = el("tr");
    headers.forEach((h, j) => hr.appendChild(el("th", h, opts.textCols && opts.textCols.includes(j) ? "txt" : "")));
    thead.appendChild(hr); table.appendChild(thead);
    const tb = el("tbody");
    rows.forEach((row) => {
      const tr = el("tr", null, row.cls);
      row.cells.forEach((c, j) => {
        const td = el("td", null, opts.textCols && opts.textCols.includes(j) ? "txt" : "");
        if (c instanceof Node) td.appendChild(c); else td.textContent = c === null || c === undefined ? "" : String(c);
        tr.appendChild(td);
      });
      tb.appendChild(tr);
    });
    table.appendChild(tb);
  }

  // ------------------------------------------------------------ tabs
  document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === b));
    document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === "tab-" + b.dataset.tab));
  }));

  // ------------------------------------------------------------ data state
  const state = { positions: [], tangent: {}, betas: {}, risk: {}, riskTarget: {}, editing: false };

  async function refreshAll() {
    setMsg("alloc-msg", "Loading…");
    const get = async (p) => { try { return await api(p); } catch (e) { setMsg("alloc-msg", e.message, true); return null; } };
    const [pos, cov, bet, tan, risk, tanDetail] = await Promise.all([
      get("positions"), get("covariance"), get("betas"), get("tangent"), get("risk"), get("tangent_detail")]);
    if (Array.isArray(pos)) state.positions = pos;
    if (tan) state.tangent = tan;
    state.tangentDetail = tanDetail || {};
    if (bet) state.betas = bet;
    if (risk) { state.risk = risk.current || {}; state.riskTarget = risk.target || {}; }
    else { state.riskTarget = {}; }
    computeMetrics();
    renderAllocation();
    renderRisk();
    renderBeta();
    renderCovariance(cov);
    if ($("alloc-msg").textContent === "Loading…") setMsg("alloc-msg", "");
  }

  // Same calculations as PortfolioVisualizer._calculate_portfolio_metrics in the Qt app.
  function computeMetrics() {
    const df = state.positions;
    const total = df.reduce((s, r) => s + num(r.MarketValue), 0);
    df.forEach((r) => {
      r["PnL%"] = num(r.AvgCost) > 0 ? (num(r.Price) - num(r.AvgCost)) / num(r.AvgCost) * 100 : 0;
      r["UnrealizedPnL"] = num(r.MarketValue) - num(r.AvgCost) * num(r.Qty);
      r["CurrentWeight%"] = total > 0 ? num(r.MarketValue) / total * 100 : 0;
      const t = state.tangent && state.tangent[r.Ticker] !== undefined ? state.tangent[r.Ticker] : 0;
      r["TangentWeight%"] = state.tangent ? num(t) * 100 : 0;
      let target = r["TangentWeight%"] / 100;
      const inp = r.Input;
      if (inp !== null && inp !== undefined && String(inp).trim() !== "" && isNum(inp)) target = Number(inp) / 100;
      r["QtyToRebalance"] = (num(r.Price) > 0 && total > 0) ? target * total / num(r.Price) - num(r.Qty) : 0;
    });
  }

  // ------------------------------------------------------------ Allocation tab
  const PIE_COLORS = ["#4e79a7", "#f28e2b", "#e15759", "#76b7b2", "#59a14f", "#edc948", "#b07aa1", "#ff9da7", "#9c755f", "#bab0ac"];
  function drawPie(canvas, labels, values, title) {
    const ctx = canvas.getContext("2d");
    const W = canvas.width, H = canvas.height;
    ctx.clearRect(0, 0, W, H);
    ctx.fillStyle = "#1d2330"; ctx.font = "15px sans-serif"; ctx.textAlign = "center";
    ctx.fillText(title, W / 2, 22);
    const total = values.reduce((s, v) => s + Math.max(0, v), 0);
    if (!labels.length || total <= 0) {
      ctx.fillText(labels.length ? "All values are zero" : "No data", W / 2, H / 2); return;
    }
    const cx = W / 2 - 40, cy = H / 2 + 12, R = Math.min(W, H) / 2 - 60;
    let a = -Math.PI / 2;
    values.forEach((v, i) => {
      const frac = Math.max(0, v) / total;
      const a2 = a + frac * 2 * Math.PI;
      ctx.beginPath(); ctx.moveTo(cx, cy); ctx.arc(cx, cy, R, a, a2); ctx.closePath();
      ctx.fillStyle = PIE_COLORS[i % PIE_COLORS.length]; ctx.fill();
      ctx.strokeStyle = "#fff"; ctx.stroke();
      if (frac >= 0.01) {
        const mid = (a + a2) / 2;
        ctx.fillStyle = "#111"; ctx.font = "12px sans-serif";
        ctx.fillText((frac * 100).toFixed(1) + "%", cx + Math.cos(mid) * R * 0.68, cy + Math.sin(mid) * R * 0.68 + 4);
      }
      a = a2;
    });
    ctx.textAlign = "left"; ctx.font = "12px sans-serif";
    labels.forEach((l, i) => {
      const y = 44 + i * 17;
      ctx.fillStyle = PIE_COLORS[i % PIE_COLORS.length]; ctx.fillRect(W - 78, y - 9, 11, 11);
      ctx.fillStyle = "#1d2330"; ctx.fillText(l, W - 62, y);
    });
  }

  function renderAllocation() {
    const df = state.positions;
    drawPie($("pie-allocation"), df.map((r) => r.Ticker), df.map((r) => num(r.MarketValue)), "Allocation by market value");
    const tk = Object.keys(state.tangent || {}).sort((a, b) => state.tangent[b] - state.tangent[a]);
    drawPie($("pie-tangent"), tk, tk.map((t) => num(state.tangent[t])), "Tangent portfolio weights");
    const reasonEl = $("tangent-reason");
    if (reasonEl) reasonEl.textContent = (state.tangentDetail && state.tangentDetail.reason) || "";

    const cols = ["Ticker", "MarketValue", "Qty", "Price", "AvgCost", "PnL%", "UnrealizedPnL",
      "CurrentWeight%", "TangentWeight%", "QtyToRebalance", "Position", "Input"];
    const rows = df.map((r) => {
      const input = el("input", null, "cell");
      input.type = "text";
      input.value = r.Input === "" || r.Input === null || r.Input === undefined ? "" : f2(r.Input);
      input.dataset.ticker = r.Ticker;
      input.setAttribute("aria-label", "Target weight for " + r.Ticker);
      input.addEventListener("change", () => onInputChanged(r.Ticker, input.value.trim()));
      return { cells: [r.Ticker, f2(r.MarketValue), String(Math.trunc(num(r.Qty))), f2(r.Price), f2(r.AvgCost),
        f2(r["PnL%"]) + "%", f4(r.UnrealizedPnL), f2(r["CurrentWeight%"]) + "%", f2(r["TangentWeight%"]) + "%",
        isNum(r.QtyToRebalance) ? String(Math.trunc(r.QtyToRebalance)) : "", r.Position, input] };
    });
    if (df.length) {
      const sum = (k) => df.reduce((s, r) => s + num(r[k]), 0);
      rows.push({ cls: "total", cells: ["TOTAL", f2(sum("MarketValue")), "", "", "", "", f4(sum("UnrealizedPnL")),
        f2(sum("CurrentWeight%")) + "%", f2(sum("TangentWeight%")) + "%", "", "", f2(sum("Input"))] });
    }
    fillTable($("portfolio-table"), cols, rows, { textCols: [0, 10] });
  }

  async function onInputChanged(ticker, value) {
    try {
      await api("update_input", { method: "POST", body: JSON.stringify({ Ticker: ticker, Input: value }) });
      await refreshAll();
    } catch (e) { setMsg("alloc-msg", "Failed to update Input for " + ticker + ": " + e.message, true); }
  }

  function renderRisk() {
    const m = state.risk || {};
    const keys = Object.keys(m);
    if (!keys.length) { fillTable($("risk-table"), ["Message"], [{ cells: ["No risk data"] }]); return; }
    const fmt = (v) => typeof v === "number" ? v.toFixed(4) : (v === null || v === undefined ? "" : String(v));
    const rows = keys.map((k) => ({ cells: [k, fmt(m[k]),
      state.riskTarget && k in state.riskTarget ? fmt(state.riskTarget[k]) : ""] }));
    fillTable($("risk-table"), ["Metric", "Value (Current)", "Value (Target Weight)"], rows, { textCols: [0] });
  }

  function setupAllocationControls() {
    ["0.25", "1", "2", "5", "10"].forEach((v) => { $("alloc-holding").appendChild(el("option", v)); $("alloc-rolling").appendChild(el("option", v)); });
    $("alloc-holding").value = "0.25"; $("alloc-rolling").value = "0.25";
    ["0.0", "0.15", "0.3"].forEach((v) => $("alloc-tax").appendChild(el("option", v)));
    $("alloc-enter").addEventListener("click", async () => {
      try {
        await api("update_params", { method: "POST", body: JSON.stringify({
          startdate: $("alloc-startdate").value, holdingPeriodYear: $("alloc-holding").value,
          rollingYr: $("alloc-rolling").value, divTaxRate: $("alloc-tax").value }) });
        await refreshAll();
      } catch (e) { setMsg("alloc-msg", e.message, true); }
    });
    $("alloc-refresh").addEventListener("click", refreshAll);
  }

  // ------------------------------------------------------------ Beta tab
  function renderBeta() {
    const b = state.betas || {};
    const tickers = Object.keys(b).filter((t) => t.toLowerCase() !== "portfolio");
    if (!tickers.length) { fillTable($("beta-table"), ["Message"], [{ cells: ["No beta data"] }]); return; }
    const pctOrMissing = (v) => isNum(v) ? (Number(v) * 100).toFixed(2) + "%" : "unavailable";
    const numOrMissing = (v, digits) => isNum(v) ? Number(v).toFixed(digits) : "unavailable";
    const rows = tickers.map((t) => ({ cells: [t, "SPY", numOrMissing(b[t].beta, 3),
      pctOrMissing(b[t].capm_er), pctOrMissing(b[t].alpha)] }));
    const p = b.portfolio || {};
    rows.push({ cls: "total", cells: ["Portfolio", "-", numOrMissing(p.beta, 3), "-", pctOrMissing(p.alpha)] });
    fillTable($("beta-table"), ["Ticker", "Market ETF", "Weighted Beta", "CAPM E[R]", "Alpha"], rows, { textCols: [0, 1] });
  }

  // ------------------------------------------------------------ covariance tab
  function coolwarm(t) {
    // approximation of matplotlib's coolwarm diverging map, t in [0, 1]
    const stops = [[59, 76, 192], [221, 221, 221], [180, 4, 38]];
    const [a, b, f] = t < 0.5 ? [stops[0], stops[1], t * 2] : [stops[1], stops[2], (t - 0.5) * 2];
    return a.map((c, i) => Math.round(c + (b[i] - c) * f));
  }

  function renderCovariance(cov) {
    if (!cov || !cov.matrix || !cov.tickers) {
      fillTable($("cov-table"), ["Message"], [{ cells: ["No covariance data"] }]); return;
    }
    const tk = cov.tickers, m = cov.matrix, hpr = cov.weighted_hpr || {};
    const flat = m.flat().map(Number);
    const vmin = Math.min(...flat), vmax = Math.max(...flat);
    fillTable($("cov-table"), [""].concat(tk), tk.map((rowT, i) => ({
      cells: [rowT].concat(tk.map((_, j) => {
        const v = Number(m[i][j]);
        const span = el("span", v.toExponential(2));
        span.dataset.v = v;
        return span;
      }))
    })), { textCols: [0] });
    const body = $("cov-table").querySelectorAll("tbody tr");
    body.forEach((tr) => tr.querySelectorAll("td").forEach((td) => {
      const s = td.querySelector("span"); if (!s) return;
      const t = vmax > vmin ? (Number(s.dataset.v) - vmin) / (vmax - vmin) : 0.5;
      const [r, g, b] = coolwarm(t);
      td.style.background = `rgb(${r},${g},${b})`;
      td.style.color = t > 0.85 || t < 0.12 ? "#fff" : "#111";
    }));
    fillTable($("hpr-table"), tk, [{ cells: tk.map((t) => num(hpr[t]).toFixed(6)) }]);
  }

  // ------------------------------------------------------------ Socket.IO
  let socket = null;
  let bucketMap = {};
  function setStatus(text, cls) { const s = $("conn-status"); s.textContent = text; s.className = "status " + (cls || ""); }

  function connectSocket() {
    socket = io({ auth: { csrf: CSRF }, withCredentials: true });
    socket.on("connect", () => { setStatus("Connected", "ok"); socket.emit("get_stocks"); });
    socket.on("disconnect", () => setStatus("Disconnected", "bad"));
    socket.on("connect_error", (err) => {
      setStatus("Not connected", "bad");
      if (/auth|refus|xhr poll error|unauthorized/i.test(err && err.message || "")) {
        fetch("/", { credentials: "same-origin", redirect: "manual" }).then((r) => {
          if (r.type === "opaqueredirect" || r.status === 401 || r.status === 302) window.location.href = "/login";
        }).catch(() => {});
      }
    });
    socket.on("backend_status", (d) => { if (d && d.connected === false) setStatus("Backend unavailable", "bad"); });
    socket.on("auth_expired", () => { window.location.href = "/login"; });

    socket.on("analysis_result", (data) => showAnalysis(data || {}));
    socket.on("stocks_list", (data) => {
      bucketMap = (data && data.stocks && !Array.isArray(data.stocks)) ? data.stocks : {};
      const sel = $("cfg-stock"); sel.replaceChildren(); sel.appendChild(el("option", "ALL"));
      Object.keys(bucketMap).forEach((b) => sel.appendChild(el("option", b)));
      Object.keys(bucketMap).forEach((b) => (bucketMap[b] || []).forEach((t) => sel.appendChild(el("option", t))));
    });
    socket.on("stocks_selected", (data) => {
      const list = $("cfg-selected"); list.replaceChildren();
      ((data && data.selected) || []).forEach((s) => list.appendChild(el("option", s)));
    });
    socket.on("load_data_result", (data) => {
      data = data || {};
      $("cfg-output").textContent = data.status === "success"
        ? `Script ${data.script} ran successfully:\n\n${data.output || ""}`
        : `Error running ${data.script || "?"}:\n\n${data.error || "Unknown error"}`;
    });
  }

  // ------------------------------------------------------------ Analyzer tab
  function setupAnalyzer() {
    ["div", "tangent", "o", "o_avg", "corr", "corr_3d", "ewm_corr_avg", "alpha", "alpha_avg",
      "beta_avg", "var", "ewm_var", "std", "std_avg"].forEach((c) => $("an-cmd").appendChild(el("option", c)));
    $("an-run").addEventListener("click", () => {
      if (!socket || !socket.connected) { setMsg("an-msg", "Not connected to server.", true); return; }
      setMsg("an-msg", "Running " + $("an-cmd").value + "…");
      $("an-run").disabled = true;
      socket.emit("run_analysis", { cmd: $("an-cmd").value, args: {
        startdate: $("an-startdate").value, holdingPeriodYear: $("an-holding").value,
        rollingYr: $("an-rolling").value, divTaxRate: $("an-tax").value } });
    });
  }

  function showAnalysis(data) {
    $("an-run").disabled = false;
    if (Array.isArray(data.selected) && data.selected.length && socket) {
      socket.emit("set_selected_stocks", { selected: data.selected });
    }
    const box = $("an-results"); box.replaceChildren();
    if (data.error) { setMsg("an-msg", "Error: " + data.error, true); return; }
    const images = data.images || {};
    const names = Object.keys(images);
    names.forEach((name) => {
      const b64 = images[name];
      if (typeof b64 !== "string" || !/^[A-Za-z0-9+/=\s]+$/.test(b64)) return;
      const fig = el("figure"); fig.appendChild(el("figcaption", name));
      const img = el("img"); img.src = "data:image/png;base64," + b64; img.alt = name;
      img.addEventListener("click", () => openViewer(name, img.src));
      fig.appendChild(img); box.appendChild(fig);
    });
    setMsg("an-msg", names.length ? "Done: " + names.length + " chart(s)." : "Done: no charts returned.");
  }

  function openViewer(name, src) {
    $("viewer-title").textContent = name; $("viewer-img").src = src; $("viewer").classList.remove("hidden");
  }
  $("viewer-close").addEventListener("click", () => $("viewer").classList.add("hidden"));

  // ------------------------------------------------------------ Config tab
  function setupConfig() {
    const scripts = ["stock", "div"];
    if (document.body.dataset.allowIbdata === "1") scripts.push("ibdata");
    scripts.forEach((s) => $("cfg-script").appendChild(el("option", s)));
    $("cfg-add").addEventListener("click", () => {
      const selected = $("cfg-stock").value;
      const current = Array.from($("cfg-selected").options).map((o) => o.value);
      const add = (t) => { if (!current.includes(t)) current.push(t); };
      if (selected === "ALL") Object.values(bucketMap).forEach((ts) => (ts || []).forEach(add));
      else if (Object.prototype.hasOwnProperty.call(bucketMap, selected)) (bucketMap[selected] || []).forEach(add);
      else if (selected) add(selected);
      if (socket) socket.emit("set_selected_stocks", { selected: current });
    });
    $("cfg-remove").addEventListener("click", () => {
      const remaining = Array.from($("cfg-selected").options).filter((o) => !o.selected).map((o) => o.value);
      if (socket) socket.emit("set_selected_stocks", { selected: remaining });
    });
    $("cfg-run").addEventListener("click", () => {
      if (socket) { $("cfg-output").textContent = "Running…"; socket.emit("loadData", { script: $("cfg-script").value }); }
    });
  }

  // ------------------------------------------------------------ Decisions tab
  function renderDataStatus(status) {
    const box = $("pm-data-status");
    box.replaceChildren();
    if (!status) {
      box.appendChild(el("p", "No data status.", "msg err"));
      return;
    }
    const table = el("table");
    const rows = [
      ["Backend", status.backend || "unknown"],
      ["Cassandra", status.cassandra || "unknown"],
      ["Cassandra host", status.cassandra_host || ""],
      ["Daily price rows", status.daily_price_rows],
      ["Portfolio rows", status.portfolio_rows],
      ["Fundamental rows", status.fundamental_rows],
      ["Event rows", status.event_rows],
      ["News rows", status.news_rows],
      ["Unit rows", status.unit_rows],
      ["Intraday rows", status.intraday_rows],
      ["Price tickers", (status.price_tickers || []).join(", ")],
      ["Last data job", status.last_job ? (status.last_job.job_id + " · " + status.last_job.status + " · " + status.last_job.finished_at) : "none"],
    ].map((pair) => ({ cells: pair }));
    fillTable(table, ["Item", "Value"], rows, { textCols: [0, 1] });
    box.appendChild(table);
  }

  async function refreshDataStatus() {
    try {
      const status = await api("data_status");
      renderDataStatus(status);
      setMsg("pm-status", "Backend connected to Cassandra. Price tickers: " + ((status.price_tickers || []).join(", ") || "none"));
    } catch (e) {
      setMsg("pm-status", "Data status failed: " + e.message, true);
    }
  }

  function renderDecision(run) {
    const box = $("pm-result");
    box.replaceChildren();
    if (!run || !run.package) {
      box.appendChild(el("p", "No decision run yet.", "muted"));
      return;
    }
    const pkg = run.package;
    const summary = el("div", null, "decision-summary");
    summary.appendChild(el("p", "Run " + run.run_id + " · scenario " + (run.scenario || pkg.scenario) + " · terminal state " + pkg.terminal_state));
    summary.appendChild(el("p", "Artifact version " + (pkg.artifact_version || run.verified_version || "") + " · data source " + (pkg.data_source || "")));
    const port = pkg.portfolio || {};
    summary.appendChild(el("p", "Current risk large: " + String(port.current_risk_large) +
      " · rebalance " + (port.rebalance_cadence || "n/a") +
      " · size " + (port.rebalance_size_pct == null ? "n/a" : port.rebalance_size_pct + "%") +
      " · buy " + ((port.quarterly_buy_recommendations || []).join(", ") || "none") +
      " · sell/reduce " + ((((pkg.decision_cards || []).filter((c) => c.action === "reduce" || c.action === "remove").map((c) => c.ticker)).join(", ")) || "none")));
    box.appendChild(summary);

    const cards = pkg.decision_cards || [];
    const table = el("table");
    fillTable(table, ["Ticker", "Action", "Current %", "Suggested %", "Price", "Fair value", "Method", "10y return", "Growth", "Confidence", "Monthly risk %", "Thesis changed", "Rationale"],
      cards.map((c) => ({
        cells: [
          c.ticker, c.action, c.current_weight_pct, c.suggested_weight_pct, c.price,
          c.valuation && c.valuation.fair_value != null ? c.valuation.fair_value : ((c.valuation && c.valuation.diagnostic_fair_value != null) ? ("unavailable; diagnostic " + c.valuation.diagnostic_fair_value) : ((c.valuation && c.valuation.reason) || "unavailable")),
          c.valuation && c.valuation.method || "",
          c.valuation && c.valuation.ten_year_return && c.valuation.ten_year_return.annualized_return != null ? (c.valuation.ten_year_return.annualized_return * 100).toFixed(2) + "%" : "",
          c.valuation && c.valuation.realizable_growth && c.valuation.realizable_growth.start_growth != null ? (c.valuation.realizable_growth.start_growth * 100).toFixed(2) + "%" : "",
          c.valuation && c.valuation.confidence ? c.valuation.confidence.label : "",
          c.monthly_risk_pct, String(c.thesis_changed), c.rationale || "",
        ],
      })), { textCols: [0, 1, 6, 9, 10, 12] });
    box.appendChild(el("h3", "Decision cards"));
    const wrap = el("div", null, "scroll");
    wrap.appendChild(table);
    box.appendChild(wrap);

    box.appendChild(el("h3", "Checks"));
    const checks = el("ul");
    (pkg.checks || []).forEach((chk) => {
      checks.appendChild(el("li", (chk.passed ? "PASS " : "FAIL ") + chk.name + " · version " + chk.artifact_version + " · " + (chk.detail || "")));
    });
    box.appendChild(checks);

    box.appendChild(el("h3", "Caveats"));
    const caveats = el("ul");
    (pkg.caveats || []).forEach((c) => caveats.appendChild(el("li", c)));
    box.appendChild(caveats);

    if ((pkg.unresolved_defects || []).length) {
      box.appendChild(el("h3", "Unresolved defects"));
      const defs = el("ul");
      pkg.unresolved_defects.forEach((d) => defs.appendChild(el("li", (d.code || "") + ": " + (d.message || JSON.stringify(d)))));
      box.appendChild(defs);
    }

    if (run.trace && run.trace.length) {
      box.appendChild(el("h3", "Trace"));
      const pre = el("pre", run.trace.map((t) => t.event + " " + JSON.stringify(t.data || {})).join("\n"));
      box.appendChild(pre);
    }
  }

  async function runDecision() {
    setMsg("pm-status", "Running decision job…");
    $("pm-run").disabled = true;
    try {
      const result = await api("pm/run", { method: "POST", body: JSON.stringify({ scenario: $("pm-scenario").value }) });
      const latest = await api("pm/latest");
      renderDecision(latest.run_id ? latest : { run_id: result.run_id, scenario: result.scenario, package: result.package, verified_version: result.verified_version, trace: [] });
      setMsg("pm-status", "Decision finished: " + result.terminal_state);
    } catch (e) {
      setMsg("pm-status", "Decision run failed: " + e.message, true);
    } finally {
      $("pm-run").disabled = false;
    }
  }

  function renderPaper(history) {
    const box = $("pm-paper");
    box.replaceChildren();
    box.appendChild(el("h3", "Paper operating loop"));
    if (!history || (!(history.fills || []).length && !(history.reviews || []).length)) {
      box.appendChild(el("p", "No paper execution history yet.", "muted"));
      return;
    }
    const review = (history.reviews || [])[(history.reviews || []).length - 1];
    if (review) {
      box.appendChild(el("p", "Quarter end " + review.quarter_end +
        " · paper return " + review.paper_return +
        " · market return " + review.market_return +
        " · paper Sharpe " + review.paper_sharpe +
        " · market Sharpe " + review.market_sharpe +
        " · beat market " + String(review.beat_market) +
        " · improvement triggered " + String(review.improvement_triggered)));
      if (review.before && review.after) {
        box.appendChild(el("p", "Before " + review.before.platform_version +
          " · paper return " + review.before.paper_return +
          " · paper Sharpe " + review.before.paper_sharpe +
          " · SPY return " + review.before.market_return +
          " · SPY Sharpe " + review.before.market_sharpe));
        box.appendChild(el("p", "After " + review.after.platform_version +
          " · paper return " + review.after.paper_return +
          " · paper Sharpe " + review.after.paper_sharpe +
          " · SPY return " + review.after.market_return +
          " · SPY Sharpe " + review.after.market_sharpe));
      }
      if (review.candidate) {
        box.appendChild(el("p", "Candidate " + review.candidate.platform_version +
          " · paper return " + review.candidate.paper_return +
          " · paper Sharpe " + review.candidate.paper_sharpe +
          " · worse than previous " + String(review.regressed_versus_previous)));
      }
      if (review.improvement && review.improvement.cause) {
        box.appendChild(el("p", "Diagnosed cause: " + review.improvement.cause));
        if (review.improvement.applied_change) {
          box.appendChild(el("p", "Applied change: " + review.improvement.applied_change));
        }
      }
    }
    const fills = history.fills || [];
    const table = el("table");
    fillTable(table, ["Time", "Ticker", "Side", "Qty", "Price", "Reason"],
      fills.slice(-20).map((f) => ({ cells: [f.filled_at, f.ticker, f.side, f.qty, f.price, f.reason] })),
      { textCols: [0, 1, 2, 5] });
    const wrap = el("div", null, "scroll");
    wrap.appendChild(table);
    box.appendChild(wrap);
    const marks = history.marks || [];
    if (marks.length) {
      const last = marks[marks.length - 1];
      box.appendChild(el("p", "Latest mark " + last.as_of + " · NAV " + last.nav + " · cash " + last.cash +
        (last.price_source ? " · price source " + last.price_source : "")));
      const priced = (last.holdings || []).filter((h) => h.price != null).slice(0, 8);
      if (priced.length) {
        box.appendChild(el("p", priced.map((h) => h.ticker + " close " + h.price +
          (h.close_date ? " on " + h.close_date : "") +
          (h.close_source ? " from " + h.close_source : "")).join(" · ")));
      }
    }
  }

  async function runPaperLoop() {
    setMsg("pm-status", "Running paper operating loop…");
    $("pm-paper-run").disabled = true;
    try {
      await api("pm/paper/run", { method: "POST", body: JSON.stringify({ weeks: 13 }) });
      const history = await api("pm/paper/latest");
      renderPaper(history);
      setMsg("pm-status", "Paper operating loop finished.");
    } catch (e) {
      setMsg("pm-status", "Paper loop failed: " + e.message, true);
    } finally {
      $("pm-paper-run").disabled = false;
    }
  }

  function fieldValue(fields, name) {
    const item = (fields || {})[name];
    if (!item) return "";
    if (item.value === null || item.value === undefined) return "missing";
    return item.value;
  }

  function latestFy(fields, seriesName) {
    const rows = (((fields || {})[seriesName] || {}).value) || [];
    return rows.length ? rows[rows.length - 1] : null;
  }

  function statementCell(fields, name) {
    const fyName = name === "revenue" ? "revenue_fy" : name === "operating_cash_flow" ? "operating_cash_flow_fy" : null;
    const fy = fyName ? latestFy(fields, fyName) : null;
    const item = (fields || {})[name] || {};
    if (fy && fy.value != null && (!item.end || String(fy.end || "") > String(item.end || ""))) {
      return { value: fy.value, end: fy.end || "", form: fy.form || "", filed: fy.filed || "" };
    }
    return {
      value: item.value != null ? item.value : "missing",
      end: item.end || "",
      form: item.form || "",
      filed: item.filed || "",
    };
  }

  function renderRetrieveResult(box, result) {
    box.replaceChildren();
    const pkg = (result && result.package) || {};
    const stored = pkg.stored || {};
    const price = stored.price || {};
    const fundamental = stored.fundamental || {};
    box.appendChild(el("p", "Ticker " + (result.ticker || pkg.ticker || "") +
      " · terminal " + (result.terminal_state || pkg.terminal_state || "") +
      " · program retrieve, not an agent copy"));
    box.appendChild(el("p", "Stored close " + (price.close != null ? price.close : "missing") +
      " on " + (price.date || "") +
      " · source " + (price.source || "missing") +
      " · as of " + (price.as_of || "missing")));
    box.appendChild(el("p", "Stored fundamental source " + (fundamental.source || "missing") +
      " · URL " + (fundamental.source_url || "missing") +
      " · as of " + (fundamental.as_of || "missing") +
      " · entity " + (fundamental.entity || "")));
    const fields = fundamental.fields || {};
    const table = el("table");
    fillTable(table, ["Field", "Value", "Period end", "Form"],
      ["revenue", "net_income", "equity", "assets", "cash", "debt", "operating_cash_flow", "eps_diluted", "shares_outstanding"].map((name) => {
        const cell = statementCell(fields, name);
        return { cells: [name, cell.value, cell.end, cell.form] };
      }), { textCols: [0, 2, 3] });
    const wrap = el("div", null, "scroll");
    wrap.appendChild(table);
    box.appendChild(wrap);
    if ((fundamental.missing_fields || []).length) {
      box.appendChild(el("p", "Missing fields: " + fundamental.missing_fields.join(", "), "muted"));
    }
    if ((stored.units || []).length) {
      box.appendChild(el("h3", "Stored unit rows"));
      const units = el("table");
      fillTable(units, ["Period", "Production", "Deliveries", "Source", "As of"],
        stored.units.map((row) => ({
          cells: [row.period_end, row.production, row.deliveries, row.source, row.as_of],
        })), { textCols: [0, 3, 4] });
      box.appendChild(units);
    }
  }

  async function runRetrieve() {
    const ticker = ($("pm-retrieve-ticker").value || "").trim();
    setMsg("pm-retrieve-status", "Retrieving " + ticker + " from the fixed free sources…");
    $("pm-retrieve-btn").disabled = true;
    try {
      const result = await api("pm/retrieve", { method: "POST", body: JSON.stringify({ ticker, mode: "retrieve" }) });
      renderRetrieveResult($("pm-retrieve-result"), result);
      setMsg("pm-retrieve-status", "Retrieve finished: " + result.terminal_state);
    } catch (e) {
      setMsg("pm-retrieve-status", "Retrieve failed: " + e.message, true);
    } finally {
      $("pm-retrieve-btn").disabled = false;
    }
  }

  function renderStatements(result) {
    const box = $("stmt-result");
    box.replaceChildren();
    const pkg = result.package || result;
    const statements = pkg.statements || result.statements || {};
    const analysis = pkg.analysis || result.analysis || {};
    const stored = pkg.stored || result.stored || {};
    box.appendChild(el("p", "Ticker " + (pkg.ticker || result.ticker || "") +
      " · source " + (statements.source || analysis.source || "missing") +
      " · URL " + (statements.source_url || analysis.source_url || "missing") +
      " · as of " + (statements.as_of || analysis.as_of || "missing")));
    if (stored.price) {
      box.appendChild(el("p", "Stored close " + stored.price.close +
        " on " + stored.price.date +
        " · source " + stored.price.source +
        " · as of " + stored.price.as_of));
    }
    const fields = statements.fields || {};
    const organized = analysis.statements || {};
    const show = (v) => (v === null || v === undefined ? "missing" : v);
    box.appendChild(el("h3", "Income statement"));
    const income = ((organized.income_statement || {}).periods) || [];
    const incomeTable = el("table");
    fillTable(incomeTable, ["Period end", "Revenue", "Operating income", "Net income", "Diluted EPS", "Filed"],
      income.map((row) => ({ cells: [row.end, show(row.revenue), show(row.operating_income), show(row.net_income), show(row.eps_diluted), row.filed || ""] })),
      { textCols: [0, 5] });
    box.appendChild(incomeTable);

    box.appendChild(el("h3", "Balance sheet"));
    const balance = ((organized.balance_sheet || {}).periods) || [];
    const balanceTable = el("table");
    fillTable(balanceTable, ["Period end", "Assets", "Equity", "Cash", "Debt", "Filed"],
      balance.map((row) => ({ cells: [row.end, show(row.assets), show(row.equity), show(row.cash), show(row.debt), row.filed || ""] })),
      { textCols: [0, 5] });
    box.appendChild(balanceTable);
    const latestBalance = (organized.balance_sheet || {}).latest || {};
    box.appendChild(el("p", "Latest stored balance sheet · assets " + show(latestBalance.assets) +
      " · equity " + show(latestBalance.equity) +
      " · cash " + show(latestBalance.cash) +
      " · debt " + show(latestBalance.debt) +
      " · shares " + show(latestBalance.shares_outstanding)));

    box.appendChild(el("h3", "Cash flow statement"));
    const cashflow = ((organized.cash_flow || {}).periods) || [];
    const cashTable = el("table");
    fillTable(cashTable, ["Period end", "Operating cash flow", "Capex", "Free cash flow", "Filed"],
      cashflow.map((row) => ({ cells: [row.end, show(row.operating_cash_flow), show(row.capex), show(row.free_cash_flow), row.filed || ""] })),
      { textCols: [0, 4] });
    box.appendChild(cashTable);

    box.appendChild(el("h3", "Analysis"));
    const analysisTable = el("table");
    fillTable(analysisTable, ["Metric", "Value"], [
      { cells: ["Revenue", analysis.revenue != null ? analysis.revenue : "missing"] },
      { cells: ["Net income", analysis.net_income != null ? analysis.net_income : "missing"] },
      { cells: ["Free cash flow", analysis.free_cash_flow != null ? analysis.free_cash_flow : "missing"] },
      { cells: ["FCF margin", analysis.fcf_margin != null ? analysis.fcf_margin : "missing"] },
      { cells: ["Revenue growth", analysis.revenue_growth != null ? analysis.revenue_growth : "missing"] },
      { cells: ["Debt", analysis.debt != null ? analysis.debt : "missing"] },
      { cells: ["SIC", analysis.sic || statements.sic || "missing"] },
    ], { textCols: [0] });
    box.appendChild(analysisTable);
    if ((analysis.missing_fields || []).length) {
      box.appendChild(el("p", "Missing fields: " + analysis.missing_fields.join(", "), "muted"));
    }
    if (analysis.debt_search && analysis.debt_search.reason) {
      box.appendChild(el("p", analysis.debt_search.reason, "muted"));
    }
  }

  async function downloadStatements() {
    const ticker = ($("stmt-ticker").value || "").trim();
    setMsg("stmt-status", "Downloading " + ticker + " financial statements…");
    $("stmt-download").disabled = true;
    try {
      const result = await api("pm/retrieve", { method: "POST", body: JSON.stringify({ ticker, mode: "statements" }) });
      renderStatements(result);
      setMsg("stmt-status", "Download finished: " + result.terminal_state + ". Stored source and as-of time are shown below.");
    } catch (e) {
      setMsg("stmt-status", "Download failed: " + e.message, true);
    } finally {
      $("stmt-download").disabled = false;
    }
  }

  function renderValuation(result) {
    const box = $("val-result");
    box.replaceChildren();
    const pkg = result.package || result;
    const valued = pkg.valuation_result || result;
    const valuation = valued.valuation || pkg.valuation || {};
    const price = valued.price || pkg.price || {};
    box.appendChild(el("p", "Ticker " + (valued.ticker || pkg.ticker || "") +
      " · refetched " + String(valued.refetched === true || pkg.refetched === true) +
      " · stored price source " + (price.source || "missing") +
      " · price as of " + (price.as_of || "missing")));
    box.appendChild(el("p", "Fundamental source " + (valued.fundamental_source || "missing") +
      " · URL " + (valued.fundamental_source_url || "missing") +
      " · as of " + (valued.fundamental_as_of || "missing")));
    if (valued.reason && !valuation.method) {
      box.appendChild(el("p", valued.reason, "msg err"));
      return;
    }
    const industry = valuation.industry || {};
    box.appendChild(el("p", "Sector " + (industry.label || industry.primary || "missing") +
      (industry.sic ? " · SIC " + industry.sic : "") +
      (industry.sic_description ? " · " + industry.sic_description : "")));
    if (industry.reason) box.appendChild(el("p", industry.reason, "muted"));
    const choice = valued.choice || pkg.choice || {};
    const chosenFamilies = (industry.families || []).length && (industry.reason || "").includes("Valuation tab")
      ? industry.families
      : (choice.families || []);
    box.appendChild(el("p", "Chosen industries " + (chosenFamilies.length ? chosenFamilies.join(" + ") : "SIC default") +
      " · selected models " + (((valuation.combination_rules || {}).selected_models || []).length ? valuation.combination_rules.selected_models.join(", ") : "sector default")));
    box.appendChild(el("p", "Market close " + (price.close != null ? price.close : "missing") +
      " · displayed estimate " + (valuation.displayed_estimate != null ? valuation.displayed_estimate : "unavailable") +
      " · trade fair value " + (valuation.fair_value != null ? valuation.fair_value : "unavailable") +
      " · reliable for trade " + String(!!valuation.reliable_for_trade)));
    if (valuation.estimate_explanation) box.appendChild(el("p", valuation.estimate_explanation));
    if (valuation.trade_note) box.appendChild(el("p", valuation.trade_note, "muted"));
    else if (valuation.reason) box.appendChild(el("p", valuation.reason, "muted"));
    if (valuation.wacc) {
      box.appendChild(el("p", "WACC " + valuation.wacc.wacc +
        " · cost of equity " + valuation.wacc.cost_of_equity +
        " · beta " + ((valuation.inputs || {}).beta) +
        " · risk-free " + ((valuation.inputs || {}).risk_free_pct) +
        " · ERP " + valuation.wacc.erp));
    }
    const rules = valuation.combination_rules || {};
    if (rules.rule) {
      box.appendChild(el("h3", "Combination rules"));
      box.appendChild(el("p", rules.rule));
      const weights = rules.applied_weights || rules.weights || valuation.model_weights || {};
      const weightText = Object.keys(weights).map((name) => name + " " + Number(weights[name]).toFixed(2)).join(" · ");
      box.appendChild(el("p", "Applied weights: " + (weightText || "none")));
    }
    const models = valuation.models || {};
    const modelTable = el("table");
    fillTable(modelTable, ["Model", "OK", "Price per share", "Reason"],
      Object.keys(models).map((name) => ({
        cells: [name, String(!!models[name].ok), models[name].price_per_share != null ? models[name].price_per_share : "", models[name].reason || ""],
      })), { textCols: [0, 1, 3] });
    box.appendChild(el("h3", "Valuation models"));
    box.appendChild(modelTable);

    const selectedModels = ((valuation.combination_rules || {}).selected_models) || [];
    const useModel = (name) => !selectedModels.length || selectedModels.includes(name);
    const growthYears = useModel("fcff_dcf") ? ((models.fcff_dcf || {}).years || []) : (useModel("unit_dcf") ? ((models.unit_dcf || {}).years || []) : []);
    if (growthYears.length) {
      box.appendChild(el("h3", "Projected free cash flow and growth"));
      const yearTable = el("table");
      fillTable(yearTable, ["Year", "Growth", "Free cash flow", "Present value"],
        growthYears.map((row) => ({ cells: [row.year, row.growth, row.fcf, row.pv_fcf] })),
        { textCols: [] });
      box.appendChild(yearTable);
    }
    const riYears = useModel("residual_income") ? ((models.residual_income || {}).years || []) : [];
    if (riYears.length) {
      box.appendChild(el("h3", "Projected residual income"));
      const riTable = el("table");
      fillTable(riTable, ["Year", "Book equity", "ROE", "Residual income"],
        riYears.map((row) => ({ cells: [row.year, row.book, row.roe, row.residual_income] })),
        { textCols: [] });
      box.appendChild(riTable);
    }
    const steady = valuation.steady_business || {};
    const growth = valuation.realizable_growth || {};
    const unrealized = valuation.unrealized_potential || {};
    box.appendChild(el("h3", "Steady business, achievable growth, and unrealized potential"));
    box.appendChild(el("p", "Steady existing business " + (!useModel("steady_business") ? "not selected" : (steady.ok ? steady.price_per_share : (steady.reason || "missing")))));
    box.appendChild(el("p", "Achievable growth start " + (growth.start_growth != null ? growth.start_growth : "missing") +
      " · revenue CAGR " + (growth.revenue_cagr != null ? growth.revenue_cagr : "missing") +
      " · " + (growth.fade || "")));
    box.appendChild(el("p", "Unrealized potential " + (unrealized.available ? unrealized.value : (unrealized.reason || "not included"))));
    const ten = valuation.ten_year_return || {};
    box.appendChild(el("h3", "10-year forward return"));
    box.appendChild(el("p", ten.ok
      ? ("Total " + ten.total_return + " · annualized " + ten.annualized_return + " · " + (ten.assumption || ""))
      : (ten.reason || "missing")));
    const peer = models.ev_ebitda || {};
    box.appendChild(el("h3", "Peer comparison"));
    if (peer.ok) {
      box.appendChild(el("p", "Peer EV/EBITDA estimate " + peer.price_per_share +
        " · median multiple " + peer.peer_median_multiple +
        " · source " + (peer.source || "missing") +
        " · as of " + (peer.as_of || "missing")));
      if ((peer.peers || []).length) {
        box.appendChild(el("p", peer.peers.map((row) => row.ticker + " " + row.enterprise_to_ebitda).join(" · ")));
      }
    } else {
      box.appendChild(el("p", peer.reason || "Peer EV/EBITDA was not stored during download.", "muted"));
    }
    if ((valuation.missing_fields || valued.missing_fields || []).length) {
      box.appendChild(el("p", "Missing: " + (valuation.missing_fields || valued.missing_fields).join(", "), "muted"));
    }
  }

  function checkedValues(name) {
    return Array.from(document.querySelectorAll('input[name="' + name + '"]:checked')).map((box) => box.value);
  }

  function setChecked(name, values) {
    const wanted = new Set(values || []);
    document.querySelectorAll('input[name="' + name + '"]').forEach((box) => { box.checked = wanted.has(box.value); });
  }

  async function loadValuationChoice() {
    const ticker = ($("val-ticker").value || "").trim();
    if (!ticker) return;
    try {
      const choice = await api("pm/valuation_choice?ticker=" + encodeURIComponent(ticker));
      setChecked("val-family", choice.families || []);
      setChecked("val-model", choice.models || []);
    } catch (e) {
      setChecked("val-family", []);
      setChecked("val-model", []);
    }
  }

  async function runValuation(save) {
    const ticker = ($("val-ticker").value || "").trim();
    const families = checkedValues("val-family");
    const models = checkedValues("val-model");
    setMsg("val-status", "Valuing " + ticker + " from stored downloaded data…");
    $("val-run").disabled = true;
    if ($("val-save")) $("val-save").disabled = true;
    try {
      const result = await api("pm/retrieve", { method: "POST", body: JSON.stringify({
        ticker, mode: "valuation", families, models, save: !!save,
      }) });
      renderValuation(result);
      setMsg("val-status", "Valuation finished: " + result.terminal_state + ". Stored data was used; nothing was refetched." + (save ? " Choice saved for " + ticker + "." : ""));
    } catch (e) {
      setMsg("val-status", "Valuation failed: " + e.message, true);
    } finally {
      $("val-run").disabled = false;
      if ($("val-save")) $("val-save").disabled = false;
    }
  }

  function setupStatements() {
    $("stmt-download").addEventListener("click", downloadStatements);
  }

  function setupValuation() {
    $("val-run").addEventListener("click", () => runValuation(false));
    $("val-save").addEventListener("click", () => runValuation(true));
    $("val-sic-default").addEventListener("click", () => setChecked("val-family", []));
    $("val-model-default").addEventListener("click", () => setChecked("val-model", []));
    $("val-ticker").addEventListener("change", loadValuationChoice);
    $("val-ticker").addEventListener("blur", loadValuationChoice);
  }

  function setupDecisions() {
    $("pm-refresh-status").addEventListener("click", refreshDataStatus);
    $("pm-run").addEventListener("click", runDecision);
    $("pm-paper-run").addEventListener("click", runPaperLoop);
    $("pm-retrieve-btn").addEventListener("click", runRetrieve);
    refreshDataStatus();
    api("pm/latest").then((latest) => { if (latest && latest.package) renderDecision(latest); }).catch(() => {});
    api("pm/paper/latest").then((history) => renderPaper(history)).catch(() => {});
    refreshDebtStatus();
    refreshUnitPath();
    refreshIntradayRisk();
  }

  async function refreshDebtStatus() {
    const box = $("pm-debt");
    if (!box) return;
    box.replaceChildren();
    box.appendChild(el("h3", "BRK-B debt"));
    try {
      const data = await api("fundamentals?tickers=BRK-B");
      const row = data["BRK-B"] || {};
      const fields = row.fields || {};
      const debt = fields.debt;
      const search = fields.debt_search || {};
      box.appendChild(el("p", "Stored debt " + (debt && debt.value != null ? debt.value : "missing") +
        " · source " + (row.source || "") +
        " · as of " + (row.as_of || "") +
        " · residual income uses debt " + String(search.residual_income_uses_debt)));
      if (search.reason) box.appendChild(el("p", search.reason, "muted"));
    } catch (e) {
      box.appendChild(el("p", "Debt status failed: " + e.message, "msg error"));
    }
  }

  async function refreshUnitPath() {
    const box = $("pm-units");
    if (!box) return;
    box.replaceChildren();
    box.appendChild(el("h3", "Workbook unit path"));
    try {
      const data = await api("unit_path?refresh=0");
      box.appendChild(el("p", data.summary || "Unit path status unavailable."));
      const table = el("table");
      fillTable(table, ["Ticker", "Latest quarter", "Quarter production", "Quarter deliveries", "Annual base units", "Annual base year", "FCF per unit", "Unit fair value", "Status", "Source", "As of"],
        (data.rows || []).map((row) => ({
          cells: [row.ticker, row.period_end, row.production, row.deliveries, row.annual_base_units, row.annual_base_year, row.fcf_per_unit, row.unit_fair_value, row.status, row.source, row.as_of],
        })), { textCols: [0, 1, 5, 8, 9, 10] });
      box.appendChild(table);
      const recon = data.workbook_reconciliation || {};
      const live = data.live_window || {};
      box.appendChild(el("p", "Workbook inputs: growth " + recon.workbook_growth +
        " · WACC " + recon.wacc +
        " · reproduced V65 " + recon.reproduced_v65 +
        " · cached V65 " + recon.cached_v65 +
        " · WACC cap applied " + String(recon.wacc_cap_applied)));
      box.appendChild(el("p", "Live sourced window: growth " + live.production_growth +
        " · WACC " + live.wacc +
        " · beta " + live.beta +
        " · risk-free " + live.risk_free));
    } catch (e) {
      box.appendChild(el("p", "Unit path failed: " + e.message, "msg error"));
    }
  }

  async function refreshIntradayRisk() {
    const box = $("pm-intraday");
    if (!box) return;
    box.replaceChildren();
    box.appendChild(el("h3", "Intraday risk"));
    box.appendChild(el("p", "Separate from daily risk. Uses free 5-minute bars, not daily closes.", "muted"));
    try {
      const data = await api("intraday_risk?refresh=0");
      const table = el("table");
      fillTable(table, ["Ticker", "Bars", "Last intraday", "Realized vol %", "Session move %", "Source", "As of"],
        (data.rows || []).map((row) => ({
          cells: [row.ticker, row.bar_count, row.last_close, row.realized_vol_pct, row.session_move_pct, row.source, row.as_of || row.reason],
        })), { textCols: [0, 5, 6] });
      box.appendChild(table);
    } catch (e) {
      box.appendChild(el("p", "Intraday risk failed: " + e.message, "msg error"));
    }
  }

  // ------------------------------------------------------------ start
  setupAllocationControls();
  setupAnalyzer();
  setupConfig();
  setupDecisions();
  setupStatements();
  setupValuation();
  $("beta-refresh").addEventListener("click", refreshAll);
  $("cov-refresh").addEventListener("click", refreshAll);
  connectSocket();
  refreshAll();
  window.__opState = state; // used by automated checks
})();
