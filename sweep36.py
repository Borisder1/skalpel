"""Fixed sweep experiment. Closed public M15, no trading callbacks or network."""
from collections import defaultdict
from random import Random

from paths34 import DAY, FEE, avg, path, stats
from replay194 import STEP, _validated

TARGETS = (2, 3, 4, 5)
BARS = 32
MODES = ('early', 'confirm', 'delay', 'fib', 'p60', 'p65', 'matched', 'delta')
LEVELS = {'p60': .60, 'fib': .618, 'p65': .65}


def cue(rows, i):
    prior = rows[i-24:i]
    top, bottom = max(b[2] for b in prior), min(b[3] for b in prior)
    _, _, high, low, close, _ = rows[i]
    if not bottom < close < top or (low < bottom) == (high > top):
        return None
    sign = 1 if low < bottom else -1
    atr = sum(max(rows[j][2], rows[j-1][4])-min(rows[j][3], rows[j-1][4])
              for j in range(i-13, i+1))/14
    wick = low if sign > 0 else high
    return sign, wick-sign*.1*atr, sign*(close-wick)/(high-low)


def simulate(rows, offset, sign, stop, target, rates):
    result = path(rows, offset, sign, stop, target, rates)
    entry = rows[offset][1]
    distance = sign*(entry-stop)
    # Keep before/after friction on one budget, also expose pure price multiples.
    result['price_r'] = result['price'] * (distance + FEE*(entry+stop)) / distance
    return result


def outcomes(rows, i, signal, delta):
    sign, stop, recovery = signal
    window = [b[:5] for b in rows[i+1:i+1+BARS]]
    if len(window) != BARS:
        raise ValueError('incomplete horizon')
    def leg(offset):
        price = window[offset][1]
        if sign*(price-stop) <= 0 or min(stop, price+5*(price-stop)) <= 0:
            return None
        return {r:simulate(window, offset, sign, stop, r, {}) for r in TARGETS}

    arms = {'early':leg(0)}
    _, o, high, low, close = window[0]
    extreme = rows[i][2 if sign > 0 else 3]
    if (sign*(close-extreme) > 0 and sign*(close-o) > 0
            and sign*((low if sign > 0 else high)-stop) > 0):
        confirmed = arms['confirm'] = leg(1)
        if sign*(window[1][3 if sign > 0 else 2]-stop) > 0:
            arms['delay'] = leg(2)
        for key, threshold in LEVELS.items():
            if recovery >= threshold:
                arms[key] = confirmed
        if delta is not None:
            arms['matched'] = confirmed
            if sign*delta > 0:
                arms['delta'] = confirmed
    return arms


def observe(symbol, raw, start, end, flow):
    """Reserve nonoverlapping opportunities before checking any future bars."""
    rows = _validated(raw)
    if not rows or rows[0][0] != start-24*STEP or rows[-1][0] != end-STEP:
        raise ValueError('archive coverage')
    free = 24
    for i in range(24, len(rows)-BARS):
        if i < free:
            continue
        signal = cue(rows, i)
        if signal is None:
            continue
        free = i+BARS
        t = rows[i][0]+STEP
        entry = rows[i+1][1]
        moves = [1e4*signal[0]*(rows[i+n][4]/entry-1) for n in (4,16)]
        yield t, symbol, signal[0], moves, outcomes(rows, i, signal, flow.get((symbol,t)))


