"""Observational research only. No exchange client, orders, or training writes."""
from collections import defaultdict
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
from statistics import mean

from strategy_diagnostics import M15, quality

BARS = 32
TRIGGERS = (.75, 1., 1.25, 1.65)
COST = .00055 + .0002  # taker + assumed slippage per side
SKIP = {'ERROR', 'ROLLOVER', 'INVALID_METRIC', 'INVALIDATED', 'LEVELS',
        'UNCLASSIFIED', 'DUPLICATE', 'SHORT_20H_HISTORY'}


def realistic_rr(rows, side, entry, stop, atr, wall=None, touches=0):
    """Cap price room by prior swings, nearby wall and median 8h excursion."""
    sign = {'LONG': 1, 'SHORT': -1}[side]
    risk = sign * (entry - stop)
    if not all(math.isfinite(x) and x > 0 for x in (entry, stop, risk, atr)):
        raise ValueError('bad geometry')
    prices = [float(r[2 if sign == 1 else 3]) for r in rows[-192:]]
    if len(prices) < 96:
        raise ValueError('insufficient lookback')
    pivots = [sign*(p-entry) for i, p in enumerate(prices)
              if 2 <= i < len(prices)-2 and sign*(p-entry) > 0
              and sign*p == max(sign*q for q in prices[i-2:i+3])]
    moves = []
    for i in range(len(prices)-BARS+1):
        start = float(rows[-len(prices)+i][1])
        moves.append(max(sign*(p-start) for p in prices[i:i+BARS]))
    room = sorted(moves)[len(moves)//2]
    limits = {'historical': room}
    if pivots:
        limits['swing'] = min(pivots)
    if wall is not None and math.isfinite(wall) and touches >= 2:
        limits['wall'] = max(0., wall - .1*atr)
    # Volume around repeated highs/lows is a liquidity proxy, not book depth.
    turns = [r[4]*r[5] for r in rows[-len(prices):]]
    threshold = sorted(turns)[int(.8*len(turns))]
    liquid = [sign*(p-entry) for p,v in zip(prices,turns)
              if v > threshold and sign*(p-entry) > 0]
    structural = min(limits.values())
    if liquid:
        limits['volume_level'] = max(0.,min(liquid)-.1*atr)
    distance = min(limits.values())
    def net(d):
        target = entry + sign*d
        return round((d-COST*(entry+target))/(risk+COST*(entry+stop)),4)

    return dict(net_room_r=net(distance), structural_room_r=net(structural),
                volume_drag_r=round(net(structural)-net(distance),4),
                binding=min(limits, key=limits.get),
                volatility_atr=round(room/atr, 4), touches=int(touches))


def replay(rows, side, stop, tp1=3., tp2=4.8, cost=COST):
    """Same full closed-bar window for all variants. Old stop first on collisions."""
    if len(rows) != BARS or any(b[0]-a[0] != M15 for a,b in zip(rows, rows[1:])):
        raise ValueError('incomplete')
    sign = {'LONG': 1, 'SHORT': -1}[side]
    entry = float(rows[0][1])
    unit = sign*(entry-stop)
    if not (0 < unit and 0 < stop and 2.30 < tp1 < tp2 and 0 <= cost < 1 and entry+sign*tp2*unit > 0):
        raise ValueError('invalid plan')
    path = []
    for _, o, h, l, c, *_ in rows:
        if not (0 < l <= min(o,c) <= max(o,c) <= h and math.isfinite(h)):
            raise ValueError('bad candle')
        op, high, low, close = [sign*(p-entry)/unit for p in (o,h,l,c)]
        path.append((op, max(high,low), min(high,low), close))
    result = {}
    for trigger in TRIGGERS:
        remain, lock, gross, fees = 1., -1., 0., entry*cost/unit
        mfe = mae = 0.
        ambiguous = False
        stage = 0
        steps = [(trigger,.30,.15), (2.30,0.,1.25), (tp1,.40,1.85), (tp2,.30,None)]
        for n,(op, best, worst, close) in enumerate(path, 1):
            # Terminal bar extremes may follow exit. Report completed prior bars only.
            if worst <= lock:
                ambiguous |= op > lock and best >= steps[stage][0]
                exit_r = min(op, lock)
                gross += remain*exit_r
                fees += remain*(entry+sign*exit_r*unit)*cost/unit
                break
            while stage < len(steps) and best >= steps[stage][0]:
                level, cut, new_lock = steps[stage]
                gross += level*cut
                fees += cut*(entry+sign*level*unit)*cost/unit
                remain -= cut
                stage += 1
                if new_lock is not None:
                    lock = new_lock
                    ambiguous |= worst <= lock
            if stage == len(steps):
                break
            mfe, mae = max(mfe, best), min(mae, worst)
            if n == BARS:
                gross += remain*close
                fees += remain*(entry+sign*close*unit)*cost/unit
        result[str(trigger)] = dict(net_r=round(gross-fees,5), bars=n,
                                    mfe=round(mfe,5), mae=round(mae,5), ambiguous=ambiguous)
    return result


def excursions(rows, opened, closed, side, entry, sl, step=M15):
    """Use complete bars strictly inside the fill interval."""
    start = ((opened+step-1)//step)*step
    end = closed//step*step
    if end <= start:
        return {'state':'too_short'}
    window = [r for r in rows if start <= r[0] < end]
    if [r[0] for r in window] != list(range(start,end,step)):
        return {'state':'missing'}
    sign = {'LONG':1, 'SHORT':-1}[side]
    risk = sign*(entry-sl)
    if risk <= 0:
        return {'state':'invalid'}
    changes = [sign*(p-entry)/risk for r in window for p in r[2:4]]
    return dict(state='done', bars=len(window), mfe=round(max(0.,max(changes)),5),
                mae=round(min(0.,min(changes)),5))


def demo_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS demo_paths(
        symbol TEXT, opened INTEGER, closed INTEGER, side TEXT, entry REAL, stop REAL,
        result TEXT, PRIMARY KEY(symbol,opened))""")


def queue_demo(directory, trade, records, ids):
    try:
        matched = {r['orderId']:int(r['updatedTime']) for r in records
                   if r.get('orderId') in ids and r.get('updatedTime')}
        if not ids or set(ids) != set(matched):
            print('LAB_NO_CLOSE_TIME')
            return
        with closing(sqlite3.connect(Path(directory)/'strategy_lab_v1.db',timeout=.1)) as db, db:
            demo_table(db)
            db.execute("INSERT OR IGNORE INTO demo_paths VALUES(?,?,?,?,?,?,NULL)",
                       (trade['symbol'], trade['opened_ms'], max(matched.values()),
                        trade['direction'], trade['entry_price'], trade['stop_loss']))
    except Exception as exc:
        print('LAB_DEMO_ERROR',type(exc).__name__)


def update_demo(db, data, now):
    demo_table(db)
    for symbol, opened, closed, side, entry, stop in db.execute(
            'SELECT symbol,opened,closed,side,entry,stop FROM demo_paths WHERE result IS NULL').fetchall():
        if closed > now:
            continue
        if opened < now-499*M15:
            result = {'state':'missing'}
        elif quality(data.get(symbol),M15,now):
            continue
        else:
            result = excursions(data[symbol],opened,closed,side,entry,stop)
        db.execute('UPDATE demo_paths SET result=? WHERE symbol=? AND opened=?',
                   (json.dumps(result),symbol,opened))
        print('DEMO_PATH',symbol,opened,json.dumps(result))


def summarize(values):
    total = peak = dd = 0.
    for value in values:
        total += value
        peak = max(peak, total)
        dd = max(dd, peak-total)
    return dict(n=len(values), preliminary=len(values)<30, win_pct=round(100*sum(v>0 for v in values)/len(values),2),
                mean_r=round(mean(values),4), sequence_dd_r=round(dd,4))


def band(score):
    return '<70' if score < .7 else '70-79' if score < .8 else '80-89' if score < .9 else '90+'


def report(conn, ledger=None):
    groups = defaultdict(list)
    status = dict(conn.execute('SELECT state,count(*) FROM samples GROUP BY state'))
    ambiguous = 0
    for side, gate, score, raw, context in conn.execute(
            "SELECT side,gate,score,result,context FROM samples WHERE state='done' ORDER BY start,symbol"):
        trials = json.loads(raw)
        base = trials['1.65']['net_r']
        groups['gate/'+gate+'/'+side].append(base)
        ctx = json.loads(context)
        groups['room/'+('>=1.65' if ctx['net_room_r'] >= 1.65 else '<1.65')].append(base)
        if 'structural_room_r' in ctx:
            for label, field in [('with_volume','net_room_r'),('no_volume','structural_room_r')]:
                value = ctx[field]
                tier = 'negative' if value < 0 else 'below_trigger' if value < 1.65 else 'above_trigger'
                groups['paired_room/'+label+'/'+tier].append(base)
            groups['binding/'+ctx['binding']].append(base)
        if score is not None:
            groups['shadow/'+side+'/'+band(score)].append(base)
        flagged = any(t['ambiguous'] for t in trials.values())
        ambiguous += int(flagged)
        for key, trial in trials.items():
            groups['exit/'+key].append(trial['net_r'])
            groups['delta/'+key].append(trial['net_r']-base)
            if not flagged:
                groups['unambiguous/'+key].append(trial['net_r'])
    if ledger and Path(ledger).is_file():
        with closing(sqlite3.connect(Path(ledger).resolve().as_uri()+'?mode=ro',uri=True,timeout=.15)) as db:
            for side, score, r in db.execute("""SELECT direction,quant_score,1.0*pnl/initial_risk
                    FROM trades WHERE confirmed=1 AND status IN ('WIN','LOSS','FLAT')
                    AND initial_risk>0 AND quant_score BETWEEN 0 AND 1 AND pnl IS NOT NULL
                    ORDER BY opened_ms,id"""):
                groups['demo/'+side+'/'+band(score)].append(r)
    paths = [json.loads(row[0]) for row in conn.execute(
        'SELECT result FROM demo_paths WHERE result IS NOT NULL')]
    done = [p for p in paths if p['state']=='done']
    stats = dict(measured=len(done), excluded=len(paths)-len(done))
    if done:
        stats.update(mean_mfe=round(mean(p['mfe'] for p in done),4),
                     mean_mae=round(mean(p['mae'] for p in done),4))
    return dict(status=status, demo_paths=stats, ambiguous=ambiguous,
                groups={k:summarize(v) for k,v in groups.items()})


class Lab:
    def __init__(self, directory, ledger):
        self.path = Path(directory)/'strategy_lab_v1.db'
        self.ledger = ledger
        self.last = None

    def observe(self, data, seeds, outcomes, now, tp1, tp2):
        try:
            self._observe(data, seeds, outcomes, now, tp1, tp2)
        except Exception as exc:
            print('LAB_ERROR', type(exc).__name__)

    def _observe(self, data, seeds, outcomes, now, tp1, tp2):
        bucket = now//M15*M15
        with closing(sqlite3.connect(self.path,timeout=.1)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS samples(
                symbol TEXT, birth TEXT, side TEXT, gate TEXT, start INTEGER, stop REAL,
                score REAL, context TEXT, state TEXT DEFAULT 'pending', result TEXT,
                PRIMARY KEY(symbol,birth,side))""")
            db.execute('CREATE INDEX IF NOT EXISTS pending ON samples(state,start)')
            update_demo(db, data, now)
            for sym, seed in seeds.items():
                gate = outcomes.get(sym,'UNCLASSIFIED')
                rows = data.get(sym)
                if gate in SKIP or quality(rows,M15,now):
                    continue
                try:
                    side, stop = seed['side'], float(seed['stop'])
                    entry = float(rows[-1][4])
                    ctx = realistic_rr(rows[:-1],side,entry,stop,seed['atr'],
                                       seed.get('wall'),seed.get('touches',0))
                    ctx.update(entry=entry, rs281=seed.get('rs281'), plan28=seed.get('plan28'), checks=seed.get('checks',{}), birth_metrics=seed.get('birth_metrics'), features=seed.get('features'), pattern=seed['pattern'], regime=seed['regime'],
                               tp1=float(tp1), tp2=float(tp2), atr=seed['atr'])
                    try:
                        from entry21 import features
                        ctx['entry21']=features(rows[:-1],side)
                    except (ValueError,TypeError,ArithmeticError,KeyError):
                        print('ENTRY21_INVALID',sym)
                    db.execute("""INSERT OR IGNORE INTO samples
                        (symbol,birth,side,gate,start,stop,score,context) VALUES (?,?,?,?,?,?,?,?)""",
                        (sym,seed['birth'],side,gate,bucket+M15,stop,seed.get('score'),
                         json.dumps(ctx,allow_nan=False)))
                    if db.execute('SELECT changes()').fetchone()[0]:
                        print('LAB_SAMPLE',sym,gate,json.dumps(ctx))
                except (ValueError,TypeError,ArithmeticError):
                    print('LAB_INVALID',sym)
            db.execute("UPDATE samples SET state='missing' WHERE state='pending' AND start<?",
                       (bucket-480*M15,))
            for key, sym, start, side, stop, raw in db.execute(
                    "SELECT rowid,symbol,start,side,stop,context FROM samples WHERE state='pending' AND start<=?",
                    (bucket-BARS*M15,)).fetchall():
                rows = data.get(sym)
                if quality(rows,M15,now):
                    continue
                window = [r for r in rows if start <= r[0] < start+BARS*M15]
                if len(window) != BARS:
                    continue
                ctx = json.loads(raw)
                try:
                    result = replay(window,side,stop,ctx['tp1'],ctx['tp2'])
                except ValueError:
                    db.execute("UPDATE samples SET state='invalid' WHERE rowid=?", (key,))
                    continue
                db.execute("UPDATE samples SET state='done',result=? WHERE rowid=?",
                           (json.dumps(result),key))
                print('LAB_RESULT',sym,start,json.dumps(result))
            if self.last != bucket:
                db.execute('DELETE FROM demo_paths WHERE closed<?',(bucket-96*90*M15,))
                db.execute('DELETE FROM samples WHERE start<?',(bucket-96*90*M15,))
                db.commit()
                print('LAB_REPORT',json.dumps(report(db,self.ledger)))
                self.last = bucket


if __name__ == '__main__':
    import sys
    directory = Path(sys.argv[1] if len(sys.argv)>1 else '/data')
    with closing(sqlite3.connect((directory/'strategy_lab_v1.db').resolve().as_uri()+'?mode=ro')) as db:
        print(json.dumps(report(db,directory/'skalpel_demo_v172.db'),indent=2))
