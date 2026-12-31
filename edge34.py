"""Private, bounded replay journal. All pre-existing databases open read-only."""
from collections import Counter, defaultdict
from contextlib import closing
import json
from math import isfinite
from pathlib import Path
import sqlite3
import threading
import time
import zlib

from paths34 import DAY, HOLD, avg, evaluate, summarize, review
from replay194 import STEP, _validated

HOUR = 4*STEP
WINDOW = 30*DAY


def reader(file):
    return closing(sqlite3.connect(file.resolve().as_uri()+'?mode=ro',uri=True,timeout=.25))


def schema(db, now):
    with db:
        db.execute('CREATE TABLE IF NOT EXISTS launch(id INTEGER PRIMARY KEY, first INTEGER)')
        db.execute('INSERT OR IGNORE INTO launch VALUES (1,?)',((now//STEP+2)*STEP,))
        db.execute("""CREATE TABLE IF NOT EXISTS slots(
            symbol TEXT,t INTEGER,side TEXT,stop REAL,atr REAL,rs REAL,seen INTEGER,
            cohort TEXT,state TEXT DEFAULT 'pending',result TEXT,PRIMARY KEY(symbol,t))""")
    first = db.execute('SELECT first FROM launch WHERE id=1').fetchone()[0]
    if not first or first%STEP:
        raise ValueError('marker')
    return first


def cohort(t,first):
    for name,start,end in [('history',first-7*DAY,first-2*STEP),
                           ('A',first,first+WINDOW),('B',first+WINDOW,first+2*WINDOW)]:
        if start<=t and t+HOLD<=end:
            return name


def register(db, src, first, now):
    # New opportunities are immutable and always registered before scheduled entry.
    # History is a separate fixed lookback, never pooled with A or B.
    history = not db.execute("SELECT 1 FROM launch WHERE id=2").fetchone()
    begin = first-7*DAY if history else now
    jobs = src.execute("""SELECT symbol,start,side,stop,context FROM samples
        WHERE start>=? AND start<=? AND side IN ('LONG','SHORT')
        ORDER BY start,symbol,birth,side""",(begin,now+STEP)).fetchall()
    last = {(sym,k):t for sym,k,t in db.execute(
        'SELECT symbol,cohort,max(t) FROM slots GROUP BY symbol,cohort')}
    with db:
        for sym,t,side,stop,raw in jobs:
            k = cohort(t,first)
            if not k or t%STEP or t<last.get((sym,k),-HOLD)+HOLD:
                continue
            try:
                ctx = json.loads(raw)
                atr,rs = float(ctx['atr']),ctx.get('rs281')
                if not (isfinite(atr) and atr>0 and isfinite(stop) and stop>0):
                    continue
                if rs is not None and not isfinite(rs):
                    rs = None
            except (TypeError,KeyError,ValueError,OverflowError):
                continue
            seen = int(time.time()*1000)
            if k!='history' and not now<=seen<t<=now+STEP:
                continue
            db.execute("""INSERT OR IGNORE INTO slots(symbol,t,side,stop,atr,rs,seen,cohort)
                       VALUES (?,?,?,?,?,?,?,?)""",(sym,t,side,stop,atr,rs,seen,k))
            last[sym,k] = t
        if history:
            db.execute('INSERT INTO launch VALUES(2,?)',(now,))


def settle(db, src, now):
    jobs = db.execute("""SELECT symbol,t,side,stop,atr FROM slots
        WHERE state='pending' AND t<=? ORDER BY t""",(now-HOLD,)).fetchall()
    computed = 0
    for sym,t,side,stop,atr in jobs:
        hit = src.execute('SELECT pack FROM minute_cache WHERE symbol=? AND start=?',(sym,t)).fetchone()
        result = None
        if not hit:
            if now<t+HOLD+DAY:
                continue
            state = 'missing'
        else:
            try:
                rows,events = json.loads(zlib.decompress(hit[0]))
                result = json.dumps(evaluate(t,side,stop,atr,rows,events),allow_nan=False)
                state = 'done'
            except (TypeError,KeyError,ValueError,IndexError,ArithmeticError,zlib.error):
                state = 'invalid'
            computed += 1
        with db:
            db.execute('UPDATE slots SET state=?,result=? WHERE symbol=? AND t=?',(state,result,sym,t))
        if computed>=80:
            break
    return computed


def crypto(db):
    result = {}
    for k in ('history','A','B'):
        counts = Counter()
        rows = []
        for t,sym,side,rs,state,raw in db.execute("""SELECT t,symbol,side,rs,state,result
                FROM slots WHERE cohort=? ORDER BY t,symbol""",(k,)):
            counts[state] += 1
            if state=='done':
                rows.append((t,sym,side,rs,json.loads(raw)))
        result[k] = dict(counts=dict(counts), **summarize(rows)) if rows else dict(counts=dict(counts))
    return result


def horizons(records, bars, now):
    """Same hourly V32 calls and same entry for all three maturities."""
    counts = Counter()
    matched = []
    for t,seen,raw in records:
        a = json.loads(raw)
        if not a['active'] or not a['side']:
            continue
        if t+STEP+HOLD>now:
            counts['pending'] += 1
            continue
        if not (t<=seen<t+STEP and a['through']<=t and a['side'] in (-1,1)
                and isfinite(a['cost']) and a['cost']>=13):
            counts['invalid'] += 1
            continue
        try:
            rows = _validated([bars[t+i*STEP] for i in range(1,33)])
        except (KeyError,ValueError):
            counts['missing'] += 1
            continue
        moves = [a['side']*10000*(rows[h*4-1][4]/rows[0][1]-1) for h in (1,4,8)]
        if all(map(isfinite,moves)):
            matched.append((moves,a['cost']))
        else:
            counts['invalid'] += 1
    return matched,dict(counts)


def fx_stats(rows):
    out = {}
    for i,h in enumerate((1,4,8)):
        out[str(h)] = dict(n=len(rows),above=sum(abs(m[i])>c for m,c in rows),
            wins=sum(m[i]>c for m,c in rows),net=avg([m[i]-c for m,c in rows]),
            stress=avg([m[i]-2*c for m,c in rows]))
    return out


def forex(root, now, first):
    groups = defaultdict(list)
    with reader(root/'forecast32.db') as forecasts:
        for sym,t,seen,raw in forecasts.execute("""SELECT symbol,t,seen,payload FROM forecasts
                WHERE fx=1 AND t%3600000=0 AND t>=? AND t<=? ORDER BY t""",(now-30*DAY,now)):
            groups[sym].append((t,seen,raw))
    result = {}
    with reader(root/'fx23.db') as archive:
        for label in ('history','forward'):
            matched,counts = [],Counter()
            for sym,records in groups.items():
                sample = [r for r in records if (r[0]>=first if label=='forward' else r[0]+STEP+HOLD<=first)]
                if not sample:
                    continue
                bars = {r[0]:r for r in archive.execute("""SELECT t,o,h,l,c,v FROM bars
                    WHERE sym=? AND t>=? AND t<=?""",(sym,sample[0][0]+STEP,now-STEP))}
                rows,issues = horizons(sample,bars,now)
                counts.update(issues)
                matched.extend(rows)
            result[label] = dict(counts=dict(counts),hours=fx_stats(matched))
    return result


def update(root,now):
    with closing(sqlite3.connect(root/'edge34.db',timeout=.4)) as db:
        first = schema(db,now)
        with reader(root/'strategy_lab_v1.db') as src:
            register(db,src,first,now)
            batch = settle(db,src,now)
        state = dict(first=first,asof=now,crypto=crypto(db))
    state['status'] = review(state['crypto'],first,now)
    try:
        state['fx'] = forex(root,now,first)
    except Exception as exc:
        print('FX34_SKIP',type(exc).__name__,flush=True)
    tmp = root/'edge34.tmp'
    tmp.write_text(json.dumps(state,allow_nan=False))
    tmp.replace(root/'edge34.json')
    return state,batch


def start(root):
    def worker():
        time.sleep(20)
        due = 0
        while True:
            try:
                state,batch = update(Path(root),int(time.time()*1000))
                if time.monotonic()>=due or batch:
                    for k,v in state['crypto'].items():
                        print('EDGE34',k,json.dumps(v,separators=(',',':')),flush=True)
                    print('FX34',json.dumps(state.get('fx'),separators=(',',':')),flush=True)
                    due = time.monotonic()+1800
                time.sleep(15 if batch>=80 else 120)
            except Exception as exc:
                print('EDGE34_RETRY',type(exc).__name__,flush=True)
                time.sleep(90)
    threading.Thread(target=worker,daemon=True,name='edge34').start()
