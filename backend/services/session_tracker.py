"""Per-segment daily close/open reference tracker persisted in SQLite.

Keyed by `session_group` ('NFO' for NIFTY/SENSEX/BANKNIFTY/MIDCPNIFTY/INDIA VIX,
'MCX' for GOLD/GOLDM/SILVER/SILVERM/SILVERMIC/CRUDEOIL) so equity and commodity
close/open resets occur independently and survive server restarts.
"""

from __future__ import annotations

import threading
from datetime import date, timedelta
from typing import Any

from backend.config import Settings
from backend.db import Database, utc_iso
from backend.instruments import SYMBOL_ORDER
from backend.market_hours import get_segment_status, is_segment_open


class SessionTracker:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self._lock = threading.RLock()
        self._quotes: dict[str, dict[str, Any]] = {}
        self._refs: dict[str, dict[str, Any]] = {}
        self._session_dates: dict[str, str] = {}
        self._session_phases: dict[str, str] = {}
        self._load_from_db()

    def _load_from_db(self) -> None:
        with self._lock:
            for grp in ("NFO", "MCX"):
                self._session_dates[grp] = self.db.get_meta(
                    f"session_date:{grp}",
                    get_segment_status(grp, self.settings)["session_date"],
                )
                self._session_phases[grp] = self.db.get_meta(
                    f"session_phase:{grp}", "LIVE_OPENED"
                )

            for inst in self.db.list_instruments():
                sym = inst["symbol"]
                grp = inst["session_group"]
                sess_date = self._session_dates[grp]
                ref = self.db.get_session_ref(sym, grp, sess_date)
                if not ref:
                    ref = self.db.get_latest_session_ref(sym)
                if not ref:
                    base = inst["base_price"]
                    ref = {
                        "symbol": sym,
                        "session_group": grp,
                        "session_date": sess_date,
                        "prev_close": base,
                        "today_close": base,
                        "last_ltp": base,
                        "session_open": None,
                        "open_gap_pts": None,
                        "open_gap_pct": None,
                        "status": "AWAITING_OPEN",
                        "close_recorded_at": utc_iso(),
                        "open_recorded_at": None,
                        "updated_at": utc_iso(),
                    }
                    self.db.upsert_session_ref(ref)
                self._refs[sym] = dict(ref)
                ltp = float(ref.get("last_ltp") or inst["base_price"])
                prev_close = float(ref.get("today_close") or ref.get("prev_close") or ltp)
                self._quotes[sym] = {
                    "symbol": sym,
                    "display_name": inst["display_name"],
                    "exchange": inst["exchange"],
                    "session_group": grp,
                    "asset_class": inst["asset_class"],
                    "quote_unit": inst["quote_unit"],
                    "ltp": round(ltp, 2),
                    "prev_close": round(prev_close, 2),
                    "day_change": round(ltp - prev_close, 2),
                    "day_change_pct": round(((ltp - prev_close) / prev_close) * 100.0, 2) if prev_close else 0.0,
                    "high": round(max(ltp, float(ref.get("session_open") or ltp)), 2),
                    "low": round(min(ltp, float(ref.get("session_open") or ltp)), 2),
                    "volume": 0,
                    "oi": 0,
                    "bid": round(ltp - inst["tick_size"], 2),
                    "ask": round(ltp + inst["tick_size"], 2),
                    "session_date": ref["session_date"],
                    "close_ref": ref.get("today_close") if ref.get("today_close") is not None else ref.get("prev_close"),
                    "session_open": ref.get("session_open"),
                    "open_gap_pts": ref.get("open_gap_pts"),
                    "open_gap_pct": ref.get("open_gap_pct"),
                    "ref_status": ref.get("status", "AWAITING_OPEN"),
                    "session_phase": self._session_phases[grp],
                    "updated_at": ref.get("updated_at") or utc_iso(),
                    "tick_dir": "flat",
                }

    def get_segment_overview(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            out: dict[str, dict[str, Any]] = {}
            for grp in ("NFO", "MCX"):
                sched = get_segment_status(grp, self.settings)
                sched["logical_session_date"] = self._session_dates[grp]
                sched["logical_phase"] = self._session_phases[grp]
                out[grp] = sched
            return out

    def get_quotes(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(self._quotes[s]) for s in SYMBOL_ORDER if s in self._quotes]

    def get_quote(self, symbol: str) -> dict[str, Any] | None:
        with self._lock:
            q = self._quotes.get(symbol)
            return dict(q) if q else None

    def get_ltp(self, symbol: str) -> float:
        with self._lock:
            q = self._quotes.get(symbol)
            return float(q["ltp"]) if q else 0.0

    def is_group_accepting_open(self, session_group: str) -> bool:
        with self._lock:
            phase = self._session_phases.get(session_group, "LIVE_OPENED")
            if phase == "PRE_OPEN_WAIT":
                return False
            if phase == "LIVE_OPENED":
                return True
            return is_segment_open(session_group, self.settings)

    def _compute_gap(self, session_open: float, ref_close: float | None) -> tuple[float | None, float | None]:
        if ref_close is None or ref_close <= 0:
            return None, None
        gap_pts = round(session_open - ref_close, 2)
        gap_pct = round((gap_pts / ref_close) * 100.0, 2)
        return gap_pts, gap_pct

    def on_tick(
        self,
        symbol: str,
        ltp: float,
        *,
        exchange_close: float | None = None,
        exchange_open: float | None = None,
        volume: int | None = None,
        oi: int | None = None,
        high: float | None = None,
        low: float | None = None,
        bid: float | None = None,
        ask: float | None = None,
        record_open_if_waiting: bool = False,
        persist_ltp: bool = False,
        source_session_date: str | None = None,
    ) -> dict[str, Any] | None:
        """Process an incoming tick from simulator or Kotak Neo WebSocket."""
        with self._lock:
            if symbol not in self._quotes:
                return None
            q = self._quotes[symbol]
            ref = self._refs[symbol]
            grp = q["session_group"]
            now = utc_iso()
            ltp_r = round(float(ltp), 2)
            prev_ltp = float(q["ltp"])
            tick_dir = "up" if ltp_r > prev_ltp else ("down" if ltp_r < prev_ltp else q.get("tick_dir", "flat"))

            # Automatic IST date rollover detection (for live Kotak Neo feeds)
            if source_session_date and source_session_date > ref["session_date"]:
                prior_close = float(exchange_close) if exchange_close else float(ref.get("today_close") or ref.get("last_ltp") or prev_ltp)
                ref = {
                    "symbol": symbol,
                    "session_group": grp,
                    "session_date": source_session_date,
                    "prev_close": round(prior_close, 2),
                    "today_close": round(prior_close, 2),
                    "last_ltp": ltp_r,
                    "session_open": None,
                    "open_gap_pts": None,
                    "open_gap_pct": None,
                    "status": "AWAITING_OPEN",
                    "close_recorded_at": now,
                    "open_recorded_at": None,
                    "updated_at": now,
                }
                self._session_dates[grp] = source_session_date
                self.db.set_meta(f"session_date:{grp}", source_session_date)
                self._refs[symbol] = ref
                self.db.upsert_session_ref(ref)

            dirty_ref = False
            # Update authoritative close if Kotak Neo sends previous close on feed
            if exchange_close is not None and exchange_close > 0:
                ec = round(float(exchange_close), 2)
                if ref.get("today_close") != ec and ref.get("status") == "AWAITING_OPEN":
                    ref["today_close"] = ec
                    ref["prev_close"] = ec
                    dirty_ref = True

            # Capture tomorrow's opening tick when awaiting open
            phase = self._session_phases.get(grp, "LIVE_OPENED")
            should_record_open = (
                ref.get("session_open") is None
                and ref.get("status") == "AWAITING_OPEN"
                and (record_open_if_waiting or phase == "LIVE_OPENED" or exchange_open is not None)
            )
            if should_record_open:
                open_px = round(float(exchange_open if exchange_open and exchange_open > 0 else ltp_r), 2)
                ref_close = ref.get("today_close") if ref.get("today_close") is not None else ref.get("prev_close")
                gap_pts, gap_pct = self._compute_gap(open_px, float(ref_close) if ref_close is not None else None)
                ref["session_open"] = open_px
                ref["open_gap_pts"] = gap_pts
                ref["open_gap_pct"] = gap_pct
                ref["status"] = "OPEN_RECORDED"
                ref["open_recorded_at"] = now
                ref["last_ltp"] = ltp_r
                dirty_ref = True

            if persist_ltp or dirty_ref:
                ref["last_ltp"] = ltp_r
                ref["updated_at"] = now
                self.db.upsert_session_ref(ref)

            close_ref = ref.get("today_close") if ref.get("today_close") is not None else ref.get("prev_close")
            close_f = float(close_ref) if close_ref is not None else ltp_r
            day_change = round(ltp_r - close_f, 2)
            day_change_pct = round((day_change / close_f) * 100.0, 2) if close_f else 0.0

            q["ltp"] = ltp_r
            q["prev_close"] = round(close_f, 2)
            q["close_ref"] = round(close_f, 2)
            q["day_change"] = day_change
            q["day_change_pct"] = day_change_pct
            q["high"] = round(float(high) if high is not None else max(q["high"], ltp_r), 2)
            q["low"] = round(float(low) if low is not None else min(q["low"], ltp_r), 2)
            if volume is not None:
                q["volume"] = int(volume)
            if oi is not None:
                q["oi"] = int(oi)
            if bid is not None:
                q["bid"] = round(float(bid), 2)
            if ask is not None:
                q["ask"] = round(float(ask), 2)
            q["session_date"] = ref["session_date"]
            q["session_open"] = ref.get("session_open")
            q["open_gap_pts"] = ref.get("open_gap_pts")
            q["open_gap_pct"] = ref.get("open_gap_pct")
            q["ref_status"] = ref.get("status", "AWAITING_OPEN")
            q["session_phase"] = self._session_phases.get(grp, "LIVE_OPENED")
            q["updated_at"] = now
            q["tick_dir"] = tick_dir

            return dict(q)

    def _target_groups(self, session_group: str) -> list[str]:
        g = session_group.upper()
        return ["NFO", "MCX"] if g == "ALL" else [g]

    def _next_trading_date(self, current_iso: str) -> str:
        try:
            d = date.fromisoformat(current_iso)
        except ValueError:
            d = date.today()
        d = d + timedelta(days=1)
        while d.weekday() >= 5:  # Skip Sat/Sun
            d = d + timedelta(days=1)
        return d.isoformat()

    def lock_eod_close(self, session_group: str = "ALL") -> list[dict[str, Any]]:
        """Lock today's closing price (C: ...) per segment and clear Open Δ to -- awaiting next open."""
        updated: list[dict[str, Any]] = []
        now = utc_iso()
        with self._lock:
            for grp in self._target_groups(session_group):
                self._session_phases[grp] = "PRE_OPEN_WAIT"
                self.db.set_meta(f"session_phase:{grp}", "PRE_OPEN_WAIT")
                sess_date = self._session_dates[grp]

                for sym in SYMBOL_ORDER:
                    q = self._quotes.get(sym)
                    if not q or q["session_group"] != grp:
                        continue
                    close_px = round(float(q["ltp"]), 2)
                    ref = {
                        "symbol": sym,
                        "session_group": grp,
                        "session_date": sess_date,
                        "prev_close": self._refs[sym].get("prev_close", close_px),
                        "today_close": close_px,
                        "last_ltp": close_px,
                        "session_open": None,
                        "open_gap_pts": None,
                        "open_gap_pct": None,
                        "status": "AWAITING_OPEN",
                        "close_recorded_at": now,
                        "open_recorded_at": None,
                        "updated_at": now,
                    }
                    self._refs[sym] = ref
                    self.db.upsert_session_ref(ref)
                    q["close_ref"] = close_px
                    q["prev_close"] = close_px
                    q["day_change"] = 0.0
                    q["day_change_pct"] = 0.0
                    q["session_open"] = None
                    q["open_gap_pts"] = None
                    q["open_gap_pct"] = None
                    q["ref_status"] = "AWAITING_OPEN"
                    q["session_phase"] = "PRE_OPEN_WAIT"
                    q["high"] = close_px
                    q["low"] = close_px
                    q["updated_at"] = now
                    updated.append(dict(q))
        return updated

    def rollover_and_open(
        self,
        session_group: str = "ALL",
        gap_map: dict[str, float] | None = None,
    ) -> list[dict[str, Any]]:
        """Roll session date forward for the chosen segment and deliver the opening tick."""
        updated: list[dict[str, Any]] = []
        now = utc_iso()
        with self._lock:
            for grp in self._target_groups(session_group):
                next_date = self._next_trading_date(self._session_dates[grp])
                self._session_dates[grp] = next_date
                self._session_phases[grp] = "LIVE_OPENED"
                self.db.set_meta(f"session_date:{grp}", next_date)
                self.db.set_meta(f"session_phase:{grp}", "LIVE_OPENED")

                for sym in SYMBOL_ORDER:
                    q = self._quotes.get(sym)
                    if not q or q["session_group"] != grp:
                        continue
                    prev_ref = self._refs[sym]
                    close_px = round(float(prev_ref.get("today_close") or q["ltp"]), 2)
                    pct_move = (gap_map or {}).get(sym, 0.0)
                    open_px = round(close_px * (1.0 + pct_move / 100.0), 2)
                    gap_pts, gap_pct = self._compute_gap(open_px, close_px)
                    new_ref = {
                        "symbol": sym,
                        "session_group": grp,
                        "session_date": next_date,
                        "prev_close": close_px,
                        "today_close": close_px,
                        "last_ltp": open_px,
                        "session_open": open_px,
                        "open_gap_pts": gap_pts,
                        "open_gap_pct": gap_pct,
                        "status": "OPEN_RECORDED",
                        "close_recorded_at": prev_ref.get("close_recorded_at") or now,
                        "open_recorded_at": now,
                        "updated_at": now,
                    }
                    self._refs[sym] = new_ref
                    self.db.upsert_session_ref(new_ref)

                    q["ltp"] = open_px
                    q["prev_close"] = close_px
                    q["close_ref"] = close_px
                    q["day_change"] = gap_pts or 0.0
                    q["day_change_pct"] = gap_pct or 0.0
                    q["high"] = open_px
                    q["low"] = open_px
                    q["session_date"] = next_date
                    q["session_open"] = open_px
                    q["open_gap_pts"] = gap_pts
                    q["open_gap_pct"] = gap_pct
                    q["ref_status"] = "OPEN_RECORDED"
                    q["session_phase"] = "LIVE_OPENED"
                    q["tick_dir"] = "up" if (gap_pts or 0.0) >= 0 else "down"
                    q["updated_at"] = now
                    updated.append(dict(q))
        return updated

    def reset_open_to_waiting(self, session_group: str = "ALL") -> list[dict[str, Any]]:
        """Clear today's recorded opening tick while keeping close reference (shows Open Δ: --)."""
        updated: list[dict[str, Any]] = []
        now = utc_iso()
        with self._lock:
            for grp in self._target_groups(session_group):
                self._session_phases[grp] = "PRE_OPEN_WAIT"
                self.db.set_meta(f"session_phase:{grp}", "PRE_OPEN_WAIT")
                for sym in SYMBOL_ORDER:
                    q = self._quotes.get(sym)
                    if not q or q["session_group"] != grp:
                        continue
                    ref = dict(self._refs[sym])
                    ref["session_open"] = None
                    ref["open_gap_pts"] = None
                    ref["open_gap_pct"] = None
                    ref["status"] = "AWAITING_OPEN"
                    ref["open_recorded_at"] = None
                    ref["updated_at"] = now
                    self._refs[sym] = ref
                    self.db.upsert_session_ref(ref)
                    q["session_open"] = None
                    q["open_gap_pts"] = None
                    q["open_gap_pct"] = None
                    q["ref_status"] = "AWAITING_OPEN"
                    q["session_phase"] = "PRE_OPEN_WAIT"
                    q["updated_at"] = now
                    updated.append(dict(q))
        return updated
