"""BTC returns following first receipt, independent of order activity."""
import hashlib
from context38 import F,DAY,M
from lab38 import read
from study39 import stats,write
import json

HORIZONS = (5,15,30,60,240)


def update(root,news,bars,now):
    old = read(root,'events39.json')
    events = {k:e for k,e in old.get('events',{}).items() if now-e['seen']<(7 if 'depth' in e else 35)*DAY}
    for source,data in news.items():
        for stamp,title,seen,tag in data['items']:
            if not 0<=now-seen<=DAY or not 0<=seen-stamp<=6*60*M:
                continue
            key = hashlib.sha256(f'{source}:{stamp}:{title}'.encode()).hexdigest()[:24]
            events.setdefault(key,dict(seen=seen,published=stamp,kind=tag,returns={}))
    depth = read(root,'depth39.json')
    if depth and 0<=now-depth['time']<=10000:
        key = 'flow/'+str(now//F)
        level = depth['imbalance']
        group = 'bid' if level>.25 else 'ask' if level<-.25 else 'neutral'
        events.setdefault(key,dict(seen=now,kind=group,depth=depth,returns={}))
    prices = {t:o for t,o,*_ in bars if t+F<=now}
    groups = {}
    gaps = 0
    for event in events.values():
        t = (event['seen']//F+1)*F
        labels = [event['kind']]
        flow = event.get('depth')
        if flow:
            labels.extend('wall_'+s for s in set(flow['walls']))
            if flow['complete']:
                if flow['long']>flow['short']:
                    labels.append('liq_long')
                elif flow['short']>flow['long']:
                    labels.append('liq_short')
        for minutes in HORIZONS:
            h = str(minutes)
            end = t+minutes*M
            if h not in event['returns'] and end+F<=now:
                if not all(i in prices for i in range(t,end+F,F)):
                    gaps += 1
                    continue
                event['returns'][h] = round(10000*(prices[end]/prices[t]-1),4)
            if h in event['returns']:
                for name in labels:
                    groups.setdefault(name,{}).setdefault(h,[]).append(event['returns'][h])
    results = {k:{h:stats(a) for h,a in g.items()} for k,g in groups.items()}
    snapshot = dict(asof=now,n=len(events),gaps=gaps,groups=results)
    write(root,'events39',dict(snapshot,events=events))
    print('EVENTS39',json.dumps(dict(asof=now,n=len(events),gaps=gaps,
          completed60={k:g['60']['n'] for k,g in results.items() if '60' in g})),flush=True)
