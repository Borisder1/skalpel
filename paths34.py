"""Equal-risk counterfactuals on cached public minutes. No trading dependencies."""
from collections import defaultdict
from math import isfinite
from statistics import fmean

from replay28 import entries, validate, MIN

FEE = .00075  # 5.5 bp taker assumption plus 2 bp execution allowance per side
HOLD = 480*MIN
DAY = 3*HOLD
ARMS = ('2R','3R','5R','protect','confirm','cheap')


def path(rows, offset, sign, stop, target_r, rates, protect=False, *, limit=None):
    entry = rows[offset][1] if limit is None else limit
    distance = sign*(entry-stop)
    target = entry+sign*target_r*distance
    if not (distance>0 and min(stop,target)>0 and isfinite(target+stop)):
        raise ValueError('geometry')
    budget = distance+(entry+stop)*FEE
    carry = 0.
    tie = False
    reason = 'time'
    for i in range(offset,len(rows)):
        ts,o,h,l,c = rows[i]
        if i>offset:
            carry += sign*o*rates.get(ts,0.)
        best,worst = (h,l) if sign>0 else (l,h)
        if sign*(o-stop)<=0:
            end,reason = o,'stop'
            break
        if limit is not None and i==offset:
            # Touch order is unknown. Charge a stop, never credit a same-minute TP.
            if sign*(worst-stop)<=0:
                end,reason,tie = stop,'stop',sign*(best-target)>=0
                break
            continue
        if sign*(o-target)>=0:
            end,reason = target,'tp'
            break
        hit = sign*(best-target)>=0
        if sign*(worst-stop)<=0:
            end,reason,tie = stop,'stop',hit
            break
        if hit:
            end,reason = target,'tp'
            break
        # A touched +1 price R can only move the stop for the following minute.
        if protect and sign*(best-entry)>=distance:
            stop = entry
    else:
        end = c
    cost = FEE*(entry+end)
    gross = sign*(end-entry)-carry
    if not isfinite(gross+cost+budget):
        raise ValueError('nonfinite')
    return dict(net=(gross-cost)/budget,stress=(gross-2*cost)/budget,
                price=sign*(end-entry)/budget,fee=cost/budget,carry=carry/budget,
                tie=tie,reason=reason)


def evaluate(start, side, stop, atr, rows, events):
    validate(rows,start)
    if len(rows)!=480 or not isfinite(atr) or atr<=0:
        raise ValueError('window')
    rates = {}
    for item in events:
        t,v = int(item['fundingRateTimestamp']),float(item['fundingRate'])
        if t in rates or t%MIN or not start<=t<start+HOLD or not isfinite(v):
            raise ValueError('funding')
        rates[t] = v
    sign = {'LONG':1,'SHORT':-1}[side]
    arms = {str(k)+'R':path(rows,0,sign,stop,k,rates) for k in (2,3,5)}
    arms['protect'] = path(rows,0,sign,stop,2,rates,True)
    entry = rows[0][1]
    if 2*entry*FEE <= .20*abs(entry-stop):
        arms['cheap'] = arms['2R']
    # Stop and end time stay anchored. Rescale distance at the next open.
    for name,i in entries(rows,sign,stop,atr):
        if name=='confirm':
            p = rows[i][1]
            if sign*(p-stop)>0 and p+2*(p-stop)>0:
                arms['confirm'] = path(rows,i,sign,stop,2,rates)
            break
    return arms


def avg(values):
    return round(fmean(values),6) if values else None


def stats(series):
    """[(start, instrument, outcome or None)] sorted by start. Abstention earns 0."""
    actual = [v for _,_,v in series if v is not None]
    daily,slots,markets = defaultdict(float),defaultdict(float),defaultdict(float)
    for t,sym,v in series:
        if v is not None:
            daily[t//DAY] += v['stress']
            markets[sym] += v['stress']
            slots[t] += v['net']
    total = peak = dd = 0.
    for t in sorted(slots):
        total += slots[t]
        peak = max(peak,total)
        dd = max(dd,peak-total)
    n = len(series)
    wins = [v['net'] for v in actual if v['net']>0]
    losses = [-v['net'] for v in actual if v['net']<0]
    return dict(n=len(actual),eligible=n,days=len(daily),symbols=len(markets),
                positive=sum(x>0 for x in markets.values()),
                wins=len(wins),win=avg(wins),loss=avg(losses),
                tp=sum(v['reason']=='tp' for v in actual),
                ties=sum(v['tie'] for v in actual),dd=round(dd,5),
                trade=avg([v['net'] for v in actual]),
                per=round(total/n,6) if n else None,
                stress=round(sum(daily.values())/n,6) if n else None,
                ex_best=round(sum(daily.values())-max(daily.values()),5) if daily else None)


def summarize(rows):
    # Input slots are reserved before observing exits or determining RS eligibility.
    arms = {k:stats([(t,sym,a.get(k)) for t,sym,_,_,a in rows]) for k in ARMS}
    rs = {}
    for direction in ('LONG','SHORT'):
        subset = [(t,sym,value,a['2R']) for t,sym,side,value,a in rows
                  if side==direction and value is not None and isfinite(value)]
        if not subset:
            continue
        base = stats([(t,s,v) for t,s,_,v in subset])
        arm = stats([(t,s,v if x>=-.015 else None) for t,s,x,v in subset])
        rs[direction] = dict(n=len(subset),rejected=len(subset)-arm['n'],
            base=base['per'],filtered=arm['per'],delta=round(arm['per']-base['per'],6),
            stress_delta=round(arm['stress']-base['stress'],6))
    return dict(arms=arms,rs=rs,unknown_rs=sum(x[3] is None for x in rows))


def review(crypto,first,now):
    """Fixed descriptive gates only. No ranking or automatic selection."""
    if now < first+60*DAY+DAY:
        return 'COLLECT'
    for k in ('A','B'):
        c = crypto[k]['counts']
        if (not c.get('done') or c.get('pending') or c['done']<.95*sum(c.values())):
            return 'INCOMPLETE'
    for k in ('A','B'):
        for a in crypto[k]['arms'].values():
            if a['n']<100 or a['days']<20 or a['symbols']<3:
                a['status'] = 'THIN'
            elif a['stress']>0 and a['ex_best']>0 and 2*a['positive']>a['symbols']:
                a['status'] = 'REVIEW'
            else:
                a['status'] = 'REJECT'
    return 'COMPLETE'
