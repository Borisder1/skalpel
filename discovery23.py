"""Fixed strategy registry, causal M15 replay and descriptive risk estimates."""
from statistics import fmean

from entry21 import session
from replay194 import _validated, _bootstrap, STEP, COST

HOLD = 16
WARM = 64
RULES = ('reversal', 'pullback', 'channel')


def signals(bars, i, fx=False):
    """Only the suffix through closed bar i is visible to the rules."""
    if i < WARM:
        return {}, 0.
    ts, o, h, l, c, _ = bars[i]
    if fx and session(ts+STEP) == 'OFF':
        return {}, 0.
    window = bars[i-24:i]
    tr = [max(b[2], a[4])-min(b[3], a[4]) for a,b in zip(bars[i-25:i-1],window)]
    atr = sum(tr[-14:])/14
    if atr <= 0 or h-l > (2.5 if fx else 3.)*atr:
        return {}, 0.
    high = max(r[2] for r in window)
    low = min(r[3] for r in window)
    fast = sum(r[4] for r in window[-10:])/10
    slow = sum(r[4] for r in bars[i-40:i])/40
    out = {}
    if low < c < high and not (h > high and l < low):
        if l < low and c > o and c >= l+.65*(h-l):
            out['reversal'] = 1
        if h > high and c < o and c <= h-.65*(h-l):
            out['reversal'] = -1
    distance = (.5 if fx else .75)*atr
    if fast-slow > distance and l <= fast < c and c > window[-1][2]:
        out['pullback'] = 1
    if slow-fast > distance and h >= fast > c and c < window[-1][3]:
        out['pullback'] = -1
    if c > high+.1*atr and c > o:
        out['channel'] = 1
    if c < low-.1*atr and c < o:
        out['channel'] = -1
    return out, atr


def outcome(future, side, atr, fx):
    price = future[0][1]
    risk = max(atr*(1.5 if fx else 1.2), price*(.0008 if fx else .003))
    stop, target = price-side*risk, price+side*risk*2
    if min(stop,target) <= 0:
        return None
    both = False
    for _,o,h,l,c,_ in future:
        if side*(o-stop) <= 0:
            end = o
            break
        if side*(o-target) >= 0:
            end = target
            break
        loss = l <= stop if side == 1 else h >= stop
        win = h >= target if side == 1 else l <= target
        if loss or win:
            both = loss and win
            end = stop if loss else target
            break
    else:
        end = c
    cost = COST*(price+end)
    unit = risk+COST*(price+stop)
    return (side*(end-price)-cost)/unit, cost/unit, both


def metrics(events):
    values = [e[0] for e in events]
    total = peak = dd = 0.
    for r in values:
        total += r
        peak = max(peak,total)
        dd = max(dd,peak-total)
    return dict(n=len(events), wins=sum(v>0 for v in values),
                mean=round(fmean(values),5) if values else None,
                stress=round(fmean(r-cost for r,cost,_ in events),5) if events else None,
                dd=round(dd,4), ambiguous=sum(int(e[2]) for e in events))


def rank(groups):
    # Both pre-test windows must pass. Never consult the final quarter here.
    eligible = []
    for key, windows in groups.items():
        a,b = map(metrics,windows[:2])
        if a['n'] >= 10 and b['n'] >= 5 and min(a['stress'],b['stress']) > 0:
            score = min(a['stress'],b['stress'])/(1+max(a['dd'],b['dd']))
            eligible.append((score,key))
    return [k for _,k in sorted(eligible,reverse=True)]


def replay(rows, fx=False):
    bars = _validated(rows)
    n = len(bars)
    if n < 400:
        raise ValueError('short history')
    edges = [WARM, n//2, 3*n//4, n]
    groups = {rule+'/'+s:[[],[],[]] for rule in RULES for s in ('LONG','SHORT')}
    for period,(start,end) in enumerate(zip(edges,edges[1:])):
        free = {}
        for i in range(start,end-HOLD):
            found,atr = signals(bars,i,fx)
            for name,side in found.items():
                key = name+('/LONG' if side>0 else '/SHORT')
                if i < free.get(key,0):
                    continue
                result = outcome(bars[i+1:i+1+HOLD],side,atr,fx)
                if result is not None:
                    groups[key][period].append(result)
                    free[key] = i+HOLD
    ranking = rank(groups)
    models = {}
    for key,(a,b,c) in groups.items():
        sim = _bootstrap([e[0] for e in c])
        models[key] = dict(train=metrics(a), validation=metrics(b), test=metrics(c),
                           dd95=sim['dd95_r'],loss_pct=sim['loss_pct'],draws=sim['draws'])
    return dict(market='FX' if fx else 'CRYPTO',bars=n,first=bars[0][0],
                test_start=bars[edges[2]][0],end=bars[-1][0]+STEP,
                ranking=ranking, models=models)
