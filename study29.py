"""Research only. Predict a completed M5 breakout from strictly prior M15 features."""
from collections import defaultdict
from contextlib import closing
from math import exp, isfinite
from statistics import fmean
import json
import sqlite3
import time

STEP=900000
DAY=86400000
HORIZON=32*STEP
REGIMES=('RANGE','UP','DOWN','SHOCK')


def mean(xs):
    return round(fmean(xs),6) if xs else None


def features(f,side,start):
    if (f.get('asof')!=start-STEP or f.get('regime') not in REGIMES
            or side not in ('LONG','SHORT')):
        return None
    try:
        rv,score,eff=map(float,(f['rv'],f['score'],f['efficiency']))
        flags=[f[k] for k in ('breakout','wick_reject','failed_break','confirmed')]
        if (not all(type(v) is bool for v in flags) or not isfinite(rv) or rv<0
                or not 0<=score<=100 or not 0<=eff<=1):
            return None
        regime=f['regime']
        aligned=regime==('UP' if side=='LONG' else 'DOWN')
        return (1.,score/50-1,min(rv,3)/1.5-1,eff,side=='LONG',aligned,
                regime=='RANGE',regime=='SHOCK',*flags)
    except (KeyError,ValueError,TypeError):
        return None


def observation(ctx,start,side,symbol,stop,rows,arms):
    from replay28 import entries
    f=ctx.get('entry21') or {}
    x=features(f,side,start)
    if x is None:
        return None
    fired=any(mode=='confirm' for mode,_ in entries(rows,1 if side=='LONG' else -1,stop,ctx['atr']))
    return dict(start=start,symbol=symbol,side=side,x=x,regime=f['regime'],y=int(fired),
                base=arms['market'],delay=arms.get('confirm'),retest=arms.get('retest'))


def probability(w,x):
    return 1/(1+exp(-max(-24,min(24,sum(a*b for a,b in zip(w,x))))))


def fit(train):
    # Fixed hyperparameters. No search on the future block.
    if len(train)<60 or min(sum(r['y']==k for r in train) for k in (0,1))<10:
        return None
    w=[0.]*len(train[0]['x'])
    for _ in range(10):
        for r in train:
            e=r['y']-probability(w,r['x'])
            w=[.999*a+.018*e*b for a,b in zip(w,r['x'])]
    return w, fmean(r['y'] for r in train)


def spaced(records):
    # Reserve eight hours even if the historical trade exited early.
    unique=[]
    free={}
    for r in sorted(records,key=lambda r:(r['start'],r['symbol'],r['side'])):
        if r['start']>=free.get(r['symbol'],0):
            unique.append(r)
            free[r['symbol']]=r['start']+HORIZON
    return unique


