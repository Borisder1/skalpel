"""Frozen post-observation opportunities. No claim about pre-observation fills."""
from statistics import mean
from context38 import DAY,F,H


def schedule(events,sym,data,manual,now):
    # First open strictly after receipt, never the closing price used to decide.
    start=(now//F+1)*F
    def add(key,side,entry):
        if key in events:
            return
        events[key]=dict(sym=sym,seen=now,start=start,side=side,entry=entry,
            decision=data['side'],reason=data['reason'],model=data['model'],
            regime=(data['frames'].get('H1') or {}).get('trend'),
            flow=data.get('flow'),calendar=data.get('calendar'),news=data.get('news',[]))
    for k,row in manual.items():
        p=row['position']
        if p['symbol']==sym:
            add('manual/'+k+'/'+str(row['first']),p['side'],p['entry'])
    if sym=='BTCUSDT' and data['model']:
        bucket=now//H
        if not any(x['sym']==sym and not x['entry'] and now-x['seen']<H for x in events.values()):
            add('btc/'+str(bucket),0,None)


def settle(events,sym,bars,now):
    prices={b[0]:b[1] for b in bars if b[0]+F<=now}
    for x in events.values():
        t=x['start']
        if x['sym']!=sym or 'out' in x or now<t+H+F:
            continue
        if not all(i in prices for i in range(t,t+H+F,F)):
            x['gap']=True
            continue
        x.pop('gap',None)
        end=prices[t+H]
        moves=[round(10000*(end/prices[t+j*F]-1),5) for j in range(3)]
        def leg(side,i):
            return round(side*moves[i]-15,5) if side else 0
        out=dict(move=moves[0],bot=leg(x['decision'],0))
        if x['side']:
            out.update(manual=leg(x['side'],0),wait1=leg(x['side'],1),wait2=leg(x['side'],2))
        if x['model']:
            out['brier']=(x['model']['up']-int(moves[0]>0))**2
        x['out']=out


def summarize(events):
    def group(group):
        done=[x['out'] for x in group if 'out' in x]
        result=dict(n=len(done),total=len(group),gaps=sum(bool(x.get('gap')) for x in group))
        for name in ('manual','bot','wait1','wait2','brier'):
            a=[x[name] for x in done if name in x]
            if a:
                result[name]=round(mean(a),6)
        diffs=[v['manual']-v['bot'] for v in done if 'manual' in v]
        if diffs:
            result['advantage']=round(mean(diffs),5)
            result['without_best']=round(mean(sorted(diffs)[:-1]),5) if len(diffs)>1 else None
        return result
    manual=[x for x in events.values() if x['entry']]
    return dict(manual=group(manual),btc=group([x for x in events.values() if not x['entry']]),
                regime={str(k):group([x for x in manual if x['regime']==k]) for k in (-1,0,1)})
