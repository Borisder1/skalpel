---
name: smc-quant-auditor
description: Built-in trading, self-learning, and Render 512MB memory management skill for SMC Racer (Skalpel V16 TradingView 1:3 to 1:5 Asymmetric Ruler Model).
---

# SMC Quant Auditor & Self-Evolution Skill (V16.2)

## 1. Core Trading Philosophy (TradingView Ruler 1:3 to 1:5 Model)
- **Fixed $100 Risk Unit (`1.0R = ~$100`):** `max_trade_risk_usd = 96.0` with `0.11%` round-trip Bybit taker fee included in position sizing and a `$11,040` (`115x` risk) hard notional cap so flash-wicks on low-ATR pairs can never slip past `~$100-$110`.
- **Structural Stop-Loss (`0.85 – 1.35 ATR`, min `0.60%` of Entry):** Placed behind the SMC Order Block / FVG / Sweep Wick (`+0.22 ATR` buffer) with a `0.60%` minimum price distance so 1m bid/ask noise wicks and taker fees don't choke trades before the `1:3..1:5` move.
- **Institutional Session Schedule & Sniper Gates (V16.2 Option A):**
  - **`18:00 – 02:59 UTC` (`VIRTUAL-ONLY` AI Training Mode):** Zero real/demo orders during the Wall Street post-close & midnight liquidity drain (`0% WR` across 3 days); all valid signals enter `VIRTUAL_OPEN` silently for `QuantEngine` learning while active positions continue to be managed.
  - **`03:00 – 06:59 UTC` (Early Asia Sniper):** Requires `ADX>=18, VOL>=0.85, MTF>=4/5, Score>=0.78`.
  - **`07:00 – 17:59 UTC` (London + New York Prime):** Full institutional execution; hard-pause during BTC `MANIPULATION`/`VOLATILE` and `CHOP Sniper` (`ADX>=20, VOL>=0.90, MTF>=4/5, Score>=0.80`) during BTC `CHOP`.
  - **Bybit `closed_pnl` Post-Close Grace Wait (`65s`):** Waits up to `65s` after position close for Bybit V5 `/v5/position/closed-pnl` indexing so SQLite always matches Bybit API cent-for-cent (eliminating `WOO +$153.60 vs +$12.50` fallback skew).
- **Non-Choking 4-Phase Asymmetric Execution (`1:3.0` to `1:5.0`):**
  - `Phase 1 (BE_TRIGGER = +1.30R)`: Closes **0%** of contracts and moves Bybit SL to `+0.25R` (`~+$22` locked).
  - `Phase 1.5 (MID_TRAIL = +2.15R)`: Closes **0%** of contracts and steps Bybit SL up to `+1.15R` (`~+$105` guaranteed profit so `+2R` runners never fall back to `+$12`!).
  - `Phase 2 (TP1 = 2.80R – 3.20R / 1:3.0)`: Closes **60%** of position in cash (`~+$180`) and moves SL on remaining 40% Runner to `+2.10R` (`+$80` locked).
  - `Phase 3 (TP2 = 4.20R – 5.00R / 1:5.0)`: Exchange Take-Profit closes the remaining **40% Runner** (`+$360..+$400` realized total, or `+$300..+$500` on 100% exit).
- **Protective Orders Safety (`cancel_stale_orders`):** Never cancel conditional `StopLoss`/`TakeProfit`/`reduceOnly` orders or orders belonging to active open positions.

## 2. Render 512MB RAM Strict Rules
- Never import `matplotlib` or `mplfinance`; render Telegram signal & trajectory charts exclusively via `chart_renderer.py` (`Pillow`, `<2MB` RAM, `~0.04s`).
- Keep only active USDT linear crypto perpetuals in `exchange.markets` (excluding TradFi/Pre-IPO stocks) and fetch klines via `async_scanner.py` direct REST (`scan_all_market_radar`).
- Call `gc.collect()` and `ctypes.CDLL("libc.so.6").malloc_trim(0)` at the end of every 25s scan cycle.

## 3. Render Shell Diagnostic One-Liner
```bash
ps -o pid,rss,pmem,etime,cmd -C python && python export_bybit_trades.py && tail -n 35 logs/bot_latest.log
```
