import numpy as np
import pandas as pd
from dataclasses import dataclass
from typing import List

@dataclass
class Trade:
    symbol: str = "BTC/USDT"
    entry_bar: int = 0
    entry_time: pd.Timestamp = None
    exit_bar: int = 0
    exit_time: pd.Timestamp = None
    direction: str = "Long"
    entry_price: float = np.nan
    stop_price: float = np.nan
    tp1: float = np.nan
    tp2: float = np.nan
    risk: float = np.nan
    qty_total: float = np.nan
    exit_price: float = np.nan
    pnl_pct: float = 0.0
    pnl_cash: float = 0.0
    exit_reason: str = ""
    bars_held: int = 0
    equity_at_entry: float = np.nan

class RacerEngine:
    def __init__(self, config: dict = None):
        self.config = config or {}
        self.trades: List[Trade] = []
        self.equity_curve: List[float] = []

    def run(self, bars: list, symbol: str = "BTCUSDT") -> dict:
        equity = self.config.get("initial_equity", 10000.0)
        risk_pct = min(float(self.config.get("risk_pct", 1.0)), 1.0)  # FIXED: cap risk/trade
        max_dd_stop = float(self.config.get("max_drawdown_stop_pct", 20.0))
        
        self.trades = []
        self.equity_curve = [equity]
        
        # Signal born on close, earliest simulated fill at next open.
        cost = (float(self.config.get("fee_bps", 0)) +
                float(self.config.get("slippage_bps", 0))) / 10000
        if not np.isfinite(cost) or cost < 0:
            raise ValueError("Invalid execution cost")
        pending = position = None
        peak = equity
        for bar in bars:
            if pending is not None:
                side = pending.dir
                entry = float(bar.o)
                risk = side * (entry - pending.sl)
                if risk > 0 and side * (pending.tp1 - entry) > 0:
                    qty = equity * risk_pct * .01 / risk
                    position = Trade(symbol=symbol, entry_bar=bar.i, entry_time=bar.timestamp,
                                     direction="Long" if side == 1 else "Short",
                                     entry_price=entry, stop_price=pending.sl,
                                     tp1=pending.tp1, tp2=pending.tp2, risk=risk,
                                     qty_total=qty, equity_at_entry=equity)
                    remaining = 1.
                    equity -= entry * qty * cost
                pending = None

            if position is not None:
                t = position
                adverse, favorable = (bar.l, bar.h) if side == 1 else (bar.h, bar.l)
                # Unknown intrabar path: assume adverse fill first, including gaps.
                reason = None
                if side * (adverse - t.stop_price) <= 0:
                    price = min(bar.o, t.stop_price) if side == 1 else max(bar.o, t.stop_price)
                    reason = "SL"
                else:
                    if remaining == 1. and side * (favorable - t.tp1) >= 0:
                        equity += .5 * qty * (side * (t.tp1 - entry) - t.tp1 * cost)
                        remaining = .5
                        t.stop_price = entry
                    if remaining == .5 and side * (adverse - entry) <= 0:
                        price, reason = entry, "BE"
                    elif side * (favorable - t.tp2) >= 0:
                        price, reason = t.tp2, "TP2"
                if reason is None and bar is bars[-1]:
                    price, reason = bar.c, "END"
                if reason:
                    equity += remaining * qty * (side * (price - entry) - price * cost)
                    t.exit_bar, t.exit_time = bar.i, bar.timestamp
                    t.exit_price, t.exit_reason = price, reason
                    t.pnl_cash = equity - t.equity_at_entry
                    t.pnl_pct = t.pnl_cash / t.equity_at_entry * 100
                    t.bars_held = bar.i - t.entry_bar
                    self.trades.append(t)
                    position = None
            self.equity_curve.append(equity)
            peak = max(peak, equity)
            if (position is None and equity > 0 and (peak-equity)*100/peak < max_dd_stop
                    and bar.setup.valid and bar.setup.born_bar == bar.i):
                pending = bar.setup

        return self._calc_stats(equity)
        
    def _calc_stats(self, final_equity):
        if not self.trades:
            return {"total_trades": 0, "net_pnl": 0, "net_pnl_pct": 0, "max_drawdown_pct": 0, "final_equity": final_equity}
            
        wins = [t for t in self.trades if t.pnl_cash > 0]
        losses = [t for t in self.trades if t.pnl_cash <= 0]
        
        gross_profit = sum(t.pnl_cash for t in wins)
        gross_loss = abs(sum(t.pnl_cash for t in losses))
        
        profit_factor = gross_profit / max(gross_loss, 1e-10)
        
        eq = np.array(self.equity_curve)
        peak = np.maximum.accumulate(eq)
        dd = (peak - eq) / np.maximum(peak, 1.0)
        max_dd = float(np.max(dd)) * 100
        
        return {
            "total_trades": len(self.trades),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(len(wins) / len(self.trades) * 100, 2),
            "profit_factor": round(profit_factor, 2),
            "net_pnl": round(final_equity - self.equity_curve[0], 2),
            "net_pnl_pct": round((final_equity - self.equity_curve[0]) / self.equity_curve[0] * 100, 2),
            "max_dd_pct": round(max_dd, 2),
            "max_drawdown_pct": round(max_dd, 2),
            "final_equity": round(final_equity, 2),
        }
