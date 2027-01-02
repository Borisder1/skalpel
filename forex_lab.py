"""Bybit V5 FX perpetual research. No account keys or order methods."""
from contextlib import closing
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from datetime import datetime, timezone
import json
import market_sources
import calendar26
import free26
import fx27
import fx_signals
import os
import math
from pathlib import Path
import sqlite3
import time
from zoneinfo import ZoneInfo

from fx_signals import research_patterns, patterns, basket, calendar_gate, restore_calendar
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


def plan(info,rows,ticker,now,risk=10.,cap=3000., *, pattern="FX_SWEEP", diagnostics=None):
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
    if diagnostics is not None:
        diagnostics.update(spread_pips=round((ask-bid)/pip,4),
            limit_pips=round(min(2,.2*atr/pip),4),basis_bps=round(((ask+bid)*.5/index-1)*10000,3))
    if not session(now):
        return 'OFF_SESSION',None
    if not atr>0 or ask-bid>min(2*pip,.2*atr):
        return 'SPREAD',None
    if abs((ask+bid)*.5/index-1)>.001:
        return 'BASIS',None
    sign=(research_patterns(closed) if pattern.startswith(('FX20_','FX21_')) else patterns(closed)).get(pattern)
    if not sign:
        return 'NO_SWEEP',None
    entry=ask if sign==1 else bid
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
                      atr=atr,tp1=3.,tp2=4.8,pattern=pattern,regime='LONDON_OR_NY',
                      funding_hint=ticker.get('fundingRate'))


def scan(db,sym,now,info,rows,frames,submit,calendar_file):
    quote=public('tickers',dict(category='linear',symbol=sym))[0]
    finished=int(time.time()*1000)
    if finished//M15!=now//M15:
        raise ValueError('rollover')
    candidates=patterns(rows[:-1])
    diagnostics={}
    samples=[]
    for name in candidates or ['FX_SWEEP']:
        reason,ctx=plan(info,rows,quote,finished,pattern=name,diagnostics=diagnostics)
        if ctx:
            samples.append(ctx)
    metrics=basket(frames,FX).get(sym,{})
    news=calendar_gate(sym,calendar_file) if submit and session(finished) else 'OFF'
    diagnostics.update(metrics,news=news,patterns=list(candidates))
    bucket=rows[-1][0]
    with db:
        for ctx in samples:
            name=ctx['pattern']
            birth=str(rows[-2][0])+('' if name=='FX_SWEEP' else ':'+name)
            ctx.update(metrics,news=news)
            db.execute("""INSERT OR IGNORE INTO samples(symbol,birth,side,gate,start,stop,context)
              VALUES(?,?,?,?,?,?,?)""",(sym[:-4]+'/USDT:USDT',birth,ctx['side'],
                          name,bucket+M15,ctx['stop'],json.dumps(ctx,allow_nan=False)))
        db.execute('INSERT OR REPLACE INTO scans VALUES(?,?,?)',(sym,bucket,reason))
        db.execute('INSERT OR REPLACE INTO details191 VALUES(?,?,?)',(sym,bucket,json.dumps(diagnostics)))
    if submit:
        fx27.observe(sym,finished/1000,(float(quote['ask1Price'])+float(quote['bid1Price']))/2,
                     diagnostics.get('spread_pips',-1))
    print('FX_SCAN',sym,reason,json.dumps(diagnostics))
    try:
        import forecast32
        bid,ask = float(quote['bid1Price']),float(quote['ask1Price'])
        forecast32.offer(sym,bucket,rows[:-1],True,20000*(ask-bid)/(ask+bid))
    except Exception as exc:
        print('FX32_SKIP',type(exc).__name__)
    if samples and submit:
        try:
            if len({c['side'] for c in samples})>1:
                result='CONFLICT'
            elif news!='CLEAR':
                result=news
            elif not metrics:
                result='INCOMPLETE_BASKET'
            else:
                result=submit(info,rows,samples[0])
            print('FX_DEMO',sym,result or 'NOT_READY')
        except Exception as exc:
            print('FX_DEMO',sym,'ERROR',type(exc).__name__)


    # Separate from samples passed to submit(), even if no live pattern fired.
    try:
        for name in research_patterns(rows[:-1]):
            reason,shadow=plan(info,rows,quote,finished,pattern=name)
            print('FX20',sym,name,reason,news)
            if shadow and news=='CLEAR':
                shadow.update(metrics,news=news,shadow=True)
                from entry21 import features, session as session21
                shadow['session21']=session21(bucket+M15)
                try:
                    shadow['entry21']=features(rows[:-1],shadow['side'])
                except (ValueError,TypeError,ArithmeticError,KeyError):
                    print('ENTRY21_INVALID',sym)
                with db:
                    db.execute("""INSERT OR IGNORE INTO samples(symbol,birth,side,gate,start,stop,context)
                      VALUES(?,?,?,?,?,?,?)""",(sym[:-4]+'/USDT:USDT',str(rows[-2][0])+':'+name,
                              shadow['side'],name,bucket+M15,shadow['stop'],json.dumps(shadow,allow_nan=False)))
    except Exception as exc:
        print('FX20_SKIP',type(exc).__name__)

    if submit and session(finished):
        mid=(float(quote['ask1Price'])+float(quote['bid1Price']))/2
        diagnostics['kraken']=market_sources.reference(sym,mid,finished/1000)
        print('FX_REFERENCE',sym,json.dumps(diagnostics['kraken']))
        with db:
            db.execute('UPDATE details191 SET data=? WHERE symbol=? AND bucket=?',
                       (json.dumps(diagnostics),sym,bucket))


