"""Option Chain & Futures/Commodity contract builder driven by live underlying LTP."""

from __future__ import annotations

import hashlib
import math
from datetime import date
from typing import Any

from backend.db import Database
from backend.services.session_tracker import SessionTracker


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _bs_price(spot: float, strike: float, t_years: float, iv: float, rate: float, is_call: bool) -> tuple[float, float]:
    """Compact Black-Scholes price & delta approximation for realistic paper chain pricing."""
    t = max(t_years, 1.0 / 365.0)
    sigma = max(iv / 100.0, 0.05)
    sqrt_t = math.sqrt(t)
    d1 = (math.log(max(spot, 0.01) / max(strike, 0.01)) + (rate + 0.5 * sigma * sigma) * t) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    if is_call:
        price = spot * _norm_cdf(d1) - strike * math.exp(-rate * t) * _norm_cdf(d2)
        delta = _norm_cdf(d1)
    else:
        price = strike * math.exp(-rate * t) * _norm_cdf(-d2) - spot * _norm_cdf(-d1)
        delta = _norm_cdf(d1) - 1.0
    return max(price, 0.05), round(delta, 2)


def _deterministic_seed(key: str) -> int:
    return int(hashlib.md5(key.encode("utf-8")).hexdigest()[:8], 16)


def _dte_days(expiry: str) -> int:
    try:
        exp_date = date.fromisoformat(expiry)
        today = date.today()
        return max(1, (exp_date - today).days)
    except ValueError:
        return 14


def _compact_expiry_label(expiry: str) -> str:
    try:
        d = date.fromisoformat(expiry)
        return d.strftime("%d%b").upper()
    except ValueError:
        return expiry.replace("-", "").upper()[:6]


def build_tradingsymbol(symbol: str, expiry: str, instrument_type: str, strike: float = 0.0, option_type: str = "") -> str:
    clean_sym = symbol.replace(" ", "")
    exp_tag = _compact_expiry_label(expiry)
    if instrument_type == "FUT":
        return f"{clean_sym}{exp_tag}FUT"
    if instrument_type == "OPT":
        strike_str = f"{strike:g}" if strike % 1 else f"{int(strike)}"
        return f"{clean_sym}{exp_tag}{strike_str}{option_type}"
    return clean_sym


