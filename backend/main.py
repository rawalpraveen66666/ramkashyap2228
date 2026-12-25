"""Omex Quant v2 — FastAPI application & real-time WebSocket broadcaster."""

from __future__ import annotations

import asyncio
import json
import logging
import random
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.config import BASE_DIR, Settings, get_settings
from backend.db import Database
from backend.feeds.base import MarketFeedAdapter, MarketTick
from backend.feeds.kotak_neo import KotakNeoFeedAdapter
from backend.feeds.simulator import SimulatorFeedAdapter
from backend.schemas import (
    AutomationUpdateRequest,
    FeedModeRequest,
    InstrumentUpdateRequest,
    OrderCreateRequest,
    SessionActionRequest,
)
from backend.services.automation import FiveMinuteAutomationEngine
from backend.services.option_chain import build_futures_list, build_option_chain
from backend.services.order_engine import OrderEngine
from backend.services.session_tracker import SessionTracker

logger = logging.getLogger("omex.app")


class ConnectionManager:
    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._clients.add(ws)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)

    async def broadcast(self, message: dict[str, Any]) -> None:
        if not self._clients:
            return
        payload = json.dumps(message)
        stale: list[WebSocket] = []
        async with self._lock:
            targets = list(self._clients)
        for ws in targets:
            try:
                await ws.send_text(payload)
            except Exception:
                stale.append(ws)
        if stale:
            async with self._lock:
                for ws in stale:
                    self._clients.discard(ws)


class AppState:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db = Database(settings.db_path)
        self.tracker = SessionTracker(self.db, settings)
        self.order_engine = OrderEngine(self.db, self.tracker, settings)
        self.automation = FiveMinuteAutomationEngine(self.db, self.tracker, self.order_engine)
        self.ws_manager = ConnectionManager()
        self.feed: MarketFeedAdapter | None = None
        self.feed_mode: str = settings.feed_mode if settings.feed_mode in ("sim", "kotak") else "sim"
        self._tick_persist_counter = 0

    async def on_market_tick(self, tick: MarketTick) -> None:
        self._tick_persist_counter += 1
        persist = (self._tick_persist_counter % 15 == 0)
        updated = self.tracker.on_tick(
            tick.symbol,
            tick.ltp,
            exchange_close=tick.exchange_close,
            exchange_open=tick.exchange_open,
            volume=tick.volume,
            oi=tick.oi,
            high=tick.high,
            low=tick.low,
            bid=tick.bid,
            ask=tick.ask,
            persist_ltp=persist,
            source_session_date=tick.source_session_date,
        )
        if not updated:
            return
        self.automation.record_tick(tick.symbol, float(updated["ltp"]))
        auto_results = self.automation.maybe_run_scheduled_cycle()
        await self.ws_manager.broadcast({"type": "tick", "quote": updated})
        if auto_results:
            await self.ws_manager.broadcast(
                {
                    "type": "automation_update",
                    "cards": self.db.list_automation_cards(),
                    "signals": self.db.list_signal_logs(limit=40),
                    "positions": self.order_engine.get_positions_with_mtm(),
                    "orders": self.db.list_orders(limit=100),
                }
            )

    async def start_feed(self, mode: str | None = None) -> dict[str, Any]:
        if self.feed:
            await self.feed.stop()
        chosen = (mode or self.feed_mode).lower()
        if chosen not in ("sim", "kotak"):
            chosen = "sim"
        self.feed_mode = chosen
        instruments = self.db.list_instruments()
        if chosen == "kotak":
            self.feed = KotakNeoFeedAdapter(self.on_market_tick, self.settings)
        else:
            self.feed = SimulatorFeedAdapter(self.on_market_tick, self.tracker, self.settings.sim_tick_ms)
        await self.feed.start(instruments)
        return self.feed.health()

    async def shutdown(self) -> None:
        if self.feed:
            await self.feed.stop()
        self.db.close()


