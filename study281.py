"""Fixed M15 hypotheses. Only closed public candles, no order or network interface."""
from datetime import datetime, timezone
from math import sqrt
from zoneinfo import ZoneInfo

from replay194 import STEP

LONDON = ZoneInfo('Europe/London')
RULES = ('channel20', 'newton', 'fib', 'sweep', 'bb_rsi', 'london', 'atr_band')
HOLD = 16


def newton(a,b,c):
    """One equally spaced step, degree two, from the last three block averages."""
    return c + (c-b) + ((c-b)-(b-a))


def london(rows,i):
    # First close outside the completed 08:00–09:00 range, through noon local time.
    dt=datetime.fromtimestamp(rows[i][0]/1000,LONDON)
    if dt.weekday()>=5 or not 9<=dt.hour<12:
        return 0
    start=i-4*(dt.hour-8)-dt.minute//15
    opening=rows[start:start+4]
    high=max(r[2] for r in opening)
    low=min(r[3] for r in opening)
    if any(not low<=r[4]<=high for r in rows[start+4:i]):
        return 0
    close=rows[i][4]
    return int(close>high)-int(close<low)


def signals(rows,i):
    """Input is validated, continuous M15 data. This function sees nothing past i."""
    if i<32:
        raise ValueError('warmup')
    _,o,h,l,c,_=rows[i]
    prev=rows[i-32:i]
    closes=[r[4] for r in prev]
    atr=sum(max(r[2],p[4])-min(r[3],p[4]) for p,r in zip(prev[-15:-1],prev[-14:]))/14
    found={}
    if atr<=0:
        return found,atr
    hi=max(r[2] for r in prev[-20:])
    lo=min(r[3] for r in prev[-20:])
    if c>hi or c<lo:
        side=1 if c>hi else -1
        found['channel20']=side
        a,b,d=(sum(closes[j:j+4])/4 for j in (20,24,28))
        if side*(newton(a,b,d)-d)>0:
            found['newton']=side
    elif lo<c<hi and not (h>hi and l<lo):
        if l<lo and c>o:
            found['sweep']=1
        if h>hi and c<o:
            found['sweep']=-1

    peak=max(range(32),key=lambda j:prev[j][2])
    trough=min(range(32),key=lambda j:prev[j][3])
    top,bot=prev[peak][2],prev[trough][3]
    span=top-bot
    if span>=4*atr and peak!=trough:
        if peak>trough and top-.618*span<=l<=top-.382*span<c and c>o:
            found['fib']=1
        if peak<trough and bot+.618*span>=h>=bot+.382*span>c and c<o:
            found['fib']=-1

    mid=sum(closes[-20:])/20
    width=2*sqrt(sum((x-mid)**2 for x in closes[-20:])/20)
    diffs=[b-a for a,b in zip(closes[-14:],closes[-13:]+[c])]
    total=sum(map(abs,diffs))
    rsi=100*sum(max(x,0) for x in diffs)/total if total else 50.
    if width>0 and c<mid-width and rsi<30:
        found['bb_rsi']=1
    if width>0 and c>mid+width and rsi>70:
        found['bb_rsi']=-1

    if l<mid-2*atr<c<mid and c>o:
        found['atr_band']=1
    if h>mid+2*atr>c>mid and c<o:
        found['atr_band']=-1
    side=london(rows,i)
    if side:
        found['london']=side
    return found,atr


def evaluate(rows,fx,start,trade,summary,active):
    """Separate historical partitions from the persistent launch boundary."""
    end=len(rows)
    cut=next((i for i,r in enumerate(rows) if r[0]>=start),end)
    edges=(0,cut//2,cut*3//4,cut,end)
    parts={}
    for part,first,last in zip(('first','middle','recent','forward'),edges,edges[1:]):
        samples={k:[] for k in RULES}
        free={}
        for i in range(max(32,first),last-HOLD):
            if fx and not active(rows[i][0]+STEP):
                continue
            found,atr=signals(rows,i)
            if not found:
                continue
            risk=max(1.5*atr,rows[i+1][1]*(.0008 if fx else .003))
            for name,side in found.items():
                # Newton is a strict subset of the same channel opportunities.
                if name=='newton' or i<free.get(name,0):
                    continue
                outcome=trade(rows,i,side,risk,2,HOLD,.00075)
                if outcome is not None:
                    free[name]=i+HOLD
                    samples[name].append(outcome)
                    if name=='channel20' and 'newton' in found:
                        samples['newton'].append(outcome)
        parts[part]={k:summary(v) for k,v in samples.items()}
    return dict(start=start,first=rows[0][0],end=rows[-1][0]+STEP,
                fresh=end-cut,parts=parts)


def pool(studies,parts=('first','middle','recent','forward')):
    """Trade-count weighting. Instruments may share market shocks."""
    result={}
    for part in parts:
        result[part]={}
        for name in RULES:
            items=[s['parts'][part][name] for s in studies if s['parts'][part][name]['n']]
            n=sum(t['n'] for t in items)
            def weighted(key):
                return round(sum(t['n']*t[key] for t in items)/n,5) if n else None
            result[part][name]=dict(n=n,mean=weighted('mean'),double=weighted('double'),
                                    amb=sum(t['amb'] for t in items),markets=len(items),
                                    positive=sum(t['double']>0 for t in items),
                                    worst_dd=max((t['dd'] for t in items),default=None))
    return result


def group(report,start):
    groups={}
    for label in ('crypto','fx'):
        studies=[]
        for symbol,row in report['research'].items():
            if (symbol in report['fx'])!=(label=='fx'):
                continue
            study=row.get('local_ml',{}).get('research281')
            if study and study['start']==start:
                studies.append(study)
        if studies:
            groups[label]=dict(count=len(studies),through=min(s['end'] for s in studies),
                               latest=max(s['end'] for s in studies),
                               fresh=sum(s['fresh'] for s in studies),
                               parts=pool(studies))
    return dict(start=start,groups=groups)


def stamp(ms):
    return datetime.fromtimestamp(ms/1000,timezone.utc).strftime('%d.%m.%Y %H:%M')


def render(lab,forward):
    record=lab.get('study281',{})
    if not record.get('groups'):
        return 'V28.1 · очікуємо архіви M15'
    part='forward' if forward else 'recent'
    title='Нові свічки від ' if forward else 'Остання чверть історії до '
    lines=['V28.1 · '+title+stamp(record['start'])+' UTC',
           'M15 · симуляція · угоди · R / подвійні витрати · ринків у плюсі після стресу']
    for label,g in record['groups'].items():
        lines.append(f"{label} · {g['count']} інстр. · кінці архівів {stamp(g['through'])} — {stamp(g['latest'])} UTC")
        if forward:
            lines.append(f"Нових M15 сумарно {g['fresh']}")
        for k,r in g['parts'][part].items():
            if not r['n']:
                lines.append(k+' · 0')
                continue
            lines.append(f"{k} · {r['n']} · {r['mean']:+.3f} / {r['double']:+.3f} · {r['positive']}/{r['markets']}")
    lines.append('Наступне відкриття, до 16 свічок. Без funding. Оновлення за архівом. Без ордерів.')
    return '\n'.join(lines)
