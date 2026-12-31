"""Public M15 tail cache. Only REST supplies the closed history."""
from collections import OrderedDict
import json
import math
import re
import threading
import time

STEP=900000
PUBLIC='wss://stream.bybit.com/v5/public/linear'


def name(symbol):
    if re.fullmatch(r'[A-Z0-9]{1,28}/USDT:USDT',symbol):
        return symbol.split('/')[0]+'USDT'


class Feed:
    def __init__(self):
        self.lock=threading.Lock()
        self.wanted=OrderedDict()
        self.live={}
        self.closed33={}
        self.arrivals34={}
        self.anchor={}
        self.thread=None
        self.retry=0

    def request(self,symbols):
        with self.lock:
            for symbol in symbols:
                sym=name(symbol)
                if sym:
                    self.wanted[sym]=None
                    self.wanted.move_to_end(sym)
            while len(self.wanted)>160:
                old,_=self.wanted.popitem(last=False)
                self.live.pop(old,None)
                self.closed33.pop(old,None)
                self.arrivals34.pop(old,None)
                self.anchor.pop(old,None)
            if self.wanted and (not self.thread or not self.thread.is_alive()):
                self.thread=threading.Thread(target=self.worker,name='kline30',daemon=True)
                self.thread.start()

    def ingest(self,msg,now):
        topic=msg.get('topic','')
        if not topic.startswith('kline.15.'):
            return
        sym=topic[9:]
        with self.lock:
            if sym not in self.wanted:
                return
        try:
            v,=msg['data']
            if v['confirm'] is True:
                from close33 import confirmed
                event = confirmed(msg, now)
                from close33 import arrival
                diagnostic = arrival(msg,now,event)
                with self.lock:
                    if sym in self.wanted:
                        self.arrivals34[sym] = diagnostic
                        if event:
                            self.closed33[sym] = event
                return
            start,end,trade,stamp=map(int,(v['start'],v['end'],v['timestamp'],msg['ts']))
            o,h,l,c,vol=(float(v[k]) for k in ('open','high','low','close','volume'))
            if (str(v['interval'])!='15' or v['confirm'] is not False
                    or start!=now//STEP*STEP or end!=start+STEP-1
                    or not start<=trade<=stamp<=now+500 or not now-3000<=stamp
                    or not math.isfinite(o+h+l+c+vol) or not 0<l<=min(o,c)<=max(o,c)<=h or vol<0):
                return
        except (ValueError,TypeError,KeyError,OverflowError):
            return
        with self.lock:
            prior=self.live.get(sym)
            if prior and (stamp<prior[0] or trade<prior[1]):
                return
            self.live[sym]=(stamp,trade,[start,o,h,l,c,vol])

    def refreshed(self,symbol,now):
        sym=name(symbol)
        if sym:
            with self.lock:
                if sym in self.wanted:
                    self.anchor[sym]=now

    def tail(self,symbol,old,now):
        sym=name(symbol)
        with self.lock:
            value=self.live.get(sym)
            anchor=self.anchor.get(sym)
        if not value or anchor is None or not 0<=now-anchor<=180000:
            return
        ts,trade,r=value
        if not (-500<=now-ts<=2500 and -500<=now-trade<=3000 and
                r[0]==old[0]==now//STEP*STEP and r[1]==old[1] and
                r[2]>=old[2] and r[3]<=old[3] and r[5]>=old[5]):
            return
        return r.copy()

    def worker(self):
        import websocket
        delay=15
        while True:
            sock=None
            try:
                sock=websocket.create_connection(PUBLIC,timeout=8,redirect_limit=0)
                sock.settimeout(1)
                subscribed=set()
                started=ping=last=time.monotonic()
                next_sub=0.
                while True:
                    tick=time.monotonic()
                    if tick-last>40:
                        raise TimeoutError
                    if tick-ping>15:
                        sock.send('{"op":"ping"}')
                        ping=tick
                    if tick>=next_sub:
                        with self.lock:
                            desired=set(self.wanted)
                        remove=subscribed-desired
                        batch=sorted(remove or desired-subscribed)[:10]
                        if batch:
                            sock.send(json.dumps(dict(op='unsubscribe' if remove else 'subscribe',
                                                      args=['kline.15.'+s for s in batch])))
                            if remove:
                                subscribed.difference_update(batch)
                            else:
                                subscribed.update(batch)
                        next_sub=tick+(.35 if batch else 2.)
                    try:
                        msg=json.loads(sock.recv())
                    except websocket.WebSocketTimeoutException:
                        continue
                    if msg.get('success') is False:
                        raise ValueError('subscription')
                    last=time.monotonic()
                    self.ingest(msg,int(time.time()*1000))
                    if last-started>300:
                        delay=15
            except Exception as exc:
                self.retry+=1
                print('KLINE30_RETRY',type(exc).__name__,delay,flush=True)
            finally:
                with self.lock:
                    self.live.clear()
                    self.closed33.clear()
                if sock:
                    try:
                        sock.close()
                    except Exception:
                        pass
            time.sleep(delay)
            delay=min(600,2*delay)


feed=Feed()
