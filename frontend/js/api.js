/**
 * Lightweight Fetch wrapper for Omex Quant v2 FastAPI endpoints.
 */
(function (global) {
  async function request(path, options = {}) {
    const res = await fetch(path, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const text = await res.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = { detail: text };
    }
    if (!res.ok) {
      throw new Error(data.detail || `HTTP ${res.status}`);
    }
    return data;
  }

  global.OmexAPI = {
    bootstrap: (symbol) => request(`/api/bootstrap?symbol=${encodeURIComponent(symbol)}`),
    optionChain: (symbol, expiry) => {
      const q = expiry ? `?expiry=${encodeURIComponent(expiry)}` : "";
      return request(`/api/option-chain/${encodeURIComponent(symbol)}${q}`);
    },
    futures: () => request("/api/futures"),
    placeOrder: (payload) => request("/api/orders", { method: "POST", body: JSON.stringify(payload) }),
    fillOrder: (orderId) => request(`/api/orders/${encodeURIComponent(orderId)}/fill`, { method: "POST" }),
    cancelOrder: (orderId) => request(`/api/orders/${encodeURIComponent(orderId)}/cancel`, { method: "POST" }),
    squareOff: (posKey) => request(`/api/positions/${encodeURIComponent(posKey)}/square-off`, { method: "POST" }),
    updateInstrument: (symbol, payload) =>
      request(`/api/instruments/${encodeURIComponent(symbol)}`, { method: "PUT", body: JSON.stringify(payload) }),
    updateAutomation: (cardId, payload) =>
      request(`/api/automation/${encodeURIComponent(cardId)}`, { method: "PATCH", body: JSON.stringify(payload) }),
    evaluateAutomation: (cardId) =>
      request(`/api/automation/${encodeURIComponent(cardId)}/evaluate`, { method: "POST" }),
    lockClose: (sessionGroup) =>
      request("/api/session/lock-close", { method: "POST", body: JSON.stringify({ session_group: sessionGroup }) }),
    resetOpen: (sessionGroup) =>
      request("/api/session/reset-open", { method: "POST", body: JSON.stringify({ session_group: sessionGroup }) }),
    openNext: (sessionGroup, gapBiasPct) =>
      request("/api/session/open-next", {
        method: "POST",
        body: JSON.stringify({ session_group: sessionGroup, gap_bias_pct: gapBiasPct }),
      }),
    listSessionRefs: () => request("/api/session/refs"),
    switchFeed: (mode) => request("/api/feed/mode", { method: "POST", body: JSON.stringify({ mode }) }),
    resetPaper: () => request("/api/paper/reset", { method: "POST" }),
  };
})(window);
