"""Public chart sources only. A single shared rate budget for the web process."""
import time
import math
import re
import threading
from datetime import datetime,timezone
from xml.etree import ElementTree
from functools import wraps
import requests
import pressure38

from engine24 import frame

INTERVALS={'5m':('5',300000),'15m':('15',900000),'1h':('60',3600000),
           '4h':('240',14400000),'1d':('D',86400000)}
LOCK=threading.Lock()
NEXT=0.


def cached(ttl,capacity=120):
    def wrap(fn):
        saved={}
        lock=threading.Lock()
        @wraps(fn)
        def get(*args):
            with lock:
                old=saved.get(args)
                if old and time.monotonic()-old[0]<ttl:
                    return old[1]
                data=fn(*args)
                if len(saved)>=capacity:
                    saved.pop(next(iter(saved)))
                saved[args]=(time.monotonic(),data)
                return data
        return get
    return wrap


def public(route,**kw):
    global NEXT
    with LOCK:
        now=time.monotonic()
        if NEXT-now>1:
            raise TimeoutError('cooldown')
        time.sleep(max(0,NEXT-now))
        NEXT=time.monotonic()+.35
        r=requests.get('https://api.bybit.com/v5/market/'+route,
                       params=dict(category='linear',**kw),timeout=5,allow_redirects=False)
        pressure38.public('chart/'+route,r)
        if r.status_code in (403,429):
            NEXT=time.monotonic()+(600 if r.status_code==403 else 30)
        r.raise_for_status()
        data=r.json()
        if data['retCode']==10006:
            NEXT=time.monotonic()+30
        if data['retCode']!=0 or abs(data['time']-time.time()*1000)>30000:
            raise ValueError('upstream')
        return data['result']


@cached(3600)
def catalog():
    found={}
    seen=set()
    cursor=''
    while cursor not in seen and len(seen)<40:
        seen.add(cursor)
        page=public('instruments-info',status='Trading',limit=1000,**({'cursor':cursor} if cursor else {}))
        for item in page['list']:
            s=item['symbol']
            if (item['status']!='Trading' or item['contractType']!='LinearPerpetual'
                    or not re.fullmatch('[A-Z0-9]{3,32}',s)):
                continue
            typ=str(item.get('symbolType') or '').lower()
            if typ=='forex':
                found[s]='FX'
            elif item['settleCoin']=='USDT' and typ in ('','crypto','cryptocurrency'):
                found[s]='CRYPTO'
        cursor=page.get('nextPageCursor')
        if not cursor:
            if not found:
                raise ValueError('catalog')
            return found
    raise ValueError('pagination')


def normalize(raw,step,now):
    rows=[]
    for r in reversed(raw):
        t=int(r[0])
        if t+step>now:
            continue
        o,h,l,c,v=map(float,r[1:6])
        if (not math.isfinite(o+h+l+c+v) or not 0<l<=min(o,c)<=max(o,c)<=h or v<0
                or t%step or (rows and t-rows[-1][0]!=step)):
            raise ValueError('candles')
        rows.append([t,o,h,l,c,v])
    if len(rows)<50 or rows[-1][0]+step!=now//step*step:
        raise ValueError('tail')
    return rows


@cached(30)
def chart(symbol,tf):
    interval,step=INTERVALS[tf]
    fx=catalog()[symbol]=='FX'
    res=public('kline',symbol=symbol,interval=interval,limit=220)
    if res['symbol']!=symbol:
        raise ValueError('symbol')
    rows=normalize(res['list'],step,int(time.time()*1000))
    markers=[]
    for i in range(48,len(rows)):
        f=frame(rows,i,step,fx)
        for rule,side in f['signals'].items():
            price=rows[i][4]
            unit=max(1.5*f['atr'],price*(.0008 if fx else .003))
            markers.append(dict(i=i,rule=rule,side=side,price=price,stop=price-side*unit,
                                targets=[price+side*unit*r for r in (1,2,3)]))
    return dict(rows=rows,context=f,markers=markers,step=step,symbol=symbol,tf=tf)


def orderflow(trades,now):
    values=[(float(t['size']),t['side']) for t in trades if 0<=now-int(t['time'])<=300000]
    if not values or any(not math.isfinite(v) or v<=0 or s not in ('Buy','Sell') for v,s in values):
        return None
    return dict(n=len(values),delta=round(sum(v if s=='Buy' else -v for v,s in values)/
                                           sum(v for v,_ in values),4))


@cached(45)
def flow(symbol):
    tick=public('tickers',symbol=symbol)['list'][0]
    bid,ask=float(tick['bid1Price']),float(tick['ask1Price'])
    if tick['symbol']!=symbol or not (0<bid<=ask and math.isfinite(bid+ask)):
        raise ValueError('quote')
    result=dict(spread=round(20000*(ask-bid)/(ask+bid),4),ts=int(time.time()*1000),
                funding=None,flow=None)
    if tick.get('fundingRate'):
        rate=float(tick['fundingRate'])
        if math.isfinite(rate):
            result['funding']=round(rate*10000,5)
    try:
        tape=public('recent-trade',symbol=symbol,limit=100)['list']
        if all(x['symbol']==symbol for x in tape):
            result['flow']=orderflow(tape,int(time.time()*1000))
    except (ValueError,TypeError,KeyError,TimeoutError,requests.RequestException):
        pass
    return result


def crosses(xml):
    table={}
    for day in ElementTree.fromstring(xml).iter():
        if 'time' not in day.attrib:
            continue
        ts=int(datetime.strptime(day.attrib['time'],'%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp()*1000)
        rates={e.attrib['currency']:float(e.attrib['rate']) for e in day}
        rates['EUR']=1.
        currencies='EUR GBP AUD NZD USD CAD CHF JPY PLN SEK NOK CZK HUF BRL'.split()
        for i,a in enumerate(currencies):
            for b in currencies[i+1:]:
                if a in rates and b in rates and 0<rates[a] and 0<rates[b]:
                    table.setdefault(a+b,[]).append([ts,rates[b]/rates[a]])
    return {k:sorted(v) for k,v in table.items() if len(v)>1}


@cached(14400)
def ecb():
    r=requests.get('https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml',timeout=7)
    r.raise_for_status()
    return crosses(r.content)
