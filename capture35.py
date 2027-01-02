"""One independent public socket. Bounded raw ring and compact hourly journal."""
from collections import Counter
from contextlib import closing
import gzip
import json
from pathlib import Path
import shutil
import sqlite3
import threading
import time

from replay35 import Engine, H, DAY, benchmark
from replay194 import STEP

SYMBOL = 'BTCUSDT'
TOPICS = ['publicTrade.'+SYMBOL,'orderbook.1.'+SYMBOL,'kline.60.'+SYMBOL,'tickers.'+SYMBOL]
RESERVE = 160*1024**2
LIMIT = 32*1024**2


def clock():
    return int(time.time()*1000)


def encode(x):
    return json.dumps(x,separators=(',',':'),allow_nan=False)


class Decoder:
    def __init__(self):
        self.ticker = {}

    def events(self,msg,now):
        topic = msg.get('topic')
        if topic not in TOPICS:
            return
        data = msg['data']
        stamp = int(msg['ts'])
        if topic==TOPICS[0]:
            for trade in data:
                if trade['s']!=SYMBOL or trade['S'] not in ('Buy','Sell'):
                    raise ValueError('trade symbol')
                yield ['trade',int(trade['T']),now,float(trade['p']),float(trade['v']),
                       int(trade['S']=='Buy'),int(trade['seq']),trade['i']]
        elif topic==TOPICS[1]:
            if data['s']!=SYMBOL or msg.get('type')!='snapshot':
                raise ValueError('L1')
            (bid,bq), = data['b']
            (ask,aq), = data['a']
            yield ['book',stamp,now,float(bid),float(ask),float(bq),float(aq),int(data['u'])]
        elif topic==TOPICS[2]:
            for row in data:
                start = int(row['start'])
                if row['confirm'] is True and str(row['interval'])=='60' and int(row['end'])==start+H-1:
                    yield ['close',stamp,now,start,*[float(row[k]) for k in ('open','high','low','close','volume')]]
        else:
            if msg.get('type')=='snapshot':
                self.ticker.clear()
            elif not self.ticker:
                return
            self.ticker.update(data)
            if self.ticker.get('symbol')==SYMBOL and all(self.ticker.get(k) for k in ('nextFundingTime','markPrice','fundingRate')):
                yield ['funding',stamp,now,int(self.ticker['nextFundingTime']),
                       float(self.ticker['fundingRate']),float(self.ticker['markPrice'])]


class Ring:
    def __init__(self,root,limit=LIMIT):
        self.root = root/'ticks35'
        self.root.mkdir(exist_ok=True)
        self.limit = limit
        self.raw = bytearray()
        self.flush_at = 0
        self.parts = 0

    def add(self,event):
        self.raw.extend((encode(event)+'\n').encode())
        if len(self.raw)>=768*1024 or event[2]>=self.flush_at:
            self.flush(event[2])

    def flush(self,now):
        if not self.raw:
            return
        if shutil.disk_usage(self.root).free<RESERVE:
            raise OSError('reserve')
        packed = gzip.compress(self.raw,compresslevel=1)
        files = sorted(self.root.glob('*.jsonl.gz'))
        size = sum(f.stat().st_size for f in files)
        while files and size+len(packed)>self.limit:
            f = files.pop(0)
            size -= f.stat().st_size
            f.unlink()
        if len(packed)>self.limit:
            raise OSError('oversize')
        temp = self.root/'part.tmp'
        temp.write_bytes(packed)
        temp.replace(self.root/f'{time.time_ns():020d}.jsonl.gz')
        self.parts += 1
        self.raw.clear()
        self.flush_at = now+30000


class Scanner:
    """Track gaps by actual symbol and closed bucket across radar rotations."""
    def __init__(self):
        self.bucket = None
        self.gaps = {}
        self.counts = Counter()
        self.lock = threading.Lock()

    def observe(self,now,outcomes,fresh):
        with self.lock:
            bucket = now//STEP
            if bucket!=self.bucket:
                if self.bucket is not None:
                    self.counts['missed_buckets'] += max(0,bucket-self.bucket-1)
                    self.counts['expired'] += len(self.gaps)
                self.bucket = bucket
                self.gaps.clear()
            for s in fresh & self.gaps.keys():
                delay = now-self.gaps.pop(s)
                self.counts['recovered'] += 1
                self.counts['max_ms'] = max(delay,self.counts['max_ms'])
            for s,why in outcomes.items():
                if s not in self.gaps and why.startswith(('15m_','4h_')):
                    self.counts['gaps'] += 1
                    self.gaps[s] = now
            self.counts['cycles'] += 1

    def report(self):
        with self.lock:
            return dict(self.counts,pending=len(self.gaps))


scanner = Scanner()


def schema(db):
    db.executescript("""CREATE TABLE IF NOT EXISTS hours(t INTEGER PRIMARY KEY, payload TEXT);
        CREATE TABLE IF NOT EXISTS marks(t INTEGER PRIMARY KEY, price REAL, rate REAL);
        CREATE TABLE IF NOT EXISTS config(id INTEGER PRIMARY KEY, payload TEXT);""")


def config(root,db):
    row = db.execute('SELECT payload FROM config WHERE id=1').fetchone()
    if row:
        return json.loads(row[0])
    cfg = dict(fee=5.5,slip=2.,source='assumed')
    try:
        x = json.loads((root/'demo32.json').read_text())
        if (x['status']=='MATCHED' and x['fee_n']>=10 and x['quote']['n']>=10
                and 0<=x['fee_bps35']<=100 and 0<=x['adverse_bps35']<=100):
            cfg = dict(fee=x['fee_bps35'],slip=x['adverse_bps35'],source='demo_proxy')
    except (OSError,ValueError,TypeError,KeyError):
        pass
    with db:
        db.execute('INSERT INTO config VALUES(1,?)',(encode(cfg),))
    return cfg


