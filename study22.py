"""Read-only V22 diagnostics. No exchange client, execution hooks or shared policy."""
from collections import Counter, defaultdict
import json
import math
from statistics import median

from entry21 import session, stats
from review20 import read
from strategy_diagnostics import M15

DAY = 86400000
HORIZON = 32*M15
GATES = ('score', 'structure', 'break', 'shock')
ARMS = ('v21', *GATES, 'all')


def masks(f, side):
    aligned = f['regime'] == ('UP' if side == 'LONG' else 'DOWN')
    # Freeze the score and regime even when dropping a veto.
    # This reveals redundant gates, including the SHOCK/structure overlap.
    structure = (f['confirmed'] if f['regime'] == 'RANGE' else
                 aligned and f['breakout'])
    checks = (f['score'] >= 60, structure,
              not (f['failed_break'] or f['wick_reject']), f['regime'] != 'SHOCK')
    failed = {k for k, ok in zip(GATES, checks) if not ok}
    return {'v21': bool(f['passed']), 'all': True,
            **{k: not (failed - {k}) for k in GATES}}


def summarize(events, arm):
    accepted = [r for _, r, flags in events if flags[arm]]
    change = [r * (int(flags[arm])-int(flags['v21'])) for _, r, flags in events]
    return dict(stats(accepted), opportunities=len(events),
                per_r=round(sum(accepted)/len(events), 5) if events else None,
                delta=stats(change)['mean'])


def evaluate(events):
    # Events are already purged at every fold boundary by history21.
    arms = {k: summarize(events,k) for k in ARMS}
    folds = []
    for period in (1, 2):
        train = [e for e in events if e[0] < period]
        test = [e for e in events if e[0] == period]
        best, score = 'skip', 0.
        for k in ARMS:
            metric = summarize(train,k)
            if metric['n'] >= 10 and metric['per_r'] > score:
                best, score = k, metric['per_r']
        vals = [r if flags.get(best,False) else 0. for _,r,flags in test]
        folds.append(dict(period=period+1, train=len(train), selected=best,
                          taken=sum(int(f.get(best,False)) for _,_,f in test),
                          test=stats(vals), baseline=summarize(test,'v21')['per_r']))
    return dict(arms=arms, folds=folds)


def recovery(file, cutoff):
    rows = read(file, """SELECT s.start,s.symbol,t.result,t.attempts FROM samples s
        LEFT JOIN trials19 t USING(symbol,birth,side)
        WHERE s.side='SHORT' AND s.gate='RANGE_MTF_REV'
        ORDER BY s.start,s.symbol,s.birth""")
    counts = Counter()
    before, after, independent = [], [], []
    free = 0
    for row in rows:
        new = row['start']-M15 >= cutoff
        bucket = 'new' if new else 'old'
        if row['result'] is None:
            counts[bucket+('_unresolved' if (row['attempts'] or 0)>=5 else '_pending')] += 1
            continue
        try:
            t = json.loads(row['result'])['trials']['market']['1.65']
            value = float(t['budget_r'])
            if not math.isfinite(value) or type(t['ambiguous']) is not bool:
                raise ValueError()
            if t['ambiguous']:
                counts[bucket+'_ambiguous'] += 1
                continue
        except (ValueError, KeyError, TypeError, OverflowError):
            counts[bucket+'_invalid'] += 1
            continue
        (after if new else before).append(value)
        if new and row['start'] >= free:
            independent.append(value)
            free = row['start'] + HORIZON
    return dict(cutoff_ms=cutoff, previous=stats(before), prospective=stats(after),
                spaced=stats(independent), counts=dict(counts),
                status='COLLECT' if len(after)<30 else 'REVIEW_ONLY')


def forex(file, now):
    start = now//M15*M15
    query = f"""SELECT s.symbol,s.bucket,s.reason,d.data FROM scans s
        LEFT JOIN details191 d USING(symbol,bucket)
        WHERE s.bucket >= {start-7*DAY} AND s.bucket < {start}
        ORDER BY s.bucket,s.symbol"""
    groups = defaultdict(list)
    for row in read(file, query):
        groups[row['symbol']+'/'+session(row['bucket'])].append(row)
    report = {}
    for key, rows in groups.items():
        reasons = Counter(r['reason'] for r in rows)
        spreads, ratios = [], []
        news = 0
        for row in rows:
            try:
                d = json.loads(row['data'])
                news += int(d.get('news') == 'NEWS')
                spread, limit = float(d['spread_pips']), float(d['limit_pips'])
                if spread < 0 or limit <= 0 or not math.isfinite(spread+limit):
                    continue
                spreads.append(spread)
                ratios.append(spread/limit)
            except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
                continue
        report[key] = dict(n=len(rows), reasons=dict(reasons), news=news,
                           measured=len(spreads), over=sum(x>1 for x in ratios),
                           median_pips=median(spreads) if spreads else None,
                           median_ratio=round(median(ratios),3) if ratios else None)
    return report
