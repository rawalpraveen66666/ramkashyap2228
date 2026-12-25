"""IST market hours evaluation per segment (NFO/BFO/IDX vs MCX)."""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from typing import Any

from backend.config import Settings

IST = timezone(timedelta(hours=5, minutes=30), name="IST")


def now_ist() -> datetime:
    return datetime.now(IST)


def _parse_hhmm(value: str) -> time:
    parts = value.strip().split(":")
    return time(hour=int(parts[0]), minute=int(parts[1]))


def segment_schedule(session_group: str, settings: Settings) -> tuple[time, time]:
    if session_group.upper() == "MCX":
        return _parse_hhmm(settings.mcx_open_time), _parse_hhmm(settings.mcx_close_time)
    return _parse_hhmm(settings.nfo_open_time), _parse_hhmm(settings.nfo_close_time)


def get_segment_status(session_group: str, settings: Settings, dt: datetime | None = None) -> dict[str, Any]:
    ref = (dt or now_ist()).astimezone(IST)
    open_t, close_t = segment_schedule(session_group, settings)
    cur_t = ref.time()
    weekday = ref.weekday()  # Mon=0 .. Sun=6
    is_weekend = weekday >= 5

    if is_weekend:
        phase = "CLOSED_WEEKEND"
        is_open = False
    elif cur_t < open_t:
        phase = "PRE_OPEN"
        is_open = False
    elif open_t <= cur_t <= close_t:
        phase = "OPEN"
        is_open = True
    else:
        phase = "CLOSED"
        is_open = False

    return {
        "session_group": session_group.upper(),
        "label": "Equity / NFO / BFO" if session_group.upper() == "NFO" else "MCX Commodities",
        "open_time_ist": open_t.strftime("%H:%M"),
        "close_time_ist": close_t.strftime("%H:%M"),
        "current_ist": ref.strftime("%Y-%m-%d %H:%M:%S IST"),
        "session_date": ref.strftime("%Y-%m-%d"),
        "phase": phase,
        "is_open": is_open,
    }


def is_segment_open(session_group: str, settings: Settings, dt: datetime | None = None) -> bool:
    return bool(get_segment_status(session_group, settings, dt)["is_open"])
