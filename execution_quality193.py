"""Read-only Demo entry audit. Positive slippage is adverse for either side.

Scope is the latest 100 ledger fills across the two markets. The quote is
observed before risk checks, not at exchange arrival. Unfilled orders, fees
not returned by the exchange, exit slippage and latency cannot be inferred.
Neither the signed price difference nor any fee is deducted from closed PnL.
"""
from collections import defaultdict
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3

from fill_metrics import fill_metrics

_FX = {'EURUSD', 'GBPUSD', 'USDJPY'}


def _number(value):
    try:
        v = float(value)
        return v if math.isfinite(v) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _mean(values):
    return round(sum(values)/len(values), 5) if values else None


def _summarize(rows):
    vals = defaultdict(list)
    for row in rows:
        try:
            snap = json.loads(row['factors_snapshot'] or '{}')
        except (TypeError, ValueError, RecursionError):
            snap = {}
        if not isinstance(snap, dict):
            snap = {}
        price, qty = float(row['entry_price']), float(row['initial_qty'])
        sign = 1 if row['direction'] == 'LONG' else -1
        for key, name in (('_entry_quote','quote'), ('_planned_entry','plan')):
            reference = _number(snap.get(key))
            if reference and reference > 0:
                diff = sign*(price-reference)
                bps = diff/reference*10000
                if math.isfinite(bps) and math.isfinite(diff*qty):
                    vals[name].append(bps)
                    vals[name+'_usdt'].append(diff*qty)
        fee = _number(snap.get('_entry_fee_usdt'))
        if fee is not None:
            vals['fee'].append(fee)
        data = dict(direction=row['direction'], sl=row['stop_loss'], tp1=row['take_profit_1'],
                    tp2=row['take_profit_2'], factors_snapshot=snap)
        geometry = fill_metrics(data, price)
        if 'plan_tp1_r' in geometry and 'fill_tp1_r' in geometry:
            vals['tp1_delta'].append(geometry['fill_tp1_r']-geometry['plan_tp1_r'])
        pnl = _number(row['pnl'])
        if row['confirmed'] == 1 and pnl is not None:
            vals['closed'].append(pnl)
    quote = sorted(vals['quote'])
    return dict(n=len(rows), quote_n=len(quote), quote_mean_bps=_mean(quote),
                quote_p95_bps=round(quote[math.ceil(.95*len(quote))-1],5) if quote else None,
                quote_above_2bps=sum(x>2+1e-9 for x in quote),
                quote_cost_usdt=round(sum(vals['quote_usdt']),6) if quote else None,
                plan_n=len(vals['plan']), plan_mean_bps=_mean(vals['plan']),
                tp1_delta_n=len(vals['tp1_delta']), tp1_delta_r=_mean(vals['tp1_delta']),
                entry_fee_n=len(vals['fee']),
                entry_fee_usdt=round(sum(vals['fee']),6) if vals['fee'] else None,
                closed_n=len(vals['closed']),
                closed_pnl_usdt=round(sum(vals['closed']),6) if vals['closed'] else None)


def report(ledger):
    """Return bounded aggregate diagnostics without identifiers or snapshots."""
    try:
        path = Path(ledger).resolve().as_uri()+'?mode=ro'
        with closing(sqlite3.connect(path, uri=True, timeout=.2)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("""SELECT symbol,direction,entry_price,initial_qty,stop_loss,
                take_profit_1,take_profit_2,factors_snapshot,confirmed,pnl
                FROM trades WHERE opened_ms>0 AND initial_qty>0 AND entry_price>0
                AND direction IN ('LONG','SHORT') AND length(order_id)>0
                AND order_id NOT LIKE 'VIRTUAL_%'
                AND (status IN ('OPEN','PENDING_RECONCILIATION')
                     OR (status IN ('WIN','LOSS','FLAT') AND confirmed=1))
                ORDER BY opened_ms DESC,id DESC LIMIT 100""").fetchall()
        groups = defaultdict(list)
        for row in rows:
            if not all((_number(row[k]) or 0)>0 for k in ('entry_price','initial_qty')):
                continue
            base = str(row['symbol']).split('/')[0]
            market = 'fx' if base in _FX or base.removesuffix('USDT') in _FX else 'crypto'
            groups[market].append(row)
        result = {k:_summarize(v) for k,v in groups.items()}
        json.dumps(result,allow_nan=False)
        return dict(status='OK',last_fills_limit=100,**result)
    except (sqlite3.Error,OSError,TypeError,ValueError,ArithmeticError):
        return dict(status='UNAVAILABLE')