def build_option_chain(
    db: Database,
    tracker: SessionTracker,
    symbol: str,
    expiry: str | None = None,
    strikes_each_side: int = 8,
) -> dict[str, Any]:
    inst = db.get_instrument(symbol)
    if not inst:
        raise ValueError(f"Unknown instrument: {symbol}")
    quote = tracker.get_quote(symbol)
    spot = float(quote["ltp"]) if quote else float(inst["base_price"])
    expiries = inst["expiries"]
    active_expiry = expiry if (expiry and expiry in expiries) else expiries[0]
    step = float(inst["strike_step"])
    atm = round(spot / step) * step
    dte = _dte_days(active_expiry)
    t_years = dte / 365.0
    rate = 0.068
    base_iv = float(inst["base_iv"])
    tick = float(inst["tick_size"])

    rows: list[dict[str, Any]] = []
    total_ce_oi = 0
    total_pe_oi = 0

    for idx in range(-strikes_each_side, strikes_each_side + 1):
        strike = round(atm + idx * step, 2)
        if strike <= 0:
            continue
        moneyness = (strike - spot) / max(spot, 1.0)
        smile = abs(moneyness) * 32.0 + (0.9 if moneyness < 0 else 0.0)
        ce_iv = round(base_iv + smile, 2)
        pe_iv = round(base_iv + smile + 0.35, 2)

        ce_raw, ce_delta = _bs_price(spot, strike, t_years, ce_iv, rate, is_call=True)
        pe_raw, pe_delta = _bs_price(spot, strike, t_years, pe_iv, rate, is_call=False)

        # Round to instrument tick
        ce_ltp = round(max(tick, round(ce_raw / tick) * tick), 2)
        pe_ltp = round(max(tick, round(pe_raw / tick) * tick), 2)

        seed_ce = _deterministic_seed(f"{symbol}:{active_expiry}:{strike}:CE")
        seed_pe = _deterministic_seed(f"{symbol}:{active_expiry}:{strike}:PE")

        dist_weight = math.exp(-0.22 * abs(idx))
        oi_scale = 180000 if inst["session_group"] == "NFO" else 14000
        ce_oi = int((oi_scale * (0.45 + (seed_ce % 100) / 100.0)) * dist_weight * (1.2 if strike >= atm else 0.65))
        pe_oi = int((oi_scale * (0.45 + (seed_pe % 100) / 100.0)) * dist_weight * (1.2 if strike <= atm else 0.65))
        # Ensure clean multiples of lot size
        lot = int(inst["lot_size"])
        ce_oi = max(lot, (ce_oi // lot) * lot)
        pe_oi = max(lot, (pe_oi // lot) * lot)
        total_ce_oi += ce_oi
        total_pe_oi += pe_oi

        ce_chg_oi = int(((seed_ce % 21) - 8) * 0.015 * ce_oi)
        pe_chg_oi = int(((seed_pe % 21) - 7) * 0.015 * pe_oi)
        ce_vol = int(ce_oi * (0.35 + (seed_ce % 40) / 100.0))
        pe_vol = int(pe_oi * (0.35 + (seed_pe % 40) / 100.0))

        ce_chg_pct = round((((seed_ce % 19) - 9) * 0.9) + (quote["day_change_pct"] * 2.2 if quote else 0.0), 2)
        pe_chg_pct = round((((seed_pe % 19) - 9) * 0.9) - (quote["day_change_pct"] * 2.1 if quote else 0.0), 2)

        spread_ce = max(tick, round(ce_ltp * 0.004, 2))
        spread_pe = max(tick, round(pe_ltp * 0.004, 2))

        rows.append(
            {
                "strike": strike,
                "is_atm": abs(strike - atm) < 1e-6,
                "ce": {
                    "tradingsymbol": build_tradingsymbol(symbol, active_expiry, "OPT", strike, "CE"),
                    "option_type": "CE",
                    "ltp": ce_ltp,
                    "bid": round(max(tick, ce_ltp - spread_ce), 2),
                    "ask": round(ce_ltp + spread_ce, 2),
                    "chg_pct": ce_chg_pct,
                    "oi": ce_oi,
                    "chg_oi": ce_chg_oi,
                    "volume": ce_vol,
                    "iv": ce_iv,
                    "delta": ce_delta,
                },
                "pe": {
                    "tradingsymbol": build_tradingsymbol(symbol, active_expiry, "OPT", strike, "PE"),
                    "option_type": "PE",
                    "ltp": pe_ltp,
                    "bid": round(max(tick, pe_ltp - spread_pe), 2),
                    "ask": round(pe_ltp + spread_pe, 2),
                    "chg_pct": pe_chg_pct,
                    "oi": pe_oi,
                    "chg_oi": pe_chg_oi,
                    "volume": pe_vol,
                    "iv": pe_iv,
                    "delta": pe_delta,
                },
            }
        )

    pcr = round(total_pe_oi / total_ce_oi, 2) if total_ce_oi else 1.0
    max_ce_oi = max((r["ce"]["oi"] for r in rows), default=1)
    max_pe_oi = max((r["pe"]["oi"] for r in rows), default=1)

    return {
        "symbol": symbol,
        "display_name": inst["display_name"],
        "exchange": inst["exchange"],
        "session_group": inst["session_group"],
        "asset_class": inst["asset_class"],
        "lot_size": inst["lot_size"],
        "strike_step": step,
        "tick_size": tick,
        "quote_unit": inst["quote_unit"],
        "spot": round(spot, 2),
        "atm_strike": atm,
        "expiry": active_expiry,
        "expiries": expiries,
        "dte": dte,
        "pcr": pcr,
        "total_ce_oi": total_ce_oi,
        "total_pe_oi": total_pe_oi,
        "max_ce_oi": max_ce_oi,
        "max_pe_oi": max_pe_oi,
        "rows": rows,
    }


def build_futures_list(db: Database, tracker: SessionTracker) -> list[dict[str, Any]]:
    """Build active Futures / Commodity contracts across all 11 symbols for the right switcher window."""
    items: list[dict[str, Any]] = []
    for inst in db.list_instruments():
        sym = inst["symbol"]
        q = tracker.get_quote(sym)
        spot = float(q["ltp"]) if q else float(inst["base_price"])
        prev_close = float(q["prev_close"]) if q else spot
        tick = float(inst["tick_size"])
        lot = int(inst["lot_size"])
        day_pct = float(q["day_change_pct"]) if q else 0.0

        for idx, exp in enumerate(inst["fut_expiries"]):
            dte = _dte_days(exp)
            carry = 0.068 * (dte / 365.0)
            fut_ltp = round(spot * (1.0 + carry * (0.95 + idx * 0.08)), 2)
            basis = round(fut_ltp - spot, 2)
            basis_pct = round((basis / spot) * 100.0, 2) if spot else 0.0
            seed = _deterministic_seed(f"{sym}:{exp}:FUT")
            oi_base = 850000 if inst["session_group"] == "NFO" else 65000
            decay = 1.0 if idx == 0 else (0.38 if idx == 1 else 0.14)
            oi = max(lot, int((oi_base * decay * (0.7 + (seed % 50) / 100.0)) // lot) * lot)
            vol = int(oi * (0.45 + (seed % 35) / 100.0))
            spread = max(tick, round(fut_ltp * 0.0004, 2))
            items.append(
                {
                    "symbol": sym,
                    "display_name": inst["display_name"],
                    "tradingsymbol": build_tradingsymbol(sym, exp, "FUT"),
                    "exchange": inst["exchange"],
                    "session_group": inst["session_group"],
                    "asset_class": inst["asset_class"],
                    "expiry": exp,
                    "expiry_label": _compact_expiry_label(exp),
                    "tier": "NEAR" if idx == 0 else ("NEXT" if idx == 1 else "FAR"),
                    "dte": dte,
                    "lot_size": lot,
                    "tick_size": tick,
                    "quote_unit": inst["quote_unit"],
                    "ltp": fut_ltp,
                    "spot": round(spot, 2),
                    "prev_close": round(prev_close * (1.0 + carry * (0.95 + idx * 0.08)), 2),
                    "chg_pct": round(day_pct + (idx * 0.03), 2),
                    "basis": basis,
                    "basis_pct": basis_pct,
                    "bid": round(fut_ltp - spread, 2),
                    "ask": round(fut_ltp + spread, 2),
                    "oi": oi,
                    "volume": vol,
                }
            )
    return items


def estimate_contract_price(
    db: Database,
    tracker: SessionTracker,
    symbol: str,
    instrument_type: str,
    expiry: str,
    strike: float = 0.0,
    option_type: str = "",
) -> float:
    """Resolve current mark price for any paper contract from live underlying LTP."""
    inst = db.get_instrument(symbol)
    if not inst:
        return 0.0
    spot = tracker.get_ltp(symbol) or float(inst["base_price"])
    if instrument_type == "SPOT":
        return round(spot, 2)
    if instrument_type == "FUT":
        dte = _dte_days(expiry or inst["fut_expiries"][0])
        carry = 0.068 * (dte / 365.0)
        return round(spot * (1.0 + carry), 2)
    if instrument_type == "OPT":
        dte = _dte_days(expiry or inst["expiries"][0])
        is_call = option_type.upper() != "PE"
        px, _ = _bs_price(spot, max(strike, inst["strike_step"]), dte / 365.0, float(inst["base_iv"]), 0.068, is_call)
        tick = float(inst["tick_size"])
        return round(max(tick, round(px / tick) * tick), 2)
    return round(spot, 2)