def predictions(rows):
    stamps=sorted({r['start'] for r in rows})
    for j in (2,3,4):
        if not stamps:
            break
        first=stamps[len(stamps)*j//5]
        end=stamps[len(stamps)*(j+1)//5] if j<4 else stamps[-1]+1
        train=[r for r in rows if r['start']+HORIZON<first]
        model=fit(train)
        if model:
            weights,prior=model
            for r in rows:
                if first<=r['start']<end:
                    yield r,probability(weights,r['x']),prior,j-1


def evaluate(items):
    items=list(items)
    brier=[]
    selected=[]
    deltas=[]
    reference=[]
    changes=[]
    regimes=defaultdict(list)
    for r,p,prior,_ in items:
        brier.append((r['y']-prior)**2-(r['y']-p)**2)
        b=r['base']
        if b['amb']:
            continue
        keep=p>=.60
        if keep:
            selected.append(b['r'])
        reference.append(b['r'])
        deltas.append(0 if keep else -b['r'])
        # Frozen shadow policy. Trend follows direction, ranges require a retest.
        name=r['regime']
        if name=='RANGE':
            chosen=r['retest']
        elif name==('UP' if r['side']=='LONG' else 'DOWN'):
            chosen=b if keep else r['delay']
        else:
            chosen=None
        if chosen and chosen['amb']:
            continue
        diff=(chosen['r'] if chosen else 0.)-b['r']
        regimes[name].append(diff)
        changes.append(diff)
    return dict(n=len(items),brier_gain=mean(brier),eligible=len(reference),base=mean(reference),
                taken=len(selected),mean=mean(selected),delta=mean(deltas),
                policy_n=len(changes),policy_delta=mean(changes),
                regimes={k:[len(v),mean(v)] for k,v in regimes.items()})


def predict_pending(root,rows,now):
    """Persist forecasts before their reference opens. Never reconstruct a missed prediction."""
    trained=fit([r for r in rows if r['start']+HORIZON<now])
    if not trained:
        return 0
    file=(root/'strategy_lab_v1.db').resolve().as_uri()+'?mode=ro'
    with closing(sqlite3.connect(file,uri=True,timeout=.2)) as source:
        pending=source.execute('SELECT symbol,start,side,context FROM samples WHERE start>? AND start<=? ORDER BY start,symbol,birth LIMIT 200',
                               (now,now+STEP)).fetchall()
    weights,prior=trained
    with closing(sqlite3.connect(root/'study29.db',timeout=.25)) as db,db:
        db.execute("""CREATE TABLE IF NOT EXISTS forecasts(
          symbol,start,side,created,p,prior,PRIMARY KEY(symbol,start,side))""")
        db.execute('DELETE FROM forecasts WHERE start<?',(now-120*DAY,))
        for sym,start,side,raw in pending:
            try:
                x=features(json.loads(raw).get('entry21') or {},side,start)
            except (ValueError,AttributeError,TypeError):
                continue
            stamp=int(time.time()*1000)
            if x and start-STEP<=now<=stamp<start:
                db.execute('INSERT OR IGNORE INTO forecasts VALUES(?,?,?,?,?,?)',
                           (sym,start,side,stamp,probability(weights,x),prior))
        return db.execute('SELECT COUNT(*) FROM forecasts').fetchone()[0]


def run(root,records,now):
    observations=[v['observation'] for v in records if v and v.get('observation')]
    rows=spaced(observations)
    items=list(predictions(rows))
    count=predict_pending(root,rows,now)
    matched=[]
    if count:
        with closing(sqlite3.connect(root/'study29.db',timeout=.25)) as db,db:
            db.execute('CREATE TABLE IF NOT EXISTS resolved(symbol,start,side,p,prior,record,PRIMARY KEY(symbol,start,side))')
            db.execute('DELETE FROM resolved WHERE start<?',(now-120*DAY,))
            for r in observations:
                key=r['symbol'],r['start'],r['side']
                pred=db.execute('SELECT p,prior FROM forecasts WHERE symbol=? AND start=? AND side=? AND created<start',key).fetchone()
                if pred:
                    db.execute('INSERT OR IGNORE INTO resolved VALUES(?,?,?,?,?,?)',
                               (*key,*pred,json.dumps(r,allow_nan=False)))
            matched=[(json.loads(raw),p,prior,0) for raw,p,prior in db.execute(
                     'SELECT record,p,prior FROM resolved ORDER BY start,symbol,side')]
    # Rolling cache boundaries may change spacing. Recheck across stored outcomes.
    by_id={id(t[0]):t for t in matched}
    return dict(spaced=len(rows),history=evaluate(items),folds=[evaluate(x for x in items if x[3]==j)['brier_gain'] for j in (1,2,3)],
                saved=count,forward=evaluate(by_id[id(r)] for r in spaced(t[0] for t in matched)))


def risk(trades):
    """Replay a fixed half-size rule, applying only results known strictly before each open."""
    if not trades or any(not t.get('opened_ms') or not t.get('closed') or t['closed']<t['opened_ms']
                         or not isfinite(t['pnl']) for t in trades):
        return dict(status='INCOMPLETE',n=len(trades))
    if len(trades)>=100:
        return dict(status='TRUNCATED',n=len(trades))
    events=defaultdict(list)
    for i,t in enumerate(trades):
        events[t['opened_ms']].append((0,i))
        events[t['closed']].append((1,i))
    factors={}
    bad=0
    net=[0.,0.]
    peak=[0.,0.]
    dd=[0.,0.]
    for stamp in sorted(events):
        closed=[]
        for kind,i in sorted(events[stamp]):
            if kind:
                closed.append(i)
            else:
                factors[i]=.5 if bad>=2 else 1.
        if not closed:
            continue
        pnl=sum(trades[i]['pnl'] for i in closed)
        adjusted=sum(trades[i]['pnl']*factors[i] for i in closed)
        bad=bad+1 if pnl<0 else 0
        for j,value in enumerate((pnl,adjusted)):
            net[j]+=value
            peak[j]=max(peak[j],net[j])
            dd[j]=max(dd[j],peak[j]-net[j])
    return dict(status='SHADOW',n=len(trades),reduced=sum(v==.5 for v in factors.values()),
                net=[round(v,5) for v in net],dd=[round(v,5) for v in dd])


def collect(root,state,now):
    """Last aggregate reading per quarter hour. Never persist raw account payloads here."""
    keys=('PNL27','EXITS27','DRIFT28','RISK29','QUALITY194','PACER22','SHORT22','FORWARD29','FX22','GUARD30','FX30','DEMO31','RISK31','BOX31','PACE31')
    selected={k:state[k] for k in keys if k in state}
    bucket=now//STEP*STEP
    with closing(sqlite3.connect(root/'study29.db',timeout=.25)) as db,db:
        db.execute('CREATE TABLE IF NOT EXISTS metrics(bucket INTEGER PRIMARY KEY,stamp INTEGER,summary TEXT)')
        db.execute('DELETE FROM metrics WHERE bucket<?',(bucket-90*DAY,))
        db.execute('INSERT OR REPLACE INTO metrics VALUES(?,?,?)',
                   (bucket,now,json.dumps(selected,separators=(',',':'),allow_nan=False)))
        return db.execute('SELECT COUNT(*) FROM metrics').fetchone()[0]
