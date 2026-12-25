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
    const [pos, cov, bet, tan, risk] = await Promise.all([
      get("positions"), get("covariance"), get("betas"), get("tangent"), get("risk")]);
    if (Array.isArray(pos)) state.positions = pos;
    if (tan) state.tangent = tan;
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
    const rows = tickers.map((t) => ({ cells: [t, "SPY", num(b[t].beta).toFixed(3),
      (num(b[t].capm_er) * 100).toFixed(2) + "%", (num(b[t].alpha) * 100).toFixed(2) + "%"] }));
    const p = b.portfolio || {};
    rows.push({ cls: "total", cells: ["Portfolio", "-", num(p.beta).toFixed(3), "-", (num(p.alpha) * 100).toFixed(2) + "%"] });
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

  // ------------------------------------------------------------ Valuation tab
  const money = (v, d) => isNum(v) ? Number(v).toLocaleString(undefined, { maximumFractionDigits: d == null ? 2 : d, minimumFractionDigits: d == null ? 2 : d }) : "—";
  const pct = (v) => isNum(v) ? (Number(v) * 100).toFixed(1) + "%" : "—";
  const big = (v) => {
    if (!isNum(v)) return "—";
    const n = Number(v);
    const abs = Math.abs(n);
    if (abs >= 1e12) return (n / 1e12).toFixed(2) + "T";
    if (abs >= 1e9) return (n / 1e9).toFixed(2) + "B";
    if (abs >= 1e6) return (n / 1e6).toFixed(2) + "M";
    return money(n, 0);
  };

  function card(label, value) {
    const box = el("div", null, "val-card");
    box.appendChild(el("div", label, "k"));
    box.appendChild(el("div", value, "v"));
    return box;
  }

  function drawFcfChart(canvas, rows, finance) {
    const ctx = canvas.getContext("2d");
    const W = canvas.width, H = canvas.height;
    ctx.clearRect(0, 0, W, H);
    if (!rows || !rows.length) {
      ctx.fillStyle = "#667085"; ctx.font = "14px sans-serif";
      ctx.fillText(finance ? "No projected earnings" : "No projected free cash flow", 16, 28);
      return;
    }
    const vals = rows.map((r) => Number(r.fcf) || 0);
    const max = Math.max(...vals, 1);
    const pad = { l: 58, r: 16, t: 24, b: 36 };
    const innerW = W - pad.l - pad.r, innerH = H - pad.t - pad.b;
    ctx.strokeStyle = "#d5d8de"; ctx.beginPath();
    ctx.moveTo(pad.l, pad.t); ctx.lineTo(pad.l, pad.t + innerH); ctx.lineTo(pad.l + innerW, pad.t + innerH); ctx.stroke();
    const bw = innerW / rows.length * 0.62;
    rows.forEach((r, i) => {
      const x = pad.l + (i + 0.5) * (innerW / rows.length) - bw / 2;
      const h = Math.max(0, (Number(r.fcf) || 0) / max * innerH);
      ctx.fillStyle = "#2f5fd0";
      ctx.fillRect(x, pad.t + innerH - h, bw, h);
      ctx.fillStyle = "#1d2330"; ctx.font = "11px sans-serif"; ctx.textAlign = "center";
      ctx.fillText("Y" + r.year, x + bw / 2, H - 14);
    });
    ctx.textAlign = "right"; ctx.fillStyle = "#667085";
    ctx.fillText(big(max), pad.l - 6, pad.t + 10);
    ctx.fillText("0", pad.l - 6, pad.t + innerH);
    ctx.textAlign = "left"; ctx.fillStyle = "#1d2330"; ctx.font = "13px sans-serif";
    ctx.fillText(finance ? "Projected net income" : "Projected free cash flow", pad.l, 16);
  }

  function renderValuation(data) {
    const box = $("val-results");
    box.replaceChildren();
    if (!data || !data.ok) {
      box.appendChild(el("p", (data && (data.error || "Valuation failed.")) || "Valuation failed.", "val-warn"));
      return;
    }
    const mkt = data.market || {};
    const comb = data.combination || {};
    const fwd = data.forward_return || {};
    const growth = data.growth || {};
    const conf = growth.confidence || {};
    const ind = data.industry || {};

    const cards = el("div", null, "val-cards");
    cards.appendChild(card("Market price", money(mkt.price)));
    cards.appendChild(card("Combined equity value / share", money(comb.price_per_share)));
    const upside = isNum(comb.price_per_share) && isNum(mkt.price) && mkt.price ? (comb.price_per_share / mkt.price - 1) : null;
    cards.appendChild(card("Gap vs market", pct(upside)));
    cards.appendChild(card("10-year total return", fwd.ok ? pct(fwd.total_return_10y) : "—"));
    cards.appendChild(card("10-year annualized return", fwd.ok ? pct(fwd.annualized_return) : "—"));
    cards.appendChild(card("Growth confidence", (conf.label || "—") + (isNum(conf.score) ? " (" + pct(conf.score) + ")" : "")));
    box.appendChild(cards);

    const head = el("div", null, "val-block");
    head.appendChild(el("h3", (data.name || data.ticker) + " · " + (ind.label || "")));
    head.appendChild(el("p", "As of " + (data.as_of || "") + ". Industry handling: " + (ind.hybrid ? "hybrid" : "single industry") + ".", "val-note"));
    (ind.reasons || []).forEach((r) => head.appendChild(el("p", r, "val-note")));
    box.appendChild(head);

    const pieces = data.pieces || {};
    const pblock = el("div", null, "val-block");
    pblock.appendChild(el("h3", "Three pieces of value"));
    const ptable = el("table");
    fillTable(ptable, ["Piece", "Value per share", "How it is treated"], [
      { cells: ["Steady existing business", pieces.steady && pieces.steady.ok ? money(pieces.steady.price_per_share) : "—",
        (pieces.steady && (pieces.steady.method || pieces.steady.reason)) || ""] },
      { cells: ["Realistic future growth", pieces.realistic_growth ? money(pieces.realistic_growth.realistic_per_share) : "—",
        pieces.realistic_growth ? pieces.realistic_growth.method + " Unadjusted growth piece: " + money(pieces.realistic_growth.unadjusted_per_share) + "." : ""] },
      { cells: ["Potential not yet realized", "Not capitalized",
        ((pieces.potential && pieces.potential.themes) || []).join("; ") + (((pieces.potential && pieces.potential.themes) || []).length ? ". " : "") + ((pieces.potential && pieces.potential.note) || "")] },
    ], { textCols: [0, 2] });
    pblock.appendChild(ptable);
    box.appendChild(pblock);

    const cblock = el("div", null, "val-block");
    cblock.appendChild(el("h3", "Models and combination rule"));
    cblock.appendChild(el("p", comb.rule || "", "val-note"));
    const ctable = el("table");
    const modelRows = [];
    Object.keys(data.models || {}).forEach((key) => {
      const m = data.models[key] || {};
      const used = (comb.rows || []).find((r) => r.model === key);
      modelRows.push({ cells: [
        m.label || key,
        m.ok ? money(m.price_per_share) : "Not used",
        used ? pct(used.weight) : "0%",
        m.ok ? (used ? money(used.contribution) : "Shown separately") : (m.reason || ""),
      ] });
    });
    if (comb.price_per_share != null) {
      modelRows.push({ cls: "total", cells: ["Combined equity price", money(comb.price_per_share), "100%", "Weighted average of the models in use"] });
    }
    fillTable(ctable, ["Model", "Equity price / share", "Weight", "Contribution or reason"], modelRows, { textCols: [0, 3] });
    cblock.appendChild(ctable);
    box.appendChild(cblock);

    const gblock = el("div", null, "val-block");
    gblock.appendChild(el("h3", "Growth, confidence, and cost of capital"));
    gblock.appendChild(el("p", growth.note || "", "val-note"));
    gblock.appendChild(el("p", growth.fade_rule || "", "val-note"));
    (conf.notes || []).forEach((n) => gblock.appendChild(el("p", n, "val-note")));
    const cap = data.capital || {};
    const capTable = el("table");
    fillTable(capTable, ["Input", "Value"], [
      { cells: ["Risk-free rate", pct(cap.risk_free)] },
      { cells: ["Beta", isNum(cap.beta) ? Number(cap.beta).toFixed(2) : "—"] },
      { cells: ["Equity risk premium", pct(cap.equity_risk_premium)] },
      { cells: ["Cost of equity", pct(cap.cost_of_equity)] },
      { cells: ["WACC", pct(cap.wacc)] },
      { cells: ["Terminal growth", pct(data.terminal_growth)] },
      { cells: ["Starting growth", pct(growth.start_growth)] },
    ], { textCols: [0] });
    gblock.appendChild(capTable);
    box.appendChild(gblock);

    const fblock = el("div", null, "val-block");
    const financeFlow = data.industry && data.industry.primary === "finance";
    fblock.appendChild(el("h3", financeFlow ? "Projected net income and growth" : "Projected free cash flow and growth"));
    const canvas = el("canvas", null, "val-chart");
    canvas.width = 860; canvas.height = 280;
    fblock.appendChild(canvas);
    const ftable = el("table");
    const hasUnits = (data.projected_fcf || []).some((r) => r.units);
    const frows = (data.projected_fcf || []).map((r) => {
      const cells = [String(r.year), pct(r.growth)];
      if (hasUnits) {
        cells.push(r.units ? big(r.units) : "—", r.fcf_per_unit ? money(r.fcf_per_unit) : "—");
      }
      cells.push(big(r.fcf), pct(r.fcf_growth), r.basis || "");
      return { cells };
    });
    const headers = ["Year", "Growth"];
    if (hasUnits) headers.push("Units", "FCF / unit");
    headers.push(financeFlow ? "Projected net income" : "Free cash flow", "Growth of amount", "Basis");
    fillTable(ftable, headers, frows, { textCols: [headers.length - 1] });
    const fscroll = el("div", null, "scroll"); fscroll.appendChild(ftable); fblock.appendChild(fscroll);
    box.appendChild(fblock);
    drawFcfChart(canvas, data.projected_fcf || [], data.industry && data.industry.primary === "finance");

    const hblock = el("div", null, "val-block");
    hblock.appendChild(el("h3", "Reported history"));
    hblock.appendChild(el("p", (data.history && data.history.fcf_definition) || "", "val-note"));
    const hist = data.history || {};
    const years = Array.from(new Set([].concat(
      (hist.revenue || []).map((p) => p.year),
      (hist.fcf || []).map((p) => p.year),
      (hist.net_income || []).map((p) => p.year),
    ))).sort();
    const byYear = (arr) => { const m = {}; (arr || []).forEach((p) => { m[p.year] = p.value; }); return m; };
    const rev = byYear(hist.revenue), fcfh = byYear(hist.fcf), ni = byYear(hist.net_income);
    const htable = el("table");
    fillTable(htable, ["Year", "Revenue", "Net income", "Free cash flow"], years.map((y) => ({
      cells: [String(y), big(rev[y]), big(ni[y]), big(fcfh[y])],
    })), { textCols: [0] });
    hblock.appendChild(htable);
    if ((hist.units || []).length) {
      const ut = el("table");
      fillTable(ut, ["Year", "Produced", "Delivered", "Filing"], hist.units.map((u) => ({
        cells: [u.year || "—", u.produced ? big(u.produced) : "—", u.delivered ? big(u.delivered) : "—",
          (u.form || "") + " " + (u.filing_date || "")],
      })), { textCols: [3] });
      hblock.appendChild(el("p", "Unit volumes read from annual reports:", "val-note"));
      hblock.appendChild(ut);
    }
    box.appendChild(hblock);

    const rblock = el("div", null, "val-block");
    rblock.appendChild(el("h3", "10-year forward return"));
    if (fwd.ok) {
      rblock.appendChild(el("p", fwd.assumption || "", "val-note"));
      rblock.appendChild(el("p", "Total return after 10 years: " + pct(fwd.total_return_10y) +
        ". Annualized: " + pct(fwd.annualized_return) + ". Dividend yield used: " + pct(fwd.dividend_yield) + ".", "val-note"));
      const rt = el("table");
      fillTable(rt, ["Year", "Implied price", "Capital return", "Dividend yield", "Total return"],
        (fwd.yearly || []).map((r) => ({ cells: [String(r.year), money(r.price), pct(r.capital_return), pct(r.dividend_yield), pct(r.total_return)] })));
      rblock.appendChild(rt);
    } else {
      rblock.appendChild(el("p", fwd.reason || "Forward return unavailable.", "val-warn"));
    }
    box.appendChild(rblock);

    if (data.company_direction) {
      const dblock = el("div", null, "val-block");
      dblock.appendChild(el("h3", "Company direction from filings or public description"));
      dblock.appendChild(el("p", data.company_direction, "val-note"));
      const latest = (data.filings && data.filings.latest) || {};
      if (latest.url) dblock.appendChild(el("p", "Source filing: " + (latest.form || "") + " " + (latest.date || "") + " · " + latest.url, "val-note"));
      box.appendChild(dblock);
    }

    if (data.workbook_reference) {
      const w = data.workbook_reference;
      const wblock = el("div", null, "val-block");
      wblock.appendChild(el("h3", "Workbook reference: Tesla DCF from MyValuation.xlsx"));
      wblock.appendChild(el("p", w.method || "", "val-note"));
      const wt = el("table");
      fillTable(wt, ["Case", "WACC", "Enterprise value ($M)", "Equity value ($M)", "Price / share"],
        (w.cases || []).map((c) => ({ cells: [c.label, pct(c.wacc), money(c.enterprise_value_musd), money(c.equity_value_musd), money(c.price_per_share)] })),
        { textCols: [0] });
      wblock.appendChild(wt);
      const yt = el("table");
      fillTable(yt, ["Year", "Unit growth", "Units", "FCF / unit", "FCF ($M)", "FCF growth"],
        (w.years || []).map((r) => ({ cells: [String(r.year), pct(r.growth), money(r.units, 0), money(r.fcf_per_unit), money(r.fcf_musd), pct(r.fcf_growth)] })));
      wblock.appendChild(el("p", "Workbook forecast path, using 2022 inputs:", "val-note"));
      const ys = el("div", null, "scroll"); ys.appendChild(yt); wblock.appendChild(ys);
      box.appendChild(wblock);
    }

    const sblock = el("div", null, "val-block");
    sblock.appendChild(el("h3", "Data sources, gaps, and limitations"));
    (data.sources || []).forEach((s) => sblock.appendChild(el("p", "Used: " + s, "val-note")));
    (data.gaps || []).forEach((s) => sblock.appendChild(el("p", "Gap: " + s, "val-warn")));
    (data.limitations || []).forEach((s) => sblock.appendChild(el("p", s, "val-note")));
    box.appendChild(sblock);
  }

  function setupValuation() {
    const run = async () => {
      const ticker = ($("val-ticker").value || "").trim().toUpperCase();
      if (!ticker) { setMsg("val-msg", "Enter a ticker.", true); return; }
      $("val-run").disabled = true;
      setMsg("val-msg", "Valuing " + ticker + " from public data…");
      $("val-results").replaceChildren();
      try {
        const data = await api("valuation?ticker=" + encodeURIComponent(ticker));
        renderValuation(data);
        setMsg("val-msg", data.ok ? "Done." : (data.error || "Valuation failed."), !data.ok);
      } catch (e) {
        setMsg("val-msg", e.message, true);
      } finally {
        $("val-run").disabled = false;
      }
    };
    $("val-run").addEventListener("click", run);
    $("val-ticker").addEventListener("keydown", (ev) => { if (ev.key === "Enter") run(); });
  }

  // ------------------------------------------------------------ start
  setupAllocationControls();
  setupAnalyzer();
  setupValuation();
  setupConfig();
  $("beta-refresh").addEventListener("click", refreshAll);
  $("cov-refresh").addEventListener("click", refreshAll);
  connectSocket();
  refreshAll();
  window.__opState = state; // used by automated checks
})();
