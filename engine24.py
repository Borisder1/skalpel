"""Pure public-price analytics. No credentials, account access or orders."""
import json
import math
from itertools import product
from datetime import datetime, timezone
from statistics import fmean
from zoneinfo import ZoneInfo
from replay194 import STEP, _validated, _bootstrap

RULES = ('reversal','pullback','channel')
GRID = tuple(product(RULES,(1,-1),(1.,1.5,2.),(1.5,2.,3.),(8,16),('raw','trend','ml')))
ZONES = tuple(ZoneInfo(z) for z in ('Europe/London','America/New_York'))


def active(ts):
    dt = datetime.fromtimestamp(ts/1000,timezone.utc)
    return any(t.weekday()<5 and 8<=t.hour<16 for t in (dt.astimezone(z) for z in ZONES))


def frame(rows,i,step=STEP,fx=False):
    if i<48:
        raise ValueError('warmup')
    t,o,h,l,c,v = rows[i]
    prev = rows[i-24:i]
    top,bottom = max(x[2] for x in prev),min(x[3] for x in prev)
    atr = sum(max(y[2],x[4])-min(y[3],x[4]) for x,y in zip(prev[-15:-1],prev[-14:]))/14
    fast = sum(x[4] for x in prev[-10:])/10
    slow = sum(x[4] for x in rows[i-40:i])/40
    drift = (fast-slow)/atr if atr else 0
    vol = sum(x[5] for x in prev)/24
    rv = v/vol if vol else 0.
    regime = ('flat' if not atr else 'shock' if h-l>atr*(2.5 if fx else 3.)
              else 'thin' if rv<.25 else 'up' if drift>.7 else 'down' if drift<-.7 else 'range')
    found = {}
    if regime not in ('flat','shock','thin') and (not fx or step>=86400000 or active(t+step)):
        if bottom<c<top and not (h>top and l<bottom):
            if l<bottom and c>o and c>=l+.65*(h-l):
                found['reversal']=1
            if h>top and c<o and c<=h-.65*(h-l):
                found['reversal']=-1
        if drift>.7 and l<=fast<c and c>prev[-1][2]:
            found['pullback']=1
        if drift<-.7 and h>=fast>c and c<prev[-1][3]:
            found['pullback']=-1
        if c>top+.1*atr and c>o:
            found['channel']=1
        if c<bottom-.1*atr and c<o:
            found['channel']=-1
    return dict(regime=regime,atr=atr,high=top,low=bottom,drift=drift,rv=rv,
                body=(c-o)/atr if atr else 0,signals=found)


def vector(f,s):
    return [1.,max(-2,min(2,s*f['drift'])),min(3,f['rv'])-1,s*f['body']]


def probability(w,x):
    return 1/(1+math.exp(-max(-30,min(30,sum(a*b for a,b in zip(w,x))))))


def fit(samples):
    # Small deterministic logistic model trained only on the earliest window.
    w=[0.]*4
    for _ in range(6):
        for x,y in samples:
            err=int(y>0)-probability(w,x)
            w=[.999*a+.025*err*b for a,b in zip(w,x)]
    return w


def trade(rows,i,s,risk,tp,hold,fee):
    entry=rows[i+1][1]
    stop,target=entry-s*risk,entry+s*tp*risk
    if min(stop,target)<=0:
        return None
    both=False
    for _,o,h,l,c,_ in rows[i+1:i+1+hold]:
        if s*(o-stop)<=0:
            end=o
            break
        if s*(o-target)>=0:
            end=target
            break
        hit=l<=stop if s>0 else h>=stop
        gain=h>=target if s>0 else l<=target
        if hit or gain:
            both=hit and gain
            end=stop if hit else target
            break
    else:
        end=c
    cost=(entry+end)*fee
    unit=risk+(entry+stop)*fee
    return ((end-entry)*s-cost)/unit,cost/unit,both


def summary(trades):
    total=peak=dd=0.
    for r,_,_ in trades:
        total+=r
        peak=max(peak,total)
        dd=max(dd,peak-total)
    n=len(trades)
    return dict(n=n,mean=round(total/n,5) if n else None,dd=round(dd,4),
                wins=sum(r>0 for r,_,_ in trades),amb=sum(b for _,_,b in trades),
                double=round(fmean(r-cost for r,cost,_ in trades),5) if n else None)


def score_local(samples,holdout,weights):
    # Predefined 16-bar outcome, unchanged across instruments and gates.
    # Measure predictive error only. Overlapping signals are not independent.
    if len(samples)<40 or not holdout:
        return dict(n=len(holdout),gain=None)
    base = sum(y>0 for _,y in samples)/len(samples)
    gain = fmean((base-int(y>0))**2-(probability(weights,x)-int(y>0))**2
                 for x,y in holdout)
    return dict(n=len(holdout),gain=round(gain,6))


