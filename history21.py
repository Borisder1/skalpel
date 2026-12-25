"""Resumable public M15 archive and paired research. Never imports the worker."""
from collections import Counter,defaultdict
from contextlib import closing
import sqlite3
import time

import study22
from entry21 import features,stats
from minute_lab import path
from replay194 import _validated
from strategy_diagnostics import M15

UNIVERSE=('BTCUSDT','SOLUSDT','ETHUSDT','XRPUSDT','ADAUSDT','LINKUSDT')
SIZE=11000
START=1760
BLOCK=3080
HOLD=24
DAY=86400000


def advance(file,symbol,end,fetch):
    """At most one public request. Only commit fully validated, ordered pages."""
    if symbol not in UNIVERSE or end%DAY or end>int(time.time()*1000):
        raise ValueError('scope')
    start=end-SIZE*M15
    with closing(sqlite3.connect(file,timeout=.25)) as db:
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS bars(
              symbol TEXT,t INTEGER,o REAL,h REAL,l REAL,c REAL,v REAL,PRIMARY KEY(symbol,t))""")
            db.execute('DELETE FROM bars WHERE symbol=? AND t<?',(symbol,start))
        stamps={r[0] for r in db.execute('SELECT t FROM bars WHERE symbol=? AND t>=? AND t<?',
                                       (symbol,start,end))}
        cursor=next((t for t in range(start,end,M15) if t not in stamps),end)
        if cursor<end:
            stop=next((t for t in range(cursor,min(cursor+1000*M15,end),M15) if t in stamps),
                      min(cursor+1000*M15,end))
            page=fetch('kline',dict(category='linear',symbol=symbol,interval='15',
                                    start=cursor,end=stop-1,limit=(stop-cursor)//M15))
            rows=_validated([r[:6] for r in reversed(page)])
            if [r[0] for r in rows]!=list(range(cursor,stop,M15)):
                raise ValueError('partial page')
            with db:
                db.executemany('INSERT INTO bars VALUES(?,?,?,?,?,?,?)',((symbol,*r) for r in rows))
            if len(stamps)+len(rows)<SIZE:
                return None
        rows=db.execute('SELECT t,o,h,l,c,v FROM bars WHERE symbol=? AND t>=? AND t<? ORDER BY t',
                        (symbol,start,end)).fetchall()
        if len(rows)!=SIZE or rows[0][0]!=start or rows[-1][0]!=end-M15:
            raise ValueError('bad archive')
        return _validated(rows)


def compare(bars,states):
    """Uniform 1.08 ATR stop with 0.62% floor. All arms use the same event clock."""
    counters=Counter()
    groups=defaultdict(list)
    periods=[defaultdict(list) for _ in range(3)]
    observations=defaultdict(list)
    free=START
    for i in range(START,len(bars)):
        signal=states[i-1]
        setup=signal.setup
        if not setup.valid or setup.born_bar!=i-1:
            continue
        counters['births']+=1
        fold=(i-START)//BLOCK
        if fold>=3 or i+HOLD>min(len(bars),START+(fold+1)*BLOCK):
            counters['purged']+=1
            continue
        if i<free:
            counters['overlap']+=1
            continue
        s=int(setup.dir)
        side='LONG' if s==1 else 'SHORT'
        p=bars[i][1]
        unit=max(1.08*float(signal.atr),.0062*p)
        if s not in (1,-1) or not 0<unit<p/4.8:
            counters['invalid']+=1
            continue
        try:
            f=features(bars[i-65:i],side)
            result=path([b[:5] for b in bars[i:i+HOLD]],s,p,p-s*unit,1.65,{},3.,4.8)
        except (ValueError,ArithmeticError):
            counters['invalid']+=1
            continue
        free=i+HOLD
        counters['ambiguous']+=int(result['ambiguous'])
        r=result['budget_r']
        if not result['ambiguous']:
            observations[side].append((fold,float(r),study22.masks(f,side)))
        flags={'baseline':True,'quality':f['passed'],'no_fake':not(f['failed_break'] or f['wick_reject']),
               'sweep':f['confirmed'],'failed':f['failed_break'],'wick':f['wick_reject'],
               'regime_'+f['regime']:True}
        for name,keep in flags.items():
            if keep:
                groups[side+'/'+name].append(r)
        # Rejected entries contribute zero to expectancy per opportunity.
        for bucket in (groups,periods[fold]):
            bucket[side+'/opportunity'].append(r)
            bucket[side+'/filtered'].append(r if f['passed'] else 0.)
            bucket[side+'/delta'].append(0. if f['passed'] else -r)
        if not result['ambiguous']:
            groups[side+'/clean'].append(r)
            if f['passed']:
                groups[side+'/clean_quality'].append(r)
    return dict(study22={s:study22.evaluate(observations[s]) for s in ('LONG','SHORT')},
                counts=dict(counters),groups={k:stats(v) for k,v in groups.items()},
                periods=[dict(start_ms=bars[START+j*BLOCK][0],end_ms=bars[START+(j+1)*BLOCK-1][0]+M15,
                              groups={k:stats(v) for k,v in group.items()}) for j,group in enumerate(periods)])
