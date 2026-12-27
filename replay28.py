"""Pure paired simulations. M1 last-price bars are proxies for mark-price execution."""
from collections import Counter, defaultdict
from statistics import fmean
from math import isfinite

MIN = 60000
ARMS = (.5,.75,1.,1.25,1.65)


def validate(rows,start):
    if not rows or start%MIN:
        raise ValueError('window')
    for i,(stamp,o,h,l,c) in enumerate(rows):
        if stamp!=start+i*MIN or not all(map(isfinite,(o,h,l,c))) or not 0<l<=min(o,c)<=max(o,c)<=h:
            raise ValueError('gap or price')


def causes(ctx,gate):
    labels=[]
    for group in ('runtime','structure'):
        for name,ok in (ctx.get('checks') or {}).get(group,{}).items():
            if ok is False:
                labels.append(name)
    return sorted(set(labels)) or ['recorded:'+gate]


def entries(rows,s,stop,atr):
    # Break a completed five-minute range, then retest on a later close.
    yield 'market',0
    edge=None
    for i,(_,o,h,l,c) in enumerate(rows[:30]):
        if s*((l if s>0 else h)-stop)<=0:
            return
        if edge is None:
            if i>=9 and (i+1)%5==0:
                level=max(s*r[2 if s>0 else 3] for r in rows[i-9:i-4])
                if s*c>level:
                    edge=level
                    yield 'confirm',i+1
        elif s*(l if s>0 else h)<=edge+.1*atr and s*c>edge and s*(c-o)>0:
            yield 'retest',i+1
            return


def breaks(rows,s):
    bars=[]
    times=set()
    for i in range(14,len(rows),15):
        block=rows[i-14:i+1]
        bars.append((block[0][1],max(x[2] for x in block),min(x[3] for x in block),block[-1][4]))
        if len(bars)>=13:
            edge=min(s*b[2 if s>0 else 1] for b in bars[-13:-2])
            if s*bars[-1][3]<s*bars[-1][0] and max(s*b[3] for b in bars[-2:])<edge:
                times.update(range(i,i+15))
    return times


class GeometryError(ValueError):
    """The remaining absolute targets no longer support this entry."""


def path(rows,offset,s,stop,ctx,trigger,rates,cfg,structure,fx=False,stress=1):
    entry=rows[offset][1]
    unit=s*(entry-stop)
    tp1,tp2=ctx['tp1'],ctx['tp2']
    if ctx.get('plan28') and unit>0:
        tp1,tp2=[s*(target-entry)/unit for target in ctx['plan28']]
    if not (unit>0 and 0<trigger<2.30<tp1<tp2 and entry+s*tp2*unit>0):
        raise GeometryError('geometry')
    # Explicit scenarios, no inference of zero transaction cost from missing quotes.
    spread=float(ctx.get('spread_pips') or 0)*(.01 if ctx.get('yen') else .0001) if fx else 0
    if fx and (ctx.get('spread_pips') is None or spread<0):
        raise ValueError('missing spread')
    fee=.00055
    slip=.0001 if fx else .0002
    def cost(p):
        return stress*(p*(fee+slip)+spread*.5)/unit
    # Keep the initial risk denominator fixed when stressing execution.
    budget=1+(cost(entry)+cost(stop))/stress
    risk=float(ctx.get('risk28') or (10 if fx else cfg['risk']))
    qty=min(risk/(unit+.0011*entry),(3000 if fx else cfg['cap'])/entry)
    gross=carry=0.
    fees=cost(entry)
    left=1.
    lock=-1.
    stage=0
    uncertain=False
    steps=((trigger,.30,.15),(2.3,0.,1.25),(tp1,.40,1.85),(tp2,.30,None))
    horizon=3*cfg['age']
    def finish(level,reason,active=False):
        net=(gross+left*level-fees-left*cost(entry+s*unit*level)-carry)/budget
        if not isfinite(net):
            raise ValueError('result')
        return dict(r=round(net,6),reason=reason,open=active,amb=uncertain)
    for i in range(offset,len(rows)):
        ts,o,h,l,c=rows[i]
        elapsed=i-offset+1
        if i>offset:
            carry+=s*left*o*rates.get(ts,0.)/unit
        op,hi,lo,end=[s*(p-entry)/unit for p in (o,h,l,c)]
        best,worst=max(hi,lo),min(hi,lo)
        if worst<=lock:
            uncertain |= op>lock and best>=steps[stage][0]
            return finish(min(op,lock),'stop' if stage==0 else 'lock')
        while stage<4 and best>=steps[stage][0]:
            level,cut,new=steps[stage]
            gross+=cut*level
            fees+=cut*cost(entry+s*level*unit)
            left=round(left-cut,8)
            stage+=1
            if new is None:
                return finish(level,'tp2')
            lock=new
            if worst<=lock:
                uncertain=True
                return finish(lock,'lock')
        unreal=left*end*unit*qty
        if unreal<=-cfg['loss'] or 100*end*unit/entry>=cfg['profit_pct']:
            return finish(end,'limit')
        if elapsed>=horizon:
            return finish(end,'timeout')
        if elapsed>=2*cfg['age'] and -15<=unreal<=45:
            return finish(end,'flat')
        if elapsed>=75 and unreal<=-68 and i in structure:
            return finish(end,'reversal')
    return finish(end,'pending',True)


