"""Chronological directional experiment. Only complete M15 bars enter this module."""
from collections import defaultdict, deque
from math import exp, fsum, isfinite, tanh

from engine24 import active
from replay194 import STEP, _validated
from study281 import signals

HOUR = 4*STEP
DAY = 24*HOUR
WARM = 150
CUTOFF = .56
NAMES = ('bias', 'hour', 'four_hour', 'location', 'wick', 'channel20', 'newton',
         'sweep', 'bb_rsi', 'london', 'atr_band', 'fib')


def vector(rows, i):
    found, atr = signals(rows, i)
    _, o, h, l, c, _ = rows[i]
    if atr <= 0:
        return None
    prior = rows[i-20:i]
    top, bottom = max(r[2] for r in prior), min(r[3] for r in prior)
    location = 2*(c-bottom)/(top-bottom)-1 if top > bottom else 0.
    wick = ((min(c,o)-l)-(h-max(c,o)))/(h-l) if h > l else 0.
    return (1., tanh((c-rows[i-4][4])/(2*atr)), tanh((c-rows[i-16][4])/(4*atr)),
            max(-1., min(1., location)), wick, *(found.get(k, 0) for k in NAMES[5:]))


def probability(weights, x):
    return 1/(1+exp(-max(-8., min(8., fsum(w*v for w,v in zip(weights,x))))))


def prediction(model, x):
    p = probability(model['w'], x)
    plain = probability(model['no_fib'], x[:-1])
    prior = (model['up']+10)/(model['n']+20)
    # Down means not strictly up, including a zero return.
    return dict(p=p, plain=plain, prior=prior, side=1 if p>=CUTOFF else -1 if p<=1-CUTOFF else 0,
                fib=x[-1], mom=1 if x[1]>0 else -1 if x[1]<0 else 0)


def learn(model, x, y):
    for weights, inputs in [(model['w'], x), (model['no_fib'], x[:-1])]:
        err = y-probability(weights, inputs)
        for i,v in enumerate(inputs):
            weights[i] += .025*(err*v-.005*weights[i])
    model['n'] += 1
    model['up'] += y


def sample(pred, move, cost, stamp, gate='ARCHIVE'):
    if not isfinite(move+cost) or cost < 0:
        raise ValueError('invalid label')
    return dict(pred, move=move, cost=cost, t=stamp, gate=gate)


def summarize(items):
    n = len(items)
    def avg(values):
        return round(fsum(values)/n, 6) if n else None
    days = len({v['t']//DAY for v in items})
    def loss(k):
        return avg((x[k]-int(x['move']>0))**2 for x in items)
    def net(key, mult=1, clear=False):
        return avg(x[key]*x['move']-mult*x['cost'] if x[key] and
                   (not clear or x['gate']=='CLEAR') else 0. for x in items)
    brier, base, plain = loss('p'), loss('prior'), loss('plain')
    n_calls = sum(bool(x['side']) for x in items)
    daily = defaultdict(float)
    for x in items:
        daily[x['t']//DAY] += x['side']*x['move']-x['cost'] if x['side'] else 0.
    excess = fsum(daily.values())-max(daily.values(),default=0.)
    status = 'COLLECT'
    if days >= 30 and n >= 100 and n_calls >= 30:
        status = 'REVIEW' if (brier < base and net('side',2)>0 and excess>0) else 'REJECT'
    return dict(n=n, days=days, calls=n_calls, brier=brier, prior=base, screen=status,
                without_best_day_sum=round(excess,5) if days>1 else None,
                gain=round(base-brier,6) if n else None,
                fib_gain=round(plain-brier,6) if n else None,
                accuracy=avg((x['p']>.5)==(x['move']>0) for x in items),
                wins=sum(x['side']*x['move']>x['cost'] for x in items if x['side']),
                gross=net('side',0), net=net('side'), stress=net('side',2),
                momentum=net('mom'), fib=net('fib'),
                clear_only=net('side',clear=True) if any(x['gate']!='ARCHIVE' for x in items) else None)


def fit(raw, fx, cutoff, trace=None):
    """Warm start on old hours, then test on the last 30 UTC days before cutoff.
    Purge the delay between making a prediction and observing its result.
    The following hourly forecast is issued BEFORE the previous result is known.
    """
    if cutoff % DAY:
        raise ValueError('UTC day')
    rows = _validated(r for r in raw if int(r[0]) < cutoff)
    model = dict(n=0, up=0, w=[0.]*len(NAMES), no_fib=[0.]*(len(NAMES)-1),
                 cutoff=cutoff, through=rows[-1][0]+STEP if rows else None)
    if not rows or rows[-1][0]+STEP != cutoff:
        raise ValueError('archive lag')
    pending = deque()
    test = []
    for i in range(32, len(rows)-5):
        t = rows[i][0]+STEP
        if t % HOUR or (fx and not active(t+STEP)):
            continue
        while pending and pending[0][0] <= t:
            _, features, label = pending.popleft()
            learn(model, features, label)
        x = vector(rows, i)
        if x is None:
            continue
        pred = prediction(model, x)
        if trace is not None:
            trace(t, pred.copy(), model['n'])
        # One full M15 is skipped. Hold the following four completed bars.
        move = 10000*(rows[i+5][4]/rows[i+2][1]-1)
        if model['n'] >= WARM and t >= cutoff-30*DAY:
            test.append(sample(pred, move, 13. if fx else 15., t))
        pending.append((t+5*STEP, x, int(move>0)))
    for maturity, x, y in pending:
        if maturity <= cutoff:
            learn(model, x, y)
    model['test'] = summarize(test)
    return model


def forecast(model, raw, bucket, fx, spread):
    if (model['cutoff'] != bucket//DAY*DAY or model['through'] != model['cutoff']
            or model['n'] < WARM or bucket % STEP):
        return None
    # Caller supplies only closed bars. Refuse a stale suffix or a forming tail.
    rows = _validated(raw[-33:])
    if len(rows) < 33 or rows[-1][0] != bucket-STEP:
        return None
    if fx and (spread is None or not isfinite(spread) or not 0 <= spread < 1000):
        return None
    x = vector(rows, len(rows)-1)
    if x is None:
        return None
    p = prediction(model, x)
    evidence = sorted(((NAMES[i], round(x[i]*w,5))
                       for i,w in enumerate(model['w']) if i and x[i]*w),
                      key=lambda pair: -abs(pair[1]))[:2]
    return dict(p, basis=evidence, cost=13.+spread if fx else 15., trained=model['n'],
                through=model['through'], active=not fx or active(bucket+STEP))
