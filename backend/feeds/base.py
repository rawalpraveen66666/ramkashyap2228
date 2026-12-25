"""Abstract adapter interface for live or simulated market data feeds."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Awaitable, Callable


@dataclass
class MarketTick:
    symbol: str
    ltp: float
    exchange_close: float | None = None
    exchange_open: float | None = None
    high: float | None = None
    low: float | None = None
    volume: int | None = None
    oi: int | None = None
    bid: float | None = None
    ask: float | None = None
    source_session_date: str | None = None
    raw: dict[str, Any] | None = None


TickCallback = Callable[[MarketTick], Awaitable[None]]


class MarketFeedAdapter(ABC):
    """Unified feed contract implemented by SimulatorFeedAdapter and KotakNeoFeedAdapter."""

    mode_name: str = "base"

    def __init__(self, on_tick: TickCallback) -> None:
        self._on_tick = on_tick

    @abstractmethod
    async def start(self, instruments: list[dict[str, Any]]) -> None:
        """Connect to the upstream market feed and start emitting ticks."""

    @abstractmethod
    async def stop(self) -> None:
        """Gracefully disconnect and clean up background tasks."""

    @abstractmethod
    async def subscribe(self, instruments: list[dict[str, Any]]) -> None:
        """Subscribe/refresh the active instrument token list."""

    @abstractmethod
    def health(self) -> dict[str, Any]:
        """Return adapter connection health and diagnostics."""
