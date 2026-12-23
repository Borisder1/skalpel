"""Paired shadow experiments. Never imported by the execution layer."""
from collections import defaultdict
import json
import math
import zlib

MODES = ('0.25','0.5','m5','reclaim','regime')


def classify(ctx):
    f = ctx.get('features') or ctx.get('birth_metrics') or {}
    adx, vol = f.get('adx'), f.get('volume')
    if not all(isinstance(x,(int,float)) and math.isfinite(x) and x >= 0 for x in (adx,vol)):
        return 'UNKNOWN'
    if vol >= 1.5 and adx >= 20:
        return 'IMPULSE'
    return 'TREND' if adx >= 25 else 'RANGE' if adx < 20 else 'TRANSITION'


def reclaim(rows, sign, atr):
    # Require a 0.25 ATR pullback, then a completed close back through the anchor.
    anchor = rows[0][1]
    touched = False
    for i,bar in enumerate(rows[:30]):
        touched |= sign*(bar[3 if sign == 1 else 2]-anchor) <= -.25*atr
        if touched and sign*(bar[4]-anchor) > 0:
            return i+1,rows[i+1][1]


def add_modes(record, ctx):
    profile = classify(ctx)
    record['regime192'] = profile
    mode = {'TREND':'0.25','RANGE':'0.5','IMPULSE':'reclaim','TRANSITION':'m5'}.get(profile)
    if mode and mode in record['trials']:
        record['trials']['regime'] = record['trials'][mode]
    record['version'] = 192
    return record


def upgrade(db, experiment, limit=8):
    # Never re-download old windows or mix unavailable history with no-fills.
    rows = db.execute("""SELECT t.symbol,t.birth,t.side,t.start,s.stop,s.context,c.pack
        FROM trials19 t JOIN samples s USING(symbol,birth,side)
        JOIN minute_cache c ON c.symbol=t.symbol AND c.start=t.start
        WHERE t.result IS NOT NULL AND t.result NOT LIKE '%"budget_r":%'
        ORDER BY t.start DESC LIMIT ?""",(limit,)).fetchall()
    for sym,birth,side,start,stop,raw,pack in rows:
        try:
            bars,events = json.loads(zlib.decompress(pack))
            rates = {int(e['fundingRateTimestamp']):float(e['fundingRate']) for e in events}
            data = experiment(bars,start,side,stop,json.loads(raw),rates)
            with db:
                db.execute("UPDATE trials19 SET result=? WHERE symbol=? AND birth=? AND side=?",
                           (json.dumps(data,allow_nan=False),sym,birth,side))
        except (ValueError,TypeError,KeyError,zlib.error):
            print('M1_CACHE_INVALID',sym,start)


def audit(db, stats, evaluate):
    groups = defaultdict(list)
    budget = defaultdict(list)
    count = legacy = 0
    selected,checked = db.execute('SELECT sum(selected),sum(checked) FROM health19').fetchone()
    coverage = (checked or 0)/(selected or 1)
    query = """SELECT t.start,t.side,s.gate,s.context,t.result FROM trials19 t
        JOIN samples s USING(symbol,birth,side) WHERE t.result IS NOT NULL
        ORDER BY t.start,t.symbol,t.birth"""
    for start,side,gate,raw,result in db.execute(query):
        rec = json.loads(result)
        ctx = json.loads(raw)
        trials = rec['trials']
        base = trials['market']['1.65']
        count += 1
        legacy += rec.get('version') != 192
        def add(key, candidate, filled=True):
            groups[key].append((start,candidate.get('r',0),base['r'],
                                bool(base['ambiguous'] or candidate.get('ambiguous')),filled))
            if 'budget_r' in base and (not filled or 'budget_r' in candidate):
                budget[key].append((start,candidate.get('budget_r',0),base['budget_r'],
                    bool(base['ambiguous'] or candidate.get('ambiguous')),candidate.get('cost_to_stop',0)))
        add('all',base)
        add('gate/'+gate+'/'+side,base)
        for block,checks in ctx.get('checks',{}).items():
            for name,passed in checks.items():
                add('check/'+name+'/'+side+('/pass' if passed else '/fail'),base)
            failed = [k for k,v in checks.items() if v is False]
            if len(failed)==1:
                add('only/'+block+'/'+failed[0]+'/'+side,base)
        for mode in MODES:
            if mode in ('regime','reclaim') and rec.get('version') != 192:
                continue
            if mode=='regime' and rec['regime192']=='UNKNOWN':
                continue
            candidate = trials.get(mode,{}).get('1.65',{})
            add('entry/'+mode,candidate,bool(candidate))
            if mode=='regime':
                add('profile/'+rec['regime192']+'/'+side,candidate,bool(candidate))
    summary = {}
    for key,rows in groups.items():
        clean = [x for x in rows if not x[3]]
        metrics = stats([x[1] for x in rows])
        fixed = budget[key]
        fm = stats([x[1] for x in fixed])
        summary[key] = dict(budget_n=len(fixed),budget_mean=fm.get('mean_r'),budget_pf=fm.get('pf'),
            budget_delta=round(sum(x[1]-x[2] for x in fixed)/len(fixed),5) if fixed else None,
            cost_over_stop=sum(x[4]>=1 for x in fixed),
            n=len(rows),fills=sum(x[4] for x in rows),clean=len(clean),
            mean=metrics['mean_r'],
            win_pct=metrics['win_pct'],pf=metrics.get('pf'),
            clean_mean=stats([x[1] for x in clean]).get('mean_r'),
            delta=round(sum(x[1]-x[2] for x in rows)/len(rows),5),
            missed=sum(not x[4] and x[2]>0 for x in rows),
            review=bool(len(fixed)==len(rows) and key.startswith(('profile/','entry/'))
                        and evaluate(fixed,coverage)['ready'] and evaluate(rows,coverage)['ready']))
    unresolved = db.execute("SELECT COUNT(*) FROM trials19 WHERE result IS NULL AND attempts>=5").fetchone()[0]
    return dict(n=count,legacy=legacy,unresolved=unresolved,coverage=round(coverage,4),groups=summary)
