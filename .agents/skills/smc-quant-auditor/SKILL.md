---
name: smc-quant-auditor
description: Built-in trading, self-learning, and Render 512MB memory management skill for SMC Racer (Skalpel V16 TradingView 1:3 to 1:5 Asymmetric Ruler Model).
---

# SMC Quant Auditor & Self-Evolution Skill (V17.0 — $30,000 Pool & True Pattern Consensus)

## 1. Core Trading Philosophy ($30,000 Dedicated Pool + TradingView Ruler 1:3 to 1:5)
- **Dedicated $30,000.00 Capital Pool (`/data/capital_pool.json`):** Isolated from the giant `$303k+` Bybit Demo balance so the bot tracks exact bankroll equity (`$30,000 + realized + unrealized`), `% ROI`, proportional Kelly sizing (`0.30%` base = `$90` 1R, max `$98` with `0.11%` fees), and genuine drawdown guards (`4.0%` daily / `12.0%` session).
- **100% Closed-Candle Non-Repainting SMC Patterns (`states[-2]` only):**
  - Never trigger market entries on unclosed 15m candles (`states[-1]`).
  - True price-touch `PINBAR_RETEST` / `BUY|SELL RETEST` (verifying `l[i] <= ob.high + 0.12*ATR`), `SWEEP_REVERSAL` (liquidity sweep + rejection), and non-extended displacement where the structural SL sits behind the true Order Block origin candle (`<= 1.48 ATR`, min `0.62%` price distance — never clipped mid-air inside an open FVG).
- **Non-Choking 4-Stage Cash-Flow + Breathing Runner (`1:3.0` to `1:5.0`):**
  - `Stage 1 (+1.65R)`: Banks **30%** of position in real cash (`~+$42`) and sets breathing SL on remaining 70% at `+0.15R` (survives 15m OB/FVG retests!).
  - `Stage 1.5 (+2.30R)`: Steps SL on remaining 70% up to `+1.25R` (`~+$115` locked).
  - `Stage 2 (TP1 = 1:3.0)`: Banks **40% more** (70% total in cash = `~+$148`) and trails SL on final 30% Macro Runner to `+1.85R`.
  - `Stage 3 (TP2 = 1:4.8..1:5.0)`: Exchange Take-Profit closes final 30% Macro Runner (`+$280..+$360` total).
- **Genuine R-Multiple Self-Learning & Empirical SQLite Memory (`quant_engine.py`):**
  - Online logistic gradient on realized `R = pnl / 90.0` updating both factor weights and `score_bias [-0.16, +0.05]`.
  - 60s cached `EmpiricalPatternMemory` weighting real trades `1.0x` and night `18:00–02:59 UTC` virtual trades `0.40x` across `(symbol)`, `(direction, setup_type)`, and `(direction, btc_regime)`.
- **Protective Orders Safety (`cancel_stale_orders`):** Never cancel conditional `StopLoss`/`TakeProfit`/`reduceOnly` orders or orders belonging to active open positions.

## 2. Render 512MB RAM Strict Rules
- Never import `matplotlib` or `mplfinance`; render Telegram signal & trajectory charts exclusively via `chart_renderer.py` (`Pillow`, `<2MB` RAM, `~0.04s`).
- Keep only active USDT linear crypto perpetuals in `exchange.markets` (excluding TradFi/Pre-IPO stocks) and fetch klines via `async_scanner.py` direct REST (`scan_all_market_radar`).
- Call `gc.collect()` and `ctypes.CDLL("libc.so.6").malloc_trim(0)` at the end of every 25s scan cycle.

## 3. Render Shell Diagnostic One-Liner
```bash
ps -o pid,rss,pmem,etime,cmd -C python && python export_bybit_trades.py && tail -n 35 logs/bot_latest.log
```
