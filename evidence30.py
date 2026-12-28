"""Public flow overlay, synchronized FX comparisons and archived research outcomes."""
from collections import defaultdict
from contextlib import closing
from math import exp, isfinite
from statistics import median
import json
import sqlite3
import time

from entry21 import session
from study29 import DAY, STEP, mean, spaced
from tape29 import CRYPTO, cvd_hour, oi_hour


def source(root,name):
    return sqlite3.connect((root/name).resolve().as_uri()+'?mode=ro',uri=True,timeout=.25)


def overlay(symbol,side,p,blocks,now):
    """Fixed log-odds adjustment. No fitting and no proxy for a missing asset feed."""
    market=symbol.split('/')[0]+'USDT'
    asset=market if market in CRYPTO else 'BTCUSDT'
    vol=cvd_hour(blocks,asset,now)
    change=oi_hour(blocks,asset,now)
    if vol is None or change is None or not isfinite(vol+change) or not 0<p<1:
        return None
    aligned={'LONG':1,'SHORT':-1}[side]*vol
    # Rising open interest strengthens either sign of taker imbalance.
    step=(.30 if change>0 else .10)*((aligned>0)-(aligned<0))
    adjusted=1/(1+(1-p)/p*exp(-step))
    return dict(p=adjusted,source=asset,scope='asset' if market==asset else 'btc_proxy',
                cvd=vol,oi=change)


def score(rows):
    out={}
    for key in ('asset','btc_proxy'):
        items=[r for r in spaced(rows) if r['scope']==key]
        changes=[(r['y']-r['base'])**2-(r['y']-r['p'])**2 for r in items]
        valid=[r for r in items if r['result'] is not None]
        out[key]=dict(n=len(items),brier_gain=mean(changes),eligible=len(valid),
            changed=sum((r['base']>=.60)!=(r['p']>=.60) for r in valid),
            delta=mean([r['result']*((r['p']>=.60)-(r['base']>=.60)) for r in valid]))
    return out


