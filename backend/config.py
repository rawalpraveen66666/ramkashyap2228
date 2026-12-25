"""Configuration loader for Omex Quant v2 (works with or without python-dotenv)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv_file(env_path: Path) -> None:
    if not env_path.exists():
        return
    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv(env_path, override=False)
        return
    except ImportError:
        pass
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        os.environ.setdefault(key, val)


_load_dotenv_file(BASE_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    app_host: str
    app_port: int
    app_debug: bool
    db_path: Path
    feed_mode: str
    sim_tick_ms: int
    nfo_open_time: str
    nfo_close_time: str
    mcx_open_time: str
    mcx_close_time: str
    paper_initial_capital: float
    kotak_consumer_key: str
    kotak_consumer_secret: str
    kotak_mobile_number: str
    kotak_ucc: str
    kotak_mpin: str
    kotak_totp_secret: str
    kotak_environment: str
    kotak_ws_url: str
    kotak_base_url: str
    kotak_symbol_tokens_json: str

    @property
    def kotak_configured(self) -> bool:
        return bool(
            self.kotak_consumer_key
            and self.kotak_consumer_secret
            and self.kotak_mobile_number
            and (self.kotak_mpin or self.kotak_totp_secret)
        )


def get_settings() -> Settings:
    raw_db = os.getenv("DB_PATH", "data/omex_quant.db")
    db_path = Path(raw_db)
    if not db_path.is_absolute():
        db_path = BASE_DIR / db_path
    return Settings(
        app_host=os.getenv("APP_HOST", "0.0.0.0"),
        app_port=int(os.getenv("APP_PORT", "8000")),
        app_debug=os.getenv("APP_DEBUG", "false").lower() == "true",
        db_path=db_path,
        feed_mode=os.getenv("FEED_MODE", "sim").strip().lower(),
        sim_tick_ms=max(200, int(os.getenv("SIM_TICK_MS", "800"))),
        nfo_open_time=os.getenv("NFO_OPEN_TIME", "09:15"),
        nfo_close_time=os.getenv("NFO_CLOSE_TIME", "15:30"),
        mcx_open_time=os.getenv("MCX_OPEN_TIME", "09:00"),
        mcx_close_time=os.getenv("MCX_CLOSE_TIME", "23:30"),
        paper_initial_capital=float(os.getenv("PAPER_INITIAL_CAPITAL", "2500000")),
        kotak_consumer_key=os.getenv("KOTAK_CONSUMER_KEY", "").strip(),
        kotak_consumer_secret=os.getenv("KOTAK_CONSUMER_SECRET", "").strip(),
        kotak_mobile_number=os.getenv("KOTAK_MOBILE_NUMBER", "").strip(),
        kotak_ucc=os.getenv("KOTAK_UCC", "").strip(),
        kotak_mpin=os.getenv("KOTAK_MPIN", "").strip(),
        kotak_totp_secret=os.getenv("KOTAK_TOTP_SECRET", "").strip(),
        kotak_environment=os.getenv("KOTAK_ENVIRONMENT", "prod").strip(),
        kotak_ws_url=os.getenv("KOTAK_WS_URL", "wss://mlhsm.kotaksecurities.com").strip(),
        kotak_base_url=os.getenv("KOTAK_BASE_URL", "https://gw-napi.kotaksecurities.com").strip(),
        kotak_symbol_tokens_json=os.getenv("KOTAK_SYMBOL_TOKENS_JSON", "").strip(),
    )
