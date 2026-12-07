---
name: smc-quant-auditor
description: Built-in trading, self-learning, and Render 512MB memory management skill for SMC Racer (Skalpel V16 TradingView 1:3 to 1:5 Asymmetric Ruler Model).
---

# SMC Quant Auditor & Self-Evolution Skill (V16.0)

## 1. Core Trading Philosophy (TradingView Ruler 1:3 to 1:5 Model)
- **Fixed $100 Risk Unit (`1.0R = ~$100`):** `max_trade_risk_usd = 96.0` with `0.11%` round-trip Bybit taker fee included in position sizing so a full `-1.0R` Stop-Loss never exceeds `-$100`.
- **Tight Structural Stop-Loss (`0.68 – 1.25 ATR`):** Placed strictly behind the SMC Order Block / FVG / Sweep Wick (`+0.18 ATR` buffer), never artificially inflated to `2.0 ATR`.
- **Non-Choking 3-Phase Asymmetric Execution (`1:3.0` to `1:5.0`):**
  - `BE_TRIGGER = +1.35R`: Closes **0%** of contracts (100% stays in the trade!) and moves Bybit SL to `+0.22R` (`+$22` locked).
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
