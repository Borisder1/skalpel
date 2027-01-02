"""Small public data job independent of order eligibility, on shared rate limits."""
import json
from pathlib import Path
import re
import threading
import time

from context38 import F,H,DAY,parse,inspect,link
import pressure38
import feeds38
import study38
import public31
from market_transport import PACER

BTC='BTCUSDT'
CROSS=('CLUSDT','EURUSDUSDT','GBPUSDUSDT','USDJPYUSDT')


def clock():
    return int(time.time()*1000)


def read(root,name):
    try:
        return json.loads((root/name).read_text())
    except (OSError,ValueError):
        return {}


def manual_now(root,now):
    snapshot=read(root,'manual37.json')
    return snapshot.get('rows',{}) if 0<=now-snapshot.get('time',0)*1000<=60000 else {}


def quiet():
    return not public31.defer(clock()) and PACER.pause<=time.monotonic() and time.monotonic()-PACER.last_limit>60


def fetch(sym,step,end):
    from minute_lab import public
    if not quiet():
        raise TimeoutError('busy')
    interval,count={F:('5',1000),H:('60',800),DAY:('D',120)}[step]
    data=public('kline',dict(category='linear',symbol=sym,interval=interval,end=end-1,limit=count))
    return parse(data,step,end)


class Lab:
    def __init__(self,root):
        self.root=Path(root)
        file=self.root/'context38.json'
        old=json.loads(file.read_text()) if file.exists() else {}
        self.events=old.get('events',{})
        self.news=old.get('news',{})
        self.cache={}
        self.next={}
        self.errors={}


    def load(self,sym,step,end):
        k=(sym,step)
        rows=self.cache.get(k,[])
        if rows and rows[-1][0]+step==end:
            return rows
        label=sym+'/'+str(step)
        if self.next.get(k,0)<=clock() and quiet():
            self.next[k]=clock()+120000
            try:
                rows=fetch(sym,step,end)
                self.cache[k]=rows
                self.next.pop(k,None)
                self.errors.pop(label,None)
                return rows
            except Exception as exc:
                self.errors[label]=type(exc).__name__
            finally:
                time.sleep(2)
        return []

    def sources(self):
        for name,fn in [('bybit',feeds38.bybit),('fed',feeds38.fed)]:
            if self.next.get(name,0)>clock() or not quiet():
                continue
            self.next[name]=clock()+900000
            try:
                items=fn()
                self.news[name]=feeds38.collect(name,items,clock(),self.news.get(name,{}))
                self.errors.pop(name,None)
            except Exception as exc:
                self.errors[name]=type(exc).__name__
            time.sleep(2)

    def update(self):
        from fx_signals import cached_events
        from forecast32 import context
        self.sources()
        now=clock()
        end=now//F*F
        manual=manual_now(self.root,now)
        selected=sorted({x['position']['symbol'] for x in manual.values()}-{BTC})
        waiting=sorted({x['sym'] for x in self.events.values()
                        if 'out' not in x and now-x['seen']<2*DAY}-{BTC}-set(selected))
        covered=[BTC]+selected[:4]
        allowed=set(covered+waiting[:2]+list(CROSS))
        self.cache={k:v for k,v in self.cache.items() if k[0] in allowed}
        self.events={k:x for k,x in self.events.items() if now-x['seen']<90*DAY or
                     any(k=='manual/'+key+'/'+str(item['first']) for key,item in manual.items())}
        cards={}
        for sym in covered+waiting[:2]:
            if not re.fullmatch('[A-Z0-9]{1,28}USDT',sym):
                continue
            five=self.load(sym,F,end)
            if not five:
                continue
            study38.settle(self.events,sym,five,clock())
            if sym not in covered:
                continue
            hourly=self.load(sym,H,end//H*H)
            daily=self.load(sym,DAY,end//DAY*DAY)
            if clock()//F*F!=end:
                break
            info=inspect(five,hourly,daily,end)
            tape=read(self.root,'tape29.json')
            if tape.get('connected') and 0<=clock()-tape['asof']<120000:
                info['flow']=tape['crypto'].get(sym)
            gate,event=context(sym,False,clock(),clock()+H,cached_events())
            info.update(calendar=gate,event=event,news=feeds38.tags(self.news,sym,clock()))
            if gate!='CLEAR' and info['side']:
                info.update(reason=gate,side=0)
            seen=clock()
            if seen//F*F!=end:
                continue
            study38.schedule(self.events,sym,info,manual_now(self.root,seen),seen)
            cards[sym]=info
        if BTC in cards:
            try:
                import events39
                events39.update(self.root,self.news,self.cache[BTC,F],clock())
            except Exception as exc:
                print('EVENTS39_WAIT',type(exc).__name__,flush=True)
        links={}
        btc=self.cache.get((BTC,H),[])
        he=end//H*H
        if btc and btc[-1][0]+H==he:
            for other in CROSS:
                otherbars=self.load(other,H,he)
                if otherbars:
                    links[other]=link(btc,otherbars,he)
        state=dict(now=clock(),end=end,cards=cards,cross=links,news=self.news,
                   errors=self.errors,manual=len(selected),events=self.events,
                   results=study38.summarize(self.events),api=pressure38.report())
        tmp=self.root/'context38.tmp'
        tmp.write_text(json.dumps(state,allow_nan=False,separators=(',',':')))
        tmp.replace(self.root/'context38.json')
        print('CONTEXT38',json.dumps(dict(end=end,assets=len(cards),btc=cards.get(BTC),
               cross=links,feeds={k:len(v['items']) for k,v in self.news.items()},
               issues=list(self.errors.values())[:10],results=state['results']),separators=(',',':')),flush=True)
        print('API38',json.dumps(state['api'],separators=(',',':')),flush=True)


def start(root):
    def worker():
        time.sleep(15)
        lab=None
        while True:
            try:
                if lab is None:
                    lab=Lab(root)
                if quiet():
                    lab.update()
                    time.sleep(90)
                else:
                    time.sleep(15)
            except Exception as exc:
                print('CONTEXT38_WAIT',type(exc).__name__,flush=True)
                time.sleep(90)
    threading.Thread(target=worker,daemon=True,name='context38').start()
