/**
 * en-IN number formatting utilities used across every financial table & tile.
 */
(function (global) {
  const num2Fmt = new Intl.NumberFormat("en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  const intFmt = new Intl.NumberFormat("en-IN", {
    maximumFractionDigits: 0,
  });
  const strikeFmt = new Intl.NumberFormat("en-IN", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 2,
  });

  function formatNum(value, decimals = 2) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return "--";
    const n = Number(value);
    if (decimals === 0) return intFmt.format(Math.round(n));
    return num2Fmt.format(n);
  }

  function formatInt(value) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return "--";
    return intFmt.format(Math.round(Number(value)));
  }

  function formatINR(value, signed = false) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return "--";
    const n = Number(value);
    const absStr = num2Fmt.format(Math.abs(n));
    if (n < 0) return `-₹${absStr}`;
    if (signed && n > 0) return `+₹${absStr}`;
    return `₹${absStr}`;
  }

  function formatSigned(value, decimals = 2) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return "--";
    const n = Number(value);
    const fmt = decimals === 0 ? intFmt : num2Fmt;
    const absStr = fmt.format(Math.abs(n));
    if (n > 0) return `+${absStr}`;
    if (n < 0) return `-${absStr}`;
    return absStr;
  }

  function formatPct(value, signed = true) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return "--";
    const n = Number(value);
    const absStr = num2Fmt.format(Math.abs(n));
    if (n > 0 && signed) return `+${absStr}%`;
    if (n < 0) return `-${absStr}%`;
    return `${absStr}%`;
  }

  function formatStrike(value) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return "--";
    return strikeFmt.format(Number(value));
  }

  function formatCompactIN(value) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return "--";
    const n = Number(value);
    const abs = Math.abs(n);
    const sign = n < 0 ? "-" : "";
    if (abs >= 1e7) return `${sign}${num2Fmt.format(abs / 1e7)}Cr`;
    if (abs >= 1e5) return `${sign}${num2Fmt.format(abs / 1e5)}L`;
    return intFmt.format(Math.round(n));
  }

  function formatTimeIST(isoStr) {
    if (!isoStr) return "--";
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return String(isoStr);
    return d.toLocaleTimeString("en-IN", {
      timeZone: "Asia/Kolkata",
      hour12: false,
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  }

  function dirClass(value) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return "flat";
    const n = Number(value);
    if (n > 0) return "up";
    if (n < 0) return "down";
    return "flat";
  }

  global.OmexFmt = {
    formatNum,
    formatInt,
    formatINR,
    formatSigned,
    formatPct,
    formatStrike,
    formatCompactIN,
    formatTimeIST,
    dirClass,
  };
})(window);
