"""Bybit V5 FX perpetual research. No account keys or order methods."""
from contextlib import closing
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3
import time
from zoneinfo import ZoneInfo

from minute_lab import public, work, schema, compare
from strategy_diagnostics import M15, quality

FX = ('EURUSDUSDT','GBPUSDUSDT','USDJPYUSDT')


def is_fx(symbol, info):
    return str(info.get('symbolType','')).lower()=='forex' or symbol.split('/')[0]+'USDT' in FX or symbol in FX


def session(now):
    utc=datetime.fromtimestamp(now/1000,timezone.utc)
    def active(zone,hour):
        local=utc.astimezone(ZoneInfo(zone))
        return local.weekday()<5 and hour<=local.hour<hour+8
    return active('Europe/London',8) or active('America/New_York',8)


def snap(n,step,up=False):
    s=Decimal(str(step))
    return float((Decimal(str(n))/s).to_integral_value(rounding=ROUND_UP if up else ROUND_DOWN)*s)


def validate(info,symbol):
    if (symbol not in FX or info['symbol']!=symbol or info['symbolType']!='forex'
            or info['status']!='Trading' or info['contractType']!='LinearPerpetual'
            or info['settleCoin']!='USDT' or info['quoteCoin']!='USDT'):
        raise ValueError('unexpected instrument')


def plan(info,rows,ticker,now,risk=10.,cap=3000.):
    sym=info['symbol']
    validate(info,sym)
    if quality(rows,M15,now):
        raise ValueError('bad M15')
    bid,ask,index=map(float,(ticker['bid1Price'],ticker['ask1Price'],ticker['indexPrice']))
    if ticker['symbol']!=sym or not 0<bid<=ask or not 0<index or not math.isfinite(index+ask):
        raise ValueError('quote')
    closed=rows[:-1]
    prior,bar=closed[-21:-1],closed[-1]
    atr=sum(max(b[2],a[4])-min(b[3],a[4]) for a,b in zip(closed[-15:],closed[-14:]))/14
    pip=.01 if sym=='USDJPYUSDT' else .0001
    tick=float(info['priceFilter']['tickSize'])
    if not session(now):
        return 'OFF_SESSION',None
    if not atr>0 or ask-bid>min(2*pip,.2*atr):
        return 'SPREAD',None
    if abs((ask+bid)*.5/index-1)>.001:
        return 'BASIS',None
    upper=max(x[2] for x in prior)
    lower=min(x[3] for x in prior)
    if bar[3]<lower<bar[4] and bar[4]>bar[1]:
        sign,entry=1,ask
    elif bar[2]>upper>bar[4] and bar[4]<bar[1]:
        sign,entry=-1,bid
    else:
        return 'NO_SWEEP',None
    if abs(entry-bar[4])>.5*atr:
        return 'LATE',None
    extreme=bar[3] if sign==1 else bar[2]
    stop=snap(extreme-sign*.25*atr,tick,sign<0)
    unit=sign*(entry-stop)
    if unit<4*tick or unit>3*atr:
        return 'STOP',None
    lot=info['lotSizeFilter']
    qty=snap(min(risk/(unit+.0015*entry),cap/entry,float(lot['maxMktOrderQty'])),lot['qtyStep'])
    if qty<float(lot['minOrderQty']) or qty*entry<float(lot['minNotionalValue']):
        return 'MIN_SIZE',None
    return 'PAPER',dict(side='LONG' if sign==1 else 'SHORT',entry=entry,stop=stop,
                      qty=qty,pips=round(unit/pip,2),spread_pips=round((ask-bid)/pip,3),
                      atr=atr,tp1=3.,tp2=4.8,pattern='FX_SWEEP',regime='LONDON_OR_NY',
                      funding_hint=ticker.get('fundingRate'))


def scan(db,sym,now):
    info=public('instruments-info',dict(category='linear',symbol=sym))[0]
    validate(info,sym)
    data=public('kline',dict(category='linear',symbol=sym,interval='15',limit=100))
    rows=sorted([[int(r[0]),*map(float,r[1:6])] for r in data])
    quote=public('tickers',dict(category='linear',symbol=sym))[0]
    finished=int(time.time()*1000)
    if finished//M15!=now//M15:
        raise ValueError('rollover')
    reason,ctx=plan(info,rows,quote,finished)
    with db:
        if ctx:
            db.execute("""INSERT OR IGNORE INTO samples(symbol,birth,side,gate,start,stop,context)
              VALUES(?,?,?,?,?,?,?)""",(sym[:-4]+'/USDT:USDT',str(rows[-2][0]),ctx['side'],
                          'FX_SWEEP',rows[-1][0]+M15,ctx['stop'],json.dumps(ctx,allow_nan=False)))
        db.execute('INSERT OR REPLACE INTO scans VALUES(?,?,?)',(sym,rows[-1][0],reason))
    print('FX_SCAN',sym,reason,json.dumps(ctx))


def cycle(db,now):
    schema(db)
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS samples(symbol TEXT,birth TEXT,side TEXT,
            gate TEXT,start INTEGER,stop REAL,context TEXT,PRIMARY KEY(symbol,birth,side))""")
        db.execute('CREATE TABLE IF NOT EXISTS scans(symbol TEXT,bucket INTEGER,reason TEXT,PRIMARY KEY(symbol,bucket))')
        for table,col,days in [('minute_cache','start',7),('trials19','start',90),
                               ('samples','start',90),('scans','bucket',90)]:
            db.execute(f'DELETE FROM {table} WHERE {col}<?',(now-days*86400000,))
    bucket=now//M15*M15
    for sym in FX:
        if db.execute('SELECT 1 FROM scans WHERE symbol=? AND bucket=?',(sym,bucket)).fetchone():
            continue
        try:
            scan(db,sym,now)
        except Exception as exc:
            print('FX_SKIP',sym,type(exc).__name__)
    with db:
        db.execute('INSERT OR REPLACE INTO health19 VALUES(?,?,?,?,?)',
                   (bucket,len(FX),db.execute('SELECT count(*) FROM scans WHERE bucket=?',(bucket,)).fetchone()[0],0,0))
        db.execute('DELETE FROM health19 WHERE bucket<?',(now-90*86400000,))
    work(db,now)


def run(directory):
    while True:
        try:
            with closing(sqlite3.connect(Path(directory)/'fx_paper.db',timeout=.25)) as db:
                cycle(db,int(time.time()*1000))
        except Exception as exc:
            print('FX_RETRY',type(exc).__name__)
        time.sleep(120)


if __name__=='__main__':
    import sys
    file=Path(sys.argv[1] if len(sys.argv)>1 else '/data/fx_paper.db')
    with closing(sqlite3.connect(file.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        print(dict(db.execute("SELECT reason,count(*) FROM scans GROUP BY reason")))
        print(json.dumps(compare(db),indent=2))
