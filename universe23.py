"""Public Bybit linear FX discovery. No account data, keys or execution."""
from contextlib import closing
import math
import re
import sqlite3
import time

import requests
import pressure38
from market_transport import PACER
from replay194 import STEP, _validated
from entry21 import session
from discovery23 import signals, replay

SIZE = 11000


def page(cursor):
    if not PACER.acquire(time.monotonic()+3):
        raise TimeoutError('busy')
    params = dict(category='linear',status='Trading',limit=1000)
    if cursor:
        params['cursor'] = cursor
    r = requests.get('https://api.bybit.com/v5/market/instruments-info',params=params,timeout=6)
    pressure38.public('catalog',r)
    if r.status_code in (403,429):
        PACER.backoff(r,0)
    r.raise_for_status()
    body = r.json()
    if str(body['retCode']) == '10006':
        PACER.backoff(r,0)
    if body['retCode'] != 0:
        raise RuntimeError('catalog')
    return body['result']


def catalog(fetch=page):
    cursor, seen, found = '', set(), {}
    while True:
        if cursor in seen or len(seen)>=100:
            raise ValueError('bad cursor')
        seen.add(cursor)
        data = fetch(cursor)
        if data['category'] != 'linear' or not isinstance(data['list'],list):
            raise ValueError('category')
        for info in data['list']:
            if (str(info.get('symbolType')).lower() != 'forex' or
                    info.get('status')!='Trading' or info.get('contractType')!='LinearPerpetual'):
                continue
            symbol = info['symbol']
            if not re.fullmatch('[A-Z0-9]{5,32}',symbol):
                raise ValueError('symbol')
            found[symbol] = int(info.get('launchTime') or 0)
        cursor = data.get('nextPageCursor')
        if not cursor:
            if not found:
                raise ValueError('empty FX catalog')
            return dict(sorted(found.items()))


def candles(fetch,symbol,end,count):
    raw = fetch('kline',dict(category='linear',symbol=symbol,interval='15',
                             end=end-1,limit=count))
    rows = _validated([r[:6] for r in reversed(raw)])
    if not rows or len(rows)>count or rows[-1][0]!=end-STEP:
        raise ValueError('stale FX page')
    return rows


def update(file,symbol,launch,end,fetch,*,defer_old=False,issues=None):
    """Refresh the latest closed bars, then fill backwards one page per turn."""
    floor = max(end-SIZE*STEP, (launch+STEP-1)//STEP*STEP)
    with closing(sqlite3.connect(file,timeout=2)) as db:
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS bars(sym,t,o,h,l,c,v,PRIMARY KEY(sym,t))')
            db.execute('DELETE FROM bars WHERE sym=? AND t<?',(symbol,floor))
        stamps = {r[0] for r in db.execute('SELECT t FROM bars WHERE sym=? AND t<?',(symbol,end))}
        missing = next((t for t in range(end-STEP,floor-1,-STEP) if t not in stamps),None)
        if missing is not None:
            count = min(1000,1+(missing-floor)//STEP)
            rows = []
            if not defer_old or missing == end-STEP:
                try:
                    rows = candles(fetch,symbol,missing+STEP,count)
                except ValueError:
                    # Reject bad latest quotes. An invalid older page must not
                    # suppress a separately validated contiguous recent suffix.
                    if missing == end-STEP or issues is None:
                        raise
                    issues.append('OLDER_PAGE_UNAVAILABLE')
            with db:
                db.executemany('INSERT OR REPLACE INTO bars VALUES(?,?,?,?,?,?,?)',
                               ((symbol,*r) for r in rows))
            stamps.update(r[0] for r in rows)
        start = next((t+STEP for t in range(end-STEP,floor-1,-STEP) if t not in stamps),floor)
        rows = db.execute('SELECT t,o,h,l,c,v FROM bars WHERE sym=? AND t>=? AND t<? ORDER BY t',
                          (symbol,start,end)).fetchall()
        return rows,start==floor


def observation(symbol,bars,end,fetch):
    found,atr = signals(bars,len(bars)-1,True)
    result = dict(asof=end,bars=len(bars),session=session(end),signals=found,
                  spread_bps=None,spread_atr=None)
    quote = fetch('tickers',dict(category='linear',symbol=symbol))[0]
    bid,ask = float(quote['bid1Price']),float(quote['ask1Price'])
    if quote['symbol']!=symbol or not math.isfinite(bid+ask) or not 0<bid<=ask:
        raise ValueError('quote')
    result.update(spread_bps=round(20000*(ask-bid)/(bid+ask),4),
                  spread_atr=round((ask-bid)/atr,4) if atr>0 else None)
    return result


class Universe:
    def __init__(self,root):
        self.file = root/'fx23.db'
        self.symbols = {}
        self.refresh = self.next = 0.
        self.due = {}
        self.observed = {}
        self.tested = {}
        self.resume = {}

    def tick(self,now,fetch,record):
        if now < self.next:
            return
        self.next = now+5000
        if now >= self.refresh:
            self.refresh = now+120000
            try:
                current = catalog()
            except Exception as exc:
                record('CATALOG23',dict(status='STALE',symbols=list(self.symbols),
                                        error=type(exc).__name__))
                return
            self.symbols = current
            self.refresh = now+3600000
            record('CATALOG23',dict(status='OK',symbols=list(current)))
            return
        end = now//STEP*STEP
        pending = [s for s in self.symbols if self.due.get(s,0)<=now]
        if not pending:
            self.next = min(self.refresh,min(self.due[s] for s in self.symbols)) if self.symbols else self.refresh
            return
        symbol = min(pending,key=lambda s:(self.observed.get(s)==end,
                                             self.due.get(s,0),s))
        self.due[symbol] = now+120000
        try:
            issues = []
            paused = now < self.resume.get(symbol,0)
            rows,complete = update(self.file,symbol,self.symbols[symbol],end,fetch,
                                   defer_old=paused,issues=issues)
            if issues:
                self.resume[symbol] = now+6*3600000
                paused = True
            if int(time.time()*1000)//STEP != end//STEP:
                self.due[symbol] = now+5000
                return
            if self.observed.get(symbol)!=end:
                try:
                    snapshot = observation(symbol,rows,end,fetch)
                    record('FX23_'+symbol,snapshot)
                    try:
                        import forecast32
                        forecast32.offer(symbol,end,rows,True,snapshot['spread_bps'])
                    except Exception as exc:
                        print('UNIVERSE32_SKIP',type(exc).__name__)
                    self.observed[symbol] = end
                except Exception as exc:
                    record('FX23_'+symbol,dict(asof=end,bars=len(rows),error=type(exc).__name__))
            # Initial short history is provisional. Replace it on completion, then daily.
            day = end//86400000
            tag = (day,complete,paused,len(rows)//2000 if not complete else 0)
            if len(rows)>=400 and self.tested.get(symbol)!=tag:
                record('LAB23_'+symbol, replay(rows,True))
                self.tested[symbol] = tag
            if complete or paused:
                self.due[symbol] = end+STEP+3000 if self.observed.get(symbol)==end else now+120000
            else:
                self.due[symbol] = now+5000
            record('ARCH23_'+symbol,dict(asof=end,bars=len(rows),complete=complete,partial=paused))
        except Exception as exc:
            record('ARCH23_'+symbol,dict(asof=end,error=type(exc).__name__,sqlite=getattr(exc,'sqlite_errorname',None)))
