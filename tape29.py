"""Public-only, capped telemetry. No credentials, account channels or REST retries."""
from collections import deque
from contextlib import closing
from statistics import median
import json
import math
import sqlite3
import threading
import time

STEP=300000
DAY=86400000
CRYPTO=('BTCUSDT','ETHUSDT','SOLUSDT')
FX=('EURUSDUSDT','GBPUSDUSDT','USDJPYUSDT','USDBRLUSDT')
URL='wss://stream.bybit.com/v5/public/linear'


def number(x):
    v=float(x)
    if not math.isfinite(v):
        raise ValueError('number')
    return v


def metrics(data,now):
    if not data or not 0<=now-data['ts']<=30000:
        return {}
    result={}
    try:
        bid,ask=number(data['bid1Price']),number(data['ask1Price'])
        if 0<bid<=ask:
            result['spread']=round(20000*(ask-bid)/(ask+bid),5)
    except (ValueError,TypeError,KeyError):
        pass
    for field,name in [('openInterest','oi'),('fundingRate','funding')]:
        try:
            v=number(data[field])
            if name=='oi' and v>0:
                result[name]=v
            if name=='funding' and int(data['nextFundingTime'])>now:
                result[name]=round(v*10000,6)
        except (ValueError,TypeError,KeyError):
            pass
    return result


class Tape:
    def __init__(self,started):
        self.started=started
        self.quotes={}
        self.flow={}
        self.ids=set()
        self.order=deque()
        self.final=started//STEP*STEP-STEP
        self.rejected=0

    def event(self,msg,now):
        topic,_,sym=msg.get('topic','').partition('.')
        if topic=='tickers' and sym in CRYPTO+FX:
            data=msg['data']
            stamp=int(msg['ts'])
            if data.get('symbol',sym)!=sym or not -2000<=now-stamp<=15000:
                return
            prior=self.quotes.get(sym)
            if prior and stamp<prior['ts']:
                return
            if msg.get('type')=='snapshot':
                self.quotes[sym]={}
            if sym in self.quotes:
                self.quotes[sym].update({k:data[k] for k in ('bid1Price','ask1Price','openInterest',
                                                'fundingRate','nextFundingTime') if k in data},ts=stamp)
        elif topic=='publicTrade' and sym in CRYPTO:
            for t in msg['data']:
                try:
                    ts=int(t['T'])
                    bucket=ts//STEP*STEP
                    size=number(t['v'])
                    key=sym,t['i']
                    if (not key[1] or t['s']!=sym or t['S'] not in ('Buy','Sell') or size<=0
                            or not -2000<=now-ts<=15000 or bucket<=self.final):
                        raise ValueError('trade')
                    if key in self.ids:
                        continue
                    self.ids.add(key)
                    self.order.append(key)
                    if len(self.order)>8192:
                        self.ids.remove(self.order.popleft())
                    row=self.flow.setdefault((bucket,sym),[0.,0.,0])
                    row[0 if t['S']=='Buy' else 1]+=size
                    row[2]+=1
                except (KeyError,TypeError,ValueError):
                    self.rejected+=1

    def snap(self,now,bucket,connected):
        result={}
        for sym in CRYPTO+FX:
            item=metrics(self.quotes.get(sym),now) if connected else {}
            if sym in CRYPTO:
                buy,sell,n=self.flow.get((bucket,sym),(0,0,0))
                item.update(n=n,cvd=round(buy-sell,8) if n else None,
                            delta=round((buy-sell)/(buy+sell),5) if n else None)
            result[sym]=item
        return result

    def flush(self,root,now,connected):
        # Wait 15 s after each boundary. No stale tick is assigned to the next window.
        bucket=(now-15000)//STEP*STEP-STEP
        if bucket<=self.final:
            return
        data=self.snap(now,bucket,connected)
        save(root,bucket,now,data,connected and self.started<=bucket and self.rejected==0)
        self.final=bucket
        self.rejected=0
        self.flow={k:v for k,v in self.flow.items() if k[0]>bucket}


def save(root,bucket,now,data,continuous):
    from entry21 import session
    with closing(sqlite3.connect(root/'flow29.db',timeout=.25)) as db,db:
        db.execute("""CREATE TABLE IF NOT EXISTS snapshots(
            bucket INTEGER PRIMARY KEY, sampled INTEGER, continuous INTEGER, payload TEXT)""")
        db.execute('DELETE FROM snapshots WHERE bucket<?',(bucket-90*DAY,))
        db.execute('INSERT OR IGNORE INTO snapshots VALUES(?,?,?,?)',
                   (bucket,now,int(continuous),json.dumps(data,allow_nan=False)))
    print('TAPE29',bucket,session(now),int(continuous),json.dumps(data,separators=(',',':')),flush=True)


