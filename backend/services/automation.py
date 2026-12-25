"""5-minute paper automation engine with per-card Signal Only toggle.

Evaluates lightweight 5-minute OHLC bars built from live ticks.
- When `signal_only` is True: logs BUY/SELL signal in SQLite (`signal_logs`) WITHOUT placing paper orders.
- When `signal_only` is False and `enabled` is True: routes paper orders through `OrderEngine`.
"""

from __future__ import annotations

import math
import time
from collections import deque
from typing import Any

from backend.db import Database, utc_iso
from backend.schemas import OrderCreateRequest
from backend.services.option_chain import build_tradingsymbol
from backend.services.order_engine import OrderEngine
from backend.services.session_tracker import SessionTracker


class FiveMinuteAutomationEngine:
    def __init__(self, db: Database, tracker: SessionTracker, order_engine: OrderEngine) -> None:
        self.db = db
        self.tracker = tracker
        self.order_engine = order_engine
        self._bars: dict[str, deque[dict[str, float]]] = {}
        self._active_bucket: dict[str, int] = {}
        self._last_eval_bucket: int = -1

    def record_tick(self, symbol: str, ltp: float) -> None:
        bucket = int(time.time()) // 300  # 5-minute bar boundary
        if symbol not in self._bars:
            # Seed 10 prior synthetic bars so strategies have warm history immediately
            dq: deque[dict[str, float]] = deque(maxlen=40)
            px = ltp * 0.996
            for i in range(10):
                drift = (ltp - px) / max(1, (10 - i))
                o = round(px, 2)
                c = round(px + drift, 2)
                hi = round(max(o, c) * 1.0012, 2)
                lo = round(min(o, c) * 0.9988, 2)
                dq.append({"open": o, "high": hi, "low": lo, "close": c, "bucket": float(bucket - (10 - i))})
                px = c
            self._bars[symbol] = dq
            self._active_bucket[symbol] = bucket
            self._bars[symbol].append({"open": ltp, "high": ltp, "low": ltp, "close": ltp, "bucket": float(bucket)})
            return

        if bucket > self._active_bucket[symbol]:
            self._active_bucket[symbol] = bucket
            self._bars[symbol].append({"open": ltp, "high": ltp, "low": ltp, "close": ltp, "bucket": float(bucket)})
        else:
            cur = self._bars[symbol][-1]
            cur["high"] = max(cur["high"], ltp)
            cur["low"] = min(cur["low"], ltp)
            cur["close"] = ltp

    def seconds_to_next_bar(self) -> int:
        return 300 - (int(time.time()) % 300)

    def maybe_run_scheduled_cycle(self) -> list[dict[str, Any]]:
        bucket = int(time.time()) // 300
        if self._last_eval_bucket == -1:
            self._last_eval_bucket = bucket
            return []
        if bucket > self._last_eval_bucket:
            self._last_eval_bucket = bucket
            return self.evaluate_all(only_enabled=True, force_signal=False)
        return []

    def _compute_signal(self, card: dict[str, Any], ltp: float) -> tuple[str, str]:
        sym = card["symbol"]
        bars = list(self._bars.get(sym, []))
        if len(bars) < 3:
            return "HOLD", "Warming up 5m bar history"

        closes = [b["close"] for b in bars]
        key = card["strategy_key"]

        if key == "orb_breakout":
            ref_hi = max(b["high"] for b in bars[-4:-1])
            ref_lo = min(b["low"] for b in bars[-4:-1])
            if ltp >= ref_hi:
                return "BUY", f"5m close {ltp:.2f} broke ORB high {ref_hi:.2f}"
            if ltp <= ref_lo:
                return "SELL", f"5m close {ltp:.2f} broke ORB low {ref_lo:.2f}"
            return "HOLD", f"Inside 5m ORB [{ref_lo:.2f} - {ref_hi:.2f}]"

        if key == "vwap_reclaim":
            avg_px = sum(closes[-6:]) / len(closes[-6:])
            prev = closes[-2]
            if ltp > avg_px and prev <= avg_px:
                return "BUY", f"Reclaimed 5m VWAP proxy {avg_px:.2f}"
            if ltp < avg_px and prev >= avg_px:
                return "SELL", f"Lost 5m VWAP proxy {avg_px:.2f}"
            return "BUY" if ltp > avg_px else "SELL", f"5m trend relative to VWAP proxy {avg_px:.2f}"

        if key == "ema_cross":
            ema_fast = sum(closes[-3:]) / min(3, len(closes))
            ema_slow = sum(closes[-8:]) / min(8, len(closes))
            if ema_fast >= ema_slow:
                return "BUY", f"EMA9 {ema_fast:.2f} >= EMA21 {ema_slow:.2f}"
            return "SELL", f"EMA9 {ema_fast:.2f} < EMA21 {ema_slow:.2f}"

        if key == "rsi_momentum":
            diffs = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
            gains = [d for d in diffs[-6:] if d > 0]
            losses = [-d for d in diffs[-6:] if d < 0]
            avg_g = (sum(gains) / 6.0) if gains else 0.001
            avg_l = (sum(losses) / 6.0) if losses else 0.001
            rs = avg_g / avg_l
            rsi = round(100.0 - (100.0 / (1.0 + rs)), 1)
            if rsi >= 58:
                return "BUY", f"5m RSI momentum bullish ({rsi})"
            if rsi <= 42:
                return "SELL", f"5m RSI momentum bearish ({rsi})"
            return "HOLD", f"5m RSI neutral ({rsi})"

        # range_break default
        hi = max(b["high"] for b in bars[-4:-1])
        lo = min(b["low"] for b in bars[-4:-1])
        mid = (hi + lo) / 2.0
        if ltp >= mid:
            return "BUY", f"Above 3-bar 5m midpoint {mid:.2f}"
        return "SELL", f"Below 3-bar 5m midpoint {mid:.2f}"

    def evaluate_card(self, card_id: str, force_signal: bool = True) -> dict[str, Any]:
        card = self.db.get_automation_card(card_id)
        if not card:
            raise ValueError(f"Automation card not found: {card_id}")

        sym = card["symbol"]
        inst = self.db.get_instrument(sym)
        if not inst:
            raise ValueError(f"Unknown symbol on card: {sym}")

        ltp = self.tracker.get_ltp(sym) or float(inst["base_price"])
        self.record_tick(sym, ltp)
        signal, reason = self._compute_signal(card, ltp)
        if force_signal and signal == "HOLD":
            q = self.tracker.get_quote(sym)
            signal = "BUY" if (q and q["day_change"] >= 0) else "SELL"
            reason = f"Manual 5m check bias ({signal}): {reason}"

        now = utc_iso()
        order_id: str | None = None
        action_taken = "NO_ACTION"
        mode = "SIGNAL_ONLY" if card["signal_only"] else "PAPER_AUTO"

        sig_count = int(card["signal_count"])
        ord_count = int(card["order_count"])

        if signal in ("BUY", "SELL"):
            sig_count += 1
            if card["signal_only"]:
                action_taken = "LOGGED_ONLY"
            elif not card["enabled"]:
                action_taken = "SKIPPED_PAUSED"
            else:
                # Build contract and place paper order via unified OrderEngine
                if card["instrument_type"] == "FUT":
                    expiry = inst["fut_expiries"][0]
                    tradingsymbol = build_tradingsymbol(sym, expiry, "FUT")
                    order_req = OrderCreateRequest(
                        symbol=sym,
                        tradingsymbol=tradingsymbol,
                        exchange=inst["exchange"],
                        instrument_type="FUT",
                        expiry=expiry,
                        side=signal,
                        order_type="MARKET",
                        product="MIS",
                        lots=int(card["lots"]),
                        source="AUTO_5M",
                        tag=card["id"],
                    )
                else:
                    step = float(inst["strike_step"])
                    atm = round(ltp / step) * step
                    opt_type = "CE" if signal == "BUY" else "PE"
                    expiry = inst["expiries"][0]
                    tradingsymbol = build_tradingsymbol(sym, expiry, "OPT", atm, opt_type)
                    order_req = OrderCreateRequest(
                        symbol=sym,
                        tradingsymbol=tradingsymbol,
                        exchange=inst["exchange"],
                        instrument_type="OPT",
                        option_type=opt_type,
                        strike=atm,
                        expiry=expiry,
                        side="BUY",
                        order_type="MARKET",
                        product="MIS",
                        lots=int(card["lots"]),
                        source="AUTO_5M",
                        tag=card["id"],
                    )
                order = self.order_engine.place_order(order_req)
                order_id = order["order_id"]
                ord_count += 1
                action_taken = f"ORDER_PLACED ({order_id})"

            log_entry = self.db.insert_signal_log(
                {
                    "card_id": card["id"],
                    "card_name": card["name"],
                    "symbol": sym,
                    "session_group": inst["session_group"],
                    "signal": signal,
                    "price": ltp,
                    "reason": reason,
                    "mode": mode,
                    "action_taken": action_taken,
                    "order_id": order_id,
                    "created_at": now,
                }
            )
        else:
            log_entry = None

        updated_card = self.db.update_automation_card(
            card["id"],
            {
                "last_signal": signal,
                "last_action": action_taken,
                "last_price": round(ltp, 2),
                "last_eval_at": now,
                "signal_count": sig_count,
                "order_count": ord_count,
            },
        )
        return {"card": updated_card, "log": log_entry, "signal": signal, "action_taken": action_taken}

    def evaluate_all(self, only_enabled: bool = True, force_signal: bool = False) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for card in self.db.list_automation_cards():
            if only_enabled and not card["enabled"]:
                continue
            results.append(self.evaluate_card(card["id"], force_signal=force_signal))
        return results
