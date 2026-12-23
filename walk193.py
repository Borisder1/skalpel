"""Read-only, cost-inclusive M1 diagnostics. No order or training writes."""
from collections import Counter
from datetime import datetime, timezone
from itertools import groupby
import json
import math
from statistics import fmean

CUTOFF = int(datetime(2026, 12, 23, 14, 27, tzinfo=timezone.utc).timestamp()*1000)
HORIZON = 480*60_000
# Signals are sampled during the M15 candle before the simulated entry.
PURGE = HORIZON + 15*60_000
TRAIN, TEST = 100, 30
MODES = ('market', '0.25', '0.5', 'm5', 'reclaim')


def _mean(values):
    return round(fmean(values), 5) if values else None


def _stats(rows):
    if not rows:
        return {'n': 0, 'wins': 0, 'losses': 0, 'mean': None}
    values = [r[2]['market'] for r in rows]
    gains = sum(v for v in values if v > 0)
    losses = -sum(v for v in values if v < 0)
    counts, profits = Counter(), Counter()
    clean, stress, nonoverlap = [], [], []
    next_open = 0
    for (start, symbol, _, ambiguous, cost), value in zip(rows, values):
        counts[symbol] += 1
        profits[symbol] += max(value, 0)
        if not ambiguous:
            clean.append(value)
        # 50% additional planned round-trip costs, fixed original risk budget.
        # This is a sensitivity test, not a reconstruction of actual exit fees.
        stress.append(value - .5*cost/(1+cost))
        if start >= next_open:
            nonoverlap.append(value)
            next_open = start + HORIZON
    best, total = profits.most_common(1)[0]
    return dict(n=len(rows), wins=sum(v>0 for v in values), losses=sum(v<0 for v in values),
                mean=_mean(values), pf=round(gains/losses, 4) if losses else None,
                symbols=len(counts), max_symbol_n=max(counts.values()),
                days=len({r[0]//86400000 for r in rows}),
                top_gain_symbol=best if gains else None,
                top_gain_frac=round(total/gains, 4) if gains else None,
                ex_top_symbol=_mean([v for r,v in zip(rows,values) if r[1]!=best]) if gains else None,
                ex_best=_mean(sorted(values)[:-1]) if gains else None,
                clean_n=len(clean), clean_mean=_mean(clean), stress_mean=_mean(stress),
                nonoverlap_n=len(nonoverlap), nonoverlap_mean=_mean(nonoverlap))


def _walk(rows):
    """Fixed policy, subsequently recomputed from available completed labels.

    Before each test block, fit on the most recent complete training groups.
    Group by simulated open to avoid splitting correlated symbols. Missing
    fills count as zero. Abstaining wins ties at zero. No test tuning.
    """
    batches = [(k,list(g)) for k,g in groupby(rows, key=lambda x:x[0])]
    left = right = 0
    train_n = 0
    chosen, baseline, selections = [], [], Counter()
    first = last = None
    i = 0
    while i < len(batches):
        start = batches[i][0]
        while right < i and batches[right][0] + PURGE <= start:
            train_n += len(batches[right][1])
            right += 1
        while left < right and train_n - len(batches[left][1]) >= TRAIN:
            train_n -= len(batches[left][1])
            left += 1
        if start < CUTOFF or train_n < TRAIN:
            i += 1
            continue
        scores = {m: sum(r[2][m] for _,g in batches[left:right] for r in g) for m in MODES}
        mode = max(scores, key=scores.get)
        if scores[mode] <= 0:
            mode = 'skip'
        test = []
        while i < len(batches) and len(test) < TEST:
            test.extend(batches[i][1])
            i += 1
        if len(test) < TEST:
            break
        first = first or start
        last = test[-1][0]
        selections[mode] += 1
        chosen.extend(r[2].get(mode, 0.) for r in test)
        baseline.extend(r[2]['market'] for r in test)
    return dict(folds=sum(selections.values()), n=len(chosen), selected=dict(selections),
                first=first, last=last, mean=_mean(chosen), market=_mean(baseline),
                delta=_mean([x-y for x,y in zip(chosen,baseline)]))


def report(db):
    """Use only the original crypto ledger. No SQL writes or exchange calls."""
    data, shorts, paired = [], [], []
    pending = unresolved = invalid = omitted = 0
    query = """SELECT s.start,s.symbol,s.side,s.gate,t.result,t.attempts
        FROM samples s LEFT JOIN trials19 t USING(symbol,birth,side)
        ORDER BY s.start,s.symbol,s.birth,s.side"""
    for start,sym,side,gate,raw,attempts in db.execute(query):
        target = gate=='RANGE_MTF_REV' and side=='SHORT'
        if raw is None:
            if target:
                if (attempts or 0) >= 5:
                    unresolved += 1
                else:
                    pending += 1
            continue
        try:
            record = json.loads(raw)
            trials = record['trials']
            base = trials['market']['1.65']
            values = {m:float(trials[m]['1.65']['budget_r']) if m in trials else 0. for m in MODES}
            cost = float(base['cost_to_stop'])
            if not all(map(math.isfinite, [cost,*values.values()])) or cost < 0:
                raise ValueError('bad metrics')
            row = (start,sym,values,base['ambiguous'],cost)
            if target:
                shorts.append(row)
            # V19.2 introduced reclaim. Earlier absent modes are unobserved.
            if record.get('version',0) >= 192:
                data.append(row)
                if target:
                    paired.append(row)
            else:
                omitted += 1
        except (ValueError,TypeError,KeyError,OverflowError):
            omitted += 1
            invalid += int(target)
    return dict(short=_stats(shorts), pre=_stats([r for r in shorts if r[0]<CUTOFF]),
                post=_stats([r for r in shorts if r[0]>=CUTOFF]),
                pending=pending, unresolved=unresolved, invalid=invalid, omitted_all=omitted,
                short_wf=_walk(paired),
                all_wf=_walk(data))
