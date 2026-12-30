"""Research on matched hourly opportunities. No order, market or account client."""
from collections import defaultdict
from math import fsum, isfinite
from statistics import median

from direction32 import DAY, STEP
from entry21 import session


def action(probability):
    if not isfinite(probability) or not 0 <= probability <= 1:
        raise ValueError('probability')
    return 1 if probability >= .56 else -1 if probability <= .44 else 0


def _arm(rows, field):
    # Reuse the recorded action for V32 even if its threshold later changes.
    n = len(rows)
    calls = correct = wins = 0
    net = stress = gross = peak = drawdown = loss = 0.
    by_day = defaultdict(float)
    for r in rows:
        prob, move, cost = r[field], r['move'], r['cost']
        side = action(prob)
        if field == 'p':
            side = r['side']
        if side not in (-1, 0, 1) or not isfinite(move + cost) or cost < 0:
            raise ValueError('sample')
        loss += (prob - int(move > 0))**2
        if not side:
            continue
        calls += 1
        correct += int(side * move > 0)
        pnl = side * move - cost
        wins += int(pnl > 0)
        gross += side * move
        net += pnl
        stress += pnl - cost
        peak = max(peak, net)
        drawdown = max(drawdown, peak - net)
        by_day[r['t'] // DAY] += pnl
    return dict(calls=calls, correct=correct, wins=wins,
                brier=round(loss/n, 8), net=round(net/n, 5), stress=round(stress/n, 5),
                net_call=round(net/calls, 5) if calls else None,
                gross_call=round(gross/calls, 5) if calls else None,
                dd=round(drawdown, 5), call_days=len(by_day),
                ex_best=round(fsum(by_day.values())-max(by_day.values()), 5)
                if len(by_day)>1 else None)


def paired(items):
    """One instrument, chronological order, same observation and cost for each arm."""
    rows = sorted(items, key=lambda x:x['t'])
    n = len(rows)
    if not n:
        return {'n':0}
    if len({r['t'] for r in rows}) != n:
        raise ValueError('duplicate hour')
    full, plain, base = (_arm(rows, k) for k in ('p','plain','prior'))
    return dict(n=n, days=len({r['t']//DAY for r in rows}),
                full=full, plain=plain, prior=base, cash=0.,
                changed=sum(r['side'] != action(r['plain']) for r in rows),
                gain=round(base['brier']-full['brier'], 8),
                fib_gain=round(plain['brier']-full['brier'], 8),
                fib_net=round(full['net']-plain['net'], 5))


def session_costs(items):
    groups = defaultdict(list)
    for item in items:
        name = session(item['t'] + STEP)
        if name != 'OFF':
            groups[name].append(item)
    return {name:dict(n=len(rows), cost=round(median(r['cost'] for r in rows), 4),
                      move=round(median(abs(r['move']) for r in rows), 4),
                      over=sum(abs(r['move']) > r['cost'] for r in rows))
            for name,rows in groups.items()}


def breakdown(symbols):
    result = {}
    for (symbol, fx), items in sorted(symbols.items()):
        row = paired(items)
        row['fx'] = fx
        if fx:
            row['sessions'] = session_costs(items)
        result[symbol] = row
    return result
