"""Simulated real-time market tick feed for testing before Kotak Neo .env is wired."""

from __future__ import annotations

import asyncio
import random
from typing import Any

from backend.feeds.base import MarketFeedAdapter, MarketTick, TickCallback
from backend.market_hours import now_ist
from backend.services.session_tracker import SessionTracker


class SimulatorFeedAdapter(MarketFeedAdapter):
    mode_name = "sim"

    def __init__(self, on_tick: TickCallback, tracker: SessionTracker, tick_ms: int = 800) -> None:
        super().__init__(on_tick)
        self.tracker = tracker
        self.tick_ms = max(200, int(tick_ms))
        self._instruments: dict[str, dict[str, Any]] = {}
        self._volumes: dict[str, int] = {}
        self._ois: dict[str, int] = {}
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._tick_count = 0

    async def start(self, instruments: list[dict[str, Any]]) -> None:
        await self.subscribe(instruments)
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="omex-sim-feed")

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def subscribe(self, instruments: list[dict[str, Any]]) -> None:
        for inst in instruments:
            sym = inst["symbol"]
            self._instruments[sym] = inst
            if sym not in self._volumes:
                self._volumes[sym] = random.randint(150000, 1250000) if inst["session_group"] == "NFO" else random.randint(8000, 75000)
            if sym not in self._ois:
                self._ois[sym] = random.randint(450000, 2800000) if inst["session_group"] == "NFO" else random.randint(12000, 95000)

    def health(self) -> dict[str, Any]:
        return {
            "mode": self.mode_name,
            "connected": self._running,
            "status": "STREAMING_SIM" if self._running else "STOPPED",
            "subscribed_count": len(self._instruments),
            "ticks_emitted": self._tick_count,
            "tick_interval_ms": self.tick_ms,
        }

    async def _loop(self) -> None:
        rng = random.Random()
        while self._running:
            try:
                symbols = list(self._instruments.keys())
                # Update 3-5 symbols per cycle for crisp, natural terminal activity
                batch = rng.sample(symbols, k=min(len(symbols), rng.randint(3, 6))) if symbols else []
                for sym in batch:
                    inst = self._instruments[sym]
                    q = self.tracker.get_quote(sym)
                    if not q:
                        continue
                    # Hold flat during simulated pre-open wait so Open Δ stays "--"
                    if q.get("session_phase") == "PRE_OPEN_WAIT":
                        continue

                    ltp = float(q["ltp"])
                    tick_size = float(inst["tick_size"])
                    vol_scale = 0.0012 if sym == "INDIA VIX" else (0.00055 if inst["session_group"] == "NFO" else 0.00065)
                    # Gentle mean reversion around close ref
                    close_ref = float(q.get("close_ref") or ltp)
                    pull = (close_ref - ltp) * 0.004
                    step = ltp * rng.gauss(0.0, vol_scale) + pull
                    new_ltp = max(tick_size * 5, round(round((ltp + step) / tick_size) * tick_size, 2))
                    if abs(new_ltp - ltp) < 1e-6:
                        new_ltp = round(ltp + rng.choice([-tick_size, tick_size]), 2)

                    self._volumes[sym] += rng.randint(120, 2400) if inst["session_group"] == "NFO" else rng.randint(10, 280)
                    if rng.random() < 0.35:
                        self._ois[sym] = max(0, self._ois[sym] + rng.randint(-1500, 2500))

                    spread = max(tick_size, round(new_ltp * 0.00018, 2))
                    tick = MarketTick(
                        symbol=sym,
                        ltp=new_ltp,
                        high=max(float(q["high"]), new_ltp),
                        low=min(float(q["low"]), new_ltp),
                        volume=self._volumes[sym],
                        oi=self._ois[sym],
                        bid=round(new_ltp - spread, 2),
                        ask=round(new_ltp + spread, 2),
                        source_session_date=None,
                    )
                    self._tick_count += 1
                    await self._on_tick(tick)

                await asyncio.sleep(self.tick_ms / 1000.0)
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(1.0)
