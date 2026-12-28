"""Fixed hypothetical M1 experiments and independent Demo deterioration checks."""
from collections import defaultdict
from math import isfinite
from statistics import fmean

from study29 import DAY, spaced, mean

MAX_FRICTION=.20


def path(rows,side,distance,target,rates,fee,spread):
    """Stop wins a same-bar tie. Both paths share the entry, absolute target and horizon."""
    sign={'LONG':1,'SHORT':-1}[side]
    entry=rows[0][1]
    stop=entry-sign*distance
    if min(stop,target,distance,entry)<=0 or not isfinite(stop+target+distance+spread):
        raise ValueError('geometry')
    carry=0.
    ambiguous=False
    for i,(ts,o,h,l,c) in enumerate(rows):
        if i:
            carry+=sign*o*rates.get(ts,0.)
        if sign*(o-stop)<=0:
            end=o
            break
        if sign*(o-target)>=0:
            end=target
            break
        hit=sign*((l if sign==1 else h)-stop)<=0
        win=sign*((h if sign==1 else l)-target)>=0
        if hit or win:
            ambiguous=hit and win
            end=stop if hit else target
            break
    else:
        end=c
    budget=distance+(entry+stop)*fee+spread
    cost=(entry+end)*fee+spread
    gross=sign*(end-entry)-carry
    # Planned round trip at the entry price. Never use eventual exit costs to select a trade.
    friction=(2*entry*fee+spread)/distance
    return dict(r=(gross-cost)/budget,double=(gross-2*cost)/budget,amb=ambiguous,
                price=sign*(end-entry)/budget,charges=cost/budget,carry=carry/budget,
                friction=friction,keep=friction<=MAX_FRICTION)


def sample(symbol,start,side,stop,ctx,regime,rows,rates,fx=False):
    # lab28 already validated all 480 minute bars and economic inputs.
    if len(rows)!=480 or rows[0][0]!=start:
        raise ValueError('time')
    sign={'LONG':1,'SHORT':-1}[side]
    entry=rows[0][1]
    risk=sign*(entry-stop)
    atr=float(ctx['atr'])
    if not (risk>0 and atr>0 and isfinite(atr+risk)):
        raise ValueError('risk')
    group=regime if regime in ('SHOCK','RANGE','UP','DOWN') else 'UNKNOWN'
    mult={'SHOCK':2.,'RANGE':1.25}.get(group,1.5)
    distance=max(.75*risk,min(1.5*risk,mult*atr))
    target=entry+sign*2*risk
    spread=float(ctx['spread_pips'])*(.01 if ctx.get('yen') else .0001) if fx else 0
    if spread<0:
        raise ValueError('spread')
    args=target,rates,.00065 if fx else .00075,spread
    base=path(rows,side,risk,*args)
    alt=path(rows,side,distance,*args)
    return dict(symbol=symbol,start=start,side=side,group=group,base=base,adaptive=alt)


def segment(rows):
    by_day=defaultdict(list)
    for r in rows:
        by_day[r['start']//DAY].append(r['base']['r'])
    negative=sum(fmean(a)<0 for a in by_day.values())
    result=mean([r['base']['r'] for r in rows])
    status='COLLECT'
    if len(rows)>=30 and len(by_day)>=5:
        status='ADVERSE' if result<=-.15 and negative>=.60*len(by_day) else 'OBSERVE'
    return dict(n=len(rows),days=len(by_day),losing_days=negative,mean=result,status=status)


def compare(rows):
    # Reserve slots before looking at ambiguities, exits or filter decisions.
    trials=spaced(rows)
    valid=[r for r in trials if not r['base']['amb'] and not r['adaptive']['amb']]
    groups=defaultdict(list)
    for r in valid:
        groups[r['group']+'/'+r['side']].append(r)
    arms={}
    for name,key,gate in [('fixed','base',False),('atr','adaptive',False),
                          ('cost','base',True),('atr_cost','adaptive',True)]:
        taken=[]
        per=[]
        stress=[]
        for r in valid:
            a=r[key]
            keep=not gate or a['keep']
            if keep:
                taken.append(a['r'])
            per.append(a['r'] if keep else 0.)
            stress.append(a['double'] if keep else 0.)
        arms[name]=dict(n=len(taken),mean=mean(taken),per=mean(per),stress=mean(stress),
                        delta=mean([v-r['base']['r'] for v,r in zip(per,valid)]))
    return dict(raw=len(rows),spaced=len(trials),n=len(valid),amb=len(trials)-len(valid),
                arms=arms,regimes={k:segment(v) for k,v in sorted(groups.items())})


def monitor(trades):
    """Read-only alarm. Use confirmed, timestamped closures and initial risk only."""
    if not trades:
        return dict(status='COLLECT',n=0)
    if any(not t.get('closed') or not (t.get('initial_risk') or 0)>0 or
           not isfinite(t['initial_risk']) or not isfinite(t['pnl']) for t in trades):
        return dict(status='INCOMPLETE',n=len(trades))
    ordered=sorted(trades,key=lambda t:t['closed'],reverse=True)
    values=[t['pnl']/t['initial_risk'] for t in ordered]
    recent=values[:10]
    previous=values[10:20]
    streak=next((i for i,v in enumerate(values) if v>=0),len(values))
    flags=[]
    if streak>=3:
        flags.append('STREAK')
    if len(recent)==10 and fmean(recent)<=-.25:
        flags.append('LOSS')
    if len(previous)==10 and fmean(recent)<=fmean(previous)-.25 and fmean(recent)<0:
        flags.append('DRIFT')
    return dict(n=len(values),recent=mean(recent),prior=mean(previous) if len(previous)==10 else None,
                streak=streak,flags=flags,status='WATCH' if flags else 'OBSERVE' if len(values)>=20 else 'COLLECT')
