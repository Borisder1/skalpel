"""Observational V19.3 candidates. No exchange client, account or order access."""
from collections import defaultdict
from contextlib import closing
import json
import math
from pathlib import Path
from queue import Queue, Empty, Full
import sqlite3
import time

from strategy_diagnostics import M15
from strategy_lab import COST

_batches = Queue(maxsize=32)


def candidates(rows, bar, regime):
    """Only the fully closed M15 bar and preceding history enter these tests."""
    if len(rows)<26 or not (math.isfinite(bar.atr) and bar.atr>0 and
                            math.isfinite(bar.rel_vol) and math.isfinite(bar.adx)):
        return []
    prior = rows[-26:-2]
    ts,o,h,l,c = rows[-2][:5]
    high,low = max(x[2] for x in prior),min(x[3] for x in prior)
    atr = float(bar.atr)
    observations = []

    def add(name,sign,stop,target=None):
        risk = sign*(c-stop)
        if not max(.6*atr,.003*c)<=risk<=2*atr or stop<=0:
            return
        if target is not None and sign*(target-c)<1.5*risk:
            return
        observations.append(dict(pattern=name,side='LONG' if sign==1 else 'SHORT',
            birth=str(int(ts)),atr=atr,stop=float(stop),regime=regime,midpoint=target,
            tp1=3.,tp2=4.8,signal_close=float(c)))

    # Rejection of one range edge only. The midpoint is fixed before the signal.
    if regime=='CHOP' and bar.adx<25 and bar.rel_vol>=.7 and high-low>=3*atr:
        if l<low<c<high and h<high and c>o:
            add('CHOP',1,l-.25*atr,(high+low)/2)
        elif h>high>c>low and l>low and c<o:
            add('CHOP',-1,h+.25*atr,(high+low)/2)
    # Same breakout in both cohorts. Do not treat opposite HTF as neutral.
    if bar.adx>=18 and bar.rel_vol>=1 and abs(c-o)>=.4*atr:
        sign = 1 if c>high and c>o else -1 if c<low and c<o else 0
        neutral = not bar.is_htf_bullish and not bar.is_htf_bearish
        aligned = bar.is_htf_bullish if sign==1 else bar.is_htf_bearish
        if sign and (neutral or aligned):
            add('HTF_NEUTRAL' if neutral else 'HTF_ALIGNED',sign,
                l-.2*atr if sign==1 else h+.2*atr)
    return observations


def recovery(seed,gate):
    if gate!='RANGE_MTF_REV' or seed['side']!='SHORT':
        return None
    checks = seed.get('checks',{}).get('structure',{})
    # Continue to veto bullish reversal and weak votes. Isolate zone and 2/5 votes.
    features = seed.get('features') or {}
    if not checks.get('REV') or features.get('votes',0)<2:
        return None
    failed = [k for k in ('RANGE','MTF') if checks.get(k) is False]
    if len(failed)!=1 or not checks.get('RSI') or not checks.get('WALL'):
        return None
    return dict(seed,pattern='SHORT_RECOVERY_'+failed[0],tp1=3.,tp2=4.8)


def enqueue(bucket,batch):
    if not batch or int(time.time()*1000)//M15*M15!=bucket:
        return
    try:
        _batches.put_nowait((bucket,batch))
    except Full:
        print('SHADOW193_QUEUE_FULL',bucket)


def persist(db,bucket,batch):
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS samples(symbol TEXT,birth TEXT,side TEXT,
          gate TEXT,start INTEGER,stop REAL,context TEXT,PRIMARY KEY(symbol,birth,side))""")
        for sym,ctx in batch:
            gate = ctx['pattern']
            cohort = 'SHORT_RECOVERY' if gate.startswith('SHORT_RECOVERY_') else gate
            birth = cohort+':'+str(ctx['birth'])
            try:
                raw=json.dumps(ctx,allow_nan=False)
            except (TypeError,ValueError):
                print("SHADOW193_BAD_CONTEXT",sym,gate)
                continue
            db.execute("INSERT OR IGNORE INTO samples VALUES(?,?,?,?,?,?,?)",
                (sym,birth,ctx['side'],gate,bucket+M15,ctx['stop'],raw))
            if db.execute('SELECT changes()').fetchone()[0]:
                print('SHADOW193_NEW',sym,gate,ctx['side'],bucket+M15)


def midpoint_path(rows,side,stop,target,rates):
    sign = 1 if side=='LONG' else -1
    entry = rows[0][1]
    unit = sign*(entry-stop)
    reward = sign*(target-entry)
    if unit<=0 or reward<1.5*unit:
        return dict(filled=False,budget_r=0.,ambiguous=False)
    funding = 0.
    ambiguous = False
    for i,(stamp,o,h,l,c) in enumerate(rows):
        if i and stamp in rates:
            funding += sign*o*rates[stamp]
        if sign*(o-stop)<=0:
            exit_price=o
            break
        if sign*(o-target)>=0:
            exit_price=target
            break
        loss = l<=stop if sign==1 else h>=stop
        win = h>=target if sign==1 else l<=target
        if loss or win:
            ambiguous = loss and win
            exit_price=stop if loss else target
            break
    else:
        exit_price=rows[-1][4]
    net = sign*(exit_price-entry)-COST*(entry+exit_price)-funding
    return dict(filled=True,budget_r=round(net/(unit+COST*(entry+stop)),6),ambiguous=ambiguous)


def summary(db):
    result = defaultdict(lambda:dict(pending=0,invalid=0,n=0,wins=0,ambiguous=0,fills=0,total=0.))
    for gate,side,raw,attempts in db.execute("""SELECT gate,side,t.result,t.attempts
          FROM samples s LEFT JOIN trials19 t USING(symbol,birth,side)"""):
        item = result[gate+'/'+side]
        if raw is None:
            item['invalid' if (attempts or 0)>=5 else 'pending']+=1
            continue
        data = json.loads(raw)
        x = data['midpoint'] if gate=='CHOP' else data['trials']['market']['1.65']
        item['n']+=1
        item['wins']+=int(x['budget_r']>0)
        item['total']+=x['budget_r']
        item['ambiguous']+=int(x['ambiguous'])
        item['fills']+=int(x.get('filled',True))
    for item in result.values():
        total=item.pop('total')
        item['mean']=round(total/item['n'],5) if item['n'] else None
    return dict(result)


def tick(directory,now,schema,work,report=False):
    with closing(sqlite3.connect(Path(directory)/'shadow193.db',timeout=.25)) as db:
        schema(db)
        persist(db,0,[])
        while True:
            try:
                bucket,batch=_batches.get_nowait()
            except Empty:
                break
            persist(db,bucket,batch)
        if report:
            with db:
                for table,days in (('samples',90),('trials19',90),('minute_cache',7)):
                    db.execute(f'DELETE FROM {table} WHERE start<?',(now-days*86400000,))
            print('SHADOW193_STATS',json.dumps(summary(db)))
        work(db,now)
