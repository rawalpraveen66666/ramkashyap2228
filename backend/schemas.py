"""Pydantic schemas for Omex Quant v2 REST API."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class OrderCreateRequest(BaseModel):
    symbol: str
    tradingsymbol: str
    exchange: str
    instrument_type: Literal["OPT", "FUT", "SPOT"] = "OPT"
    option_type: Literal["CE", "PE", ""] = ""
    strike: float = 0.0
    expiry: str = ""
    side: Literal["BUY", "SELL"]
    order_type: Literal["MARKET", "LIMIT", "SL", "SL-M"] = "MARKET"
    product: Literal["MIS", "NRML"] = "MIS"
    lots: int = Field(ge=1, le=500)
    price: float = Field(default=0.0, ge=0.0)
    trigger_price: float = Field(default=0.0, ge=0.0)
    source: str = "MANUAL"
    tag: str = ""


class InstrumentUpdateRequest(BaseModel):
    lot_size: int = Field(ge=1, le=100000)
    expiries: list[str] = Field(min_length=1)
    fut_expiries: list[str] = Field(min_length=1)
    strike_step: float | None = Field(default=None, gt=0)
    tick_size: float | None = Field(default=None, gt=0)
    margin_rate: float | None = Field(default=None, gt=0, le=1.0)


class AutomationUpdateRequest(BaseModel):
    enabled: bool | None = None
    signal_only: bool | None = None
    symbol: str | None = None
    instrument_type: Literal["OPT", "FUT"] | None = None
    lots: int | None = Field(default=None, ge=1, le=100)
    sl_pts: float | None = Field(default=None, gt=0)
    target_pts: float | None = Field(default=None, gt=0)


class SessionActionRequest(BaseModel):
    session_group: Literal["NFO", "MCX", "ALL"] = "ALL"
    gap_bias_pct: float | None = Field(default=None, ge=-8.0, le=8.0)


class FeedModeRequest(BaseModel):
    mode: Literal["sim", "kotak"]
