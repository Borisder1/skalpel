---
name: smc-quant-auditor
description: Built-in trading, self-learning, and Render 512MB memory management skill for SMC Racer (Skalpel V16 TradingView 1:3 to 1:5 Asymmetric Ruler Model).
---

# SMC Quant Auditor & Self-Evolution Skill (V16.1)

## 1. Core Trading Philosophy (TradingView Ruler 1:3 to 1:5 Model)
- **Fixed $100 Risk Unit (`1.0R = ~$100`):** `max_trade_risk_usd = 96.0` with `0.11%` round-trip Bybit taker fee included in position sizing and a `$11,040` (`115x` risk) hard notional cap so flash-wicks on low-ATR pairs can never slip past `~$100-$110`.
- **Structural Stop-Loss (`0.85 – 1.35 ATR`, min `0.60%` of Entry):** Placed behind the SMC Order Block / FVG / Sweep Wick (`+0.22 ATR` buffer) with a `0.60%` minimum price distance so 1m bid/ask noise wicks and taker fees don't choke trades before the `1:3..1:5` move.
- **Anti-Chop, Night & Short-Squeeze Sniper Gates (V16.1 Lesson from 62-Trade Live Test):**
  - Hard-pause entries during BTC `MANIPULATION` / `VOLATILE`, and enforce `CHOP Sniper Mode` (`ADX>=20, VOL>=0.90, MTF>=4/5, Score>=0.80`) during BTC `CHOP`.
  - Night Dead-Zone (`18:00–07:00 UTC`): require `ADX>=18, VOL>=0.85, MTF>=4/5, Score>=0.78`.
  - Short-Squeeze Shield: `SHORT` requires `ADX>=18, VOL>=0.80`, and `MTF Bear>=4/5` (or BTC `BEARISH`), `Score>=0.77`.
  - Never copy old `closed_pnl_records[-1]` from before `trade_open_ms`; auto-ban repeat losers for `12h` after **2 losses** in 24h.
- **Non-Choking 3-Phase Asymmetric Execution (`1:3.0` to `1:5.0`):**
  - `BE_TRIGGER = +1.30R`: Closes **0%** of contracts (100% stays in the trade!) and moves Bybit SL to `+0.22R` (`+$22` locked).
  - `TP1 = 2.80R – 3.20R (1:3.0)`: Closes **60%** of position in cash (`~+$180`) and moves SL on remaining 40% Runner to `+2.0R` (`+$80` locked).
  - `TP2 = 4.20R – 5.00R (1:5.0)`: Exchange Take-Profit closes the remaining **40% Runner** (`+$360..+$400` realized total, or `+$300..+$500` on 100% exit).
- **Protective Orders Safety (`cancel_stale_orders`):** Never cancel conditional `StopLoss`/`TakeProfit`/`reduceOnly` orders or orders belonging to active open positions.

## 2. Render 512MB RAM Strict Rules
- Never import `matplotlib` or `mplfinance`; render Telegram signal & trajectory charts exclusively via `chart_renderer.py` (`Pillow`, `<2MB` RAM, `~0.04s`).
- Keep only active USDT linear crypto perpetuals in `exchange.markets` (excluding TradFi/Pre-IPO stocks) and fetch klines via `async_scanner.py` direct REST (`scan_all_market_radar`).
- Call `gc.collect()` and `ctypes.CDLL("libc.so.6").malloc_trim(0)` at the end of every 25s scan cycle.

## 3. Render Shell Diagnostic One-Liner
```bash
ps -o pid,rss,pmem,etime,cmd -C python && python export_bybit_trades.py && tail -n 35 logs/bot_latest.log
```