def run(rows,rates,ctx,side,stop,cfg,fx=False):
    if not rows or not isfinite(stop) or stop<=0:
        raise ValueError('input')
    validate(rows,rows[0][0])
    if len(rows)<480 or any(t%MIN or not isfinite(rate) for t,rate in rates.items()):
        raise ValueError('window')
    s={'LONG':1,'SHORT':-1}[side]
    structure=breaks(rows,s)
    result={}
    for mode,i in entries(rows,s,stop,ctx['atr']):
        if s*(rows[i][1]-stop)<=0:
            if not i:
                raise ValueError('crossed stop')
            continue
        try:
            result[mode]=path(rows,i,s,stop,ctx,cfg['trigger'],rates,cfg,structure,fx)
            if mode=='confirm':
                result['confirm125']=path(rows,i,s,stop,ctx,1.25,rates,cfg,structure,fx)
        except GeometryError:
            if not i:
                raise
            # A late fill can leave insufficient room for the planned ladder.
            continue
    for t in ARMS:
        result[str(t)]=path(rows,0,s,stop,ctx,t,rates,cfg,structure,fx)
    result['stress']=path(rows,0,s,stop,ctx,cfg['trigger'],rates,cfg,structure,fx,2)
    return result


def summarize(records,full):
    # Same cohort per arm and baseline. No signal means zero return per opportunity.
    usable=[]
    exclusions=Counter()
    for record in records:
        # Preserve the original V28 intersection for longitudinal comparisons.
        a={k:v for k,v in record['arms'].items() if k!='confirm125'}
        if full and any(v['open'] for v in a.values()):
            exclusions['need_tail']+=1
        elif any(v['amb'] for v in a.values()):
            exclusions['ambiguous']+=1
        else:
            usable.append(record)
    arms={}
    for name in ['market',*map(str,ARMS),'confirm','retest','stress']:
        values=[x['arms'][name]['r'] for x in usable if name in x['arms']]
        arms[name]=dict(n=len(values),mean=round(fmean(values),5) if values else None,
                        per=round(sum(values)/len(usable),5) if usable else None)
    if usable:
        for a in arms.values():
            a['delta']=round(a['per']-arms['market']['per'],5)
    groups=defaultdict(list)
    for x in usable:
        base=x['arms']['market']['r']
        for reason in x['causes']:
            groups[x['side']+'/'+reason].append(base)
    return dict(n=len(usable),excluded=dict(exclusions),arms=arms,
                reasons={k:[len(v),round(fmean(v),5)] for k,v in groups.items()})


def regimes(records):
    # Fixed policies, no fitting on the reporting window. Skip is zero per opportunity.
    groups=defaultdict(list)
    for x in records:
        a={k:v for k,v in x['arms'].items() if k!='confirm125'}
        if any(v['amb'] or v['open'] for v in a.values()):
            continue
        regime=x['regime']
        if regime in ('UP','DOWN'):
            mode='confirm' if (regime=='UP')==(x['side']=='LONG') else 'skip'
        elif regime=='RANGE':
            mode='retest'
        elif regime=='SHOCK':
            mode='skip'
        else:
            continue
        groups[regime].append((a['market']['r'],a.get(mode,{}).get('r',0.)))
    return {k:[len(v),round(fmean(x for x,y in v),5),round(fmean(y for x,y in v),5)]
            for k,v in groups.items()}


def paired(records):
    """Marked at 8h from the same origin. Only the two compared paths can veto a row."""
    out={}
    for name in ('confirm','confirm125','retest',*map(str,ARMS),'stress'):
        deltas=[]
        baseline=[]
        taken=[]
        for row in records:
            a=row['short']
            b=a['market']
            alternative=a.get(name)
            if b['amb'] or (alternative and alternative['amb']):
                continue
            deltas.append((alternative['r'] if alternative else 0.)-b['r'])
            if alternative:
                baseline.append(b['r'])
                taken.append(alternative['r'])
        out[name]=dict(eligible=len(deltas),n=len(taken),
                       ambiguous=len(records)-len(deltas),
                       base=round(fmean(baseline),5) if baseline else None,
                       arm=round(fmean(taken),5) if taken else None,
                       delta=round(fmean(deltas),5) if deltas else None)
    return out


def relative_strength(records):
    """Signed returns stored before the veto, never impute missing values from survivors."""
    out={}
    for side in ('LONG','SHORT'):
        vals=[(x['rs'],x['short']['market']['r']) for x in records
              if x['side']==side and x.get('rs') is not None and isfinite(x['rs'])
              and not x['short']['market']['amb']]
        if not vals:
            continue
        out[side]={'n':len(vals)}
        for threshold in (.01,.015,.02):
            excluded=[y for rs,y in vals if rs < -threshold]
            out[side][str(threshold)]=[len(excluded),round(-sum(excluded)/len(vals),5)]
    return out


def protection(records):
    """Isolate the exit change while holding M5 entry timing fixed."""
    pairs=[]
    for row in records:
        a=row['short']
        if 'confirm' in a and 'confirm125' in a:
            x,y=a['confirm'],a['confirm125']
            if not (x['amb'] or y['amb']):
                pairs.append((x['r'],y['r']))
    if not pairs:
        return dict(n=0)
    return dict(n=len(pairs),base=round(fmean(x for x,y in pairs),5),
                arm=round(fmean(y for x,y in pairs),5),
                delta=round(fmean(y-x for x,y in pairs),5))