def clustered(pairs):
    """Descriptive percentile interval on the paired mean, resampling whole UTC days."""
    days = defaultdict(list)
    for t, diff in pairs:
        days[t//DAY].append(diff)
    result = dict(mean=avg([d for _, d in pairs]), days=len(days), ci=None)
    if len(days) >= 10:
        group = [(sum(v), len(v)) for v in days.values()]
        rng = Random(36)
        draws = []
        for _ in range(1000):
            sample = rng.choices(group, k=len(group))
            draws.append(sum(x for x, _ in sample)/sum(n for _, n in sample))
        draws.sort()
        result['ci'] = [round(draws[i], 6) for i in (24,974)]
    return result


def detail(series):
    a = stats(series)
    live = [v for _,_,v in series if v is not None]
    plus = sum(max(v['net'],0) for v in live)
    minus = sum(max(-v['net'],0) for v in live)
    return dict(n=a['n'], per=a['per'], trade=a['trade'], stress=a['stress'],
                gross=avg([v['price_r'] for v in live]), before=avg([v['price'] for v in live]),
                wins=a['wins'], tp=a['tp'],
                pf=round(plus/minus,4) if minus else None,
                dd=a['dd'], ties=a['ties'], positive=a['positive'])


def summarize(events):
    events = sorted(events, key=lambda x:x[:2])
    report = dict(n=len(events), arms={}, contrasts={}, sides={}, markets={})
    for mode in MODES:
        pool = events if mode not in ('matched','delta') else [
            x for x in events if x[4].get('matched')]
        for r in TARGETS:
            seq = [(t,s,(a.get(mode) or {}).get(r)) for t,s,_,_,a in pool]
            report['arms'][mode+str(r)] = detail(seq)
    def value(arms, key):
        return arms[key][3]['net'] if key and arms.get(key) else 0.
    for left,right in [('early',None),('confirm',None),('confirm','early'),
                       ('delay','confirm'),('fib','confirm'),('delta','matched')]:
        pairs = [(t,value(a,left)-value(a,right)) for t,_,_,_,a in events
                 if left!='delta' or a.get('matched')]
        report['contrasts'][left+'-'+(right or 'flat')] = clustered(pairs)
    # Diagnostics on the intersection separate timing from abstentions.
    # Applying these retrospective labels to the earlier entry would leak data.
    for later,earlier in [('confirm','early'),('delay','confirm')]:
        both = [(t,value(a,later)-value(a,earlier)) for t,_,_,_,a in events
                if a.get(later) and a.get(earlier)]
        report['contrasts'][later+'-paired'] = dict(n=len(both),**clustered(both))
    for side in (-1,1):
        pool = [x for x in events if x[2]==side]
        report['sides']['LONG' if side>0 else 'SHORT'] = dict(
            n=len(pool), h1=avg([x[3][0] for x in pool]), h4=avg([x[3][1] for x in pool]),
            early=avg([value(x[4],'early') for x in pool]),
            confirm=avg([value(x[4],'confirm') for x in pool]))
    for symbol in sorted({x[1] for x in events}):
        report['markets'][symbol] = avg([value(x[4],'confirm') for x in events if x[1]==symbol])
    report['direction'] = [clustered([(x[0],x[3][i]) for x in events]) for i in (0,1)]
    return report


def m5_study(rows, side, stop, ctx, rates):
    """Secondary selected sample. Keep the existing M1 anchor and funding events."""
    from replay28 import entries
    f = ctx.get('entry21') or {}
    if f.get('asof') != rows[0][0]-STEP or f.get('confirmed') is not True:
        return {}
    sign = {'LONG':1,'SHORT':-1}[side]
    result = {}
    for mode,i in entries(rows,sign,stop,ctx['atr']):
        if mode not in ('market','confirm') or sign*(rows[i][1]-stop)<=0:
            continue
        for r in TARGETS:
            result[mode+str(r)] = simulate(rows,i,sign,stop,r,rates)
    return result


def selected(cache):
    last, rows, unknown = {}, [], 0
    for key in sorted(cache,key=lambda k:(k[3],k[:3])):
        sym,_,_,t = key
        if t < last.get(sym,-BARS*STEP)+BARS*STEP:
            continue
        last[sym] = t
        data = (cache[key] or {}).get('v36')
        if data is None:
            unknown += 1
        elif data:
            rows.append((t,sym,data))
    result = {}
    for r in TARGETS:
        for mode in ('market','confirm','same'):
            series = [(t,s,a.get(mode+str(r)) if mode!='same' else
                       a['market'+str(r)] if 'confirm3' in a else None) for t,s,a in rows]
            result[mode+str(r)] = detail(series)
    return dict(n=len(rows),unknown=unknown,arms=result)