def cvd_hour(blocks,sym,now):
    # No interpolation across disconnects, invalid windows or holes.
    end=(now-15000)//STEP*STEP
    windows={b:data.get(sym,{}) for b,ok,data in blocks if ok}
    values=[windows.get(b,{}).get('cvd') for b in range(end-12*STEP,end,STEP)]
    return round(sum(values),8) if all(v is not None for v in values) else None


def oi_hour(blocks,sym,now):
    # Compare like-for-like snapshots, one hour apart, on the same clock as CVD.
    last=(now-15000)//STEP*STEP-STEP
    values={b:data.get(sym,{}).get('oi') for b,ok,data in blocks if ok}
    old,new=values.get(last-12*STEP),values.get(last)
    if old and new and min(old,new)>0 and math.isfinite(old+new):
        return round(100*(new/old-1),5)


def report(root,tape,now,connected,failures):
    from entry21 import session
    recent=tape.snap(now,now//STEP*STEP,connected)
    past=[]
    blocks=[]
    path=root/'flow29.db'
    if path.exists():
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=.25)) as db:
            for b,ts,flag,s in db.execute(
                    'SELECT bucket,sampled,continuous,payload FROM snapshots WHERE sampled>=? ORDER BY sampled',(now-DAY,)):
                data=json.loads(s)
                past.append((ts,flag,data))
                blocks.append((b,flag,data))
    fx={}
    for sym in FX:
        spreads=[r[sym]['spread'] for ts,_,r in past if session(ts)!='OFF' and 'spread' in r.get(sym,{})]
        # One round-trip spread plus 5.5 bp taker and 1 bp assumed slip per leg.
        med=round(median(spreads),4) if spreads else None
        fx[sym]=dict(n=len(spreads),median=med,scenario=round(med+13,4) if spreads else None,
                     now=recent[sym].get('spread'),funding=recent[sym].get('funding'))
    for sym in CRYPTO:
        r=recent[sym]
        r['cvd_1h']=cvd_hour(blocks,sym,now)
        r['oi_1h_pct']=oi_hour(blocks,sym,now)
    data=dict(asof=now,connected=connected,interruptions=failures,continuous=sum(f for _,f,_ in past),
              samples=len(past),crypto={s:recent[s] for s in CRYPTO},fx=fx)
    tmp=root/'tape29.tmp'
    tmp.write_text(json.dumps(data,allow_nan=False))
    tmp.replace(root/'tape29.json')
    print('FLOW29',json.dumps(data,separators=(',',':')),flush=True)


def worker(root):
    import websocket
    failures=0
    backoff=15
    topics=['publicTrade.'+s for s in CRYPTO]+['tickers.'+s for s in CRYPTO+FX]
    while True:
        sock=None
        tape=Tape(int(time.time()*1000))
        ticker33 = None
        try:
            sock=websocket.create_connection(URL,timeout=8,redirect_limit=0)
            sock.settimeout(1)
            sock.send(json.dumps(dict(op='subscribe',args=topics)))
            begin=last=ping=time.monotonic()
            due=begin+15
            ready=False
            while True:
                tick=time.monotonic()
                if tick-last>40 or (not ready and tick-begin>15):
                    raise TimeoutError
                if tick-ping>=15:
                    sock.send('{"op":"ping"}')
                    ping=tick
                try:
                    raw=sock.recv()
                    if not raw or len(raw)>2000000:
                        raise ValueError('message')
                    msg=json.loads(raw)
                    if msg.get('req_id') == 'xrp33':
                        print('TICKER33', 'OK' if msg.get('success') else 'UNAVAILABLE', flush=True)
                        continue
                    if msg.get('topic') == 'tickers.XRPUSDT':
                        if ticker33:
                            ticker33.event(msg, int(time.time()*1000))
                    else:
                        last=time.monotonic()
                    if msg.get('success') is False:
                        raise ValueError('subscription')
                    if msg.get('op')=='subscribe' and msg.get('success'):
                        ready=True
                        tape.started=int(time.time()*1000)
                        if ticker33 is None:
                            try:
                                from xrp33 import Ticker
                                ticker33 = Ticker()
                                sock.send(json.dumps(dict(req_id='xrp33',op='subscribe',
                                                          args=['tickers.XRPUSDT'])))
                            except Exception as exc:
                                print('TICKER33_SKIP', type(exc).__name__, flush=True)
                    tape.event(msg,int(time.time()*1000))
                except websocket.WebSocketTimeoutException:
                    pass
                now=int(time.time()*1000)
                tape.flush(root,now,ready)
                if tick>=due:
                    report(root,tape,now,ready,failures)
                    due=tick+60
                if tick-begin>=300:
                    backoff=15
        except Exception as exc:
            failures+=1
            print('FEED29_RETRY',type(exc).__name__,backoff,flush=True)
            try:
                now=int(time.time()*1000)
                report(root,Tape(now),now,False,failures)
            except Exception:
                print('FEED29_REPORT_SKIP')
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
        time.sleep(backoff)
        backoff=min(600,2*backoff)


def start(root):
    threading.Thread(target=worker,args=(root,),daemon=True,name='public29').start()
