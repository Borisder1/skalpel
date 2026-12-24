"""Observational features. Inputs must end at a closed M15 candle."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from statistics import fmean
from collections import defaultdict
import json
import math
from strategy_diagnostics import M15

LONDON, NY = ZoneInfo('Europe/London'), ZoneInfo('America/New_York')


def session(stamp):
    now = datetime.fromtimestamp(stamp/1000,timezone.utc)
    def active(zone):
        local = now.astimezone(zone)
        return local.weekday()<5 and 8<=local.hour<16
    london,ny = active(LONDON),active(NY)
    return 'OVERLAP' if london and ny else 'LONDON' if london else 'NY' if ny else 'OFF'


def opening_retest(closed):
    """First-hour range break followed by retest in the next two local hours."""
    found = {}
    if len(closed)<14:
        return found
    ts,o,h,l,c = closed[-1][:5]
    for zone,name in ((LONDON,'FX21_LONDON'),(NY,'FX21_NY')):
        local=datetime.fromtimestamp(ts/1000,zone)
        if local.weekday()>=5 or not 9<=local.hour<11:
            continue
        start=int(local.replace(hour=8,minute=0,second=0,microsecond=0).timestamp()*1000)
        window=[b for b in closed if start<=b[0]<=ts]
        if len(window)<6 or [b[0] for b in window]!=list(range(start,ts+M15,M15)):
            continue
        top=max(b[2] for b in window[:4])
        bottom=min(b[3] for b in window[:4])
        prev=window[-2][4]
        if prev>top and bottom<l<=top<c and c>o:
            found[name]=1
        elif prev<bottom and top>h>=bottom>c and c<o:
            found[name]=-1
    return found


def features(closed, side):
    rows=closed[-65:]
    sign={'LONG':1,'SHORT':-1}[side]
    if len(rows)!=65 or any(b[0]-a[0]!=M15 for a,b in zip(rows,rows[1:])):
        raise ValueError('incomplete history')
    for t,o,h,l,c,v in rows:
        if not (all(map(math.isfinite,(t,o,h,l,c,v))) and t%M15==0
                and 0<l<=min(o,c)<=max(o,c)<=h and v>=0):
            raise ValueError('invalid bar')
    ts,o,h,l,c,v=rows[-1]
    tr=[max(b[2]-b[3],abs(b[2]-a[4]),abs(b[3]-a[4])) for a,b in zip(rows,rows[1:])]
    atr=fmean(tr[-15:-1])
    vol=fmean(r[5] for r in rows[-21:-1])
    if not atr>0 or not vol>0 or h==l:
        raise ValueError('flat market')
    # No current/previous candle enters the reference range.
    prior=rows[-26:-2]
    top,bottom=max(r[2] for r in prior),min(r[3] for r in prior)
    prev=rows[-2]
    level,other=(top,bottom) if sign>0 else (bottom,top)
    edge,back=(h,l) if sign>0 else (l,h)
    prev_back=prev[3] if sign>0 else prev[2]
    prior_break=sign*(prev[4]-level)>0
    failed=prior_break and sign*(c-level)<=0
    wick=sign*(edge-level)>0 and sign*(c-level)<=0
    swept=sign*(prev_back-other)<0 and bottom<prev[4]<top
    confirmed=swept and sign*(c-(prev[2] if sign>0 else prev[3]))>0 and sign*(c-o)>0
    breakout=sign*(c-level)>.1*atr and sign*(c-o)>0
    movement=c-rows[-21][4]
    travel=sum(abs(b[4]-a[4]) for a,b in zip(rows[-21:-1],rows[-20:]))
    efficiency=abs(movement)/travel if travel else 0
    shock=tr[-1]>=2.5*atr or atr>=1.8*fmean(tr[:-15])
    regime='SHOCK' if shock else ('UP' if movement>0 else 'DOWN') if efficiency>=.35 and abs(movement)>=atr else 'RANGE'
    aligned=regime==('UP' if sign>0 else 'DOWN')
    close_strength=sign*(c-back)/(h-l)
    rv=v/vol
    structure=confirmed if regime=='RANGE' else aligned and breakout
    points=20*int(close_strength>=.65)+15*int(rv>=1.1)+15*int(sign*(c-o)>.25*atr)
    points+=25*int(confirmed)+15*int(aligned)+10*int(breakout)
    points-=25*int(wick or failed)+25*int(shock)
    score=max(0,min(100,points))
    passes=bool(structure and score>=60 and not (failed or wick or shock))
    return dict(asof=int(ts+M15),regime=regime,score=int(score),passed=passes,
                failed_break=bool(failed),wick_reject=bool(wick),swept=bool(swept),
                confirmed=bool(confirmed),breakout=bool(breakout),rv=round(rv,3),
                efficiency=round(efficiency,3))


def stats(vals):
    return dict(n=len(vals),mean=round(fmean(vals),5) if vals else None,
                wins=sum(int(v>0) for v in vals))


def forward(file,fx=False):
    """Compare stored funded M1 trials. Refuse to infer missing historical scores."""
    from review20 import read
    groups=defaultdict(list)
    counts=defaultdict(int)
    rows=read(file,"""SELECT s.start,s.gate,s.context,s.side,t.result FROM samples s
        LEFT JOIN trials19 t USING(symbol,birth,side)
        ORDER BY s.start DESC,s.symbol,s.birth LIMIT 1500""")
    for row in rows:
        try:
            side=row['side']
            ctx=json.loads(row['context'])
            feat=ctx.get('entry21')
            if fx:
                keys=['session/'+session(row['start'])+'/'+side, 'model/'+row['gate']+'/'+side]
            else:
                keys=['baseline/'+side]
                if side=='SHORT':
                    keys.append('short_gate/'+row['gate'])
            if feat and feat['asof']==row['start']-M15:
                keys.extend(['grade/'+side+('/pass' if feat['passed'] else '/skip'),
                             'regime/'+feat['regime']+'/'+side])
                keys.extend(k+'/'+side for k in ('failed_break','confirmed','wick_reject') if feat[k])
                counts['scored']+=1
            if row['result'] is None:
                counts['unresolved']+=1
                continue
            trial=json.loads(row['result'])['trials']['market']['1.65']
            v=float(trial['budget_r'])
            if not math.isfinite(v):
                raise ValueError()
            if trial['ambiguous']:
                counts['ambiguous']+=1
                continue
            for k in keys:
                groups[k].append(v)
        except (ValueError,TypeError,KeyError,AttributeError):
            counts['invalid']+=1
    return dict(rows=len(rows),counts=dict(counts),groups={k:stats(v) for k,v in groups.items()})
