"""Research on closed M15 bars. No API calls, order client, or access to balances."""
from collections import Counter
from contextlib import closing
import json
import sqlite3
from statistics import fmean
import time

from entry21 import features
from replay194 import _validated
from stops30 import MAX_FRICTION, path
from study29 import STEP, DAY, mean

HOLD = 32
FEE = .00075


def plan(closed):
    """Fade a rejection at the edge of a prior 24-bar channel in a range."""
    if len(closed) < 65:
        return None
    t, o, h, l, c, _ = closed[-1]
    ref = closed[-25:-1]
    low, high = min(x[3] for x in ref), max(x[2] for x in ref)
    width = high-low
    if not low < c < high or c == o:
        return None
    side = 'LONG' if c > o else 'SHORT'
    if (c-low if side == 'LONG' else high-c) > width/3:
        return None
    tr = [max(b[2]-b[3], abs(b[2]-a[4]), abs(b[3]-a[4]))
          for a, b in zip(ref[-15:-1], ref[-14:])]
    atr = fmean(tr)
    if not atr > 0 or not 1.8*atr <= width <= 8*atr:
        return None
    if side == 'LONG':
        if l > low+.15*atr or o-l < .25*atr:
            return None
        stop = min(low, l)-.25*atr
    else:
        if h < high-.15*atr or h-o < .25*atr:
            return None
        stop = max(high, h)+.25*atr
    if stop <= 0 or not any(x[5] for x in closed[-21:-1]):
        return None
    if features(closed, side)['regime'] != 'RANGE':
        return None
    # Leave an entire M15 interval between feature cutoff and modeled fill.
    return dict(start=t+2*STEP, side=side, stop=stop, target=(low+high)/2)


def resolve(p, bars):
    if len(bars) != HOLD or bars[0][0] != p['start']:
        raise ValueError('window')
    rows = [r[:5] for r in _validated(bars)]
    entry = rows[0][1]
    sign = {'LONG': 1, 'SHORT': -1}[p['side']]
    distance = sign*(entry-p['stop'])
    reward = sign*(p['target']-entry)
    if distance <= 0 or reward < distance:
        return dict(status='geometry')
    if 2*entry*FEE > MAX_FRICTION*distance:
        return dict(status='cost')
    result = path(rows, p['side'], distance, p['target'], {}, FEE, 0)
    if result['amb']:
        return dict(status='ambiguous')
    return dict(status='ok', r=result['r'], stress=result['double'])


def stats(rows):
    clean = [r for r in rows if r['status']=='ok']
    return dict(n=len(clean), wins=sum(v['r']>0 for v in clean),
                mean=mean([v['r'] for v in clean]), stress=mean([v['stress'] for v in clean]))


def report(rows):
    return dict(plans=len(rows), status=dict(Counter(r['status'] for r in rows)),
                all=stats(rows), **{side:stats([r for r in rows if r['side']==side])
                                   for side in ('LONG','SHORT')})


def archive(bars):
    """Three disjoint periods. Spacing starts before evaluating entry geometry or path."""
    bars = _validated(bars)
    if len(bars) < 66+3*HOLD:
        raise ValueError('short history')
    results = []
    folds = []
    for k in range(3):
        start = 66+(len(bars)-66)*k//3
        end = 66+(len(bars)-66)*(k+1)//3
        i = start
        items = []
        while i+HOLD <= end:
            p = plan(bars[i-66:i-1])
            if not p:
                i += 1
                continue
            items.append(dict(side=p['side'], **resolve(p, bars[i:i+HOLD])))
            i += HOLD
        folds.append(stats(items))
        results.extend(items)
    return dict(report(results), periods=folds, end=bars[-1][0]+STEP)


def tick(root, candles, bucket, now):
    """Record plans before the fill. Recover only complete historical paths on rotation."""
    if bucket != now//STEP*STEP:
        raise ValueError('stale batch')
    closed = {}
    for symbol, bars in candles.items():
        if not symbol.endswith('/USDT:USDT') or not bars or bars[-1][0]!=bucket:
            continue
        try:
            rows = _validated(bars[:-1])
            if rows and rows[-1][0] == bucket-STEP:
                closed[symbol] = rows
        except (ValueError,TypeError,IndexError,OverflowError):
            continue
    with closing(sqlite3.connect(root/'range31.db',timeout=.25)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS plans(
            symbol TEXT,start INTEGER,seen INTEGER,side TEXT,stop REAL,target REAL,
            outcome TEXT,PRIMARY KEY(symbol,start))""")
        db.execute('DELETE FROM plans WHERE start<?',(now-90*DAY,))
        pending = db.execute("""SELECT symbol,start,side,stop,target FROM plans
            WHERE outcome IS NULL AND start<=?""", (bucket-HOLD*STEP,)).fetchall()
        for symbol,start,side,stop,target in pending:
            bars = [x for x in closed.get(symbol,[]) if start<=x[0]<start+HOLD*STEP]
            if len(bars) == HOLD:
                data = resolve(dict(start=start,side=side,stop=stop,target=target),bars)
            elif bucket-start >= 97*STEP:
                data = dict(status='missing')
            else:
                continue
            db.execute('UPDATE plans SET outcome=? WHERE symbol=? AND start=?',
                       (json.dumps(data,allow_nan=False),symbol,start))
        reserved = dict(db.execute('SELECT symbol,max(start) FROM plans GROUP BY symbol'))
        for symbol,bars in closed.items():
            if reserved.get(symbol,-HOLD*STEP)+HOLD*STEP > bucket+STEP:
                continue
            p = plan(bars)
            if p is None:
                continue
            stamp = int(time.time()*1000)
            if now <= stamp < p['start']:
                db.execute('INSERT OR IGNORE INTO plans VALUES(?,?,?,?,?,?,NULL)',
                           (symbol,p['start'],stamp,p['side'],p['stop'],p['target']))
        rows = [dict(side=side,**(json.loads(raw) if raw else dict(status='pending')))
                for side,raw in db.execute('SELECT side,outcome FROM plans WHERE seen<start')]
    return dict(report(rows), checked=len(closed), bucket=bucket)
