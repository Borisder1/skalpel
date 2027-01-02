"""Private Demo audit. One bounded read per opportunity, no order client."""
from collections import Counter
import json
import math
from pathlib import Path
from statistics import mean
import threading
import time

from context38 import M, parse
from lab38 import quiet, clock, read

TARGETS = (1.5, 2, 3, 4, 5)


def write(root, name, data):
    tmp = root / (name+'.tmp')
    tmp.write_text(json.dumps(data, separators=(',', ':'), allow_nan=False))
    tmp.replace(root / (name+'.json'))


def bounds(row):
    start = (row['start']//M+1)*M
    stop = row['end']//M*M
    return start, stop, start-60*M, min(start+930*M, max(stop, start+480*M))


def replay(bars, sign, unit, target):
    entry = bars[0][1]
    result = sign*(bars[-1][4]-entry)/unit
    ambiguous = False
    for _, o, h, l, _, _ in bars:
        first = sign*(o-entry)/unit
        worst, best = sorted(sign*(price-entry)/unit for price in (h,l))
        if first <= -1 or first >= target:
            result = min(first,target)
            break
        if worst <= -1:
            result = -1
            ambiguous = best >= target
            break
        if best >= target:
            result = target
            break
    return [round(result-.0015*entry/unit,6), ambiguous]


def analyze(row, page):
    t, close, left, right = bounds(row)
    bars = parse(page,M,right)
    if len(bars)!=(right-left)//M or bars[0][0]!=left:
        raise ValueError('gap')
    entry, sign = row['entry'], row['side']
    unit = sign*(entry-float(row['stop']))
    if not math.isfinite(unit) or unit<=0:
        raise ValueError('stop')
    before, after = bars[:60], bars[60:]
    # Exclude the fill minute from regime features.
    prior = before[:-1]
    path = sum(abs(a[4]-b[4]) for a,b in zip(prior,prior[1:]))
    drift = prior[-1][4]-prior[0][4]
    ranges = [b[2]-b[3] for b in prior]
    if mean(ranges[-5:])>2*mean(ranges[:-5]):
        regime = 'shock'
    elif abs(drift)>.28*path:
        regime = 'up' if drift>0 else 'down'
    else:
        regime = 'range'
    inside = [b for b in after if b[0]<close]
    moves = [sign*(p-entry)/unit for b in inside for p in b[2:4]]
    peak = round(max([0]+moves),4) if moves else None
    low = round(min([0]+moves),4) if moves else None
    label = ('win' if row['net']>=0 else 'cost' if row['gross']>=0 else
             'partial' if close>right or not moves else 'gave_back_1R' if peak>=1
             else 'gave_back_half' if peak>=.5 else 'below_half')
    return dict(symbol=row['symbol'],side=sign,start=row['start'],regime=regime,
                net=round(row['net'],6),mfe=peak,mae=low,minutes=len(inside),
                capped=close>right,label=label,
                grid={str(x):replay(after[:480],sign,unit,x) for x in TARGETS})


def stats(values):
    losses = -sum(min(0,x) for x in values)
    return dict(n=len(values),avg=round(mean(values),5),
                pf=round(sum(max(0,x) for x in values)/losses,4) if losses else None,
                ex=round(mean(sorted(values)[:-1]),5) if len(values)>1 else None)


def summary(rows):
    groups = {}
    for row in rows:
        for key in ('all',row['regime'],'LONG' if row['side']==1 else 'SHORT'):
            groups.setdefault(key,[]).append(row)
    return dict(labels=dict(Counter(r['label'] for r in rows)),
                groups={k:{str(x):dict(stats([r['grid'][str(x)][0] for r in group]),
                         ambiguous=sum(r['grid'][str(x)][1] for r in group))
                         for x in TARGETS} for k,group in groups.items()})


def step(root, attempts, now):
    from minute_lab import public
    src = read(root,'matched39.json')
    if not src:
        return
    last = read(root,'study39.json')
    cache = last.get('cache',{})
    if last.get('asof')==src['asof'] and len(cache)==len(src['rows']):
        return
    valid = {}
    waiting = []
    for row in src['rows']:
        key = json.dumps(row,sort_keys=True)
        if key in cache:
            valid[key] = cache[key]
        else:
            waiting.append((key,row))
    for key,row in waiting:
        _,_,left,right = bounds(row)
        if right>now-M or attempts.get(key,0)>now:
            continue
        if not quiet():
            break
        attempts[key] = now+15*M
        try:
            page = public('kline',dict(category='linear',symbol=row['symbol'],interval='1',
                                      start=left,end=right-1,limit=1000))
            valid[key] = analyze(row,page)
            attempts.pop(key,None)
        except Exception as exc:
            attempts[key] = now+15*M
            print('PATH39_WAIT',type(exc).__name__,flush=True)
        break
    report = summary(list(valid.values()))
    report.update(ledger=src['ledger'],matched=len(src['rows']),asof=src['asof'],
                  done=len(valid),retry=sum(k in attempts for k,_ in waiting))
    write(root,'study39',dict(report,cache=valid))
    print('PATH39',json.dumps({k:v if k!='groups' else v.get('all') for k,v in report.items()}),flush=True)


def start(root):
    def worker():
        attempts = {}
        while True:
            time.sleep(8)
            try:
                now = clock()
                attempts = {k:v for k,v in attempts.items() if v>now}
                if quiet():
                    step(Path(root),attempts,now)
            except Exception as exc:
                print('STUDY39_WAIT',type(exc).__name__,flush=True)
    threading.Thread(target=worker,daemon=True,name='paths39').start()