def flow(root,now):
    # The V29 model is always fitted first. A prediction must be created before entry.
    if not (root/'study29.db').is_file() or not (root/'flow29.db').is_file():
        return dict(status='WAIT')
    with closing(source(root,'study29.db')) as db:
        tables={x[0] for x in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'forecasts' not in tables:
            return dict(status='WAIT')
        pending=db.execute('SELECT symbol,start,side,created,p FROM forecasts WHERE start>? AND start<=? AND created<=?',
                           (now,now+STEP,now)).fetchall()
        resolved={}
        if 'resolved' in tables:
            resolved={(s,t,d):json.loads(raw) for s,t,d,raw in db.execute(
                'SELECT symbol,start,side,record FROM resolved WHERE start>=?',(now-120*DAY,))}
    with closing(source(root,'flow29.db')) as db:
        blocks=[(b,ok,json.loads(raw)) for b,ok,raw in db.execute(
            'SELECT bucket,continuous,payload FROM snapshots WHERE sampled BETWEEN ? AND ? ORDER BY bucket',
            (now-75*60000,now))]
    with closing(sqlite3.connect(root/'research30.db',timeout=.25)) as db,db:
        db.execute("""CREATE TABLE IF NOT EXISTS overlay(
          symbol,start,side,created,base,info,PRIMARY KEY(symbol,start,side))""")
        db.execute('DELETE FROM overlay WHERE start<?',(now-120*DAY,))
        for sym,start,side,created,p in pending:
            info=overlay(sym,side,p,blocks,now)
            stamp=int(time.time()*1000)
            if info and start-STEP<=created<=now<=stamp<start:
                db.execute('INSERT OR IGNORE INTO overlay VALUES(?,?,?,?,?,?)',
                           (sym,start,side,stamp,p,json.dumps(info,allow_nan=False)))
        rows=db.execute('SELECT symbol,start,side,base,info FROM overlay WHERE created<start').fetchall()
    matched=[]
    for s,t,d,p,raw in rows:
        rec=resolved.get((s,t,d))
        if rec:
            a=rec['base']
            matched.append(dict(json.loads(raw),symbol=s,start=t,side=d,base=p,y=rec['y'],
                                result=None if a['amb'] else a['r']))
    live={}
    for sym in CRYPTO:
        item=overlay(sym[:-4]+'/USDT:USDT','LONG',.5,blocks,now)
        if item:
            live[sym]=[item['cvd'],item['oi']]
    return dict(status='READY' if live else 'WARMUP',saved=len(rows),matched=len(matched),
                models=score(matched),inputs=live)


def paired(row):
    values=row['bybit'],row['other'],row['basis']
    return all(isfinite(x) for x in values) and min(values[:2])>=0


def summarize(quotes):
    result={}
    for key,rows in sorted(quotes.items()):
        valid=[r for r in rows if r and paired(r)]
        item=dict(total=len(rows),n=len(valid))
        if valid:
            item.update(bybit=round(median(r['bybit'] for r in valid),4),
                        other=round(median(r['other'] for r in valid),4),
                        cheaper=sum(r['other']<r['bybit'] for r in valid),
                        basis=round(median(abs(r['basis']) for r in valid),4))
        result[key]=item
    return result


def compare_fx(root,now):
    from datetime import datetime
    import fx27
    quotes=defaultdict(list)
    cutoff=now-7*DAY
    with closing(sqlite3.connect(root/'research30.db',timeout=.25)) as db,db:
        db.execute("""CREATE TABLE IF NOT EXISTS refs(
            symbol,bucket,stamp,report,PRIMARY KEY(symbol,bucket))""")
        db.execute('DELETE FROM refs WHERE stamp<?',(cutoff,))
        for sym,r in fx27.latest().items():
            stamp=int(datetime.fromisoformat(r['utc']).timestamp()*1000)
            if cutoff<=stamp<=now:
                db.execute('INSERT OR IGNORE INTO refs VALUES(?,?,?,?)',
                           (sym,stamp//STEP*STEP,stamp,json.dumps(r,allow_nan=False)))
        reference=db.execute('SELECT symbol,stamp,report FROM refs').fetchall()
    for sym,stamp,raw in reference:
        row=json.loads(raw)
        key='biquote/'+sym+('/OFF' if session(stamp)=='OFF' else '/ACTIVE')
        quotes[key].append(dict(bybit=row['bybit_pips'],other=row['pips'],basis=row['delta_bps'])
                           if row.get('status')=='PAIRED' else None)
    if (root/'fx_paper.db').is_file():
        with closing(source(root,'fx_paper.db')) as db:
            for sym,stamp,raw in db.execute('SELECT symbol,bucket,data FROM details191 WHERE bucket BETWEEN ? AND ?',
                                             (cutoff,now)):
                try:
                    d=json.loads(raw)
                    k=d.get('kraken')
                    if not k:
                        continue
                    key='Kraken/'+sym[:-4]+('/OFF' if session(stamp)=='OFF' else '/ACTIVE')
                    ok=k.get('status')=='OK' and 0<=k['age_s']<=15
                    quotes[key].append(dict(bybit=d['spread_pips'],other=k['spread_pips'],
                                            basis=k['bybit_delta_bps']) if ok else None)
                except (KeyError,AttributeError,TypeError,ValueError):
                    continue
    return summarize(quotes)


def archive(root,observations,now):
    """Persist only de-identified price-risk results by instrument, not minute arrays."""
    with closing(sqlite3.connect(root/'research30.db',timeout=.25)) as db,db:
        db.execute('CREATE TABLE IF NOT EXISTS launch(id INTEGER PRIMARY KEY,stamp)')
        db.execute('INSERT OR IGNORE INTO launch VALUES(1,?)',((now//STEP+1)*STEP,))
        first=db.execute('SELECT stamp FROM launch WHERE id=1').fetchone()[0]
        if first<=0 or first%STEP or first>now+STEP:
            raise ValueError('cutoff')
        db.execute("""CREATE TABLE IF NOT EXISTS experiments(
            symbol,start,side,data,PRIMARY KEY(symbol,start,side))""")
        db.execute('DELETE FROM experiments WHERE start<?',(now-90*DAY,))
        db.executemany('INSERT OR IGNORE INTO experiments VALUES(?,?,?,?)',
            ((r['symbol'],r['start'],r['side'],json.dumps(r,allow_nan=False)) for r in observations
             if r['start']>=first and r['start']+32*STEP<=now))
        complete=[json.loads(s) for s, in db.execute('SELECT data FROM experiments ORDER BY start')]
    return first,complete
