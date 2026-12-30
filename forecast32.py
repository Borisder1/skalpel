"""Private, forward-only forecast journal. No exchange client, network or order API."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
import json
from math import isfinite
from pathlib import Path
from queue import Empty, Full, Queue
import re
import sqlite3
import threading
import time

import direction32 as model
from direction32 import DAY, HOUR, STEP
from replay194 import _validated

QUEUE = Queue(maxsize=40)
CRYPTO = ('BTCUSDT','ETHUSDT','SOLUSDT','XRPUSDT','ADAUSDT','LINKUSDT')
EXPIRE = 24 * HOUR


def offer(symbol, bucket, rows, fx=False, spread=None):
    """Callers pass only public, closed rows. Never block the scanner."""
    if (not fx and symbol not in CRYPTO) or not re.fullmatch('[A-Z0-9]{5,32}', symbol):
        return
    try:
        QUEUE.put_nowait((symbol, bucket, tuple(rows[-97:]), fx, spread))
    except Full:
        print('FORECAST32_BUSY', flush=True)


def context(symbol, fx, now, end, events):
    """Known calendar timing only. Missing coverage cannot mean quiet markets."""
    import fx_signals
    currencies = (symbol[:3], symbol[3:6]) if fx else ('USD',)
    moment = datetime.fromtimestamp(now/1000, timezone.utc)
    covered = True
    nearest = None
    try:
        for currency in currencies:
            data = [v for v in events if v['country']==currency]
            gate = fx_signals.event_gate(data, currency, moment)
            if gate=='CALENDAR_UNKNOWN':
                covered = False
            for event in data:
                at = datetime.fromisoformat(event['date'])
                if at.tzinfo is None:
                    return 'UNKNOWN', None
                if event['impact'] not in ('Holiday','High') and not any(
                        token in event['title'].upper() for token in ('NON-FARM','NONFARM','NFP','CPI','FOMC','ECB')):
                    continue
                stamp = int(at.timestamp()*1000)
                if (now-1800000 <= stamp <= end+1800000 or
                        (event['impact']=='Holiday' and
                         moment.astimezone(fx_signals.NY).date()==at.astimezone(fx_signals.NY).date())):
                    if nearest is None or abs(stamp-now)<abs(nearest-now):
                        nearest = stamp
    except (TypeError, KeyError, ValueError, OverflowError):
        return 'UNKNOWN', None
    if nearest is not None:
        return 'NEWS', nearest
    return ('CLEAR' if covered else 'UNKNOWN'), None


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS forecasts(
        symbol TEXT, fx INTEGER, t INTEGER, seen INTEGER NOT NULL,
        payload TEXT NOT NULL, state TEXT DEFAULT 'pending', move REAL,
        CHECK(t<=seen AND seen<t+900000),PRIMARY KEY(symbol,t))""")


def store(db, symbol, fx, bucket, now, forecast):
    if not bucket <= now < bucket+STEP or bucket%STEP or forecast['through']>bucket:
        return False
    return bool(db.execute("""INSERT OR IGNORE INTO forecasts(symbol,fx,t,seen,payload)
        VALUES(?,?,?,?,?)""",(symbol,int(fx),bucket,now,json.dumps(forecast,allow_nan=False))).rowcount)


def settle(db, symbol, rows, now):
    bars = {r[0]:r for r in _validated(rows) if r[0]+STEP <= now}
    end = now-5*STEP
    db.execute("""UPDATE forecasts SET state='missing' WHERE state='pending' AND t<=?""",
               (end-EXPIRE,))
    for (t,) in db.execute("""SELECT t FROM forecasts WHERE symbol=? AND t<=?
                             AND state='pending' ORDER BY t""", (symbol,end)).fetchall():
        if not all(t+i*STEP in bars for i in range(1,5)):
            continue
        move = 10000*(bars[t+4*STEP][4]/bars[t+STEP][1]-1)
        if not isfinite(move):
            raise ValueError('move')
        db.execute("""UPDATE forecasts SET state='done',move=?
                      WHERE symbol=? AND t=? AND state='pending'""", (move,symbol,t))


def report(db, now):
    groups = defaultdict(list)
    instruments = defaultdict(list)
    counts, latest = Counter(), {}
    # Use one UTC hourly cohort for scoring. Other quarter-hour offsets are previews.
    for symbol,fx,t,seen,raw,state,move in db.execute(
            """SELECT symbol,fx,t,seen,payload,state,move FROM forecasts
               WHERE t>=? AND (t%3600000=0 OR t>=?) ORDER BY t DESC""",
            (now-90*DAY,now-2*HOUR)):
        a = json.loads(raw)
        if t>=now-2*HOUR and symbol not in latest:
            latest[symbol] = dict(t=t, seen=seen, fx=bool(fx), **a)
        if t%HOUR:
            continue
        if not a['active']:
            counts['off']+=1
            continue
        counts[state]+=1
        if state!='done':
            continue
        item = model.sample(a,move,a['cost'],t,a['gate'])
        market = 'fx' if fx else 'crypto'
        instruments[symbol, bool(fx)].append(item)
        groups[market].append(item)
        groups[market+'/'+a['gate']].append(item)
    paired = {}
    try:
        from paired33 import breakdown
        paired = breakdown(instruments)
    except Exception as exc:
        print('PAIRED33_SKIP',type(exc).__name__,flush=True)
    return dict(asof=now, latest=latest, counts=dict(counts), paired33=paired,
                scores={k:model.summarize(v) for k,v in groups.items()})


