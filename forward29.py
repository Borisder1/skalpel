"""Incremental replay of the V28.1 rules from the original persistent boundary."""
from contextlib import closing
from datetime import datetime,timezone
import json
import sqlite3

import engine24
from replay194 import STEP, _validated
from study281 import RULES, HOLD, signals, pool

DAY=86400000
TRIAL=90*DAY


def blank(start):
    return dict(next=start,free={},end=start,stats={k:dict(n=0,total=0.,cost=0.,amb=0,peak=0.,
                dd=0.,wins=0) for k in RULES})


def advance(state,rows,fx,start):
    """Update a contiguous prefix. A gap never resets the reservation clock."""
    if not rows:
        return
    bars=_validated(rows)
    if bars[0][0]!=state['next']-32*STEP:
        raise ValueError('missing warmup')
    if bars[-1][0]+STEP<state['end']:
        return
    for i in range(32,len(bars)-HOLD):
        t=bars[i][0]
        if t!=state['next'] or t<start or t+HOLD*STEP>=start+TRIAL:
            raise ValueError('unexpected horizon')
        state['next']=t+STEP
        if fx and not engine24.active(t+STEP):
            continue
        found,atr=signals(bars,i)
        for k,side in found.items():
            if k=='newton' or state['free'].get(k,0)>t:
                continue
            risk=max(1.5*atr,bars[i+1][1]*(.0008 if fx else .003))
            result=engine24.trade(bars,i,side,risk,2,HOLD,.00075)
            if result is None:
                continue
            state['free'][k]=t+HOLD*STEP
            r,cost,both=result
            keys=(k,'newton') if k=='channel20' and 'newton' in found else (k,)
            for name in keys:
                a=state['stats'][name]
                a['n']+=1
                a['total']+=r
                a['cost']+=cost
                a['amb']+=int(both)
                a['wins']+=int(r>0)
                a['peak']=max(a['peak'],a['total'])
                a['dd']=max(a['dd'],a['peak']-a['total'])
    state['end']=max(start,bars[-1][0]+STEP)


def snapshot(state):
    result={}
    for k,a in state['stats'].items():
        n=a['n']
        result[k]=dict(n=n,mean=round(a['total']/n,5) if n else None,
                       double=round((a['total']-a['cost'])/n,5) if n else None,
                       amb=a['amb'],wins=a['wins'],dd=round(a['dd'],4))
    return dict(parts={'forward':result})


def archive(root,symbol,fx,latest,first,end):
    file=root/('fx23.db' if fx else 'archive21.db')
    key='sym' if fx else 'symbol'
    by_time={}
    if file.exists():
        with closing(sqlite3.connect(file.resolve().as_uri()+'?mode=ro',uri=True,timeout=.25)) as db:
            by_time={r[0]:r for r in db.execute(
                f'SELECT t,o,h,l,c,v FROM bars WHERE {key}=? AND t>=? AND t<? ORDER BY t',
                (symbol,first,end))}
    for r in latest:
        if first<=r[0]<end:
            by_time.setdefault(r[0],r)
    rows=[]
    for stamp in range(first,end,STEP):
        if stamp not in by_time:
            break
        rows.append(by_time[stamp])
    return rows


def decision(r,elapsed,complete):
    # Schedule a review only. No account or model configuration is touched.
    if not complete or elapsed<30*DAY or r['n']<100 or r['markets']<3:
        return 'COLLECT'
    if r['double']<=0 or 2*r['positive']<=r['markets']:
        return 'REJECT'
    return 'REVIEW'


def update(root,candles,bucket,fx):
    from history21 import UNIVERSE
    start=int((root/'start281').read_text())
    if start<=0 or start%STEP or bucket%STEP or start>bucket+STEP:
        raise ValueError('boundary')
    path=root/'progress29.json'
    book=json.loads(path.read_text()) if path.exists() else dict(start=start,items={})
    if book['start']!=start:
        raise ValueError('boundary changed')
    if fx:
        book['fx']=list(fx)
    else:
        fx=book.get('fx',[])
        if not fx and (root/'research24.json').exists():
            fx=json.loads((root/'research24.json').read_text()).get('fx',[])
    end=min(bucket,start+TRIAL)
    report=dict(start=start,asof=bucket,groups={})
    for label,symbols in [('crypto',UNIVERSE),('fx',fx)]:
        if not symbols:
            continue
        items=[]
        for symbol in symbols:
            state=book['items'].setdefault(symbol,blank(start))
            if state['end']<end:
                try:
                    live=candles.get(symbol[:-4]+'/USDT:USDT',[]) if label=='crypto' else []
                    rows=archive(root,symbol,label=='fx',live,state['next']-32*STEP,end)
                    advance(state,rows,label=='fx',start)
                except (ValueError,TypeError,IndexError,sqlite3.Error) as exc:
                    print('HISTORY29_SKIP',symbol,type(exc).__name__)
            items.append(state)
        models=pool([snapshot(s) for s in items],parts=('forward',))['forward']
        through=min(s['end'] for s in items)
        lag=[symbol for symbol,s in zip(symbols,items) if s['end']<end]
        for r in models.values():
            r['decision']=decision(r,through-start,not lag)
        report['groups'][label]=dict(through=through,lag=lag,count=len(items),
                                      fresh=sum((s['end']-start)//STEP for s in items),models=models)
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(book,allow_nan=False))
    tmp.replace(path)
    return report


def render(report):
    def utc(t):
        return datetime.fromtimestamp(t/1000,timezone.utc).strftime('%d.%m %H:%M')
    lines=['V29 · нові M15 від '+utc(report['start'])+' UTC · 90 днів',
           'Кількість · R / подвійні витрати · ринків у плюсі після стресу']
    for label,g in report['groups'].items():
        lines.append(f"{label} · свічок сумарно {g['fresh']} · спільні дані до {utc(g['through'])} UTC")
        if g['lag']:
            lines.append('Очікуємо архіви '+', '.join(g['lag']))
        for k,r in g['models'].items():
            value=f"{r['mean']:+.3f} / {r['double']:+.3f} · {r['positive']}/{r['markets']}" if r['n'] else '—'
            lines.append(f"{k} · {r['n']} · {value} · {r['decision']}")
    return '\n'.join(lines+['Симуляція. Без автоматичної зміни правил.'])
