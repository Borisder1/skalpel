"""Read-only Demo diagnostics and paired research. Never scale an actual order."""
from collections import defaultdict
from math import isfinite, fsum

from study29 import spaced, mean


def side_replay(records):
    # Use the same candidates and eight-hour clock as the V30 paired experiment.
    rows = spaced([dict(r['stop30'],gate=r['gate31']) for r in records
                   if r and r.get('stop30') and 'gate31' in r])
    result = {}
    for direction in ('LONG','SHORT'):
        cohort = [r for r in rows if r['side']==direction
                  and not r['base']['amb'] and not r['adaptive']['amb']]
        gates = defaultdict(list)
        for r in cohort:
            gates[r['gate']].append(r['base']['r'])
        top = sorted(gates,key=lambda k:(fsum(gates[k]),k))
        by_gate = {k:dict(n=len(gates[k]),mean=mean(gates[k]),total=round(fsum(gates[k]),6))
                   for k in top if len(gates[k])>=5 and fsum(gates[k])<0}
        fixed = [r['base'] for r in cohort]
        paired = [r['adaptive']['r'] if r['adaptive']['keep'] else 0. for r in cohort]
        result[direction] = dict(n=len(cohort),wins=sum(r['r']>0 for r in fixed),
            price=mean([r['price'] for r in fixed]),charges=mean([r['charges'] for r in fixed]),
            carry=mean([r['carry'] for r in fixed]),net=mean([r['r'] for r in fixed]),
            atr_cost=mean(paired),weak=dict(list(by_gate.items())[:3]))
    return result


def breakdown(trades):
    groups = defaultdict(list)
    for t in trades:
        if t['direction'] not in ('LONG','SHORT') or not isfinite(t['pnl']):
            raise ValueError('ledger')
        market = 'FX' if t['symbol'].split('/')[0] in ('EURUSD','GBPUSD','USDJPY','USDBRL') else 'crypto'
        groups[market+'/'+t['direction']].append(t)
    out = {}
    for key,rows in sorted(groups.items()):
        pnl = [r['pnl'] for r in rows]
        losses = [r for r in rows if r['pnl']<0]
        measured = [r['path']['mfe'] for r in losses if (r.get('path') or {}).get('state')=='done']
        out[key] = dict(n=len(rows),wins=sum(p>0 for p in pnl),losses=len(losses),
            net=round(fsum(pnl),5),avg_win=mean([v for v in pnl if v>0]),
            avg_loss=mean([v for v in pnl if v<0]), measured=len(measured),
            below_half=sum(x<.5 for x in measured),half_to_one=sum(.5<=x<1 for x in measured),
            above_one=sum(x>=1 for x in measured))
    return out


def risk(trades):
    """Compare V29 half size with staged reductions governed by prior close groups."""
    if len(trades)>=100:
        return dict(status='TRUNCATED',n=len(trades))
    if not trades:
        return dict(status='COLLECT',n=0)
    events = defaultdict(lambda: [[],[]])
    for i,t in enumerate(trades):
        opened,closed = t.get('opened_ms'),t.get('closed')
        if not (opened and closed and 0<opened<closed and isfinite(t['pnl'])):
            return dict(status='INCOMPLETE',n=len(trades))
        events[opened][0].append(i)
        events[closed][1].append(i)
    factors = {}
    streak = level = 0
    net = [0.]*3
    peaks = [0.]*3
    draw = [0.]*3
    for stamp,(opens,closes) in sorted(events.items()):
        # Strictly earlier closes only. Positions opening on the same tick keep old state.
        for i in opens:
            factors[i] = (1., .5 if streak>=2 else 1., (1.,1.,.5,.25)[level])
        if not closes:
            continue
        group = fsum(trades[i]['pnl'] for i in closes)
        for j in range(3):
            net[j] += fsum(trades[i]['pnl']*factors[i][j] for i in closes)
            peaks[j] = max(peaks[j],net[j])
            draw[j] = max(draw[j],peaks[j]-net[j])
        streak = streak+1 if group<0 else 0
        if group<0:
            level = min(3,level+1)
        elif group>0:
            level = max(0,level-1)
    arms = {k:dict(net=round(net[j],5),dd=round(draw[j],5),
                   half=sum(v[j]==.5 for v in factors.values()),
                   quarter=sum(v[j]==.25 for v in factors.values()))
            for j,k in enumerate(('actual','half29','staged'))}
    return dict(status='SHADOW',n=len(trades),arms=arms)
