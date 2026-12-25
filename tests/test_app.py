"""Comprehensive automated tests for Omex Quant v2.

Uses FastAPI/Starlette in-process logic and temporary SQLite databases (no external deps required)
so tests run cleanly anywhere with Python 3.12 + FastAPI installed.
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from backend.config import Settings
from backend.db import Database
from backend.feeds.kotak_neo import KotakNeoFeedAdapter
from backend.instruments import SYMBOL_ORDER
from backend.schemas import (
    AutomationUpdateRequest,
    InstrumentUpdateRequest,
    OrderCreateRequest,
    SessionActionRequest,
)
from backend.services.automation import FiveMinuteAutomationEngine
from backend.services.option_chain import build_futures_list, build_option_chain
from backend.services.order_engine import OrderEngine
from backend.services.session_tracker import SessionTracker


def make_settings(db_path: Path, feed_mode: str = "sim") -> Settings:
    return Settings(
        app_host="127.0.0.1",
        app_port=8000,
        app_debug=False,
        db_path=db_path,
        feed_mode=feed_mode,
        sim_tick_ms=500,
        nfo_open_time="09:15",
        nfo_close_time="15:30",
        mcx_open_time="09:00",
        mcx_close_time="23:30",
        paper_initial_capital=2500000.0,
        kotak_consumer_key="",
        kotak_consumer_secret="",
        kotak_mobile_number="",
        kotak_ucc="",
        kotak_mpin="",
        kotak_totp_secret="",
        kotak_environment="prod",
        kotak_ws_url="wss://mlhsm.kotaksecurities.com",
        kotak_base_url="https://gw-napi.kotaksecurities.com",
        kotak_symbol_tokens_json="",
    )


class TestOmexQuantV2(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test_omex.db"
        self.settings = make_settings(self.db_path)
        self.db = Database(self.db_path)
        self.tracker = SessionTracker(self.db, self.settings)
        self.orders = OrderEngine(self.db, self.tracker, self.settings)
        self.auto = FiveMinuteAutomationEngine(self.db, self.tracker, self.orders)

    def tearDown(self) -> None:
        self.db.close()
        self.tmpdir.cleanup()

    def test_all_11_symbols_and_segment_groups(self) -> None:
        quotes = self.tracker.get_quotes()
        self.assertEqual([q["symbol"] for q in quotes], SYMBOL_ORDER)
        self.assertEqual(len(quotes), 11)
        by_sym = {q["symbol"]: q for q in quotes}
        # Equity / NFO hours
        for sym in ("NIFTY", "SENSEX", "BANKNIFTY", "MIDCPNIFTY", "INDIA VIX"):
            self.assertEqual(by_sym[sym]["session_group"], "NFO")
        # MCX hours
        for sym in ("GOLD", "GOLDM", "SILVER", "SILVERM", "SILVERMIC", "CRUDEOIL"):
            self.assertEqual(by_sym[sym]["session_group"], "MCX")

    def test_per_segment_close_open_reset_and_sqlite_restart_persistence(self) -> None:
        # Lock close ONLY for MCX; NFO must keep its existing open gap untouched
        self.tracker.lock_eod_close("MCX")
        gold_wait = self.tracker.get_quote("GOLD")
        nifty_untouched = self.tracker.get_quote("NIFTY")
        self.assertIsNotNone(gold_wait["close_ref"])
        self.assertIsNone(gold_wait["session_open"])
        self.assertIsNone(gold_wait["open_gap_pts"])
        self.assertEqual(gold_wait["ref_status"], "AWAITING_OPEN")
        self.assertEqual(nifty_untouched["ref_status"], "OPEN_RECORDED")

        # Simulate server restart (close DB, construct fresh Database + SessionTracker)
        self.db.close()
        restarted_db = Database(self.db_path)
        restarted_tracker = SessionTracker(restarted_db, self.settings)

        gold_after_restart = restarted_tracker.get_quote("GOLD")
        self.assertEqual(gold_after_restart["close_ref"], gold_wait["close_ref"])
        self.assertIsNone(gold_after_restart["open_gap_pts"])
        self.assertEqual(gold_after_restart["ref_status"], "AWAITING_OPEN")

        # Now deliver next-session opening tick for MCX with +1.0% gap
        restarted_tracker.rollover_and_open("MCX", gap_map={"GOLD": 1.0, "CRUDEOIL": -0.5})
        gold_open = restarted_tracker.get_quote("GOLD")
        crude_open = restarted_tracker.get_quote("CRUDEOIL")
        self.assertEqual(gold_open["ref_status"], "OPEN_RECORDED")
        self.assertGreater(gold_open["open_gap_pts"], 0)
        self.assertAlmostEqual(gold_open["open_gap_pct"], 1.0, delta=0.05)
        self.assertLess(crude_open["open_gap_pts"], 0)

        # Restart a second time and verify computed Open Δ persists
        expected_gap = gold_open["open_gap_pts"]
        restarted_db.close()
        self.db = Database(self.db_path)
        self.tracker = SessionTracker(self.db, self.settings)
        self.assertEqual(self.tracker.get_quote("GOLD")["open_gap_pts"], expected_gap)

    def test_manual_lot_size_and_expiry_mapping_persists(self) -> None:
        updated = self.db.update_instrument(
            symbol="NIFTY",
            lot_size=100,
            expiries=["2027-01-14", "2027-01-28"],
            fut_expiries=["2027-01-28", "2027-02-25"],
        )
        self.assertEqual(updated["lot_size"], 100)
        chain = build_option_chain(self.db, self.tracker, "NIFTY")
        self.assertEqual(chain["lot_size"], 100)
        self.assertEqual(chain["expiry"], "2027-01-14")

        order = self.orders.place_order(
            OrderCreateRequest(
                symbol="NIFTY",
                tradingsymbol="NIFTY14JAN24850CE",
                exchange="NFO",
                instrument_type="OPT",
                option_type="CE",
                strike=24850,
                expiry="2027-01-14",
                side="BUY",
                order_type="MARKET",
                product="MIS",
                lots=2,
            )
        )
        self.assertEqual(order["lot_size"], 100)
        self.assertEqual(order["qty"], 200)
        self.assertEqual(order["status"], "FILLED")

    def test_limit_order_fill_cancel_and_position_square_off(self) -> None:
        lim = self.orders.place_order(
            OrderCreateRequest(
                symbol="GOLDM",
                tradingsymbol="GOLDM05JANFUT",
                exchange="MCX",
                instrument_type="FUT",
                expiry="2027-01-05",
                side="BUY",
                order_type="LIMIT",
                product="NRML",
                lots=1,
                price=82000.0,
            )
        )
        self.assertEqual(lim["status"], "OPEN")
        filled = self.orders.fill_open_order(lim["order_id"])
        self.assertEqual(filled["status"], "FILLED")

        pos_data = self.orders.get_positions_with_mtm()
        self.assertEqual(pos_data["summary"]["open_count"], 1)
        pos_key = pos_data["positions"][0]["position_key"]

        sq = self.orders.square_off_position(pos_key)
        self.assertEqual(sq["side"], "SELL")
        self.assertEqual(self.orders.get_positions_with_mtm()["summary"]["open_count"], 0)

        lim2 = self.orders.place_order(
            OrderCreateRequest(
                symbol="CRUDEOIL",
                tradingsymbol="CRUDEOIL19JANFUT",
                exchange="MCX",
                instrument_type="FUT",
                expiry="2027-01-19",
                side="SELL",
                order_type="LIMIT",
                product="MIS",
                lots=1,
                price=6300.0,
            )
        )
        cancelled = self.orders.cancel_order(lim2["order_id"])
        self.assertEqual(cancelled["status"], "CANCELLED")

    def test_signal_only_toggle_logs_without_placing_orders(self) -> None:
        # Card 'orb_5m_nifty' defaults to signal_only=True
        card_before = self.db.get_automation_card("orb_5m_nifty")
        self.assertTrue(card_before["signal_only"])
        orders_before = len(self.db.list_orders())

        res_sig_only = self.auto.evaluate_card("orb_5m_nifty", force_signal=True)
        self.assertEqual(res_sig_only["action_taken"], "LOGGED_ONLY")
        self.assertEqual(len(self.db.list_orders()), orders_before)
        self.assertEqual(len(self.db.list_signal_logs()), 1)
        self.assertEqual(self.db.list_signal_logs()[0]["mode"], "SIGNAL_ONLY")

        # Turn Signal Only OFF -> places real paper order via OrderEngine
        self.db.update_automation_card("orb_5m_nifty", {"signal_only": False, "enabled": True})
        res_live = self.auto.evaluate_card("orb_5m_nifty", force_signal=True)
        self.assertTrue(res_live["action_taken"].startswith("ORDER_PLACED"))
        self.assertEqual(len(self.db.list_orders()), orders_before + 1)

    def test_kotak_neo_adapter_tick_parsing(self) -> None:
        received = []

        async def capture(tick) -> None:
            received.append(tick)

        adapter = KotakNeoFeedAdapter(capture, self.settings)
        asyncio.run(adapter.subscribe(self.db.list_instruments()))
        count = asyncio.run(
            adapter.ingest_raw_payload(
                [
                    {"e": "nse_cm", "tk": "26000", "ltp": "25010.50", "c": "24800.00", "o": "24925.00", "v": "1250000"},
                    {"e": "mcx_fo", "tk": "430001", "ltp": "82900", "c": "82400", "o": "82650", "oi": "14200"},
                ]
            )
        )
        self.assertEqual(count, 2)
        self.assertEqual(received[0].symbol, "NIFTY")
        self.assertEqual(received[0].exchange_open, 24925.0)
        self.assertEqual(received[0].exchange_close, 24800.0)
        self.assertEqual(received[1].symbol, "GOLD")
        self.assertEqual(received[1].exchange_open, 82650.0)

        # Feed parsed tick directly into SessionTracker while awaiting open
        self.tracker.lock_eod_close("NFO")
        q = self.tracker.on_tick(
            "NIFTY",
            received[0].ltp,
            exchange_close=received[0].exchange_close,
            exchange_open=received[0].exchange_open,
        )
        self.assertEqual(q["ref_status"], "OPEN_RECORDED")
        self.assertEqual(q["session_open"], 24925.0)
        self.assertEqual(q["open_gap_pts"], 125.0)


if __name__ == "__main__":
    unittest.main()
