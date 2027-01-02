"""Pure closed-bar statistics for V38. No trading API."""
import math
from statistics import correlation,mean,median
from collections import defaultdict

M=60_000
F=5*M
H=60*M
DAY=24*H


def parse(page,step,end):
    bars=[]
    for row in reversed(page):
        t=int(row[0])
        o,h,l,c,v=map(float,row[1:6])
        if (t%step or t+step>end or (bars and bars[-1][0]>=t)
            or not all(map(math.isfinite,(o,h,l,c,v))) or not 0<l<=min(o,c)<=max(o,c)<=h or v<0):
            raise ValueError('bad bar')
        bars.append((t,o,h,l,c,v))
    if not bars or bars[-1][0]+step!=end:
        raise ValueError('stale')
    return bars


def aggregate(rows,step,span,end):
    if span%step:
        raise ValueError('interval')
    blocks=defaultdict(list)
    for b in rows:
        k=b[0]//span*span
        if k+span<=end:
            blocks[k].append(b)
    result=[]
    for t,b in sorted(blocks.items()):
        if [x[0] for x in b]!=list(range(t,t+span,step)):
            continue
        result.append((t,b[0][1],max(x[2] for x in b),min(x[3] for x in b),
                       b[-1][4],sum(x[5] for x in b)))
    return result


def structure(rows,span,end):
    b=rows[-21:]
    if len(b)!=21 or b[-1][0]+span!=end//span*span or b[-1][0]-b[0][0]!=20*span:
        return None
    t,o,h,l,c,v=b[-1]
    high=max(r[2] for r in b[:-1])
    low=min(r[3] for r in b[:-1])
    width=high-low
    if width<=0:
        return None
    path=sum(abs(y[4]-x[4]) for x,y in zip(b,b[1:]))
    drift=c-b[0][4]
    efficiency=drift/path if path else 0
    trend=1 if efficiency>.28 else -1 if efficiency<-.28 else 0
    bos=int(c>high)-int(c<low)
    sweep=(int(l<low)-int(h>high)) if low<c<high else 0
    impulse=b[-5][4]-b[-11][4]
    tight=max(r[2] for r in b[-4:])-min(r[3] for r in b[-4:])
    flag=0
    if tight<.4*width and abs(impulse)>.55*width and (c-b[-5][4])*impulse<0:
        flag=1 if impulse>0 else -1
    vol=median(r[5] for r in b[:-1])
    return dict(support=low,resistance=high,trend=trend,bos=bos,sweep=sweep,
                flag=flag,volume=round(v/vol,2) if vol else None,through=t+span)


def link(btc,other,end):
    def changes(rows):
        return {b[0]:math.log(b[4]/a[4]) for a,b in zip(rows,rows[1:])
                if b[0]-a[0]==H and b[0]+H<=end and a[5]>0 and b[5]>0}
    x,y=changes(btc),changes(other)
    def calc(days,lead):
        pairs=[(v,x[t+lead]) for t,v in y.items() if t>=end-days*DAY and t+lead in x]
        n=len(pairs)
        try:
            r=round(correlation(*zip(*pairs)),4) if n>=48 else None
        except ValueError:
            r=None
        return [n,r]
    # Fixed directional hypotheses. No fitting or sign selection on this window.
    # One full hour for delivery. Entry at the next hour after that delay.
    by_time={b[0]:b for b in btc}
    outcomes=[]
    for t,v in y.items():
        b=by_time.get(t+2*H)
        if b and v and t>=end-30*DAY and b[0]+H<=end and b[5]>0:
            outcomes.append(math.copysign(1,v)*10000*(b[4]/b[1]-1))
    test=dict(n=len(outcomes))
    if len(outcomes)>=48:
        for name,sign in [('inverse',-1),('same',1)]:
            net=[sign*v-15 for v in outcomes]
            test[name]=round(mean(net),3)
            test[name+'_ex_best']=round(mean(sorted(net)[:-1]),3)
    return dict(week=calc(7,0),month=calc(30,0),next_btc=calc(30,H),test=test)


def vector(rows,i):
    a=rows[i-20:i+1]
    if len(a)<21 or a[-1][0]-a[0][0]!=20*F:
        return None
    c=a[-1][4]
    scale=mean(x[2]-x[3] for x in a)
    if not scale:
        return None
    level=(c-min(x[3] for x in a))/max(scale,max(x[2] for x in a)-min(x[3] for x in a))
    return [math.tanh((c-a[-j-1][4])/(scale*math.sqrt(j))) for j in (1,3,12)]+[
        level,math.tanh((a[-1][5]/max(1e-12,mean(x[5] for x in a)))-1)]


def analog(rows):
    # Local k-nearest neighbours. Nonoverlapping hourly labels, recent hour purged.
    i=len(rows)-1
    if i<400:
        return None
    q=vector(rows,i)
    if not q:
        return None
    candidates=[]
    for j in range(i-26,19,-12):
        v=vector(rows,j)
        if v and rows[j+14][0]-rows[j][0]==H+2*F:
            candidates.append((math.dist(q,v),j,rows[j+14][1]/rows[j+2][1]-1))
    if len(candidates)<30:
        return None
    sample=[x[2] for x in sorted(candidates)[:25]]
    return dict(up=round((1+sum(x>0 for x in sample))/27,4),n=len(candidates),
                median_bp=round(median(sample)*10000,2))


def inspect(five,hour,daily,end):
    bars={'M5':(five,F),'M15':(aggregate(five,F,3*F,end),3*F),
          'M45':(aggregate(five,F,9*F,end),9*F),'H1':(hour,H),
          'H4':(aggregate(hour,H,4*H,end),4*H),'D1':(daily,DAY),
          'D4':(aggregate(daily,DAY,4*DAY,end),4*DAY)}
    frames={k:structure(r,s,end) for k,(r,s) in bars.items()}
    prediction=analog(five)
    side=0
    reason='MISSING'
    if all(frames[k] for k in ('M5','M15','M45','H1','H4')) and prediction:
        h=frames['H1']['trend']
        trigger=frames['M5']['bos'] or frames['M5']['sweep']
        reason='RANGE' if not h else 'CONFLICT'
        if h and h==frames['H4']['trend'] and all(frames[k]['trend']!=-h for k in ('M15','M45')):
            reason='WAIT_TRIGGER'
            if trigger==h and h*(prediction['up']-.5)>.05:
                side,reason=h,'ALIGNED'
    return dict(frames=frames,model=prediction,side=side,reason=reason)