def train(root, symbol, fx, day):
    file = root/('fx23.db' if fx else 'archive21.db')
    key = 'sym' if fx else 'symbol'
    with closing(sqlite3.connect(file.resolve().as_uri()+'?mode=ro', uri=True, timeout=.25)) as db:
        data = db.execute(f"""SELECT t,o,h,l,c,v FROM bars WHERE {key}=? AND t<?
            ORDER BY t DESC LIMIT 10000""",(symbol, day)).fetchall()
    # A missing candle shortens training. It is never interpolated.
    for i,row in enumerate(data):
        if row[0] != day-(i+1)*STEP:
            data = data[:i]
            break
    return model.fit(data[::-1],fx,day)


def publish(root, data):
    tmp = root/'forecast32.tmp'
    tmp.write_text(json.dumps(data, allow_nan=False), encoding='utf8')
    tmp.replace(root/'forecast32.json')
    # Keep one small log line for the primary cohorts. Detailed slices stay private.
    primary = {k:v for k,v in data['scores'].items() if '/' not in k}
    print('SCORES32', json.dumps(dict(counts=data['counts'],groups=primary),
                                separators=(',', ':'), allow_nan=False), flush=True)


def publish33(state):
    x = state.get('xrp33',{})
    pairs = state.get('paired33',{})
    print('PAIRED33', json.dumps(dict(
        pairs={s:[r['n'],r['full']['calls'],r['changed'],r['full']['net'],
                  r['plain']['net'],r['prior']['net'],r['fib_gain']] for s,r in pairs.items()},
        start=x.get('start'), calls=x.get('predictions'), quotes=x.get('snapshots'),
        scored=[w['paired']['n'] for w in x.get('windows',[])]),
        separators=(',',':'), allow_nan=False),flush=True)


def clock():
    return int(time.time()*1000)


def handle(db, root, packet, models, retry):
    import fx_signals
    sym, bucket, rows, fx, spread = packet
    now = clock()
    if not bucket <= now < bucket+STEP or not rows or rows[-1][0]!=bucket-STEP:
        return False
    if db.execute('SELECT 1 FROM forecasts WHERE symbol=? AND t=?',(sym,bucket)).fetchone():
        return False
    day = bucket//DAY*DAY
    with db:
        settle(db, sym, rows, now)
    if models.get(sym,{}).get('cutoff') != day:
        if now < retry.get(sym,0):
            return False
        retry[sym] = now+120000
        fitted = train(root, sym, fx, day)
        if fitted['n'] < model.WARM:
            print('TRAIN32_SHORT',sym,fitted['n'],flush=True)
            return False
        models[sym] = fitted
        print('HISTORY32', sym, json.dumps(dict(n_train=fitted['n'],cutoff=day,
              **fitted['test']),separators=(',',':'), allow_nan=False), flush=True)
    pred = model.forecast(models[sym],rows,bucket,fx,spread)
    if not pred:
        return False
    # The snapshot is copied from memory only. Do not fetch or change the calendar.
    events = fx_signals.cached_events()
    now = clock()
    pred['gate'],pred['event'] = context(sym,fx,now,bucket+5*STEP,events)
    with db:
        seen = clock()
        if not store(db,sym,fx,bucket,seen,pred):
            return False
    print('PREDICT32',sym,json.dumps(dict(t=bucket,seen=seen,p=round(pred['p'],5),
          side=pred['side'],gate=pred['gate'],active=pred['active']),separators=(',',':')),flush=True)
    return True


def worker(root):
    models, retry, due = {}, {}, 0
    with closing(sqlite3.connect(root/'forecast32.db',timeout=.4)) as db:
        with db:
            schema(db)
        trial = None
        try:
            import xrp33
            with db:
                xrp33.schema(db)
            trial = xrp33
        except Exception as exc:
            print('TRIAL33_DISABLED',type(exc).__name__,flush=True)
        while True:
            try:
                try:
                    packet = QUEUE.get(timeout=5)
                except Empty:
                    packet = None
                if packet is not None:
                    try:
                        handle(db, root, packet, models, retry)
                    except Exception as exc:
                        print('FORECAST32_SKIP',packet[0],type(exc).__name__,flush=True)
                    if trial and packet[0] == trial.SYMBOL:
                        try:
                            trial.observe(db,packet,models.get(trial.SYMBOL))
                        except Exception as exc:
                            print('TRIAL33_SKIP',type(exc).__name__,flush=True)
                now = clock()
                if trial and (not due or not trial.QUOTES.empty()):
                    try:
                        trial.drain(db, now)
                    except Exception as exc:
                        print('QUOTE33_SKIP',type(exc).__name__,flush=True)
                if now >= due:
                    due = now+60000
                    with db:
                        db.execute('DELETE FROM forecasts WHERE t<?',(now-90*DAY,))
                        db.execute("UPDATE forecasts SET state='missing' WHERE state='pending' AND t<=?",
                                   (now-EXPIRE-5*STEP,))
                    state = report(db,now)
                    try:
                        import close33
                        state['close33'] = close33.snapshot()
                        if trial:
                            state['xrp33'] = trial.report(db, now)
                    except Exception as exc:
                        print('REPORT33_SKIP',type(exc).__name__,flush=True)
                    state['history'] = {s:dict(m['test'], through=m['through'], trained=m['n'])
                                        for s,m in models.items()}
                    publish(root,state)
                    publish33(state)
            except Exception as exc:
                print('REPORT32_SKIP',type(exc).__name__,flush=True)
                time.sleep(10)


def start(root):
    def supervise():
        while True:
            try:
                worker(Path(root))
            except Exception as exc:
                print('FORECAST32_RETRY',type(exc).__name__,flush=True)
                time.sleep(60)
    threading.Thread(target=supervise, daemon=True, name='forecast32').start()
