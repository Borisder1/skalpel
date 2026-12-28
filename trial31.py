"""One pre-registered crypto opportunity across the entire market per eight hours."""
from collections import Counter
from contextlib import closing
import json
from math import isfinite
import sqlite3
import time

from study29 import DAY, HORIZON, STEP, mean

GOAL = 100
GRACE = DAY


def pending(root, now):
    source = root/'strategy_lab_v1.db'
    with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro', uri=True, timeout=.25)) as db:
        return db.execute("""SELECT symbol,birth,side,start FROM samples WHERE start>? AND start<=?
            AND side IN ('LONG','SHORT') ORDER BY start,symbol,birth,side""",(now,now+STEP)).fetchall()


def register(db, candidates, now, first):
    # The first poll with a candidate wins. Stable ordering within that poll.
    last = db.execute('SELECT max(start) FROM slots').fetchone()[0]
    for symbol,birth,side,start in sorted(candidates,key=lambda x:(x[3],x[0],x[1],x[2])):
        if (start%STEP or start<first or not start-STEP<=now<start
                or (last is not None and start<last+HORIZON)):
            continue
        stamp = int(time.time()*1000)
        if now<=stamp<start:
            db.execute("INSERT INTO slots VALUES(?,?,?,?,?,'pending',NULL)",
                       (start,symbol,birth,side,stamp))
            break


def observe(sample):
    if sample['base']['amb'] or sample['adaptive']['amb']:
        return 'ambiguous', None
    fixed = sample['base']
    arm = sample['adaptive']
    if not all(isfinite(a[k]) for a in (fixed,arm) for k in ('r','double')):
        return 'invalid', None
    if type(arm['keep']) is not bool:
        return 'invalid', None
    return 'done', dict(base=fixed['r'],r=arm['r'] if arm['keep'] else 0.,
                        stress=arm['double'] if arm['keep'] else 0.,keep=arm['keep'])


def settle(db, cache, now):
    rows = db.execute("""SELECT start,symbol,birth,side FROM slots WHERE state='pending'
                          AND seen<start AND start<=? ORDER BY start""",(now-HORIZON,)).fetchall()
    for start,symbol,birth,side in rows:
        rec = (cache.get((symbol,birth,side,start)) or {}).get('stop30')
        data = None
        if now >= start+HORIZON+GRACE:
            state = 'missing'
        elif not rec:
            continue
        elif (rec['symbol'],rec['side'],rec['start']) != (symbol,side,start):
            state = 'invalid'
        else:
            state, data = observe(rec)
        db.execute("UPDATE slots SET state=?,result=? WHERE start=? AND state='pending'",
                   (state,json.dumps(data,allow_nan=False) if data else None,start))


def report(db, first):
    rows = db.execute('SELECT start,state,result FROM slots ORDER BY start').fetchall()
    states = Counter(s for _,s,_ in rows)
    # A slow outcome cannot be replaced by a later, more convenient result.
    fixed = []
    for t,state,raw in rows:
        if state=='pending' or len(fixed)==GOAL:
            break
        if state=='done':
            fixed.append((t,json.loads(raw)))
    items = [r for t,r in fixed]
    delta = mean([r['r']-r['base'] for r in items])
    stress = mean([r['stress'] for r in items])
    status = 'COLLECT'
    if len(items)==GOAL:
        status = 'REVIEW' if delta>0 and stress>0 else 'REJECT'
    return dict(first=first,goal=GOAL,n=len(items),status=status,slots=len(rows),
                states=dict(states),admitted=sum(r['keep'] for r in items),
                days=len({t//DAY for t,r in fixed}),base=mean([r['base'] for r in items]),
                per=mean([r['r'] for r in items]),stress=stress,delta=delta)


def update(root, cache, now):
    with closing(sqlite3.connect(root/'trial31.db',timeout=.25)) as db,db:
        db.execute('CREATE TABLE IF NOT EXISTS launch(id INTEGER PRIMARY KEY,first INTEGER)')
        db.execute('INSERT OR IGNORE INTO launch VALUES(1,?)',((now//STEP+1)*STEP,))
        first = db.execute('SELECT first FROM launch WHERE id=1').fetchone()[0]
        if first<=0 or first%STEP or first>now+STEP:
            raise ValueError('cutoff')
        db.execute("""CREATE TABLE IF NOT EXISTS slots(
           start INTEGER PRIMARY KEY,symbol TEXT,birth TEXT,side TEXT,seen INTEGER,
           state TEXT,result TEXT,CHECK(seen<start))""")
        settle(db, cache, now)
        if report(db,first)['n']<GOAL:
            register(db,pending(root,now),now,first)
        return report(db,first)
