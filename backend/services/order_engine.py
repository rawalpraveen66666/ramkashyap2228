"""Unified paper order execution & MTM position engine persisted in SQLite."""

from __future__ import annotations

import uuid
from typing import Any

from backend.config import Settings
from backend.db import Database, utc_iso
from backend.schemas import OrderCreateRequest
from backend.services.option_chain import estimate_contract_price
from backend.services.session_tracker import SessionTracker


class OrderEngine:
    def __init__(self, db: Database, tracker: SessionTracker, settings: Settings) -> None:
        self.db = db
        self.tracker = tracker
        self.settings = settings

    def place_order(self, req: OrderCreateRequest) -> dict[str, Any]:
        inst = self.db.get_instrument(req.symbol)
        if not inst:
            raise ValueError(f"Unknown underlying symbol: {req.symbol}")

        lot_size = int(inst["lot_size"])
        qty = int(req.lots) * lot_size
        mark_price = estimate_contract_price(
            self.db,
            self.tracker,
            req.symbol,
            req.instrument_type,
            req.expiry,
            req.strike,
            req.option_type,
        )
        if req.order_type == "MARKET":
            # Tiny realistic slippage (1 tick)
            tick = float(inst["tick_size"])
            slip = tick if req.side == "BUY" else -tick
            exec_price = round(max(tick, mark_price + slip), 2)
            order_price = mark_price
            status = "FILLED"
            avg_price = exec_price
        else:
            order_price = round(req.price if req.price > 0 else mark_price, 2)
            status = "OPEN"
            avg_price = 0.0

        now = utc_iso()
        order_id = f"OMX{uuid.uuid4().hex[:8].upper()}"
        order = {
            "order_id": order_id,
            "symbol": req.symbol,
            "tradingsymbol": req.tradingsymbol,
            "exchange": req.exchange or inst["exchange"],
            "session_group": inst["session_group"],
            "instrument_type": req.instrument_type,
            "option_type": req.option_type,
            "strike": float(req.strike),
            "expiry": req.expiry,
            "side": req.side,
            "order_type": req.order_type,
            "product": req.product,
            "lots": int(req.lots),
            "lot_size": lot_size,
            "qty": qty,
            "price": order_price,
            "trigger_price": float(req.trigger_price),
            "avg_price": avg_price,
            "status": status,
            "source": req.source,
            "tag": req.tag,
            "reject_reason": "",
            "created_at": now,
            "updated_at": now,
        }
        self.db.insert_order(order)

        if status == "FILLED":
            self._apply_fill_to_position(order, avg_price)
        return order

    def fill_open_order(self, order_id: str) -> dict[str, Any]:
        order = self.db.get_order(order_id)
        if not order:
            raise ValueError(f"Order not found: {order_id}")
        if order["status"] != "OPEN":
            raise ValueError(f"Order {order_id} is {order['status']}, cannot fill")
        fill_px = float(order["price"] or estimate_contract_price(
            self.db,
            self.tracker,
            order["symbol"],
            order["instrument_type"],
            order["expiry"],
            order["strike"],
            order["option_type"],
        ))
        self.db.update_order_status(order_id, "FILLED", avg_price=fill_px)
        order["status"] = "FILLED"
        order["avg_price"] = fill_px
        self._apply_fill_to_position(order, fill_px)
        return order

    def cancel_order(self, order_id: str) -> dict[str, Any]:
        order = self.db.get_order(order_id)
        if not order:
            raise ValueError(f"Order not found: {order_id}")
        if order["status"] != "OPEN":
            raise ValueError(f"Order {order_id} cannot be cancelled (status: {order['status']})")
        self.db.update_order_status(order_id, "CANCELLED")
        order["status"] = "CANCELLED"
        return order

    def square_off_position(self, position_key: str) -> dict[str, Any]:
        pos = self.db.get_position(position_key)
        if not pos:
            raise ValueError(f"Position not found: {position_key}")
        net_qty = int(pos["net_qty"])
        if net_qty == 0:
            raise ValueError("Position is already flat")
        side = "SELL" if net_qty > 0 else "BUY"
        lot_size = max(1, int(pos["lot_size"]))
        lots = max(1, abs(net_qty) // lot_size)
        req = OrderCreateRequest(
            symbol=pos["symbol"],
            tradingsymbol=pos["tradingsymbol"],
            exchange=pos["exchange"],
            instrument_type=pos["instrument_type"],
            option_type=pos["option_type"],
            strike=pos["strike"],
            expiry=pos["expiry"],
            side=side,
            order_type="MARKET",
            product=pos["product"],
            lots=lots,
            source="SQUARE_OFF",
            tag="CLOSE_POS",
        )
        return self.place_order(req)

    def _apply_fill_to_position(self, order: dict[str, Any], fill_price: float) -> dict[str, Any]:
        key = f"{order['tradingsymbol']}:{order['product']}"
        existing = self.db.get_position(key)
        qty = int(order["qty"])
        signed_qty = qty if order["side"] == "BUY" else -qty

        if not existing:
            pos = {
                "position_key": key,
                "symbol": order["symbol"],
                "tradingsymbol": order["tradingsymbol"],
                "exchange": order["exchange"],
                "session_group": order["session_group"],
                "instrument_type": order["instrument_type"],
                "option_type": order.get("option_type", ""),
                "strike": float(order.get("strike", 0.0)),
                "expiry": order.get("expiry", ""),
                "product": order["product"],
                "lot_size": int(order["lot_size"]),
                "net_qty": signed_qty,
                "buy_qty": qty if order["side"] == "BUY" else 0,
                "sell_qty": qty if order["side"] == "SELL" else 0,
                "buy_value": round(qty * fill_price, 2) if order["side"] == "BUY" else 0.0,
                "sell_value": round(qty * fill_price, 2) if order["side"] == "SELL" else 0.0,
                "avg_price": round(fill_price, 2),
                "last_price": round(fill_price, 2),
                "realized_pnl": 0.0,
                "updated_at": utc_iso(),
            }
            self.db.upsert_position(pos)
            return pos

        net_qty = int(existing["net_qty"])
        avg_price = float(existing["avg_price"])
        realized = float(existing["realized_pnl"])
        buy_qty = int(existing["buy_qty"])
        sell_qty = int(existing["sell_qty"])
        buy_value = float(existing["buy_value"])
        sell_value = float(existing["sell_value"])

        if order["side"] == "BUY":
            buy_qty += qty
            buy_value += qty * fill_price
        else:
            sell_qty += qty
            sell_value += qty * fill_price

        if net_qty == 0:
            new_net = signed_qty
            new_avg = fill_price
        elif (net_qty > 0 and signed_qty > 0) or (net_qty < 0 and signed_qty < 0):
            total = abs(net_qty) + qty
            new_avg = ((abs(net_qty) * avg_price) + (qty * fill_price)) / total
            new_net = net_qty + signed_qty
        else:
            closed = min(abs(net_qty), qty)
            pnl_per_unit = (fill_price - avg_price) if net_qty > 0 else (avg_price - fill_price)
            realized += closed * pnl_per_unit
            new_net = net_qty + signed_qty
            if new_net == 0:
                new_avg = 0.0
            elif (net_qty > 0 and new_net < 0) or (net_qty < 0 and new_net > 0):
                new_avg = fill_price
            else:
                new_avg = avg_price

        pos = {
            **existing,
            "net_qty": new_net,
            "buy_qty": buy_qty,
            "sell_qty": sell_qty,
            "buy_value": round(buy_value, 2),
            "sell_value": round(sell_value, 2),
            "avg_price": round(new_avg, 2),
            "last_price": round(fill_price, 2),
            "realized_pnl": round(realized, 2),
            "updated_at": utc_iso(),
        }
        self.db.upsert_position(pos)
        return pos

    def get_positions_with_mtm(self) -> dict[str, Any]:
        raw = self.db.list_positions()
        enriched: list[dict[str, Any]] = []
        total_realized = 0.0
        total_unrealized = 0.0
        used_margin = 0.0

        for pos in raw:
            mark = estimate_contract_price(
                self.db,
                self.tracker,
                pos["symbol"],
                pos["instrument_type"],
                pos["expiry"],
                pos["strike"],
                pos["option_type"],
            )
            net_qty = int(pos["net_qty"])
            avg_px = float(pos["avg_price"])
            unrealized = round((mark - avg_px) * net_qty, 2) if net_qty != 0 else 0.0
            realized = round(float(pos["realized_pnl"]), 2)
            total_pnl = round(realized + unrealized, 2)
            total_realized += realized
            total_unrealized += unrealized

            inst = self.db.get_instrument(pos["symbol"])
            margin_rate = float(inst["margin_rate"]) if inst else 0.12
            if net_qty != 0:
                if pos["instrument_type"] == "OPT" and net_qty > 0:
                    used_margin += abs(net_qty) * mark
                else:
                    spot = self.tracker.get_ltp(pos["symbol"]) or mark
                    used_margin += abs(net_qty) * spot * margin_rate

            enriched.append(
                {
                    **pos,
                    "last_price": round(mark, 2),
                    "unrealized_pnl": unrealized,
                    "realized_pnl": realized,
                    "total_pnl": total_pnl,
                    "lots": abs(net_qty) // max(1, int(pos["lot_size"])),
                }
            )

        initial_cap = self.settings.paper_initial_capital
        total_pnl = round(total_realized + total_unrealized, 2)
        available = round(max(0.0, initial_cap + total_realized - used_margin), 2)

        return {
            "positions": enriched,
            "summary": {
                "initial_capital": round(initial_cap, 2),
                "available_margin": available,
                "used_margin": round(used_margin, 2),
                "realized_pnl": round(total_realized, 2),
                "unrealized_pnl": round(total_unrealized, 2),
                "total_pnl": total_pnl,
                "open_count": sum(1 for p in enriched if p["net_qty"] != 0),
            },
        }