def compare27(samples,events,weights):
    # Train-only smoothed probability by trend direction and relative volume.
    if len(samples)<40 or not events:
        return dict(n=0,status='COLLECT')
    prior = fmean(y>0 for _,y in samples)
    buckets = {}
    for x,y in samples:
        cell = buckets.setdefault((x[1]>0,x[2]>0),[0,0])
        cell[0] += int(y>0)
        cell[1] += 1
    free = 0
    gains = []
    for i,x,y in events:
        if i<free:
            continue
        free = i+16
        wins,n = buckets.get((x[1]>0,x[2]>0),(0,0))
        pred = (wins+20*prior)/(n+20)
        target = int(y>0)
        gains.append(tuple((prior-target)**2-(p-target)**2 for p in (probability(weights,x),pred)))
    a,b = (round(fmean(v),6) for v in zip(*gains))
    return dict(n=len(gains),logit=a,bins=b,status='COLLECT' if len(gains)<50 else
                'REVIEW' if max(a,b)>0 else 'HOLD')


def walk28(events,n):
    # Train on all preceding resolved labels. Purge 16 bars at every boundary.
    reports=[]
    for j in (3,4,5):
        lo,hi=n*j//6,n*(j+1)//6
        train=[(x,y) for i,x,y in events if i+16<lo]
        test=[e for e in events if lo<=e[0] and e[0]+16<hi]
        reports.append(compare27(train,test,fit(train)))
    return reports


def run(rows,fx=False,*,diagnostics=False,start281=None):
    bars=_validated(rows)
    n=len(bars)
    if n<400:
        raise ValueError('short')
    edges=(48,n//2,n*3//4,n)
    windows=[{} for _ in range(3)]
    samples=[]
    holdout=[]
    timed=[]
    history28=[]
    fee=.00075
    for j,(first,last) in enumerate(zip(edges,edges[1:])):
        for i in range(first,last-8):
            f=frame(bars,i,STEP,fx)
            for k,s in f['signals'].items():
                x=vector(f,s)
                windows[j].setdefault((k,s),[]).append((i,f['atr'],x))
                if (j==0 or diagnostics) and i+16<last:
                    r=trade(bars,i,s,max(f['atr']*1.5,bars[i+1][1]*(.0008 if fx else .003)),2,16,fee)
                    if r is not None:
                        if j!=1:
                            (samples if j==0 else holdout).append((x,r[0]))
                        if diagnostics and not r[2]:
                            history28.append((i,x,r[0]))
                        if j==2 and not r[2]:
                            timed.append((i,x,r[0]))
    weights=fit(samples)
    def evaluate(j,params):
        k,s,m,tp,hold,gate=params
        free=0
        result=[]
        for i,atr,x in windows[j].get((k,s),()):
            if i<free or i+hold>=edges[j+1]:
                continue
            if gate=='trend' and x[1]<.7:
                continue
            if gate=='ml' and (len(samples)<40 or probability(weights,x)<.5):
                continue
            item=trade(bars,i,s,max(m*atr,bars[i+1][1]*(.0008 if fx else .003)),tp,hold,fee)
            if item is not None:
                result.append(item)
                free=i+hold
        return result
    ranked=[]
    qualified=0
    for params in GRID:
        a,b=[summary(evaluate(j,params)) for j in (0,1)]
        if a['n']<20 or b['n']<10:
            continue
        qualified+=1
        if min(a['double'],b['double'])<=0:
            continue
        score=min(a['double'],b['double'])/(1+max(a['dd'],b['dd']))
        ranked.append((score,params,a,b))
    # Only the frozen winner sees the last quarter. No reselection after failure.
    report=dict(bars=n,end=bars[-1][0]+STEP,grid=len(GRID),enough=qualified,
                passed=len(ranked),ml_n=len(samples),test_start=bars[edges[2]][0],
                status='SKIP',winner=None)
    if ranked:
        _,params,a,b=max(ranked,key=lambda r:r[0])
        events=evaluate(2,params)
        control=summary(events)
        mc=_bootstrap([e[0] for e in events])
        report.update(winner=params,train=a,validation=b,test=control,mc=mc,
                      status='REVIEW' if control['n']>=20 and control['double']>0 else 'HOLD')
    if diagnostics:
        report["local_ml"]=score_local(samples,holdout,weights)
        if start281 is not None:
            from study281 import evaluate as study
            report["local_ml"]["research281"]=study(bars,fx,start281,trade,summary,active)
        report["local_ml"]["walk28"]=walk28(history28,n)
        report["local_ml"]["models27"]=compare27(samples,timed,weights)
    return report


if __name__=='__main__':
    import sys,os
    if hasattr(os,'nice'):
        os.nice(10)
    print(json.dumps(run(diagnostics=True,**json.load(sys.stdin)),allow_nan=False))