def create_app(settings_override: Settings | None = None) -> FastAPI:
    settings = settings_override or get_settings()
    state = AppState(settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await state.start_feed(state.feed_mode)
        yield
        await state.shutdown()

    app = FastAPI(title="Omex Quant v2 Paper Trading API", version="2.0.0", lifespan=lifespan)
    app.state.omex = state

    frontend_dir = BASE_DIR / "frontend"
    if frontend_dir.exists():
        app.mount("/static", StaticFiles(directory=str(frontend_dir)), name="static")

    @app.get("/")
    async def serve_index() -> FileResponse:
        index_path = frontend_dir / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=404, detail="Frontend index.html missing")
        return FileResponse(str(index_path))

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Any:
        from fastapi.responses import Response

        return Response(status_code=204)

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "app": "Omex Quant v2",
            "feed": state.feed.health() if state.feed else {"mode": state.feed_mode, "connected": False},
            "segments": state.tracker.get_segment_overview(),
            "next_bar_seconds": state.automation.seconds_to_next_bar(),
            "db_path": str(settings.db_path),
        }

    @app.get("/api/bootstrap")
    async def bootstrap(symbol: str = Query(default="NIFTY")) -> dict[str, Any]:
        instruments = state.db.list_instruments()
        active_sym = symbol if state.db.get_instrument(symbol) else "NIFTY"
        return {
            "quotes": state.tracker.get_quotes(),
            "segments": state.tracker.get_segment_overview(),
            "instruments": instruments,
            "active_symbol": active_sym,
            "option_chain": build_option_chain(state.db, state.tracker, active_sym),
            "futures": build_futures_list(state.db, state.tracker),
            "orders": state.db.list_orders(limit=150),
            "positions": state.order_engine.get_positions_with_mtm(),
            "automation_cards": state.db.list_automation_cards(),
            "signal_logs": state.db.list_signal_logs(limit=100),
            "session_refs": state.db.list_session_refs(limit=55),
            "feed": state.feed.health() if state.feed else {"mode": state.feed_mode, "connected": False},
            "next_bar_seconds": state.automation.seconds_to_next_bar(),
        }

    @app.get("/api/quotes")
    async def get_quotes() -> dict[str, Any]:
        return {
            "quotes": state.tracker.get_quotes(),
            "segments": state.tracker.get_segment_overview(),
            "next_bar_seconds": state.automation.seconds_to_next_bar(),
        }

    @app.get("/api/option-chain/{symbol}")
    async def get_option_chain(symbol: str, expiry: str | None = Query(default=None)) -> dict[str, Any]:
        try:
            return build_option_chain(state.db, state.tracker, symbol, expiry=expiry)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.get("/api/futures")
    async def get_futures() -> dict[str, Any]:
        return {"futures": build_futures_list(state.db, state.tracker)}

    @app.get("/api/instruments")
    async def get_instruments() -> dict[str, Any]:
        return {"instruments": state.db.list_instruments()}

    @app.put("/api/instruments/{symbol}")
    async def update_instrument(symbol: str, req: InstrumentUpdateRequest) -> dict[str, Any]:
        updated = state.db.update_instrument(
            symbol=symbol,
            lot_size=req.lot_size,
            expiries=req.expiries,
            fut_expiries=req.fut_expiries,
            strike_step=req.strike_step,
            tick_size=req.tick_size,
            margin_rate=req.margin_rate,
        )
        if not updated:
            raise HTTPException(status_code=404, detail=f"Instrument not found: {symbol}")
        await state.ws_manager.broadcast({"type": "instrument_updated", "instrument": updated})
        return {"instrument": updated}

    @app.get("/api/orders")
    async def list_orders() -> dict[str, Any]:
        return {"orders": state.db.list_orders(limit=200)}

    @app.post("/api/orders")
    async def create_order(req: OrderCreateRequest) -> dict[str, Any]:
        try:
            order = state.order_engine.place_order(req)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        positions = state.order_engine.get_positions_with_mtm()
        await state.ws_manager.broadcast(
            {"type": "orders_positions_update", "orders": state.db.list_orders(limit=150), "positions": positions}
        )
        return {"order": order, "positions": positions}

    @app.post("/api/orders/{order_id}/fill")
    async def fill_order(order_id: str) -> dict[str, Any]:
        try:
            order = state.order_engine.fill_open_order(order_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        positions = state.order_engine.get_positions_with_mtm()
        await state.ws_manager.broadcast(
            {"type": "orders_positions_update", "orders": state.db.list_orders(limit=150), "positions": positions}
        )
        return {"order": order, "positions": positions}

    @app.post("/api/orders/{order_id}/cancel")
    async def cancel_order(order_id: str) -> dict[str, Any]:
        try:
            order = state.order_engine.cancel_order(order_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        await state.ws_manager.broadcast({"type": "orders_positions_update", "orders": state.db.list_orders(limit=150)})
        return {"order": order}

    @app.get("/api/positions")
    async def list_positions() -> dict[str, Any]:
        return state.order_engine.get_positions_with_mtm()

    @app.post("/api/positions/{position_key:path}/square-off")
    async def square_off(position_key: str) -> dict[str, Any]:
        try:
            order = state.order_engine.square_off_position(position_key)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        positions = state.order_engine.get_positions_with_mtm()
        await state.ws_manager.broadcast(
            {"type": "orders_positions_update", "orders": state.db.list_orders(limit=150), "positions": positions}
        )
        return {"order": order, "positions": positions}

    @app.get("/api/automation")
    async def list_automation() -> dict[str, Any]:
        return {
            "cards": state.db.list_automation_cards(),
            "signals": state.db.list_signal_logs(limit=100),
            "next_bar_seconds": state.automation.seconds_to_next_bar(),
        }

    @app.patch("/api/automation/{card_id}")
    async def update_automation(card_id: str, req: AutomationUpdateRequest) -> dict[str, Any]:
        payload = {k: v for k, v in req.model_dump().items() if v is not None}
        if "symbol" in payload and not state.db.get_instrument(payload["symbol"]):
            raise HTTPException(status_code=400, detail=f"Invalid symbol: {payload['symbol']}")
        card = state.db.update_automation_card(card_id, payload)
        if not card:
            raise HTTPException(status_code=404, detail=f"Automation card not found: {card_id}")
        await state.ws_manager.broadcast({"type": "automation_update", "cards": state.db.list_automation_cards()})
        return {"card": card}

    @app.post("/api/automation/{card_id}/evaluate")
    async def evaluate_automation_card(card_id: str) -> dict[str, Any]:
        try:
            res = state.automation.evaluate_card(card_id, force_signal=True)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        payload = {
            "type": "automation_update",
            "cards": state.db.list_automation_cards(),
            "signals": state.db.list_signal_logs(limit=100),
            "orders": state.db.list_orders(limit=150),
            "positions": state.order_engine.get_positions_with_mtm(),
        }
        await state.ws_manager.broadcast(payload)
        return {**res, **payload}

    @app.post("/api/session/lock-close")
    async def lock_close(req: SessionActionRequest) -> dict[str, Any]:
        updated = state.tracker.lock_eod_close(req.session_group)
        await state.ws_manager.broadcast(
            {
                "type": "session_update",
                "quotes": state.tracker.get_quotes(),
                "segments": state.tracker.get_segment_overview(),
                "session_refs": state.db.list_session_refs(limit=55),
            }
        )
        return {"updated": updated, "segments": state.tracker.get_segment_overview()}

    @app.post("/api/session/reset-open")
    async def reset_open(req: SessionActionRequest) -> dict[str, Any]:
        updated = state.tracker.reset_open_to_waiting(req.session_group)
        await state.ws_manager.broadcast(
            {
                "type": "session_update",
                "quotes": state.tracker.get_quotes(),
                "segments": state.tracker.get_segment_overview(),
                "session_refs": state.db.list_session_refs(limit=55),
            }
        )
        return {"updated": updated, "segments": state.tracker.get_segment_overview()}

    @app.post("/api/session/open-next")
    async def open_next_session(req: SessionActionRequest) -> dict[str, Any]:
        rng = random.Random()
        gap_map: dict[str, float] = {}
        for inst in state.db.list_instruments():
            sym = inst["symbol"]
            if req.gap_bias_pct is not None:
                # Apply mild dispersion around requested gap bias
                gap_map[sym] = round(req.gap_bias_pct + rng.uniform(-0.25, 0.25), 2)
            else:
                # Realistic mix of gap-up and gap-down opens
                gap_map[sym] = round(rng.uniform(-1.35, 1.45), 2)
        updated = state.tracker.rollover_and_open(req.session_group, gap_map=gap_map)
        await state.ws_manager.broadcast(
            {
                "type": "session_update",
                "quotes": state.tracker.get_quotes(),
                "segments": state.tracker.get_segment_overview(),
                "session_refs": state.db.list_session_refs(limit=55),
            }
        )
        return {"updated": updated, "segments": state.tracker.get_segment_overview()}

    @app.get("/api/session/refs")
    async def list_session_refs() -> dict[str, Any]:
        return {
            "session_refs": state.db.list_session_refs(limit=55),
            "segments": state.tracker.get_segment_overview(),
        }

    @app.post("/api/feed/mode")
    async def switch_feed_mode(req: FeedModeRequest) -> dict[str, Any]:
        health_info = await state.start_feed(req.mode)
        await state.ws_manager.broadcast({"type": "feed_status", "feed": health_info})
        return {"feed": health_info}

    @app.post("/api/feed/kotak-tick")
    async def inject_kotak_tick(payload: dict[str, Any]) -> dict[str, Any]:
        """Webhook-style endpoint to test Kotak Neo HSM tick parsing & daily open/close logic."""
        adapter = KotakNeoFeedAdapter(state.on_market_tick, settings)
        await adapter.subscribe(state.db.list_instruments())
        count = await adapter.ingest_raw_payload(payload)
        return {"ingested": count}

    @app.post("/api/paper/reset")
    async def reset_paper_account() -> dict[str, Any]:
        state.db.reset_paper_account()
        payload = {
            "type": "automation_update",
            "cards": state.db.list_automation_cards(),
            "signals": [],
            "orders": [],
            "positions": state.order_engine.get_positions_with_mtm(),
        }
        await state.ws_manager.broadcast(payload)
        return payload

    @app.websocket("/ws/stream")
    async def websocket_stream(ws: WebSocket) -> None:
        await state.ws_manager.connect(ws)
        try:
            await ws.send_text(
                json.dumps(
                    {
                        "type": "snapshot",
                        "quotes": state.tracker.get_quotes(),
                        "segments": state.tracker.get_segment_overview(),
                        "feed": state.feed.health() if state.feed else {"mode": state.feed_mode},
                        "next_bar_seconds": state.automation.seconds_to_next_bar(),
                    }
                )
            )
            while True:
                msg = await ws.receive_text()
                if msg == "ping":
                    await ws.send_text(json.dumps({"type": "pong"}))
        except WebSocketDisconnect:
            await state.ws_manager.disconnect(ws)
        except Exception:
            await state.ws_manager.disconnect(ws)

    return app


app = create_app()
