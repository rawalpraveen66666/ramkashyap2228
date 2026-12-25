# Omex Quant v2 — Paper Trading Terminal

A fast, zero-build-step full-stack paper trading dashboard built with **FastAPI**, **SQLite**, and clean **HTML/CSS/JS** (`en-IN` formatted). Designed for Indian index derivatives (`NFO`/`BFO`/`IDX`) and `MCX` commodities with a pluggable **Kotak Neo WebSocket** feed adapter.

## Key Features

- **Top Ticker Strip (11 Symbols, Segmented Hours)**
  - **Equity / NFO / BFO hours (`09:15–15:30 IST`)**: `NIFTY`, `SENSEX`, `BANKNIFTY`, `MIDCPNIFTY`, `INDIA VIX`
  - **MCX hours (`09:00–23:30 IST`)**: `GOLD`, `GOLDM`, `SILVER`, `SILVERM`, `SILVERMIC`, `CRUDEOIL`
  - Displays live **LTP**, Today's Close (**`C: ...`**), and Next-Session Opening Gap (**`Open Δ: +pts (+%)`** in green/red, or **`--`** before the opening tick arrives).
  - Daily close/open resets are **keyed independently per segment (`NFO` vs `MCX`)** and persisted in SQLite so values survive server restarts.
- **Synced Dual-Window Layout + Single Unified Order Ticket**
  - Main **Option Chain** window (Calls `CE` | Strike | Puts `PE`, OI bars, IV, PCR, ATM highlight).
  - Adjacent **Futures / Commodity Switcher** window (`ALL` / `SYNCED` / `NFO` / `MCX`).
  - Both windows stay synchronized on underlying selection and route directly into one **Unified Order Ticket** with manual **lot-size and expiry mapping per segment** (persisted in SQLite).
- **5-Minute Paper Automation Cards**
  - Five configurable 5-minute strategy cards (`ORB Breakout`, `VWAP Reclaim`, `EMA 9/21 Cross`, `RSI Momentum`, `Crude Range Break`).
  - Each card includes an **Active** switch and a **`Signal Only`** toggle so strategies can log signals to SQLite **without placing paper orders**.
- **`en-IN` Formatting & Kotak Neo WebSocket Adapter**
  - All financial tables, margins, P&L, OI, and prices use `en-IN` formatting (`₹25,00,000.00`).
  - Built-in simulator (`FEED_MODE=sim`) runs out of the box; plug in credentials in `.env` and switch to `FEED_MODE=kotak` (see `backend/feeds/kotak_neo.py`).
- **SQLite Persistence**
  - Stores `daily_session_refs`, `instrument_mappings`, `orders`, `positions`, `automation_cards`, `signal_logs`, and `app_meta`.

## Quick Start

```bash
cp .env.example .env
pip install -r requirements.txt
python3 run.py
```

Open `http://localhost:8000` in your browser.

## Plugging in Live Kotak Neo Feeds

1. Copy `.env.example` to `.env` and populate:
   - `FEED_MODE=kotak`
   - `KOTAK_CONSUMER_KEY`, `KOTAK_CONSUMER_SECRET`, `KOTAK_MOBILE_NUMBER`, `KOTAK_UCC`, `KOTAK_MPIN`, `KOTAK_TOTP_SECRET`
   - Optional `KOTAK_SYMBOL_TOKENS_JSON` to override instrument token IDs.
2. Wire your `neo_api_client` login call inside `KotakNeoFeedAdapter._authenticate()` in `backend/feeds/kotak_neo.py` (the HSM tick parser `parse_kotak_message()` and daily open/close persistence are already implemented).
3. You can also test Kotak HSM JSON payloads against the live server via:
   ```bash
   curl -X POST http://localhost:8000/api/feed/kotak-tick \
     -H "Content-Type: application/json" \
     -d '{"e":"nse_cm","tk":"26000","ltp":"25020.00","c":"24800.00","o":"24910.00"}'
   ```

## Testing

```bash
python3 -m unittest discover -s tests -v
```
