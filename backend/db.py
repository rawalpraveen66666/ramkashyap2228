"""SQLite persistence layer for Omex Quant v2.

Stores:
- daily_session_refs: per-symbol & per-segment close/open reference values (survive restarts)
- instrument_mappings: manual lot-size & expiry mapping per segment
- orders: paper order book
- positions: net open/closed positions with realized P&L
- automation_cards: 5-minute strategy configs including signal_only flag
- signal_logs: persisted signal & order-dispatch audit trail
- app_meta: logical session dates/phases per segment (NFO vs MCX)
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.instruments import DEFAULT_AUTOMATION_CARDS, DEFAULT_INSTRUMENTS, SYMBOL_ORDER
from backend.market_hours import now_ist

_LOCK = threading.RLock()


def utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with _LOCK:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._init_schema()
            self._seed_defaults()

    def close(self) -> None:
        with _LOCK:
            self._conn.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS app_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS instrument_mappings (
                symbol TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                exchange TEXT NOT NULL,
                spot_exchange TEXT NOT NULL,
                session_group TEXT NOT NULL,
                asset_class TEXT NOT NULL,
                lot_size INTEGER NOT NULL,
                tick_size REAL NOT NULL,
                strike_step REAL NOT NULL,
                quote_unit TEXT NOT NULL,
                base_price REAL NOT NULL,
                base_iv REAL NOT NULL,
                kotak_token TEXT NOT NULL,
                kotak_segment TEXT NOT NULL,
                expiries_json TEXT NOT NULL,
                fut_expiries_json TEXT NOT NULL,
                margin_rate REAL NOT NULL,
                tradable INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS daily_session_refs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                session_group TEXT NOT NULL,
                session_date TEXT NOT NULL,
                prev_close REAL,
                today_close REAL,
                last_ltp REAL,
                session_open REAL,
                open_gap_pts REAL,
                open_gap_pct REAL,
                status TEXT NOT NULL DEFAULT 'AWAITING_OPEN',
                close_recorded_at TEXT,
                open_recorded_at TEXT,
                updated_at TEXT NOT NULL,
                UNIQUE(symbol, session_group, session_date)
            );

            CREATE TABLE IF NOT EXISTS orders (
                order_id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                tradingsymbol TEXT NOT NULL,
                exchange TEXT NOT NULL,
                session_group TEXT NOT NULL,
                instrument_type TEXT NOT NULL,
                option_type TEXT NOT NULL DEFAULT '',
                strike REAL NOT NULL DEFAULT 0,
                expiry TEXT NOT NULL DEFAULT '',
                side TEXT NOT NULL,
                order_type TEXT NOT NULL,
                product TEXT NOT NULL,
                lots INTEGER NOT NULL,
                lot_size INTEGER NOT NULL,
                qty INTEGER NOT NULL,
                price REAL NOT NULL,
                trigger_price REAL NOT NULL DEFAULT 0,
                avg_price REAL NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'MANUAL',
                tag TEXT NOT NULL DEFAULT '',
                reject_reason TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS positions (
                position_key TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                tradingsymbol TEXT NOT NULL,
                exchange TEXT NOT NULL,
                session_group TEXT NOT NULL,
                instrument_type TEXT NOT NULL,
                option_type TEXT NOT NULL DEFAULT '',
                strike REAL NOT NULL DEFAULT 0,
                expiry TEXT NOT NULL DEFAULT '',
                product TEXT NOT NULL,
                lot_size INTEGER NOT NULL,
                net_qty INTEGER NOT NULL DEFAULT 0,
                buy_qty INTEGER NOT NULL DEFAULT 0,
                sell_qty INTEGER NOT NULL DEFAULT 0,
                buy_value REAL NOT NULL DEFAULT 0,
                sell_value REAL NOT NULL DEFAULT 0,
                avg_price REAL NOT NULL DEFAULT 0,
                last_price REAL NOT NULL DEFAULT 0,
                realized_pnl REAL NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS automation_cards (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                strategy_key TEXT NOT NULL,
                description TEXT NOT NULL,
                symbol TEXT NOT NULL,
                instrument_type TEXT NOT NULL,
                timeframe TEXT NOT NULL DEFAULT '5m',
                lots INTEGER NOT NULL DEFAULT 1,
                sl_pts REAL NOT NULL,
                target_pts REAL NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                signal_only INTEGER NOT NULL DEFAULT 1,
                last_signal TEXT NOT NULL DEFAULT 'HOLD',
                last_action TEXT NOT NULL DEFAULT 'IDLE',
                last_price REAL,
                last_eval_at TEXT,
                signal_count INTEGER NOT NULL DEFAULT 0,
                order_count INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS signal_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                card_id TEXT NOT NULL,
                card_name TEXT NOT NULL,
                symbol TEXT NOT NULL,
                session_group TEXT NOT NULL,
                signal TEXT NOT NULL,
                price REAL NOT NULL,
                reason TEXT NOT NULL,
                mode TEXT NOT NULL,
                action_taken TEXT NOT NULL,
                order_id TEXT,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_refs_symbol_date
                ON daily_session_refs (symbol, session_date);
            CREATE INDEX IF NOT EXISTS idx_orders_created
                ON orders (created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_signals_created
                ON signal_logs (created_at DESC);
            """
        )
        self._conn.commit()

    def _seed_defaults(self) -> None:
        now = utc_iso()
        today_ist = now_ist().strftime("%Y-%m-%d")

        for grp in ("NFO", "MCX"):
            self._conn.execute(
                "INSERT OR IGNORE INTO app_meta (key, value, updated_at) VALUES (?, ?, ?)",
                (f"session_date:{grp}", today_ist, now),
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO app_meta (key, value, updated_at) VALUES (?, ?, ?)",
                (f"session_phase:{grp}", "LIVE_OPENED", now),
            )

        for inst in DEFAULT_INSTRUMENTS:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO instrument_mappings (
                    symbol, display_name, exchange, spot_exchange, session_group,
                    asset_class, lot_size, tick_size, strike_step, quote_unit,
                    base_price, base_iv, kotak_token, kotak_segment,
                    expiries_json, fut_expiries_json, margin_rate, tradable, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    inst["symbol"],
                    inst["display_name"],
                    inst["exchange"],
                    inst["spot_exchange"],
                    inst["session_group"],
                    inst["asset_class"],
                    inst["lot_size"],
                    inst["tick_size"],
                    inst["strike_step"],
                    inst["quote_unit"],
                    inst["base_price"],
                    inst["base_iv"],
                    inst["kotak_token"],
                    inst["kotak_segment"],
                    json.dumps(inst["expiries"]),
                    json.dumps(inst["fut_expiries"]),
                    inst["margin_rate"],
                    inst["tradable"],
                    now,
                ),
            )

        for card in DEFAULT_AUTOMATION_CARDS:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO automation_cards (
                    id, name, strategy_key, description, symbol, instrument_type,
                    timeframe, lots, sl_pts, target_pts, enabled, signal_only, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    card["id"],
                    card["name"],
                    card["strategy_key"],
                    card["description"],
                    card["symbol"],
                    card["instrument_type"],
                    card["timeframe"],
                    card["lots"],
                    card["sl_pts"],
                    card["target_pts"],
                    card["enabled"],
                    card["signal_only"],
                    now,
                ),
            )

        # Ensure initial daily close/open reference exists for every symbol so first launch
        # immediately displays realistic C: ... and Open Δ: values (and survives restarts).
        existing_refs = self._conn.execute(
            "SELECT COUNT(*) AS cnt FROM daily_session_refs"
        ).fetchone()["cnt"]
        if existing_refs == 0:
            seed_gaps = {
                "NIFTY": (24768.20, 24815.40, 24840.50),
                "SENSEX": (81690.50, 81845.00, 81920.25),
                "BANKNIFTY": (53520.00, 53380.25, 53410.80),
                "MIDCPNIFTY": (13140.00, 13172.60, 13185.40),
                "INDIA VIX": (14.68, 14.42, 14.32),
                "GOLD": (82180.00, 82340.00, 82450.00),
                "GOLDM": (82140.00, 82290.00, 82390.00),
                "SILVER": (96620.00, 96410.00, 96280.00),
                "SILVERM": (96730.00, 96520.00, 96410.00),
                "SILVERMIC": (96760.00, 96560.00, 96450.00),
                "CRUDEOIL": (6198.00, 6226.00, 6245.00),
            }
            for inst in DEFAULT_INSTRUMENTS:
                sym = inst["symbol"]
                grp = inst["session_group"]
                prev_close, sess_open, ltp = seed_gaps[sym]
                gap_pts = round(sess_open - prev_close, 2)
                gap_pct = round((gap_pts / prev_close) * 100.0, 2) if prev_close else 0.0
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO daily_session_refs (
                        symbol, session_group, session_date, prev_close, today_close,
                        last_ltp, session_open, open_gap_pts, open_gap_pct,
                        status, close_recorded_at, open_recorded_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sym,
                        grp,
                        today_ist,
                        prev_close,
                        prev_close,
                        ltp,
                        sess_open,
                        gap_pts,
                        gap_pct,
                        "OPEN_RECORDED",
                        now,
                        now,
                        now,
                    ),
                )

        self._conn.commit()

    # ---------- Meta ----------
    def get_meta(self, key: str, default: str = "") -> str:
        with _LOCK:
            row = self._conn.execute(
                "SELECT value FROM app_meta WHERE key = ?", (key,)
            ).fetchone()
            return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        with _LOCK:
            self._conn.execute(
                """
                INSERT INTO app_meta (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (key, value, utc_iso()),
            )
            self._conn.commit()

    # ---------- Instruments ----------
    def _row_to_instrument(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "symbol": row["symbol"],
            "display_name": row["display_name"],
            "exchange": row["exchange"],
            "spot_exchange": row["spot_exchange"],
            "session_group": row["session_group"],
            "asset_class": row["asset_class"],
            "lot_size": int(row["lot_size"]),
            "tick_size": float(row["tick_size"]),
            "strike_step": float(row["strike_step"]),
            "quote_unit": row["quote_unit"],
            "base_price": float(row["base_price"]),
            "base_iv": float(row["base_iv"]),
            "kotak_token": row["kotak_token"],
            "kotak_segment": row["kotak_segment"],
            "expiries": json.loads(row["expiries_json"]),
            "fut_expiries": json.loads(row["fut_expiries_json"]),
            "margin_rate": float(row["margin_rate"]),
            "tradable": bool(row["tradable"]),
            "updated_at": row["updated_at"],
        }

    def list_instruments(self) -> list[dict[str, Any]]:
        with _LOCK:
            rows = self._conn.execute("SELECT * FROM instrument_mappings").fetchall()
        by_sym = {r["symbol"]: self._row_to_instrument(r) for r in rows}
        return [by_sym[s] for s in SYMBOL_ORDER if s in by_sym]

    def get_instrument(self, symbol: str) -> dict[str, Any] | None:
        with _LOCK:
            row = self._conn.execute(
                "SELECT * FROM instrument_mappings WHERE symbol = ?", (symbol,)
            ).fetchone()
        return self._row_to_instrument(row) if row else None

    def update_instrument(
        self,
        symbol: str,
        lot_size: int,
        expiries: list[str],
        fut_expiries: list[str],
        strike_step: float | None = None,
        tick_size: float | None = None,
        margin_rate: float | None = None,
    ) -> dict[str, Any] | None:
        with _LOCK:
            current = self.get_instrument(symbol)
            if not current:
                return None
            clean_exp = [e.strip() for e in expiries if e.strip()]
            clean_fut = [e.strip() for e in fut_expiries if e.strip()]
            self._conn.execute(
                """
                UPDATE instrument_mappings
                SET lot_size = ?,
                    expiries_json = ?,
                    fut_expiries_json = ?,
                    strike_step = ?,
                    tick_size = ?,
                    margin_rate = ?,
                    updated_at = ?
                WHERE symbol = ?
                """,
                (
                    int(lot_size),
                    json.dumps(clean_exp or current["expiries"]),
                    json.dumps(clean_fut or current["fut_expiries"]),
                    float(strike_step if strike_step is not None else current["strike_step"]),
                    float(tick_size if tick_size is not None else current["tick_size"]),
                    float(margin_rate if margin_rate is not None else current["margin_rate"]),
                    utc_iso(),
                    symbol,
                ),
            )
            self._conn.commit()
        return self.get_instrument(symbol)

    # ---------- Daily Session Refs ----------
    def get_session_ref(self, symbol: str, session_group: str, session_date: str) -> dict[str, Any] | None:
        with _LOCK:
            row = self._conn.execute(
                """
                SELECT * FROM daily_session_refs
                WHERE symbol = ? AND session_group = ? AND session_date = ?
                """,
                (symbol, session_group, session_date),
            ).fetchone()
        return dict(row) if row else None

    def get_latest_session_ref(self, symbol: str) -> dict[str, Any] | None:
        with _LOCK:
            row = self._conn.execute(
                """
                SELECT * FROM daily_session_refs
                WHERE symbol = ?
                ORDER BY session_date DESC, id DESC
                LIMIT 1
                """,
                (symbol,),
            ).fetchone()
        return dict(row) if row else None

    def upsert_session_ref(self, ref: dict[str, Any]) -> None:
        with _LOCK:
            self._conn.execute(
                """
                INSERT INTO daily_session_refs (
                    symbol, session_group, session_date, prev_close, today_close,
                    last_ltp, session_open, open_gap_pts, open_gap_pct,
                    status, close_recorded_at, open_recorded_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, session_group, session_date) DO UPDATE SET
                    prev_close = excluded.prev_close,
                    today_close = excluded.today_close,
                    last_ltp = excluded.last_ltp,
                    session_open = excluded.session_open,
                    open_gap_pts = excluded.open_gap_pts,
                    open_gap_pct = excluded.open_gap_pct,
                    status = excluded.status,
                    close_recorded_at = excluded.close_recorded_at,
                    open_recorded_at = excluded.open_recorded_at,
                    updated_at = excluded.updated_at
                """,
                (
                    ref["symbol"],
                    ref["session_group"],
                    ref["session_date"],
                    ref.get("prev_close"),
                    ref.get("today_close"),
                    ref.get("last_ltp"),
                    ref.get("session_open"),
                    ref.get("open_gap_pts"),
                    ref.get("open_gap_pct"),
                    ref["status"],
                    ref.get("close_recorded_at"),
                    ref.get("open_recorded_at"),
                    ref.get("updated_at") or utc_iso(),
                ),
            )
            self._conn.commit()

    def list_session_refs(self, limit: int = 55) -> list[dict[str, Any]]:
        with _LOCK:
            rows = self._conn.execute(
                """
                SELECT * FROM daily_session_refs
                ORDER BY session_date DESC, session_group ASC, symbol ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------- Orders ----------
    def insert_order(self, order: dict[str, Any]) -> None:
        with _LOCK:
            self._conn.execute(
                """
                INSERT INTO orders (
                    order_id, symbol, tradingsymbol, exchange, session_group,
                    instrument_type, option_type, strike, expiry, side, order_type,
                    product, lots, lot_size, qty, price, trigger_price, avg_price,
                    status, source, tag, reject_reason, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order["order_id"],
                    order["symbol"],
                    order["tradingsymbol"],
                    order["exchange"],
                    order["session_group"],
                    order["instrument_type"],
                    order.get("option_type", ""),
                    float(order.get("strike", 0.0)),
                    order.get("expiry", ""),
                    order["side"],
                    order["order_type"],
                    order["product"],
                    int(order["lots"]),
                    int(order["lot_size"]),
                    int(order["qty"]),
                    float(order["price"]),
                    float(order.get("trigger_price", 0.0)),
                    float(order.get("avg_price", 0.0)),
                    order["status"],
                    order.get("source", "MANUAL"),
                    order.get("tag", ""),
                    order.get("reject_reason", ""),
                    order["created_at"],
                    order["updated_at"],
                ),
            )
            self._conn.commit()

    def update_order_status(self, order_id: str, status: str, avg_price: float | None = None) -> None:
        with _LOCK:
            if avg_price is not None:
                self._conn.execute(
                    "UPDATE orders SET status = ?, avg_price = ?, updated_at = ? WHERE order_id = ?",
                    (status, float(avg_price), utc_iso(), order_id),
                )
            else:
                self._conn.execute(
                    "UPDATE orders SET status = ?, updated_at = ? WHERE order_id = ?",
                    (status, utc_iso(), order_id),
                )
            self._conn.commit()

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        with _LOCK:
            row = self._conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
        return dict(row) if row else None

    def list_orders(self, limit: int = 200) -> list[dict[str, Any]]:
        with _LOCK:
            rows = self._conn.execute(
                "SELECT * FROM orders ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------- Positions ----------
    def get_position(self, position_key: str) -> dict[str, Any] | None:
        with _LOCK:
            row = self._conn.execute(
                "SELECT * FROM positions WHERE position_key = ?", (position_key,)
            ).fetchone()
        return dict(row) if row else None

    def upsert_position(self, pos: dict[str, Any]) -> None:
        with _LOCK:
            self._conn.execute(
                """
                INSERT INTO positions (
                    position_key, symbol, tradingsymbol, exchange, session_group,
                    instrument_type, option_type, strike, expiry, product, lot_size,
                    net_qty, buy_qty, sell_qty, buy_value, sell_value, avg_price,
                    last_price, realized_pnl, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(position_key) DO UPDATE SET
                    net_qty = excluded.net_qty,
                    buy_qty = excluded.buy_qty,
                    sell_qty = excluded.sell_qty,
                    buy_value = excluded.buy_value,
                    sell_value = excluded.sell_value,
                    avg_price = excluded.avg_price,
                    last_price = excluded.last_price,
                    realized_pnl = excluded.realized_pnl,
                    updated_at = excluded.updated_at
                """,
                (
                    pos["position_key"],
                    pos["symbol"],
                    pos["tradingsymbol"],
                    pos["exchange"],
                    pos["session_group"],
                    pos["instrument_type"],
                    pos.get("option_type", ""),
                    float(pos.get("strike", 0.0)),
                    pos.get("expiry", ""),
                    pos["product"],
                    int(pos["lot_size"]),
                    int(pos["net_qty"]),
                    int(pos["buy_qty"]),
                    int(pos["sell_qty"]),
                    float(pos["buy_value"]),
                    float(pos["sell_value"]),
                    float(pos["avg_price"]),
                    float(pos["last_price"]),
                    float(pos["realized_pnl"]),
                    pos.get("updated_at") or utc_iso(),
                ),
            )
            self._conn.commit()

    def list_positions(self) -> list[dict[str, Any]]:
        with _LOCK:
            rows = self._conn.execute(
                "SELECT * FROM positions ORDER BY ABS(net_qty) DESC, updated_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------- Automation Cards ----------
    def list_automation_cards(self) -> list[dict[str, Any]]:
        with _LOCK:
            rows = self._conn.execute(
                "SELECT * FROM automation_cards ORDER BY rowid ASC"
            ).fetchall()
        return [self._row_to_card(r) for r in rows]

    def get_automation_card(self, card_id: str) -> dict[str, Any] | None:
        with _LOCK:
            row = self._conn.execute(
                "SELECT * FROM automation_cards WHERE id = ?", (card_id,)
            ).fetchone()
        return self._row_to_card(row) if row else None

    def _row_to_card(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["enabled"] = bool(d["enabled"])
        d["signal_only"] = bool(d["signal_only"])
        return d

    def update_automation_card(self, card_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        if not fields:
            return self.get_automation_card(card_id)
        allowed = {
            "enabled",
            "signal_only",
            "symbol",
            "instrument_type",
            "lots",
            "sl_pts",
            "target_pts",
            "last_signal",
            "last_action",
            "last_price",
            "last_eval_at",
            "signal_count",
            "order_count",
        }
        updates = []
        params = []
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k in ("enabled", "signal_only"):
                v = 1 if v else 0
            updates.append(f"{k} = ?")
            params.append(v)
        if not updates:
            return self.get_automation_card(card_id)
        updates.append("updated_at = ?")
        params.append(utc_iso())
        params.append(card_id)
        with _LOCK:
            self._conn.execute(
                f"UPDATE automation_cards SET {', '.join(updates)} WHERE id = ?",
                tuple(params),
            )
            self._conn.commit()
        return self.get_automation_card(card_id)

    # ---------- Signal Logs ----------
    def insert_signal_log(self, log: dict[str, Any]) -> dict[str, Any]:
        with _LOCK:
            cur = self._conn.execute(
                """
                INSERT INTO signal_logs (
                    card_id, card_name, symbol, session_group, signal, price,
                    reason, mode, action_taken, order_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    log["card_id"],
                    log["card_name"],
                    log["symbol"],
                    log["session_group"],
                    log["signal"],
                    float(log["price"]),
                    log["reason"],
                    log["mode"],
                    log["action_taken"],
                    log.get("order_id"),
                    log.get("created_at") or utc_iso(),
                ),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM signal_logs WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
        return dict(row)

    def list_signal_logs(self, limit: int = 100) -> list[dict[str, Any]]:
        with _LOCK:
            rows = self._conn.execute(
                "SELECT * FROM signal_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def reset_paper_account(self) -> None:
        with _LOCK:
            self._conn.execute("DELETE FROM orders")
            self._conn.execute("DELETE FROM positions")
            self._conn.execute("DELETE FROM signal_logs")
            self._conn.execute(
                """
                UPDATE automation_cards
                SET last_signal = 'HOLD', last_action = 'IDLE', signal_count = 0, order_count = 0, updated_at = ?
                """,
                (utc_iso(),),
            )
            self._conn.commit()
