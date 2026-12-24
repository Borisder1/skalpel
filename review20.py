"""Read-only Demo ledger and public M1 observations. No private client."""
from contextlib import closing
from collections import defaultdict
import json
import math
from pathlib import Path
import sqlite3
from statistics import mean
import time

from minute_lab import MIN, public
from strategy_lab import excursions, COST


def read(file, query):
    with closing(sqlite3.connect(Path(file).resolve().as_uri()+'?mode=ro',uri=True,timeout=.2)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(query)]


def portfolio(positions, cap):
    total = 0.
    unknown = 0
    for pos in positions:
        try:
            sign = {'long':1,'short':-1,'buy':1,'sell':-1}[pos['side'].lower()]
            info = pos.get('info') or {}
            stop = float(pos.get('stopLossPrice') or pos.get('stopLoss') or info.get('stopLoss'))
            entry = float(pos.get('entryPrice') or info.get('avgPrice'))
            qty = abs(float(pos.get('contracts') or info.get('size')))*float(pos.get('contractSize') or 1)
            if (not all(math.isfinite(x) and x>0 for x in (stop,entry,qty))
                    or pos.get('inverse') or not pos['symbol'].endswith('/USDT:USDT')):
                raise ValueError('unsupported')
            total += qty*(max(0.,sign*(entry-stop))+COST*(entry+stop))
        except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
            unknown+=1
    return dict(n=len(positions),unknown=unknown,known_usdt=round(total,3),cap_usdt=cap,
                status='UNKNOWN' if unknown else 'ALERT' if total>=cap else 'OK')


def drift(rows):
    # Ordered by entry. Only confirmed results normalized by original risk.
    values = [r['pnl']/r['initial_risk'] for r in rows if (r['initial_risk'] or 0)>0]
    result = dict(n=len(values),status='INSUFFICIENT')
    if len(values)>=40:
        recent, prior = mean(values[:20]),mean(values[20:40])
        result.update(status='ALERT' if recent<0 and recent-prior<=-.25 else 'OK',
                      recent_r=round(recent,4),prior_r=round(prior,4))
    return result


def audit(row):
    opened,closed = row['opened_ms'],row['closed']
    start,end = (opened+MIN-1)//MIN*MIN,closed//MIN*MIN
    if end<=start:
        return dict(state='no_complete_minutes')
    if end-start>1000*MIN:
        return dict(state='too_long')
    market = row['symbol'].split('/')[0]+'USDT'
    data = public('kline',dict(category='linear',symbol=market,interval='1',
                               start=start,end=end-1,limit=(end-start)//MIN))
    bars = sorted([[int(r[0]),*map(float,r[1:5])] for r in data])
    if any(not all(map(math.isfinite,b)) or not 0<b[3]<=min(b[1],b[4])<=max(b[1],b[4])<=b[2]
           for b in bars):
        raise ValueError('M1')
    result = excursions(bars,opened,closed,row['direction'],row['entry_price'],row['stop_loss'],MIN)
    if result['state']=='done':
        risk = abs(row['entry_price']-row['stop_loss'])*row['initial_qty']
        result.update(price_risk=round(risk,4),pnl_r=round(row['pnl']/risk,4),
                      excluded_ms=closed-opened-(end-start))
    return result


def report(root, ledger, cache, allow_request=True):
    try:
        verified = json.loads((root/"demo_closes20.json").read_text())
        if not isinstance(verified,dict):
            verified = {}
    except (OSError,ValueError):
        verified = {}
    rows = read(ledger,"""SELECT symbol,opened_ms,direction,entry_price,stop_loss,
        initial_qty,initial_risk,pnl FROM trades WHERE confirmed=1 AND opened_ms>0
        AND initial_qty>0 AND pnl IS NOT NULL AND status IN ('WIN','LOSS','FLAT')
        AND length(order_id)>0 AND order_id NOT LIKE 'VIRTUAL_%'
        ORDER BY opened_ms DESC,id DESC LIMIT 100""")
    times = {(r['symbol'],r['opened']):r['closed'] for r in read(root/'strategy_lab_v1.db',
             'SELECT symbol,opened,closed FROM demo_paths ORDER BY opened DESC LIMIT 200')}
    groups = defaultdict(list)
    for row in rows:
        sym = row['symbol']
        groups['FX' if sym.split('/')[0] in ('EURUSD','GBPUSD','USDJPY') else 'crypto'].append(row)
        key = sym+'@'+str(row['opened_ms'])
        row['closed'] = times.get((sym,row['opened_ms']))
        apply_verified(row,verified.get(key))
        if (allow_request and row['closed'] and row['closed']<=time.time()*1000
                and cache.get(key,{}).get('retry',0)<=time.time() and
                cache.get(key,{}).get('state') in (None,'missing','error')):
            allow_request = False
            try:
                result = audit(row)
            except Exception as exc:
                result = dict(state='error',reason=type(exc).__name__)
            if result['state'] in ('missing','error'):
                result['retry'] = time.time()+3600
            cache[key] = result
            print('M1_PATH20',sym,row['opened_ms'],json.dumps(result))
        row['path'] = cache.get(key,dict(state='pending' if row['closed'] else 'no_close_time'))
    return dict(trades=rows,drift={k:drift(v) for k,v in groups.items()})


def forward(file):
    """Actual recorded candidates, not fills. Compare paired, funded M1 outcomes."""
    rows = read(file,"""SELECT s.gate,s.side,t.result FROM samples s
        JOIN trials19 t USING(symbol,birth,side) WHERE t.result IS NOT NULL
        ORDER BY s.start DESC LIMIT 500""")
    groups = defaultdict(list)
    for row in rows:
        try:
            market = json.loads(row['result'])['trials']['market']
            pair = [market[k] for k in ('1.65','1.25')]
            if any(x['ambiguous'] for x in pair):
                continue
            values = [float(x['budget_r']) for x in pair]
            if all(map(math.isfinite,values)):
                name = row['gate'] if row['gate'].startswith('FX20_') else 'all_candidates'
                groups[name+'/'+row['side']].append(values)
        except (ValueError,TypeError,KeyError):
            continue
    return {key:dict(n=len(v),base=round(mean(x for x,y in v),4),
                     early=round(mean(y for x,y in v),4)) for key,v in groups.items()}


def apply_verified(row, verified):
    """Prefer original reconciled timestamps. Never infer timestamps from log text."""
    if not isinstance(verified,dict):
        return
    try:
        closed = int(verified['closed'])
        if (closed<=row['opened_ms'] or closed>time.time()*1000 or
                (row['closed'] and closed!=row['closed']) or
                not math.isclose(row['pnl'],float(verified['pnl']),abs_tol=1e-6,rel_tol=0)):
            return
        row['closed'] = closed
        row['legs'] = int(verified['legs'])
        if 'fee' in verified and math.isfinite(float(verified['fee'])):
            row['fee'] = float(verified['fee'])
    except (ValueError,TypeError,KeyError,OverflowError):
        return
