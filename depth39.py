"""Public BTC linear depth and liquidations. Isolated socket, bounded memory."""
from collections import deque
import json
import math
from pathlib import Path
import threading
import time

from lab38 import clock
from study39 import write

BOOK = 'orderbook.50.BTCUSDT'
LIQ = 'allLiquidation.BTCUSDT'


def number(x):
    v = float(x)
    if not math.isfinite(v) or v<0:
        raise ValueError('bad number')
    return v


class Depth:
    def __init__(self):
        self.bids,self.asks = {},{}
        self.seq = self.last = self.since = 0
        self.levels = {}
        self.liq = deque(maxlen=20000)
        self.overflow = 0

    def accept(self,msg,now):
        topic = msg.get('topic')
        if topic==LIQ:
            for x in msg['data']:
                t = int(x['T'])
                if x['s']=='BTCUSDT' and 0<=now-t<300000 and x['S'] in ('Buy','Sell'):
                    if len(self.liq)==self.liq.maxlen:
                        self.overflow = now+300000
                    self.liq.append((t,x['S'],number(x['v'])))
        if topic!=BOOK:
            return
        data = msg['data']
        seq = int(data['u'])
        if data['s']!='BTCUSDT' or abs(now-int(msg['ts']))>5000:
            raise ValueError('stale')
        if msg['type']=='snapshot':
            self.bids.clear()
            self.asks.clear()
            self.levels.clear()
        elif not self.seq or seq<=self.seq or seq==1 or msg['type']!='delta':
            raise ValueError('sequence')
        for side,updates in ((self.bids,data['b']),(self.asks,data['a'])):
            for p,q in updates:
                price,size = number(p),number(q)
                if size:
                    side[price] = size
                else:
                    side.pop(price,None)
            if not side or len(side)>100:
                raise ValueError('depth')
        if max(self.bids)>=min(self.asks):
            raise ValueError('crossed')
        self.seq,self.last = seq,now

    def sample(self,now):
        if not self.seq or now-self.last>3000:
            raise TimeoutError
        previous,self.levels = self.levels,{}
        sizes,walls = [],[]
        for name,side in [('bid',self.bids),('ask',self.asks)]:
            top = sorted(side,reverse=name=='bid')[:10]
            total = sum(side[p] for p in top)
            sizes.append(total)
            for price in top:
                if len(top)==10 and side[price]>=.3*total:
                    key = (name,price)
                    self.levels[key] = previous.get(key,now)
                    if now-self.levels[key]>=10000:
                        walls.append(name)
        while self.liq and self.liq[0][0]<=now-300000:
            self.liq.popleft()
        def volume(side):
            return round(sum(v for t,s,v in self.liq if s==side and t>now-300000),6)
        return dict(time=now,imbalance=round((sizes[0]-sizes[1])/sum(sizes),5),
                    walls=walls,long=volume('Buy'),short=volume('Sell'),
                    complete=bool(self.since and now-self.since>=300000 and now>=self.overflow))


def session(root):
    import websocket
    sock = websocket.create_connection('wss://stream.bybit.com/v5/public/linear',
                                       timeout=8,redirect_limit=0)
    try:
        book = Depth()
        sock.settimeout(2)
        sock.send(json.dumps(dict(op='subscribe',args=[BOOK,LIQ])))
        ping = sample = start = clock()
        while True:
            raw = sock.recv()
            if not raw or len(raw)>500000:
                raise ValueError('frame')
            msg = json.loads(raw)
            now = clock()
            if msg.get('op')=='subscribe':
                if not msg.get('success'):
                    raise ValueError('subscription')
                book.since = now
            book.accept(msg,now)
            if not book.since and now-start>8000:
                raise TimeoutError
            if now-ping>=15000:
                sock.send('{"op":"ping"}')
                ping = now
            if book.since and book.seq and now-sample>=1000:
                state = book.sample(now)
                if now//5000!=sample//5000:
                    write(root,'depth39',state)
                    if sample==start or now//60000!=sample//60000:
                        print('DEPTH39',json.dumps(state),flush=True)
                sample = now
    finally:
        sock.close()


def start(root):
    def worker():
        while True:
            try:
                session(Path(root))
            except Exception as exc:
                print('DEPTH39_WAIT',type(exc).__name__,flush=True)
                time.sleep(30)
    threading.Thread(target=worker,daemon=True,name='depth39').start()
