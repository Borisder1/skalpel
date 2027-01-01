"""BTCUSDT event-time research. Events are consumed in observed receipt order."""
from collections import Counter, OrderedDict, defaultdict
from math import floor, isfinite
from statistics import median

H = 3_600_000
DAY = 24*H
ARMS = ('A','B','C')
STRESS = ((1,1,False),(1,2,False),(1.5,3,True),(2,5,True))
LATENCY = 250
TTL = 5000


def costs(position, cashflows):
    """Fixed denominator, executable side of the book, signed funding per BTC."""
    p = position
    start,end = p['entry_ts'],p['exit_ts']
    sign = p['side']
    due = p['due']
    if due is None or (due and due<=end and due not in cashflows):
        return None
    carry = [sign*value for stamp,value in cashflows.items() if start<stamp<=end] if due else []
    gross = sign*(p['exit']-p['entry'])
    cash = p['exit']+p['entry']
    return [round((gross-cash*(p['fee']*f+p['slip']*s)/10000-
                   sum(map(abs,carry) if bad else carry))/p['risk'],8)
            for f,s,bad in STRESS]


def confirm(row, now):
    t,op,hi,lo,cl,volume = row
    if not (t%H==0 and t+H<=now and all(map(isfinite,row)) and
            0<lo<=min(op,cl)<=max(op,cl)<=hi and volume>=0):
        raise ValueError('invalid close')


