/**
 * Omex Quant v2 — Main Terminal Controller (Vanilla JS, no build step)
 */
(function () {
  const F = window.OmexFmt;
  const API = window.OmexAPI;

  const state = {
    activeSymbol: "NIFTY",
    activeExpiry: "",
    quotes: new Map(),
    quoteOrder: [],
    segments: {},
    instruments: new Map(),
    optionChain: null,
    futures: [],
    futFilter: "ALL",
    orders: [],
    positionsData: { positions: [], summary: { initial_capital: 2500000, available_margin: 2500000, used_margin: 0, realized_pnl: 0, unrealized_pnl: 0, total_pnl: 0, open_count: 0 } },
    automationCards: [],
    signalLogs: [],
    sessionRefs: [],
    feed: { mode: "sim", connected: false },
    nextBarSeconds: 300,
    ticket: {
      side: "BUY",
      symbol: "NIFTY",
      tradingsymbol: "NIFTY31DEC24850CE",
      exchange: "NFO",
      instrument_type: "OPT",
      option_type: "CE",
      strike: 24850,
      expiry: "2026-12-31",
      ltp: 150,
      source: "OPTION CHAIN",
    },
    ws: null,
    wsTimer: null,
    chainRefreshPending: false,
  };

  function el(id) {
    return document.getElementById(id);
  }

  function toast(message, kind = "info") {
    const stack = el("toast-stack");
    const div = document.createElement("div");
    div.className = `toast ${kind}`;
    div.textContent = message;
    stack.appendChild(div);
    setTimeout(() => div.remove(), 3400);
  }

  function escHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // ---------- Ticker Strip (11 Symbols) ----------
  function renderTickerTileHtml(q) {
    const segLower = q.exchange.toLowerCase();
    const isActive = q.symbol === state.activeSymbol ? "active" : "";
    const chgCls = F.dirClass(q.day_change);
    const closeText = q.close_ref !== null && q.close_ref !== undefined ? F.formatNum(q.close_ref) : "--";

    let gapHtml = `<span class="tile-gap awaiting">Open Δ: --</span>`;
    if (q.session_open !== null && q.session_open !== undefined && q.open_gap_pts !== null && q.open_gap_pts !== undefined) {
      const gCls = F.dirClass(q.open_gap_pts);
      const ptsStr = F.formatSigned(q.open_gap_pts);
      const pctStr = F.formatPct(q.open_gap_pct, true);
      gapHtml = `<span class="tile-gap ${gCls}">Open Δ: ${ptsStr} (${pctStr})</span>`;
    }

    return `
      <button type="button" class="ticker-tile ${isActive}" data-sym="${escHtml(q.symbol)}" id="tile-${escHtml(q.symbol.replace(/\s+/g, "_"))}">
        <div class="tile-head">
          <span class="tile-sym">${escHtml(q.symbol)}</span>
          <span class="tile-seg ${segLower}">${escHtml(q.exchange)}</span>
        </div>
        <div class="tile-ltp-row">
          <span class="tile-ltp">${F.formatNum(q.ltp)}</span>
          <span class="tile-chg ${chgCls}">${F.formatPct(q.day_change_pct, true)}</span>
        </div>
        <div class="tile-ref-row">
          <span class="tile-close">C: ${closeText}</span>
          ${gapHtml}
        </div>
      </button>
    `;
  }

  function renderTickerStrip() {
    const nfoRow = el("ticker-row-nfo");
    const mcxRow = el("ticker-row-mcx");
    const nfoItems = [];
    const mcxItems = [];
    for (const sym of state.quoteOrder) {
      const q = state.quotes.get(sym);
      if (!q) continue;
      if (q.session_group === "MCX") mcxItems.push(renderTickerTileHtml(q));
      else nfoItems.push(renderTickerTileHtml(q));
    }
    nfoRow.innerHTML = nfoItems.join("");
    mcxRow.innerHTML = mcxItems.join("");
    document.querySelectorAll(".ticker-tile").forEach((btn) => {
      btn.addEventListener("click", () => selectUnderlying(btn.dataset.sym));
    });
  }

  function updateSingleTickerTile(q) {
    const safeId = `tile-${q.symbol.replace(/\s+/g, "_")}`;
    const btn = el(safeId);
    if (!btn) {
      renderTickerStrip();
      return;
    }
    const chgCls = F.dirClass(q.day_change);
    const closeText = q.close_ref !== null && q.close_ref !== undefined ? F.formatNum(q.close_ref) : "--";
    let gapHtml = `<span class="tile-gap awaiting">Open Δ: --</span>`;
    if (q.session_open !== null && q.session_open !== undefined && q.open_gap_pts !== null && q.open_gap_pts !== undefined) {
      const gCls = F.dirClass(q.open_gap_pts);
      gapHtml = `<span class="tile-gap ${gCls}">Open Δ: ${F.formatSigned(q.open_gap_pts)} (${F.formatPct(q.open_gap_pct, true)})</span>`;
    }

    const ltpEl = btn.querySelector(".tile-ltp");
    const chgEl = btn.querySelector(".tile-chg");
    const refEl = btn.querySelector(".tile-ref-row");
    if (ltpEl) ltpEl.textContent = F.formatNum(q.ltp);
    if (chgEl) {
      chgEl.className = `tile-chg ${chgCls}`;
      chgEl.textContent = F.formatPct(q.day_change_pct, true);
    }
    if (refEl) {
      refEl.innerHTML = `<span class="tile-close">C: ${closeText}</span>${gapHtml}`;
    }

    btn.classList.remove("flash-up", "flash-down");
    void btn.offsetWidth;
    if (q.tick_dir === "up") btn.classList.add("flash-up");
    else if (q.tick_dir === "down") btn.classList.add("flash-down");
  }

  // ---------- Segment Clocks & Feed Status ----------
  function renderSegments() {
    for (const grp of ["NFO", "MCX"]) {
      const info = state.segments[grp];
      if (!info) continue;
      const key = grp.toLowerCase();
      el(`seg-hours-${key}`).textContent = `${info.open_time_ist}–${info.close_time_ist}`;
      el(`seg-date-${key}`).textContent = info.logical_session_date || info.session_date;
      const dot = el(`seg-dot-${key}`);
      dot.className = "status-dot";
      if (info.logical_phase === "PRE_OPEN_WAIT") dot.classList.add("wait");
      else if (info.logical_phase === "LIVE_OPENED" || info.is_open) dot.classList.add("open");
    }
  }

  function renderFeedStatus() {
    const mode = state.feed.mode || "sim";
    el("btn-feed-sim").classList.toggle("active", mode === "sim");
    el("btn-feed-kotak").classList.toggle("active", mode === "kotak");
    const banner = el("feed-banner");
    if (mode === "kotak" && !state.feed.connected) {
      el("feed-banner-text").textContent =
        state.feed.last_error ||
        `Kotak Neo WS status: ${state.feed.status || "DISCONNECTED"}. Add credentials in .env or switch to SIM.`;
      banner.classList.remove("hidden");
    } else {
      banner.classList.add("hidden");
    }
  }

  // ---------- Underlying Sync (Top Strip <-> Option Chain <-> Futures) ----------
  function populateUnderlyingSelects() {
    const optionsHtml = state.quoteOrder
      .map((sym) => {
        const inst = state.instruments.get(sym);
        const seg = inst ? inst.exchange : "";
        return `<option value="${escHtml(sym)}">${escHtml(sym)} (${escHtml(seg)})</option>`;
      })
      .join("");
    el("chain-symbol-select").innerHTML = optionsHtml;
    el("fut-symbol-select").innerHTML = optionsHtml;
    el("chain-symbol-select").value = state.activeSymbol;
    el("fut-symbol-select").value = state.activeSymbol;
  }

  async function selectUnderlying(symbol, expiryOverride = "") {
    if (!state.instruments.has(symbol)) return;
    state.activeSymbol = symbol;
    state.activeExpiry = expiryOverride;
    el("chain-symbol-select").value = symbol;
    el("fut-symbol-select").value = symbol;

    document.querySelectorAll(".ticker-tile").forEach((t) => {
      t.classList.toggle("active", t.dataset.sym === symbol);
    });

    await refreshOptionChain();
    renderFuturesList();

    // Keep unified ticket aligned to ATM CE on underlying switch if user changed symbol
    if (state.optionChain && state.optionChain.rows.length > 0 && state.ticket.symbol !== symbol) {
      const atmRow = state.optionChain.rows.find((r) => r.is_atm) || state.optionChain.rows[Math.floor(state.optionChain.rows.length / 2)];
      loadContractIntoTicket({
        symbol,
        tradingsymbol: atmRow.ce.tradingsymbol,
        exchange: state.optionChain.exchange,
        instrument_type: "OPT",
        option_type: "CE",
        strike: atmRow.strike,
        expiry: state.optionChain.expiry,
        ltp: atmRow.ce.ltp,
        side: state.ticket.side,
        source: "OPTION CHAIN",
      });
    }
  }

  // ---------- Option Chain ----------
  async function refreshOptionChain() {
    try {
      const data = await API.optionChain(state.activeSymbol, state.activeExpiry);
      state.optionChain = data;
      state.activeExpiry = data.expiry;
      renderOptionChain();
    } catch (err) {
      toast(`Option chain error: ${err.message}`, "err");
    }
  }

  function renderOptionChain() {
    const oc = state.optionChain;
    if (!oc) return;
    el("chain-spot").textContent = F.formatNum(oc.spot);
    el("chain-atm").textContent = F.formatStrike(oc.atm_strike);
    el("chain-pcr").textContent = F.formatNum(oc.pcr);
    el("chain-lot").textContent = F.formatInt(oc.lot_size);
    el("chain-dte").textContent = F.formatInt(oc.dte);

    const expSel = el("chain-expiry-select");
    expSel.innerHTML = oc.expiries
      .map((exp) => `<option value="${escHtml(exp)}" ${exp === oc.expiry ? "selected" : ""}>${escHtml(exp)}</option>`)
      .join("");

    const body = el("option-chain-body");
    const maxCe = Math.max(oc.max_ce_oi || 1, 1);
    const maxPe = Math.max(oc.max_pe_oi || 1, 1);

    body.innerHTML = oc.rows
      .map((row) => {
        const ce = row.ce;
        const pe = row.pe;
        const ceW = Math.min(100, Math.round((ce.oi / maxCe) * 100));
        const peW = Math.min(100, Math.round((pe.oi / maxPe) * 100));
        const atmCls = row.is_atm ? "row-atm" : "";

        return `
          <tr class="${atmCls}">
            <td class="num oi-cell">
              <span class="oi-bar ce" style="width:${ceW}%"></span>
              <span class="oi-val">${F.formatCompactIN(ce.oi)}</span>
            </td>
            <td class="num ${F.dirClass(ce.chg_oi)}">${F.formatCompactIN(ce.chg_oi)}</td>
            <td class="num">${F.formatNum(ce.iv)}</td>
            <td class="num ${F.dirClass(ce.chg_pct)}">${F.formatPct(ce.chg_pct, true)}</td>
            <td class="num">
              <div class="opt-trade-cell">
                <button type="button" class="mini-bs b" data-load="opt" data-opt="CE" data-strike="${row.strike}" data-side="BUY" title="Buy ${escHtml(ce.tradingsymbol)}">B</button>
                <button type="button" class="mini-bs s" data-load="opt" data-opt="CE" data-strike="${row.strike}" data-side="SELL" title="Sell ${escHtml(ce.tradingsymbol)}">S</button>
                <button type="button" class="ltp-click" data-load="opt" data-opt="CE" data-strike="${row.strike}" data-side="BUY">${F.formatNum(ce.ltp)}</button>
              </div>
            </td>
            <td class="col-strike">${F.formatStrike(row.strike)}</td>
            <td class="num">
              <div class="opt-trade-cell" style="justify-content:flex-start;">
                <button type="button" class="ltp-click" data-load="opt" data-opt="PE" data-strike="${row.strike}" data-side="BUY">${F.formatNum(pe.ltp)}</button>
                <button type="button" class="mini-bs b" data-load="opt" data-opt="PE" data-strike="${row.strike}" data-side="BUY" title="Buy ${escHtml(pe.tradingsymbol)}">B</button>
                <button type="button" class="mini-bs s" data-load="opt" data-opt="PE" data-strike="${row.strike}" data-side="SELL" title="Sell ${escHtml(pe.tradingsymbol)}">S</button>
              </div>
            </td>
            <td class="num ${F.dirClass(pe.chg_pct)}">${F.formatPct(pe.chg_pct, true)}</td>
            <td class="num">${F.formatNum(pe.iv)}</td>
            <td class="num ${F.dirClass(pe.chg_oi)}">${F.formatCompactIN(pe.chg_oi)}</td>
            <td class="num oi-cell">
              <span class="oi-bar pe" style="width:${peW}%"></span>
              <span class="oi-val">${F.formatCompactIN(pe.oi)}</span>
            </td>
          </tr>
        `;
      })
      .join("");

    body.querySelectorAll("[data-load='opt']").forEach((btn) => {
      btn.addEventListener("click", () => {
        const strike = Number(btn.dataset.strike);
        const optType = btn.dataset.opt;
        const side = btn.dataset.side || "BUY";
        const row = oc.rows.find((r) => Math.abs(r.strike - strike) < 1e-6);
        if (!row) return;
        const leg = optType === "CE" ? row.ce : row.pe;
        loadContractIntoTicket({
          symbol: oc.symbol,
          tradingsymbol: leg.tradingsymbol,
          exchange: oc.exchange,
          instrument_type: "OPT",
          option_type: optType,
          strike: row.strike,
          expiry: oc.expiry,
          ltp: leg.ltp,
          side,
          source: "OPTION CHAIN",
        });
      });
    });
  }

  // ---------- Futures / Commodity Switcher ----------
  function renderFuturesList() {
    const container = el("futures-list");
    let items = state.futures.slice();

    // Update live price estimates from current quotes map
    items = items.map((item) => {
      const q = state.quotes.get(item.symbol);
      const inst = state.instruments.get(item.symbol);
      const lotSize = inst ? inst.lot_size : item.lot_size;
      if (q && item.spot > 0) {
        const ratio = item.ltp / item.spot;
        const liveFut = Math.round(q.ltp * ratio * 100) / 100;
        return {
          ...item,
          lot_size: lotSize,
          spot: q.ltp,
          ltp: liveFut,
          basis: Math.round((liveFut - q.ltp) * 100) / 100,
          chg_pct: q.day_change_pct,
        };
      }
      return { ...item, lot_size: lotSize };
    });

    if (state.futFilter === "SYNCED") {
      items = items.filter((f) => f.symbol === state.activeSymbol);
    } else if (state.futFilter === "NFO") {
      items = items.filter((f) => f.session_group === "NFO");
    } else if (state.futFilter === "MCX") {
      items = items.filter((f) => f.session_group === "MCX");
    } else {
      // Show synced symbol first, then near contracts of all others
      items.sort((a, b) => {
        const aSync = a.symbol === state.activeSymbol ? 0 : 1;
        const bSync = b.symbol === state.activeSymbol ? 0 : 1;
        if (aSync !== bSync) return aSync - bSync;
        if (a.tier === "NEAR" && b.tier !== "NEAR") return -1;
        if (b.tier === "NEAR" && a.tier !== "NEAR") return 1;
        return 0;
      });
    }

    container.innerHTML = items
      .map((f) => {
        const syncedCls = f.symbol === state.activeSymbol ? "synced" : "";
        const segCls = f.session_group === "MCX" ? "mcx" : "nfo";
        const chgCls = F.dirClass(f.chg_pct);
        return `
          <div class="fut-card ${syncedCls}" data-fut-ts="${escHtml(f.tradingsymbol)}" data-fut-sym="${escHtml(f.symbol)}">
            <div class="fut-top">
              <span class="fut-ts">${escHtml(f.tradingsymbol)}</span>
              <div style="display:flex;gap:4px;align-items:center;">
                <span class="fut-tier">${escHtml(f.tier)}</span>
                <span class="badge-seg ${segCls}">${escHtml(f.exchange)}</span>
              </div>
            </div>
            <div class="fut-mid">
              <span class="fut-ltp">${F.formatNum(f.ltp)}</span>
              <span class="mono ${chgCls}" style="font-size:11px;font-weight:600;">${F.formatPct(f.chg_pct, true)}</span>
            </div>
            <div class="fut-meta">
              <span>Basis: ${F.formatSigned(f.basis)}</span>
              <span>Lot: ${F.formatInt(f.lot_size)}</span>
              <span>OI: ${F.formatCompactIN(f.oi)}</span>
            </div>
            <div class="fut-actions">
              <button type="button" class="fut-act-btn buy" data-fut-side="BUY" data-fut-ts="${escHtml(f.tradingsymbol)}">BUY FUT</button>
              <button type="button" class="fut-act-btn sell" data-fut-side="SELL" data-fut-ts="${escHtml(f.tradingsymbol)}">SELL FUT</button>
            </div>
          </div>
        `;
      })
      .join("");

    container.querySelectorAll(".fut-card").forEach((card) => {
      card.addEventListener("click", (ev) => {
        if (ev.target.closest("[data-fut-side]")) return;
        const sym = card.dataset.futSym;
        if (sym !== state.activeSymbol) selectUnderlying(sym);
      });
    });

    container.querySelectorAll("[data-fut-side]").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        const ts = btn.dataset.futTs;
        const side = btn.dataset.futSide;
        const f = items.find((x) => x.tradingsymbol === ts);
        if (!f) return;
        if (f.symbol !== state.activeSymbol) {
          selectUnderlying(f.symbol);
        }
        loadContractIntoTicket({
          symbol: f.symbol,
          tradingsymbol: f.tradingsymbol,
          exchange: f.exchange,
          instrument_type: "FUT",
          option_type: "",
          strike: 0,
          expiry: f.expiry,
          ltp: f.ltp,
          side,
          source: "FUTURES",
        });
      });
    });
  }

  // ---------- Unified Order Ticket ----------
  function loadContractIntoTicket(contract) {
    state.ticket = { ...state.ticket, ...contract };
    renderOrderTicket();
  }

  function renderOrderTicket() {
    const t = state.ticket;
    const inst = state.instruments.get(t.symbol);
    const lotSize = inst ? inst.lot_size : 1;
    const lots = Math.max(1, parseInt(el("ticket-lots").value || "1", 10));
    const totalQty = lots * lotSize;

    const isBuy = t.side === "BUY";
    el("ticket-side-buy").classList.toggle("active", isBuy);
    el("ticket-side-sell").classList.toggle("active", !isBuy);

    el("ticket-source-badge").textContent = t.source || "UNIFIED";
    el("ticket-tradingsymbol").textContent = t.tradingsymbol;
    const segBadge = el("ticket-exchange");
    segBadge.textContent = t.exchange;
    segBadge.className = `badge-seg ${inst && inst.session_group === "MCX" ? "mcx" : ""}`;

    el("ticket-underlying-meta").textContent = `${t.symbol} · ${t.instrument_type} · ${t.expiry || "SPOT"}`;
    el("ticket-ltp").textContent = F.formatNum(t.ltp);
    el("ticket-lot-size").textContent = F.formatInt(lotSize);
    el("ticket-total-qty").textContent = F.formatInt(totalQty);

    const ordType = el("ticket-order-type").value;
    const priceInput = el("ticket-price");
    const trigInput = el("ticket-trigger");
    if (ordType === "MARKET") {
      priceInput.disabled = true;
      trigInput.disabled = true;
      priceInput.value = "";
      trigInput.value = "";
    } else if (ordType === "LIMIT") {
      priceInput.disabled = false;
      trigInput.disabled = true;
      if (!priceInput.value) priceInput.value = Number(t.ltp || 0).toFixed(2);
      trigInput.value = "";
    } else if (ordType === "SL") {
      priceInput.disabled = false;
      trigInput.disabled = false;
      if (!priceInput.value) priceInput.value = Number(t.ltp || 0).toFixed(2);
      if (!trigInput.value) trigInput.value = Number(t.ltp || 0).toFixed(2);
    } else {
      priceInput.disabled = true;
      trigInput.disabled = false;
      priceInput.value = "";
      if (!trigInput.value) trigInput.value = Number(t.ltp || 0).toFixed(2);
    }

    const refPrice = ordType === "MARKET" ? Number(t.ltp || 0) : Number(priceInput.value || t.ltp || 0);
    let estMargin = refPrice * totalQty;
    if (inst && (t.instrument_type === "FUT" || (t.instrument_type === "OPT" && !isBuy))) {
      const q = state.quotes.get(t.symbol);
      estMargin = (q ? q.ltp : refPrice) * totalQty * (inst.margin_rate || 0.12);
    }
    el("ticket-est-margin").textContent = F.formatINR(estMargin);
    el("ticket-avail-margin").textContent = F.formatINR(state.positionsData.summary?.available_margin ?? 2500000);

    const submitBtn = el("ticket-submit-btn");
    submitBtn.className = `submit-order-btn ${isBuy ? "is-buy" : "is-sell"}`;
    submitBtn.textContent = `${t.side} ${F.formatInt(lots)} Lot${lots > 1 ? "s" : ""} (${F.formatInt(totalQty)})`;
  }

  function upsertOrderLocal(order) {
    if (!order || !order.order_id) return;
    const idx = state.orders.findIndex((o) => o.order_id === order.order_id);
    if (idx >= 0) state.orders[idx] = order;
    else state.orders.unshift(order);
  }

  async function submitOrder(ev) {
    ev.preventDefault();
    const t = state.ticket;
    const lots = Math.max(1, parseInt(el("ticket-lots").value || "1", 10));
    const ordType = el("ticket-order-type").value;
    const payload = {
      symbol: t.symbol,
      tradingsymbol: t.tradingsymbol,
      exchange: t.exchange,
      instrument_type: t.instrument_type,
      option_type: t.option_type || "",
      strike: Number(t.strike || 0),
      expiry: t.expiry || "",
      side: t.side,
      order_type: ordType,
      product: el("ticket-product").value,
      lots,
      price: ordType === "MARKET" || ordType === "SL-M" ? 0 : Number(el("ticket-price").value || 0),
      trigger_price: ordType === "SL" || ordType === "SL-M" ? Number(el("ticket-trigger").value || 0) : 0,
      source: "MANUAL",
    };

    try {
      const res = await API.placeOrder(payload);
      toast(`${res.order.side} ${res.order.tradingsymbol} (${res.order.status})`, "ok");
      upsertOrderLocal(res.order);
      if (res.positions) state.positionsData = res.positions;
      renderBlotter();
      renderOrderTicket();
    } catch (err) {
      toast(`Order failed: ${err.message}`, "err");
    }
  }

  // ---------- 5-Minute Automation Cards ----------
  function renderAutomationCards() {
    const grid = el("automation-grid");
    grid.innerHTML = state.automationCards
      .map((card) => {
        const pausedCls = card.enabled ? "" : "is-paused";
        const sigOnlyCls = card.signal_only ? "is-signal-only" : "";
        return `
          <article class="auto-card ${pausedCls} ${sigOnlyCls}" data-card-id="${escHtml(card.id)}">
            <div class="auto-card-top">
              <div>
                <div class="auto-name">${escHtml(card.name)}</div>
                <div class="auto-sym-line">${escHtml(card.symbol)} · ${escHtml(card.instrument_type)} · ${card.lots} Lot · ${escHtml(card.timeframe)}</div>
              </div>
              <span class="sig-badge ${card.signal_only ? "SIGNAL_ONLY" : "PAPER_AUTO"}">${card.signal_only ? "SIG ONLY" : "AUTO ORD"}</span>
            </div>
            <p class="auto-desc">${escHtml(card.description)}</p>
            <div class="auto-toggles">
              <label class="toggle-row">
                <span><strong>Active</strong> (${card.enabled ? "Running" : "Paused"})</span>
                <span class="switch">
                  <input type="checkbox" class="js-auto-enabled" data-id="${escHtml(card.id)}" ${card.enabled ? "checked" : ""} />
                  <span class="slider green"></span>
                </span>
              </label>
              <label class="toggle-row ${card.signal_only ? "sig-on" : ""}">
                <span><strong>Signal Only</strong> (no orders)</span>
                <span class="switch">
                  <input type="checkbox" class="js-auto-sigonly" data-id="${escHtml(card.id)}" ${card.signal_only ? "checked" : ""} />
                  <span class="slider amber"></span>
                </span>
              </label>
            </div>
            <div class="auto-stats">
              <span>SL ${F.formatNum(card.sl_pts, 0)} / TGT ${F.formatNum(card.target_pts, 0)}</span>
              <span>Sig: ${F.formatInt(card.signal_count)} · Ord: ${F.formatInt(card.order_count)}</span>
            </div>
            <div class="auto-footer">
              <span class="sig-badge ${escHtml(card.last_signal)}">${escHtml(card.last_signal)}</span>
              <button type="button" class="run-check-btn js-auto-eval" data-id="${escHtml(card.id)}">Run 5m Check</button>
            </div>
          </article>
        `;
      })
      .join("");

    grid.querySelectorAll(".js-auto-enabled").forEach((chk) => {
      chk.addEventListener("change", async () => {
        try {
          const res = await API.updateAutomation(chk.dataset.id, { enabled: chk.checked });
          replaceCard(res.card);
          toast(`${res.card.name}: ${res.card.enabled ? "Enabled" : "Paused"}`, "info");
        } catch (err) {
          toast(err.message, "err");
        }
      });
    });

    grid.querySelectorAll(".js-auto-sigonly").forEach((chk) => {
      chk.addEventListener("change", async () => {
        try {
          const res = await API.updateAutomation(chk.dataset.id, { signal_only: chk.checked });
          replaceCard(res.card);
          toast(
            `${res.card.name}: ${res.card.signal_only ? "Signal Only ON (no paper orders)" : "Paper Auto Orders ON"}`,
            res.card.signal_only ? "warn" : "ok"
          );
        } catch (err) {
          toast(err.message, "err");
        }
      });
    });

    grid.querySelectorAll(".js-auto-eval").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await API.evaluateAutomation(btn.dataset.id);
          state.automationCards = res.cards;
          state.signalLogs = res.signals;
          state.orders = res.orders;
          state.positionsData = res.positions;
          renderAutomationCards();
          renderBlotter();
          renderOrderTicket();
          toast(`${res.card.name}: ${res.signal} → ${res.action_taken}`, res.order_id ? "ok" : "warn");
        } catch (err) {
          toast(err.message, "err");
        }
      });
    });
  }

  function replaceCard(updated) {
    const idx = state.automationCards.findIndex((c) => c.id === updated.id);
    if (idx >= 0) state.automationCards[idx] = updated;
    renderAutomationCards();
  }

  // ---------- Blotter (Positions / Orders / Signals / Session Refs) ----------
  function renderBlotter() {
    const posSummary = state.positionsData.summary || {};
    const totalPnl = posSummary.total_pnl || 0;
    const hdrPnl = el("header-total-pnl");
    hdrPnl.textContent = F.formatINR(totalPnl, true);
    hdrPnl.className = `pnl-chip-value mono ${F.dirClass(totalPnl)}`;

    el("sum-realized").textContent = F.formatINR(posSummary.realized_pnl || 0, true);
    el("sum-realized").className = F.dirClass(posSummary.realized_pnl || 0);
    el("sum-unrealized").textContent = F.formatINR(posSummary.unrealized_pnl || 0, true);
    el("sum-unrealized").className = F.dirClass(posSummary.unrealized_pnl || 0);
    el("sum-used").textContent = F.formatINR(posSummary.used_margin || 0);

    const positions = state.positionsData.positions || [];
    el("count-positions").textContent = F.formatInt(positions.filter((p) => p.net_qty !== 0).length);
    el("count-orders").textContent = F.formatInt(state.orders.length);
    el("count-signals").textContent = F.formatInt(state.signalLogs.length);
    el("count-refs").textContent = F.formatInt(state.sessionRefs.length);

    // Positions table
    const pBody = el("positions-body");
    if (!positions.length) {
      pBody.innerHTML = `<tr class="empty-row"><td colspan="11">No paper positions yet. Click any Option Chain price or Futures contract to place an order.</td></tr>`;
    } else {
      pBody.innerHTML = positions
        .map((p) => {
          const isOpen = p.net_qty !== 0;
          return `
            <tr>
              <td class="mono" style="font-weight:600;">${escHtml(p.tradingsymbol)}</td>
              <td><span class="badge-seg ${p.session_group === "MCX" ? "mcx" : ""}">${escHtml(p.exchange)}</span></td>
              <td>${escHtml(p.product)}</td>
              <td class="num ${F.dirClass(p.net_qty)}">${F.formatSigned(p.net_qty, 0)}</td>
              <td class="num">${F.formatInt(p.lots)}</td>
              <td class="num">${F.formatNum(p.avg_price)}</td>
              <td class="num">${F.formatNum(p.last_price)}</td>
              <td class="num ${F.dirClass(p.realized_pnl)}">${F.formatINR(p.realized_pnl, true)}</td>
              <td class="num ${F.dirClass(p.unrealized_pnl)}">${F.formatINR(p.unrealized_pnl, true)}</td>
              <td class="num ${F.dirClass(p.total_pnl)}" style="font-weight:700;">${F.formatINR(p.total_pnl, true)}</td>
              <td class="center">
                ${isOpen ? `<button type="button" class="tbl-btn danger js-sqoff" data-key="${escHtml(p.position_key)}">Square Off</button>` : `<span class="flat">Closed</span>`}
              </td>
            </tr>
          `;
        })
        .join("");
      pBody.querySelectorAll(".js-sqoff").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            const res = await API.squareOff(btn.dataset.key);
            upsertOrderLocal(res.order);
            state.positionsData = res.positions;
            renderBlotter();
            renderOrderTicket();
            toast(`Squared off ${res.order.tradingsymbol}`, "ok");
          } catch (err) {
            toast(err.message, "err");
          }
        });
      });
    }

    // Orders table
    const oBody = el("orders-body");
    if (!state.orders.length) {
      oBody.innerHTML = `<tr class="empty-row"><td colspan="14">No orders placed in this session yet.</td></tr>`;
    } else {
      oBody.innerHTML = state.orders
        .map((o) => {
          const isOpen = o.status === "OPEN";
          return `
            <tr>
              <td class="mono">${escHtml(o.order_id)}</td>
              <td class="mono">${F.formatTimeIST(o.created_at)}</td>
              <td class="mono" style="font-weight:600;">${escHtml(o.tradingsymbol)}</td>
              <td><span class="badge-seg ${o.session_group === "MCX" ? "mcx" : ""}">${escHtml(o.exchange)}</span></td>
              <td class="${o.side === "BUY" ? "up" : "down"}" style="font-weight:700;">${escHtml(o.side)}</td>
              <td>${escHtml(o.order_type)}</td>
              <td>${escHtml(o.product)}</td>
              <td class="num">${F.formatInt(o.lots)}</td>
              <td class="num">${F.formatInt(o.qty)}</td>
              <td class="num">${F.formatNum(o.price)}</td>
              <td class="num">${o.avg_price > 0 ? F.formatNum(o.avg_price) : "--"}</td>
              <td class="mono">${escHtml(o.source)}</td>
              <td><span class="sig-badge ${escHtml(o.status)}">${escHtml(o.status)}</span></td>
              <td class="center">
                ${isOpen
                  ? `<button type="button" class="tbl-btn ok js-fill-ord" data-id="${escHtml(o.order_id)}">Fill</button>
                     <button type="button" class="tbl-btn danger js-cancel-ord" data-id="${escHtml(o.order_id)}">Cancel</button>`
                  : `<span class="flat">—</span>`}
              </td>
            </tr>
          `;
        })
        .join("");

      oBody.querySelectorAll(".js-fill-ord").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            const res = await API.fillOrder(btn.dataset.id);
            const idx = state.orders.findIndex((x) => x.order_id === res.order.order_id);
            if (idx >= 0) state.orders[idx] = res.order;
            state.positionsData = res.positions;
            renderBlotter();
            renderOrderTicket();
            toast(`Filled ${res.order.order_id}`, "ok");
          } catch (err) {
            toast(err.message, "err");
          }
        });
      });

      oBody.querySelectorAll(".js-cancel-ord").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            const res = await API.cancelOrder(btn.dataset.id);
            const idx = state.orders.findIndex((x) => x.order_id === res.order.order_id);
            if (idx >= 0) state.orders[idx] = res.order;
            renderBlotter();
            toast(`Cancelled ${res.order.order_id}`, "warn");
          } catch (err) {
            toast(err.message, "err");
          }
        });
      });
    }

    // Signals Log
    const sBody = el("signals-body");
    if (!state.signalLogs.length) {
      sBody.innerHTML = `<tr class="empty-row"><td colspan="9">No 5-minute strategy signals logged yet. Click "Run 5m Check" on any card to test.</td></tr>`;
    } else {
      sBody.innerHTML = state.signalLogs
        .map(
          (s) => `
          <tr>
            <td class="mono">${F.formatTimeIST(s.created_at)}</td>
            <td><strong>${escHtml(s.card_name)}</strong></td>
            <td class="mono">${escHtml(s.symbol)}</td>
            <td><span class="badge-seg ${s.session_group === "MCX" ? "mcx" : ""}">${escHtml(s.session_group)}</span></td>
            <td><span class="sig-badge ${escHtml(s.signal)}">${escHtml(s.signal)}</span></td>
            <td class="num">${F.formatNum(s.price)}</td>
            <td><span class="sig-badge ${escHtml(s.mode)}">${escHtml(s.mode)}</span></td>
            <td class="mono">${escHtml(s.action_taken)}</td>
            <td style="color:var(--text-sec);">${escHtml(s.reason)}</td>
          </tr>`
        )
        .join("");
    }

    // Daily Session Close / Open Refs (persisted in SQLite)
    const rBody = el("refs-body");
    rBody.innerHTML = state.sessionRefs
      .map((r) => {
        const gCls = F.dirClass(r.open_gap_pts);
        return `
          <tr>
            <td class="mono" style="font-weight:700;">${escHtml(r.symbol)}</td>
            <td><span class="badge-seg ${r.session_group === "MCX" ? "mcx" : ""}">${escHtml(r.session_group)}</span></td>
            <td class="mono">${escHtml(r.session_date)}</td>
            <td class="num">${F.formatNum(r.prev_close)}</td>
            <td class="num" style="font-weight:700;">${F.formatNum(r.today_close)}</td>
            <td class="num">${r.session_open !== null ? F.formatNum(r.session_open) : "--"}</td>
            <td class="num ${gCls}">${r.open_gap_pts !== null ? F.formatSigned(r.open_gap_pts) : "--"}</td>
            <td class="num ${gCls}">${r.open_gap_pct !== null ? F.formatPct(r.open_gap_pct, true) : "--"}</td>
            <td><span class="sig-badge ${escHtml(r.status)}">${escHtml(r.status)}</span></td>
            <td class="mono">${r.open_recorded_at ? F.formatTimeIST(r.open_recorded_at) : "--"}</td>
          </tr>
        `;
      })
      .join("");
  }

  // ---------- Modals ----------
  function openModal(id) {
    el(id).classList.remove("hidden");
  }
  function closeModal(id) {
    el(id).classList.add("hidden");
  }

  function renderMappingModal() {
    const tbody = el("mapping-body");
    tbody.innerHTML = state.quoteOrder
      .map((sym) => {
        const inst = state.instruments.get(sym);
        if (!inst) return "";
        return `
          <tr data-map-sym="${escHtml(sym)}">
            <td class="mono" style="font-weight:700;">${escHtml(sym)}</td>
            <td><span class="badge-seg ${inst.session_group === "MCX" ? "mcx" : ""}">${escHtml(inst.exchange)}</span></td>
            <td><input type="number" class="js-map-lot" min="1" value="${inst.lot_size}" /></td>
            <td><input type="number" class="js-map-step" step="0.5" min="0.05" value="${inst.strike_step}" /></td>
            <td class="exp-cell"><input type="text" class="js-map-exp" value="${escHtml(inst.expiries.join(", "))}" /></td>
            <td class="exp-cell"><input type="text" class="js-map-fexp" value="${escHtml(inst.fut_expiries.join(", "))}" /></td>
            <td class="center"><button type="button" class="tbl-btn ok js-save-map" data-sym="${escHtml(sym)}">Save</button></td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll(".js-save-map").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const sym = btn.dataset.sym;
        const tr = btn.closest("tr");
        const lot_size = parseInt(tr.querySelector(".js-map-lot").value, 10);
        const strike_step = parseFloat(tr.querySelector(".js-map-step").value);
        const expiries = tr.querySelector(".js-map-exp").value.split(",").map((s) => s.trim()).filter(Boolean);
        const fut_expiries = tr.querySelector(".js-map-fexp").value.split(",").map((s) => s.trim()).filter(Boolean);
        try {
          const res = await API.updateInstrument(sym, { lot_size, strike_step, expiries, fut_expiries });
          state.instruments.set(sym, res.instrument);
          toast(`Saved ${sym}: lot size ${F.formatInt(res.instrument.lot_size)}`, "ok");
          if (sym === state.activeSymbol) await refreshOptionChain();
          const futRes = await API.futures();
          state.futures = futRes.futures;
          renderFuturesList();
          renderOrderTicket();
        } catch (err) {
          toast(`Save failed: ${err.message}`, "err");
        }
      });
    });
  }

  // ---------- WebSocket Real-Time Stream ----------
  function setWsBadge(online) {
    el("ws-dot").className = `ws-dot ${online ? "online" : "offline"}`;
    el("ws-label").textContent = online ? "LIVE" : "RETRY";
  }

  function connectWebSocket() {
    if (state.ws) {
      try { state.ws.close(); } catch {}
    }
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws/stream`);
    state.ws = ws;

    ws.onopen = () => setWsBadge(true);
    ws.onclose = () => {
      setWsBadge(false);
      clearTimeout(state.wsTimer);
      state.wsTimer = setTimeout(connectWebSocket, 2200);
    };
    ws.onerror = () => setWsBadge(false);

    ws.onmessage = (event) => {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch {
        return;
      }
      if (msg.type === "snapshot") {
        applyQuotesSnapshot(msg.quotes, msg.segments);
        if (msg.feed) {
          state.feed = msg.feed;
          renderFeedStatus();
        }
        if (typeof msg.next_bar_seconds === "number") state.nextBarSeconds = msg.next_bar_seconds;
      } else if (msg.type === "tick" && msg.quote) {
        const q = msg.quote;
        state.quotes.set(q.symbol, q);
        updateSingleTickerTile(q);
        if (q.symbol === state.activeSymbol) {
          el("chain-spot").textContent = F.formatNum(q.ltp);
          if (!state.chainRefreshPending) {
            state.chainRefreshPending = true;
            setTimeout(() => {
              state.chainRefreshPending = false;
              refreshOptionChain();
            }, 2200);
          }
        }
        renderFuturesList();
      } else if (msg.type === "session_update") {
        applyQuotesSnapshot(msg.quotes, msg.segments);
        if (msg.session_refs) state.sessionRefs = msg.session_refs;
        renderBlotter();
        refreshOptionChain();
        renderFuturesList();
      } else if (msg.type === "orders_positions_update") {
        if (msg.orders) state.orders = msg.orders;
        if (msg.positions) state.positionsData = msg.positions;
        renderBlotter();
        renderOrderTicket();
      } else if (msg.type === "automation_update") {
        if (msg.cards) state.automationCards = msg.cards;
        if (msg.signals) state.signalLogs = msg.signals;
        if (msg.orders) state.orders = msg.orders;
        if (msg.positions) state.positionsData = msg.positions;
        renderAutomationCards();
        renderBlotter();
        renderOrderTicket();
      } else if (msg.type === "instrument_updated" && msg.instrument) {
        state.instruments.set(msg.instrument.symbol, msg.instrument);
        renderOrderTicket();
        renderFuturesList();
      } else if (msg.type === "feed_status" && msg.feed) {
        state.feed = msg.feed;
        renderFeedStatus();
      }
    };
  }

  function applyQuotesSnapshot(quotes, segments) {
    if (Array.isArray(quotes)) {
      state.quoteOrder = quotes.map((q) => q.symbol);
      for (const q of quotes) state.quotes.set(q.symbol, q);
      renderTickerStrip();
    }
    if (segments) {
      state.segments = segments;
      renderSegments();
    }
  }

  // ---------- Event Binding ----------
  function bindEvents() {
    el("chain-symbol-select").addEventListener("change", (e) => selectUnderlying(e.target.value));
    el("fut-symbol-select").addEventListener("change", (e) => selectUnderlying(e.target.value));
    el("chain-expiry-select").addEventListener("change", (e) => {
      state.activeExpiry = e.target.value;
      refreshOptionChain();
    });

    document.querySelectorAll("[data-fut-filter]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.futFilter = btn.dataset.futFilter;
        document.querySelectorAll("[data-fut-filter]").forEach((b) => b.classList.toggle("active", b === btn));
        renderFuturesList();
      });
    });

    // Order ticket controls
    el("ticket-side-buy").addEventListener("click", () => { state.ticket.side = "BUY"; renderOrderTicket(); });
    el("ticket-side-sell").addEventListener("click", () => { state.ticket.side = "SELL"; renderOrderTicket(); });
    el("ticket-order-type").addEventListener("change", renderOrderTicket);
    el("ticket-lots").addEventListener("input", renderOrderTicket);
    el("ticket-price").addEventListener("input", renderOrderTicket);
    el("ticket-lots-dec").addEventListener("click", () => {
      const inp = el("ticket-lots");
      inp.value = Math.max(1, parseInt(inp.value || "1", 10) - 1);
      renderOrderTicket();
    });
    el("ticket-lots-inc").addEventListener("click", () => {
      const inp = el("ticket-lots");
      inp.value = Math.min(500, parseInt(inp.value || "1", 10) + 1);
      renderOrderTicket();
    });
    el("order-ticket-form").addEventListener("submit", submitOrder);

    // Blotter tabs
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tab = btn.dataset.tab;
        document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll(".tab-pane").forEach((p) => p.classList.toggle("active", p.id === `pane-${tab}`));
      });
    });

    // Feed switches
    const handleFeedSwitch = async (mode) => {
      try {
        const res = await API.switchFeed(mode);
        state.feed = res.feed;
        renderFeedStatus();
        toast(`Feed switched to ${mode.toUpperCase()} (${res.feed.status})`, mode === "sim" ? "ok" : "warn");
      } catch (err) {
        toast(err.message, "err");
      }
    };
    el("btn-feed-sim").addEventListener("click", () => handleFeedSwitch("sim"));
    el("btn-feed-kotak").addEventListener("click", () => handleFeedSwitch("kotak"));
    el("btn-banner-sim").addEventListener("click", () => handleFeedSwitch("sim"));

    // Modals
    el("btn-open-mapping-modal").addEventListener("click", () => {
      renderMappingModal();
      openModal("mapping-modal");
    });
    el("btn-edit-active-lot").addEventListener("click", () => {
      renderMappingModal();
      openModal("mapping-modal");
    });
    el("btn-open-session-modal").addEventListener("click", () => openModal("session-modal"));
    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
    });
    document.querySelectorAll(".modal-backdrop").forEach((bd) => {
      bd.addEventListener("click", (ev) => {
        if (ev.target === bd) bd.classList.add("hidden");
      });
    });

    // Session controls
    el("btn-lock-close").addEventListener("click", async () => {
      const grp = el("session-group-select").value;
      try {
        await API.lockClose(grp);
        const refs = await API.listSessionRefs();
        state.sessionRefs = refs.session_refs;
        renderBlotter();
        toast(`Locked C: close reference for ${grp} (Open Δ reset to --)`, "ok");
      } catch (err) {
        toast(err.message, "err");
      }
    });

    el("btn-reset-open").addEventListener("click", async () => {
      const grp = el("session-group-select").value;
      try {
        await API.resetOpen(grp);
        const refs = await API.listSessionRefs();
        state.sessionRefs = refs.session_refs;
        renderBlotter();
        toast(`Cleared opening tick for ${grp} (Open Δ: --)`, "warn");
      } catch (err) {
        toast(err.message, "err");
      }
    });

    el("btn-open-next").addEventListener("click", async () => {
      const grp = el("session-group-select").value;
      const rawBias = el("session-gap-bias").value.trim();
      const gapBias = rawBias === "" ? null : parseFloat(rawBias);
      try {
        await API.openNext(grp, gapBias);
        const refs = await API.listSessionRefs();
        state.sessionRefs = refs.session_refs;
        renderBlotter();
        toast(`Opening tick delivered for ${grp} — Open Δ computed & persisted`, "ok");
      } catch (err) {
        toast(err.message, "err");
      }
    });

    el("btn-reset-paper").addEventListener("click", async () => {
      try {
        const res = await API.resetPaper();
        state.orders = res.orders;
        state.signalLogs = res.signals;
        state.positionsData = res.positions;
        state.automationCards = res.cards;
        renderAutomationCards();
        renderBlotter();
        renderOrderTicket();
        toast("Paper account reset (daily close/open refs preserved)", "info");
      } catch (err) {
        toast(err.message, "err");
      }
    });

    // 5m bar countdown ticker
    setInterval(() => {
      const sec = 300 - (Math.floor(Date.now() / 1000) % 300);
      const mm = String(Math.floor(sec / 60)).padStart(2, "0");
      const ss = String(sec % 60).padStart(2, "0");
      el("bar-countdown").textContent = `${mm}:${ss}`;
    }, 1000);
  }

  // ---------- Bootstrap ----------
  async function init() {
    bindEvents();
    try {
      const data = await API.bootstrap("NIFTY");
      state.activeSymbol = data.active_symbol;
      state.instruments = new Map(data.instruments.map((i) => [i.symbol, i]));
      state.optionChain = data.option_chain;
      state.activeExpiry = data.option_chain.expiry;
      state.futures = data.futures;
      state.orders = data.orders;
      state.positionsData = data.positions;
      state.automationCards = data.automation_cards;
      state.signalLogs = data.signal_logs;
      state.sessionRefs = data.session_refs;
      state.feed = data.feed;
      state.nextBarSeconds = data.next_bar_seconds;

      applyQuotesSnapshot(data.quotes, data.segments);
      populateUnderlyingSelects();
      renderOptionChain();
      renderFuturesList();
      renderAutomationCards();
      renderBlotter();
      renderFeedStatus();

      // Preload ATM Call into the single unified Order Ticket
      const oc = data.option_chain;
      const atm = oc.rows.find((r) => r.is_atm) || oc.rows[0];
      if (atm) {
        loadContractIntoTicket({
          symbol: oc.symbol,
          tradingsymbol: atm.ce.tradingsymbol,
          exchange: oc.exchange,
          instrument_type: "OPT",
          option_type: "CE",
          strike: atm.strike,
          expiry: oc.expiry,
          ltp: atm.ce.ltp,
          side: "BUY",
          source: "OPTION CHAIN",
        });
      }

      connectWebSocket();
    } catch (err) {
      toast(`Startup error: ${err.message}`, "err");
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
