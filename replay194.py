"""Research only. A compact, causal M15 benchmark, not a reconstruction of Demo.

Supply *closed*, contiguous UTC candles, oldest first. The four fixed rules
are ranked descriptively on test data. Only the rolling portfolio chooses
using training data. Each instrument is independent. Funding, order book
depth, lot rounding and cross-market limits are outside this model.
"""
import math
import random
from statistics import fmean

STEP = 900_000
LOOKBACK, HOLD, TRAIN, TEST = 24, 32, 960, 480
COST = .00055 + .0002
RULES = ('range_long', 'range_short', 'break_long', 'break_short')
SEED, DRAWS, BLOCK = 194, 500, 4


def _validated(rows):
    out = []
    for row in rows:
        try:
            t, o, h, l, c, v = map(float, row)
        except (ValueError, TypeError, OverflowError) as err:
            raise ValueError('invalid M15 fields') from err
        if not (all(map(math.isfinite, (t,o,h,l,c,v))) and t>=0 and t%STEP==0
                and 0<l<=min(o,c)<=max(o,c)<=h and v>=0):
            raise ValueError('invalid M15 price, volume or timestamp')
        if out and t != out[-1][0]+STEP:
            raise ValueError('M15 duplicate, gap or out of order')
        out.append((int(t),o,h,l,c,v))
    return out


def _setup(rows, i):
    # i is the last fully observed candle. ATR is a simple 14-bar TR mean.
    prior = rows[i-LOOKBACK:i]
    high, low = max(b[2] for b in prior), min(b[3] for b in prior)
    _,o,h,l,c,v = rows[i]
    atr = sum(max(rows[j][2],rows[j-1][4])-min(rows[j][3],rows[j-1][4])
              for j in range(i-13,i+1))/14
    avg = sum(b[5] for b in prior)/LOOKBACK
    if atr<=0 or avg<=0 or v < .7*avg:
        return None
    if high-low>=3*atr:
        if l<low<c<high and h<high and c>o:
            return 'range_long',1,l-.25*atr,(high+low)/2,atr
        if h>high>c>low and l>low and c<o:
            return 'range_short',-1,h+.25*atr,(high+low)/2,atr
    if v>=avg and abs(c-o)>=.4*atr:
        if c>high and c>o:
            return 'break_long',1,l-.2*atr,None,atr
        if c<low and c<o:
            return 'break_short',-1,h+.2*atr,None,atr
    return None


def _trade(rows, i, setup):
    # Limit adverse gaps at the stop only by the actual open, never by -1R.
    name,side,stop,target,atr = setup
    price = rows[i+1][1]
    risk = side*(price-stop)
    if stop<=0 or not max(.003*price,.6*atr)<=risk<=2*atr:
        return None
    if target is None:
        target = price + side*2*risk
    if target<=0 or side*(target-price)<1.5*risk:
        return None
    ambiguous = False
    for _,o,h,l,c,_ in rows[i+1:i+1+HOLD]:
        if side*(o-stop)<=0:
            end = o
            break
        if side*(o-target)>=0:
            end = target
            break
        loss = l<=stop if side==1 else h>=stop
        gain = h>=target if side==1 else l<=target
        if loss or gain:
            ambiguous = loss and gain
            end = stop if loss else target
            break
    else:
        end = c
    net = side*(end-price)-COST*(price+end)
    return i,name,net/(risk+COST*(price+stop)),ambiguous


def _window(events, first, last):
    # Every entry reserves the full 32 bars, even if it exits early. Test
    # windows end before the next test's decision. No peeking at exit time.
    groups = {name:[] for name in RULES}
    for event in events:
        i,name,_,_ = event
        if first<=i and i+HOLD<last:
            group = groups[name]
            if not group or i-group[-1][0]>=HOLD:
                group.append(event)
    return groups


def _summary(group):
    values = [e[2] for e in group]
    loss = -sum(r for r in values if r<0)
    return dict(n=len(group),mean=round(fmean(values),5) if values else None,
                wins=sum(v>0 for v in values),amb=sum(e[3] for e in group),
                pf=round(sum(v for v in values if v>0)/loss,4) if loss else None)


def _bootstrap(values):
    """Circular moving blocks of four consecutive OOS trades, fixed R sizing."""
    n = len(values)
    result = dict(n=n,block=BLOCK,seed=SEED,draws=0,dd95_r=None,loss_pct=None)
    if n<20:
        return result
    rng = random.Random(SEED)
    losses = 0
    dds = []
    for _ in range(DRAWS):
        pnl = peak = dd = 0.
        for offset in range(0,n,BLOCK):
            index = rng.randrange(n)
            for k in range(min(BLOCK,n-offset)):
                pnl += values[(index+k)%n]
                peak = max(peak,pnl)
                dd = max(dd,peak-pnl)
        losses += pnl<0
        dds.append(dd)
    result.update(draws=DRAWS,dd95_r=round(sorted(dds)[math.ceil(.95*DRAWS)-1],4),
                  loss_pct=round(100*losses/DRAWS,2))
    return result


def run(rows):
    bars = _validated(rows)
    n = len(bars)
    events = []
    for i in range(LOOKBACK,n-HOLD):
        setup = _setup(bars,i)
        if setup:
            event = _trade(bars,i,setup)
            if event:
                events.append(event)
    selected, counts = [], {}
    oos = {name:[] for name in RULES}
    folds = 0
    for cut in range(LOOKBACK+TRAIN,n-TEST+1,TEST):
        train = _window(events,cut-TRAIN,cut)
        test = _window(events,cut,cut+TEST)
        # Low-sample or nonpositive training means force abstention.
        scores = {k:fmean(e[2] for e in v) for k,v in train.items() if len(v)>=5}
        winner = max(scores,key=scores.get) if scores else 'skip'
        if scores.get(winner,0)<=0:
            winner = 'skip'
        counts[winner] = counts.get(winner,0)+1
        selected.extend(test.get(winner,[]))
        for key in RULES:
            oos[key].extend(test[key])
        folds += 1
    ranking = [dict(rule=k,**_summary(v)) for k,v in oos.items()]
    ranking.sort(key=lambda x:x['mean'] if x['n'] else -math.inf,reverse=True)
    split = dict(train=TRAIN,test=TEST,purge=HOLD,folds=folds,
                 first_test_ms=bars[LOOKBACK+TRAIN][0] if folds else None,
                 last_test_ms=bars[LOOKBACK+TRAIN+folds*TEST-1][0] if folds else None)
    return dict(bars=n,status='OK' if folds else 'INSUFFICIENT',split=split,
                cost_bps_side=round(COST*10000,2),funding=False,ranking=ranking,
                selected=dict(picks=counts,**_summary(selected)),
                mc=_bootstrap([e[2] for e in selected]))
