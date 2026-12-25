"""Kotak Neo WebSocket Market Feed Adapter.

Clean drop-in interface ready for live Kotak Neo credentials via `.env`.
Handles:
- Token-to-symbol reverse mapping (defaults + `KOTAK_SYMBOL_TOKENS_JSON` override)
- Standard Kotak Neo HSM JSON tick payload parsing (`ltp`, `c`, `o`, `h`, `l`, `v`, `oi`, `bp`, `sp`, `tk`, `e`)
- Credential & dependency checks with graceful diagnostic status (never crashes app startup)
- Pluggable `_authenticate()` and `_stream_loop()` hooks for `neo_api_client` or raw `websockets`
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from backend.config import Settings
from backend.feeds.base import MarketFeedAdapter, MarketTick, TickCallback
from backend.market_hours import now_ist

logger = logging.getLogger("omex.kotak_feed")


class KotakNeoFeedAdapter(MarketFeedAdapter):
    mode_name = "kotak"

    def __init__(self, on_tick: TickCallback, settings: Settings) -> None:
        super().__init__(on_tick)
        self.settings = settings
        self._token_to_symbol: dict[str, str] = {}
        self._subscriptions: list[dict[str, str]] = []
        self._running = False
        self._connected = False
        self._status = "DISCONNECTED"
        self._last_error = ""
        self._ticks_received = 0
        self._task: asyncio.Task[None] | None = None

    async def start(self, instruments: list[dict[str, Any]]) -> None:
        await self.subscribe(instruments)
        if not self.settings.kotak_configured:
            self._status = "CREDENTIALS_MISSING"
            self._last_error = (
                "Add KOTAK_CONSUMER_KEY, KOTAK_CONSUMER_SECRET, KOTAK_MOBILE_NUMBER, "
                "and KOTAK_MPIN/KOTAK_TOTP_SECRET in .env to enable live ticks."
            )
            logger.warning("Kotak Neo feed selected but credentials are missing.")
            return
        self._running = True
        self._status = "CONNECTING"
        self._task = asyncio.create_task(self._run_with_backoff(), name="omex-kotak-ws")

    async def stop(self) -> None:
        self._running = False
        self._connected = False
        self._status = "STOPPED"
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def subscribe(self, instruments: list[dict[str, Any]]) -> None:
        overrides: dict[str, str] = {}
        if self.settings.kotak_symbol_tokens_json:
            try:
                overrides = json.loads(self.settings.kotak_symbol_tokens_json)
            except json.JSONDecodeError as exc:
                self._last_error = f"Invalid KOTAK_SYMBOL_TOKENS_JSON: {exc}"

        self._token_to_symbol.clear()
        self._subscriptions.clear()
        for inst in instruments:
            sym = inst["symbol"]
            token = str(overrides.get(sym, inst["kotak_token"]))
            seg = str(inst["kotak_segment"])
            self._token_to_symbol[f"{seg}|{token}"] = sym
            self._token_to_symbol[token] = sym
            self._subscriptions.append({"instrument_token": token, "exchange_segment": seg})

    def health(self) -> dict[str, Any]:
        return {
            "mode": self.mode_name,
            "connected": self._connected,
            "configured": self.settings.kotak_configured,
            "status": self._status,
            "ws_url": self.settings.kotak_ws_url,
            "subscribed_count": len(self._subscriptions),
            "ticks_received": self._ticks_received,
            "last_error": self._last_error,
        }

    def parse_kotak_message(self, payload: dict[str, Any] | list[dict[str, Any]]) -> list[MarketTick]:
        """Convert Kotak Neo HSM WebSocket packet(s) into normalized `MarketTick` objects.

        Expected Kotak fields (when present):
          tk: instrument token       e: exchange segment (nse_cm/bse_cm/mcx_fo)
          ltp: last traded price     c: previous close
          o: session open            h/l: day high/low
          v: volume                  oi: open interest
          bp/sp: best bid / ask
        """
        records = payload if isinstance(payload, list) else [payload]
        ticks: list[MarketTick] = []
        session_date_ist = now_ist().strftime("%Y-%m-%d")

        for item in records:
            if not isinstance(item, dict):
                continue
            token = str(item.get("tk") or item.get("instrument_token") or "")
            seg = str(item.get("e") or item.get("exchange_segment") or "")
            symbol = self._token_to_symbol.get(f"{seg}|{token}") or self._token_to_symbol.get(token)
            if not symbol:
                continue
            raw_ltp = item.get("ltp") or item.get("lp") or item.get("last_price")
            if raw_ltp is None:
                continue
            try:
                ltp = float(raw_ltp)
            except (TypeError, ValueError):
                continue

            def _opt_float(key: str) -> float | None:
                val = item.get(key)
                if val in (None, "", "0", 0):
                    return None
                try:
                    return float(val)
                except (TypeError, ValueError):
                    return None

            def _opt_int(key: str) -> int | None:
                val = item.get(key)
                if val in (None, ""):
                    return None
                try:
                    return int(float(val))
                except (TypeError, ValueError):
                    return None

            ticks.append(
                MarketTick(
                    symbol=symbol,
                    ltp=ltp,
                    exchange_close=_opt_float("c"),
                    exchange_open=_opt_float("o"),
                    high=_opt_float("h"),
                    low=_opt_float("l"),
                    volume=_opt_int("v"),
                    oi=_opt_int("oi"),
                    bid=_opt_float("bp"),
                    ask=_opt_float("sp"),
                    source_session_date=session_date_ist,
                    raw=item,
                )
            )
        return ticks

    async def ingest_raw_payload(self, payload: dict[str, Any] | list[dict[str, Any]]) -> int:
        """Public hook allowing an external neo_api_client callback to push ticks into Omex Quant v2."""
        ticks = self.parse_kotak_message(payload)
        for tick in ticks:
            self._ticks_received += 1
            await self._on_tick(tick)
        return len(ticks)

    async def _authenticate(self) -> dict[str, str]:
        """Plug in your Kotak Neo TOTP / MPIN login call here to obtain session_token & sid.

        Example with `neo_api_client`:
            client = NeoAPI(environment=self.settings.kotak_environment,
                            consumer_key=self.settings.kotak_consumer_key,
                            consumer_secret=self.settings.kotak_consumer_secret)
            client.totp_login(mobile_number=..., ucc=..., totp=...)
            client.totp_validate(mpin=self.settings.kotak_mpin)
            return {"token": client.configuration.edit_token, "sid": client.configuration.edit_sid}
        """
        raise NotImplementedError(
            "Install `neo_api_client` (or wire REST TOTP login) inside KotakNeoFeedAdapter._authenticate()."
        )

    async def _run_with_backoff(self) -> None:
        delay = 2.0
        while self._running:
            try:
                auth = await self._authenticate()
                import websockets  # type: ignore

                async with websockets.connect(self.settings.kotak_ws_url, ping_interval=20) as ws:
                    self._connected = True
                    self._status = "CONNECTED_LIVE"
                    self._last_error = ""
                    delay = 2.0

                    # Send Kotak Neo auth + subscription frame
                    await ws.send(json.dumps({"type": "cn", "Authorization": auth["token"], "Sid": auth["sid"]}))
                    await ws.send(json.dumps({"type": "mws", "scrips": self._subscriptions, "channelnum": 1}))

                    async for raw in ws:
                        if not self._running:
                            break
                        try:
                            data = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        await self.ingest_raw_payload(data)
            except asyncio.CancelledError:
                raise
            except NotImplementedError as exc:
                self._connected = False
                self._status = "AUTH_HOOK_PENDING"
                self._last_error = str(exc)
                logger.info(str(exc))
                return
            except Exception as exc:
                self._connected = False
                self._status = "RECONNECTING"
                self._last_error = str(exc)
                logger.warning("Kotak WS disconnected (%s); retrying in %.1fs", exc, delay)
                await asyncio.sleep(delay)
                delay = min(30.0, delay * 1.8)