def cycle(db,now,submit=None,cache=None,calendar_file=None):
    schema(db)
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS samples(symbol TEXT,birth TEXT,side TEXT,
            gate TEXT,start INTEGER,stop REAL,context TEXT,PRIMARY KEY(symbol,birth,side))""")
        db.execute('CREATE TABLE IF NOT EXISTS scans(symbol TEXT,bucket INTEGER,reason TEXT,PRIMARY KEY(symbol,bucket))')
        db.execute('CREATE TABLE IF NOT EXISTS details191(symbol TEXT,bucket INTEGER,data TEXT,PRIMARY KEY(symbol,bucket))')
        for table,col,days in [('details191','bucket',90),('minute_cache','start',7),('trials19','start',90),
                               ('samples','start',90),('scans','bucket',90)]:
            db.execute(f'DELETE FROM {table} WHERE {col}<?',(now-days*86400000,))
    bucket=now//M15*M15
    done={x[0] for x in db.execute('SELECT symbol FROM scans WHERE bucket=?',(bucket,))}
    frames={}
    cache={} if cache is None else cache
    if not done.issuperset(FX):
        for sym in FX:
            try:
                expiry,info,last,rows=cache.get(sym,(0,None,None,None))
                if expiry<=now:
                    info=public('instruments-info',dict(category='linear',symbol=sym))[0]
                    validate(info,sym)
                    expiry=now+3600000
                if last!=bucket:
                    data=public('kline',dict(category='linear',symbol=sym,interval='15',limit=100))
                    rows=sorted([[int(r[0]),*map(float,r[1:6])] for r in data])
                    if quality(rows,M15,now):
                        raise ValueError('M15')
                cache[sym]=(expiry,info,bucket,rows)
                frames[sym]=rows
            except Exception as exc:
                print('FX_SKIP',sym,type(exc).__name__)
        for sym,rows in frames.items():
            if sym not in done:
                try:
                    scan(db,sym,now,cache[sym][1],rows,frames,submit,calendar_file)
                except Exception as exc:
                    print('FX_SKIP',sym,type(exc).__name__)
    if submit:
        try:
            fx27.schedule()
        except RuntimeError:
            print('FX27_SKIP')
    with db:
        db.execute('INSERT OR REPLACE INTO health19 VALUES(?,?,?,?,?)',
                   (bucket,len(FX),db.execute('SELECT count(*) FROM scans WHERE bucket=?',(bucket,)).fetchone()[0],0,0))
        db.execute('DELETE FROM health19 WHERE bucket<?',(now-90*86400000,))
    work(db,now)


def run(directory,submit=None):
    calendar_file=restore_calendar(directory)
    if submit:
        print("V39.0 CALENDAR_BACKUP", "FINNHUB_CONFIGURED" if os.getenv("FINNHUB_API_KEY") else "BLS_ONLY")
        print("FX_CALENDAR", {symbol:calendar_gate(symbol,calendar_file) for symbol in FX})
    cache={}
    startup=True
    while True:
        if submit:
            try:
                primary = fx_signals.snapshot(calendar_file)
                free26.schedule(primary)
                calendar26.probe(datetime.now(timezone.utc))
            except Exception as exc:
                print('CALENDAR26_RETRY',type(exc).__name__)
        try:
            with closing(sqlite3.connect(Path(directory)/'fx_paper.db',timeout=.25)) as db:
                cycle(db,int(time.time()*1000),submit,cache,calendar_file)
                if startup and submit and not cache:
                    # An existing bucket was already handled. Test references without replaying signals.
                    for sym in FX:
                        try:
                            q=public("tickers",dict(category="linear",symbol=sym))[0]
                            mid=(float(q["bid1Price"])+float(q["ask1Price"]))/2
                            print("FX_REFERENCE",sym,json.dumps(market_sources.reference(sym,mid,time.time())))
                        except Exception as exc:
                            print("FX_REFERENCE",sym,type(exc).__name__)
                if startup and submit:
                    startup=False
                    print('FINNHUB_QUOTE194',json.dumps(market_sources.probe_quote()))
        except Exception as exc:
            print('FX_RETRY',type(exc).__name__)
        time.sleep(120)


if __name__=='__main__':
    import sys
    file=Path(sys.argv[1] if len(sys.argv)>1 else '/data/fx_paper.db')
    with closing(sqlite3.connect(file.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        print(dict(db.execute("SELECT reason,count(*) FROM scans GROUP BY reason")))
        print(json.dumps(compare(db,by_pair=True),indent=2))