def funding(db,now,fetch):
    rows = db.execute('SELECT t FROM marks WHERE rate IS NULL AND t<?',(now-120000,)).fetchall()
    if not rows:
        return
    events = fetch('funding/history',dict(category='linear',symbol=SYMBOL,limit=50))
    with db:
        for e in events:
            t,rate = int(e['fundingRateTimestamp']),float(e['fundingRate'])
            if abs(rate)<1 and t<=now:
                db.execute('UPDATE marks SET rate=? WHERE t=? AND rate IS NULL',(rate,t))


def publish(root,db,engine,ring,now,cfg,retries):
    with db:
        for h in engine.drain(now):
            db.execute('INSERT OR IGNORE INTO hours VALUES(?,?)',(h['t'],encode(h)))
        db.execute('DELETE FROM hours WHERE t<?',(now-400*DAY,))
        db.execute('DELETE FROM marks WHERE t<?',(now-400*DAY,))
    rows = [json.loads(x) for x, in db.execute('SELECT payload FROM hours WHERE t>=? ORDER BY t',(now-30*DAY,))]
    flows = dict(db.execute('SELECT t,rate*price FROM marks WHERE rate IS NOT NULL'))
    result = benchmark(rows,flows)
    state = dict(now=now,counters=dict(engine.counters),cfg=cfg,parts=ring.parts,retries=retries,
                 observed=len(rows),scanner=scanner.report(),score=result,
                 signals={t:dict(n=h['n'],episodes=h['episodes'],vanished=h['vanished'],
                       arms=list(h['arms']),bad=h['bad']) for t,h in engine.hours.items()})
    tmp = root/'capture35.tmp'
    tmp.write_text(encode(state))
    tmp.replace(root/'capture35.json')
    print('REPLAY35',encode(state),flush=True)
    try:
        import adaptive37
        adaptive37.publish(root,rows,flows,now)
    except Exception as exc:
        print('ADAPT37_SKIP',type(exc).__name__,flush=True)


def session(root,db,retries):
    from minute_lab import public, PACER
    from public31 import defer
    import websocket
    cfg = config(root,db)
    replay = Engine(fee=cfg['fee'],slip=cfg['slip'])
    decoder,ring = Decoder(),Ring(root)
    boundary = [clock()//H]
    def feed(event):
        if event[2]//H>boundary[0]:
            with db:
                for h in replay.drain(event[2]):
                    db.execute('INSERT OR IGNORE INTO hours VALUES(?,?)',(h['t'],encode(h)))
            boundary[0] = event[2]//H
        replay.push(event)
        ring.add(event)
    now = clock()
    feed(['gap',now,now,'startup'])
    if PACER.interval<=.4 and not defer(now) and PACER.pause<=time.monotonic():
        try:
            end = now//H*H
            bars = public('kline',dict(symbol=SYMBOL,category='linear',interval='60',end=end-1,limit=9))
            for row in reversed(bars):
                feed(['seed',end,clock(),int(row[0]),*map(float,row[1:6])])
        except Exception as exc:
            print('SEED35_SKIP',type(exc).__name__,flush=True)
    sock = websocket.create_connection('wss://stream.bybit.com/v5/public/linear',timeout=8,redirect_limit=0)
    try:
        sock.settimeout(1)
        sock.send(encode(dict(op='subscribe',args=TOPICS)))
        ping = last = clock()
        report_at = last+15000
        last_mark = None
        while True:
            try:
                raw = sock.recv()
                now = clock()
                if not raw or len(raw)>2000000:
                    raise ValueError('message')
                msg = json.loads(raw)
                if msg.get('success') is False:
                    raise ValueError('subscription')
                for e in decoder.events(msg,now):
                    feed(e)
                    last = now
                    if e[0]=='funding':
                        if last_mark and last_mark[0]<=e[1] and 0<=last_mark[0]-last_mark[1]<=3000:
                            with db:
                                db.execute('INSERT OR IGNORE INTO marks VALUES(?,?,NULL)',(last_mark[0],last_mark[2]))
                            last_mark = None
                        if e[3]>e[1]:
                            last_mark = (e[3],e[1],e[5])
            except websocket.WebSocketTimeoutException:
                now = clock()
            if now-last>10000:
                raise TimeoutError('no public events')
            if now>=ping+15000:
                sock.send('{"op":"ping"}')
                ping = now
            if now>=report_at:
                publish(root,db,replay,ring,now,cfg,retries)
                report_at = now+120000
    finally:
        sock.close()
        ring.flush(clock())


def start(root):
    root = Path(root)
    def worker():
        time.sleep(45)
        retries = 0
        while True:
            try:
                if shutil.disk_usage(root).free<RESERVE+LIMIT:
                    raise OSError('reserve')
                with closing(sqlite3.connect(root/'capture35.db',timeout=.4)) as db:
                    schema(db)
                    session(root,db,retries)
            except Exception as exc:
                retries += 1
                print('CAPTURE35_RETRY',type(exc).__name__,retries,flush=True)
                time.sleep(min(600,15*2**min(6,retries-1)))

    def settle():
        from minute_lab import public, PACER
        from public31 import defer
        while True:
            time.sleep(300)
            if not (root/'capture35.db').exists() or PACER.interval>.4 or defer(clock()):
                continue
            try:
                with closing(sqlite3.connect(root/'capture35.db',timeout=.3)) as db:
                    funding(db,clock(),public)
            except Exception as exc:
                print('FUNDING35_SKIP',type(exc).__name__,flush=True)
    threading.Thread(target=worker,daemon=True,name='events35').start()
    threading.Thread(target=settle,daemon=True,name='funding35').start()