class Engine:
    """One opportunity per UTC hour. Only the time of detection differs."""
    def __init__(self, market='linear', fee=5.5, slip=2., risk_usd=1.):
        if market not in ('linear','spot') or not (0<=fee<=100 and 0<=slip<=100 and 0<risk_usd<=100):
            raise ValueError('setup')
        self.market,self.fee,self.slip,self.risk = market,fee,slip,risk_usd
        self.bars = {}
        self.hours = {}
        self.ids = OrderedDict()
        self.counters = Counter()
        self.last = self.trade_ts = self.book_ts = self.seq = self.u = 0
        self.due = None if market=='linear' else 0
        self.since = None
        self.invalid = set()
        self.buffer = []

    def gap(self,reason,now):
        self.counters[reason] += 1
        self.invalid.add(now//H*H)
        for h in self.hours.values():
            h['bad'] = True
            h['active'] = None

    def context(self,t):
        end = t//(4*H)*(4*H)
        if any(s not in self.bars for s in [t-H,*range(end-4*H,end,H)]):
            return
        prev = self.bars[t-H]
        bars = [self.bars[s] for s in range(end-4*H,end,H)]
        op,cl = bars[0][1],bars[-1][4]
        side = int(cl>op)-int(cl<op)
        if self.market=='spot' and side<0:
            side = 0
        level = prev[2] if side==1 else prev[3]
        top,bot = max(b[2] for b in bars),min(b[3] for b in bars)
        return dict(t=t,side=side,level=level,hi=top,lo=bot,
                    risk=max(prev[2]-prev[3],.003*prev[4]),arms={},episodes=0,
                    vanished=0,active=None,first=None,low=None,high=None,
                    bad=t in self.invalid or self.since is None or self.since>t,
                    book={},n=0,volume=0.,closed=False,market=self.market)

    def signal(self,h,key,ts,now,price):
        if key in h['arms']:
            return
        side = h['side']
        size = h['hi']-h['lo']
        retrace = h['low'] if side>0 else h['high']
        ratio = ((h['hi']-retrace) if side>0 else (retrace-h['lo']))/size if size else -1
        bucket = floor(price/10)
        buy,sell = h['book'].get(bucket,(0.,0.))
        h['arms'][key] = dict(signal=ts,seen=now,side=side,price=price,risk=h['risk'],
            fee=self.fee,slip=self.slip,fib=.382<=ratio<=.618,
            footprint=bool(buy+sell and side*(buy-sell)>=.2*(buy+sell)),state='wait')

    def trade(self,ts,now,price,qty,buy,seq,uid):
        if not (0<price and 0<qty and isfinite(price+qty) and uid and buy in (0,1)):
            raise ValueError('trade')
        if uid in self.ids:
            self.counters['duplicate'] += 1
            return
        self.ids[uid] = None
        if len(self.ids)>16384:
            self.ids.popitem(last=False)
        if ts<self.trade_ts or seq<self.seq:
            self.gap('late_trade',now)
            return
        if seq and self.seq and seq>self.seq+1:
            # Cross sequence is shared. A jump is not proof of missing trades.
            self.counters['sequence_jumps'] += 1
        if self.trade_ts and ts-self.trade_ts>30000:
            self.gap('trade_silence',now)
        self.trade_ts,self.seq = ts,seq
        t = ts//H*H
        if t not in self.hours and ts-t<5000 and not self.context(t):
            if len(self.buffer)<10000:
                self.buffer.append((ts,price,qty,buy))
            else:
                self.gap('overflow',now)
            return
        self.observe(ts,now,price,qty,buy)

    def observe(self,ts,now,price,qty,buy):
        t = ts//H*H
        if t not in self.hours:
            h = self.context(t)
            if not h:
                self.counters['warmup_ticks'] += 1
                return
            self.hours[t] = h
        h = self.hours[t]
        if h['closed']:
            self.gap('after_close',now)
            return
        h['n'] += 1
        h['volume'] += qty
        h['low'] = min(h['low'] or price,price)
        h['high'] = max(h['high'] or price,price)
        cell = h['book'].setdefault(floor(price/10),[0.,0.])
        cell[0 if buy else 1] += qty
        if h['side']*(price-h['level'])>0:
            if h['active'] is None:
                h['active'] = ts
                h['episodes'] += 1
                if h['first'] is None:
                    h['first'] = ts
                self.signal(h,'B',ts,now,price)
            if ts-h['active']>=300000:
                self.signal(h,'C',ts,now,price)
        elif h['active'] is not None:
            h['vanished'] += 1
            h['active'] = None

    def close(self,row,now):
        confirm(row,now)
        t = row[0]
        if t in self.bars:
            if tuple(row)!=tuple(self.bars[t]):
                self.gap('revision',now)
            return
        self.bars[t] = row
        for stamp,price,qty,buy in self.buffer:
            if stamp//H*H==t+H:
                self.observe(stamp,now,price,qty,buy)
        self.buffer.clear()
        h = self.hours.get(t)
        if h is None:
            self.counters['unobserved_hours'] += 1
            return
        h['closed'] = True
        if abs(row[5]-h['volume'])>max(.000001,row[5]*.000001):
            h['bad'] = True
            self.counters['volume_mismatch'] += 1
        if h['side']*(row[4]-h['level'])>0:
            self.signal(h,'A',t+H,now,row[4])
        elif h['active'] is not None:
            h['vanished'] += 1
        h['active'] = None

    def quote(self,ts,now,bid,ask,bq,aq,u):
        if not (0<bid<=ask and min(bq,aq)>0 and isfinite(bid+ask+bq+aq)):
            raise ValueError('book')
        if ts<self.book_ts or u<self.u:
            self.gap('book_reset',now)
            self.u = self.book_ts = 0
            return
        if self.u and u>self.u+1:
            self.counters['update_jumps'] += 1
        if self.book_ts and ts-self.book_ts>6000:
            self.gap('book_silence',now)
        self.book_ts,self.u = ts,u
        for h in self.hours.values():
            if h['bad']:
                continue
            for p in h['arms'].values():
                side = p['side']
                if p['state']=='open':
                    mark = bid if side>0 else ask
                    move = side*(mark-p['entry'])/p['risk']
                    reason = 'stop' if move<=-1 else 'target' if move>=2 else 'time' if ts>=p['entry_ts']+55*60000 else None
                    if reason:
                        p.update(state='exit',trigger=now,trigger_ts=ts,reason=reason)
                    continue
                if p['state'] not in ('wait','exit'):
                    continue
                entering = p['state']=='wait'
                direction = side if entering else -side
                age = now-p.get('trigger',p['seen'])
                if age>TTL:
                    p['state'] = 'missing'
                elif age>=LATENCY and ts>=max(p.get('trigger',p['seen']),
                                                  p.get('trigger_ts',p['signal']))+LATENCY:
                    price,size = (ask,aq) if direction>0 else (bid,bq)
                    if size*p['risk']<self.risk:
                        p['state'] = 'thin'
                    elif entering:
                        due = self.due
                        if due and due<=ts:
                            due = None
                        p.update(state='open',entry=price,entry_ts=ts,due=due)
                    else:
                        p.update(state='done',exit=price,exit_ts=ts)

    def push(self,event):
        kind,ts,now,*v = event
        if self.since is None:
            self.since = now
        if now<self.last:
            raise ValueError('receipt order')
        if self.last and now-self.last>10000:
            self.gap('stream_silence',now)
        self.last = now
        if kind=='gap':
            self.gap(v[0],now)
            self.u = self.seq = self.book_ts = self.trade_ts = 0
            self.due = None if self.market=='linear' else 0
            return
        if kind=='seed':
            confirm(v,now)
            if v[0] in self.bars or self.hours:
                raise ValueError('seed after start')
            self.bars[v[0]] = v
            return
        if not -500<=now-ts<=5000:
            self.gap('lag',now)
            return
        self.counters[kind] += 1
        if kind=='trade':
            self.trade(ts,now,*v)
        elif kind=='book':
            self.quote(ts,now,*v)
        elif kind=='close':
            self.close(v,now)
        elif kind=='funding' and self.market=='linear':
            due,rate,mark = v
            if due>ts and isfinite(rate+mark) and mark>0:
                self.due = due
        else:
            raise ValueError('kind')

    def drain(self,now):
        for t in sorted(self.hours):
            if now<t+2*H:
                continue
            h = self.hours.pop(t)
            del h['book']
            h['bad'] |= not h['closed'] or any(p['state']!='done' for p in h['arms'].values())
            yield h
        self.bars = {k:v for k,v in self.bars.items() if k>=now-10*H}
        self.invalid = {k for k in self.invalid if k>=now-3*H}


def benchmark(hours, cashflows, flag=None, direction=None):
    """Each A/B/C comparison and ablation uses the same eligible hours."""
    samples = []
    skipped = Counter()
    for h in hours:
        if direction and direction!=h['side']:
            continue
        if h['bad'] or not h['closed']:
            skipped['bad'] += 1
            continue
        paths = {k:costs(p,cashflows) for k,p in h['arms'].items()}
        if any(x is None for x in paths.values()):
            skipped['funding'] += 1
            continue
        samples.append((h,paths))
    result = {}
    for key in ARMS:
        trades,lead = [],[]
        lost = 0
        for h,paths in samples:
            p = h['arms'].get(key)
            if not p or (flag and not p[flag]):
                continue
            trades.append((p['exit_ts'],paths[key]))
            if 'A' not in paths:
                lost += 1
            else:
                lead.append((h['t']+H-p['signal'])/60000)
        trades.sort()
        result[key] = metrics(trades,len(samples),lost,lead)
    return dict(hours=len(samples),excluded=dict(skipped),models=result)


def metrics(trades,n,lost,lead):
    total = peak = dd = win = loss = 0.
    for _,v in trades:
        total += v[0]
        peak = max(peak,total)
        dd = max(dd,peak-total)
        win += max(0,v[0])
        loss += max(0,-v[0])
    count = len(trades)
    return dict(n=count,expectancy=[round(sum(v[i] for _,v in trades)/count,7)
                for i in range(4)] if count else None,
                per=round(total/n,7) if n else None,dd=round(dd,6),
                pf=round(win/loss,6) if loss else None,
                lost=lost,vanished=lost/count if count else None,
                lead_min=median(lead) if lead else None)
