"""Isolated crypto research. Every comparison uses the same 480 closed minutes."""
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from datetime import datetime, timezone
import json
import math
import sqlite3
import threading
import time
import zlib

import requests
import pressure38
import crypto_research as research
import walk193
import execution_quality193
import shadow193
from market_transport import PACER
import public31
from strategy_lab import COST, TRIGGERS, summarize

MIN = 60000
WINDOW = 480
PROFILES = {
    'LONG': dict(adx=14, volume=.70, rsi=(0,67), btc_min=-.015, votes=3, zone=(0,64),
                 stop_atr=1.08, tp1=3., tp2=4.8),
    'SHORT': dict(adx=18, volume=.80, rsi=(33,100), btc_min=-.015, votes=4, zone=(36,100),
                  stop_atr=1.08, tp1=3., tp2=4.8)
}


def profile(side, features):
    if not features or any(features.get(k) is None for k in ('adx','volume','rsi','rs','votes','zone')):
        return None
    p = PROFILES[side]
    return (features['adx'] >= p['adx'] and features['volume'] >= p['volume']
            and p['rsi'][0] <= features['rsi'] <= p['rsi'][1]
            and features['rs'] >= p['btc_min'] and features['votes'] >= p['votes']
            and p['zone'][0] <= features['zone'] <= p['zone'][1])


def entries(rows, sign, atr):
    anchor = rows[0][1]
    yield 'market', 0, anchor
    for fraction in (.25,.50):
        limit = anchor-sign*atr*fraction
        for i,(_,o,h,l,c) in enumerate(rows[:30]):
            if (l <= limit if sign == 1 else h >= limit):
                yield str(fraction), i, min(o,limit) if sign == 1 else max(o,limit)
                break
    recovery = research.reclaim(rows,sign,atr)
    if recovery:
        yield 'reclaim',*recovery
    # Close through the preceding completed five-minute range, enter next open.
    for i in range(10,31,5):
        edge = max(sign*r[2 if sign==1 else 3] for r in rows[i-10:i-5])
        if sign*rows[i-1][4] > edge:
            yield 'm5',i,rows[i][1]
            break


def path(rows, sign, entry, stop, trigger, rates, tp1, tp2, limit_fill=False):
    unit = sign*(entry-stop)
    if unit <= 0 or entry+sign*tp2*unit <= 0 or not 0 < trigger < 2.30 < tp1 < tp2:
        raise ValueError('geometry')
    gross, cost, funding = 0., COST*entry/unit, 0.
    lock, remain, stage = -1., 1., 0
    mfe = mae = 0.
    uncertain = False
    steps = [(trigger,.3,.15),(2.30,0.,1.25),(tp1,.4,1.85),(tp2,.3,None)]
    for i,(stamp,o,h,l,c) in enumerate(rows):
        if i and stamp in rates:
            funding += sign*remain*o*rates[stamp]/unit
        op, hi, lo, end = [sign*(p-entry)/unit for p in (o,h,l,c)]
        best,worst = max(hi,lo),min(hi,lo)
        # Limit order can fill after the minute's favorable extreme.
        if i == 0 and limit_fill and op > 0:
            uncertain |= best >= steps[0][0]
            best = max(0.,end)
            op = 0.
        if worst <= lock:
            uncertain |= op > lock and best >= steps[stage][0]
            level = min(op,lock)
            gross += remain*level
            cost += remain*COST*(entry+sign*level*unit)/unit
            break
        while stage < 4 and best >= steps[stage][0]:
            level,cut,new_lock = steps[stage]
            gross += cut*level
            cost += cut*COST*(entry+sign*unit*level)/unit
            remain -= cut
            stage += 1
            if new_lock is not None:
                lock = new_lock
                if worst <= lock:
                    # Conservative ordering when the new lock and target share a minute.
                    uncertain = True
                    gross += remain*lock
                    cost += remain*COST*(entry+sign*unit*lock)/unit
                    remain = 0.
                    break
        if remain < 1e-8:
            break
        mfe,mae = max(mfe,best),min(mae,worst)
        if i == len(rows)-1:
            gross += remain*end
            cost += remain*COST*c/unit
    # Fixed loss budget includes costs of entry and an exit at the original stop.
    # Gaps and funding still affect realized PnL. Never clip a loss.
    stop_cost = COST*(entry+stop)/unit
    return dict(r=round(gross-cost-funding,5), ambiguous=uncertain,
                budget_r=round((gross-cost-funding)/(1+stop_cost),6),
                cost_to_stop=round(stop_cost,5),
                mfe=round(mfe,4),mae=round(mae,4), funding=round(funding,6),minutes=i+1)


def experiment(rows, start, side, stop, ctx, rates):
    sign = {'LONG':1,'SHORT':-1}[side]
    if len(rows)!=WINDOW or any(r[0]!=start+i*MIN or len(r)!=5 or
        not all(math.isfinite(x) for x in r) or not 0<r[3]<=min(r[1],r[4])<=max(r[1],r[4])<=r[2]
        for i,r in enumerate(rows)):
        raise ValueError('bad M1 window')
    atr = ctx['atr']
    if not (0 < atr and math.isfinite(atr) and 0 < stop and sign*(rows[0][1]-stop)>0):
        raise ValueError('bad stop')
    results = {}
    for key,i,price in entries(rows,sign,atr):
        if key=='reclaim' and ctx.get('regime')=='LONDON_OR_NY':
            continue
        if sign*(price-stop)<=0 or any(sign*(r[3 if sign==1 else 2]-stop)<=0 for r in rows[:i]):
            continue
        results[key] = {str(t):path(rows[i:],sign,price,stop,t,rates,ctx['tp1'],ctx['tp2'],
                                   key in ('0.25','0.5')) for t in TRIGGERS}
    passed = profile(side,ctx.get('features'))
    if passed:
        p = PROFILES[side]
        price = rows[0][1]
        results['profile'] = {str(t):path(rows,sign,price,price-sign*atr*p['stop_atr'],
                                         t,rates,p['tp1'],p['tp2']) for t in TRIGGERS}
    record = research.add_modes(dict(profile_pass=passed,trials=results),ctx)
    if ctx.get('midpoint') is not None:
        record['midpoint']=shadow193.midpoint_path(rows,side,stop,ctx['midpoint'],rates)
    return record


def public(route,params):
    if not PACER.acquire(time.monotonic()+10):
        raise TimeoutError('cooldown')
    res = requests.get('https://api.bybit.com/v5/market/'+route,params=params,timeout=6)
    pressure38.public('research/'+route,res)
    if res.status_code in (403,429):
        PACER.backoff(res,0)
    res.raise_for_status()
    payload=res.json()
    if str(payload['retCode'])=='10006':
        PACER.backoff(res,0)
    if payload['retCode']:
        raise RuntimeError('market data', payload['retCode'])
    body=payload['result']
    rows=body['list']
    if route=='kline':
        if body.get('symbol')!=params['symbol']:
            raise ValueError('kline symbol')
    elif any(x.get('symbol')!=params['symbol'] for x in rows):
        raise ValueError('unexpected symbol')
    return rows


def schema(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS minute_cache(symbol TEXT,start INTEGER,pack BLOB,PRIMARY KEY(symbol,start));
    CREATE TABLE IF NOT EXISTS trials19(symbol TEXT,birth TEXT,side TEXT,start INTEGER,
        result TEXT,attempts INTEGER DEFAULT 0,retry INTEGER DEFAULT 0,
        PRIMARY KEY(symbol,birth,side));
    CREATE TABLE IF NOT EXISTS health19(bucket INTEGER PRIMARY KEY,selected INTEGER,checked INTEGER,
        limits INTEGER,requests INTEGER);
    CREATE TABLE IF NOT EXISTS reports19(day TEXT PRIMARY KEY);
    """)


def work(db,now):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='samples'").fetchone():
        return
    row=db.execute("""SELECT s.symbol,s.birth,s.side,s.start,s.stop,s.context
        FROM samples s LEFT JOIN trials19 t USING(symbol,birth,side)
        WHERE s.start<=? AND s.start>=? AND t.result IS NULL AND coalesce(t.attempts,0)<5
        AND coalesce(t.retry,0)<=? ORDER BY s.start LIMIT 1""",
        (now-WINDOW*MIN-5000,now-90*86400000,now)).fetchone()
    if not row:
        return
    sym,birth,side,start,stop,raw=row
    key=(sym,birth,side)
    with db:
        db.execute("INSERT OR IGNORE INTO trials19(symbol,birth,side,start) VALUES(?,?,?,?)",(*key,start))
        db.execute("UPDATE trials19 SET attempts=attempts+1,retry=? WHERE symbol=? AND birth=? AND side=?",
                   (now+900000,*key))
    if not sym.endswith('/USDT:USDT'):
        raise ValueError('not linear USDT')
    hit=db.execute('SELECT pack FROM minute_cache WHERE symbol=? AND start=?',(sym,start)).fetchone()
    if hit:
        rows,events=json.loads(zlib.decompress(hit[0]))
    else:
        market=sym.split('/')[0]+'USDT'
        end=start+WINDOW*MIN-1
        data=public('kline',dict(symbol=market,category='linear',interval='1',start=start,end=end,limit=500))
        rows=sorted([[int(r[0]),*map(float,r[1:5])] for r in data])
        events=public('funding/history',dict(symbol=market,category='linear',startTime=start,endTime=end,limit=50))
    rates={int(e['fundingRateTimestamp']):float(e['fundingRate']) for e in events}
    if not all(math.isfinite(v) and start<=k<start+WINDOW*MIN and k%MIN==0 for k,v in rates.items()):
        raise ValueError('invalid funding')
    try:
        result=experiment(rows,start,side,stop,json.loads(raw),rates)
    except ValueError as exc:
        if str(exc) in ('bad stop','geometry'):
            with db:
                db.execute("UPDATE trials19 SET attempts=5 WHERE symbol=? AND birth=? AND side=?",key)
            print('M1_INVALID',sym,start)
            return
        raise
    with db:
        if not hit:
            db.execute("INSERT OR REPLACE INTO minute_cache VALUES(?,?,?)",
                       (sym,start,zlib.compress(json.dumps([rows,events]).encode())))
        db.execute("UPDATE trials19 SET result=? WHERE symbol=? AND birth=? AND side=?",
                   (json.dumps(result,allow_nan=False),*key))
    print('M1_RESULT',sym,start,side,sorted(result['trials']))


def stats(values):
    if not values:
        return {'n':0}
    loss=-sum(v for v in values if v<0)
    return dict(summarize(values),pf=round(sum(v for v in values if v>0)/loss,3) if loss else None)


def evaluate(pairs,coverage):
    """Fixed chronological split, embargo one full horizon after development."""
    clean=[r for r in pairs if not r[3]]
    train=clean[:100]
    test=[r for r in clean[100:] if r[0]>=train[-1][0]+WINDOW*MIN][:30] if train else []
    result=dict(n=len(pairs),clean=len(clean),ready=False,coverage=coverage,
                ambiguous=round(1-len(clean)/len(pairs),5) if pairs else 1)
    for name,part in [('development',train),('holdout',test)]:
        a=stats([r[1] for r in part])
        b=stats([r[2] for r in part])
        result[name]=dict(candidate=a,baseline=b)
    def beats(item):
        a,b=item['candidate'],item['baseline']
        return (a['mean_r']>=.15 and a['mean_r']>b['mean_r'] and
                (a['pf'] is None or a['pf']>=1.30) and a['sequence_dd_r']<=b['sequence_dd_r'])
    result['ready']=bool(len(test)==30 and coverage>=.99 and result['ambiguous']<=.10
                         and beats(result['development']) and beats(result['holdout']))
    return result


def compare(db, by_pair=False):
    groups=defaultdict(list)
    misses=defaultdict(int)
    selected,checked=db.execute("SELECT sum(selected),sum(checked) FROM health19").fetchone()
    coverage=(checked or 0)/(selected or 1)
    query = """SELECT t.start,t.side,t.result,t.symbol,s.gate FROM trials19 t JOIN samples s USING(symbol,birth,side) WHERE t.result IS NOT NULL ORDER BY t.start,t.symbol,t.birth""" if by_pair else "SELECT start,side,result,NULL,NULL FROM trials19 WHERE result IS NOT NULL ORDER BY start,symbol,birth"
    for start,side,raw,sym,gate in db.execute(query):
        if by_pair:
            side = f"{sym} {gate} {side}"
        record=json.loads(raw)
        trials=record['trials']
        base=trials['market']['1.65']
        for mode in ('market','0.25','0.5','m5','profile'):
            if mode=='profile' and record['profile_pass'] is None:
                continue
            if mode not in trials and base['r']>0:
                misses[side+'/'+mode]+=1
            for trigger in TRIGGERS:
                x=trials.get(mode,{}).get(str(trigger),{})
                groups[f'{side}/{mode}/{trigger}'].append(
                    (start,x.get('r',0),base['r'],bool(x.get('ambiguous') or base['ambiguous'])))
    failed=db.execute("SELECT count(*) FROM trials19 WHERE result IS NULL AND attempts>=5").fetchone()[0]
    return dict(unresolved=failed,missed_winners=dict(misses), comparisons={k:evaluate(v,coverage) for k,v in groups.items()})


def record_health(file,selected,checked,limits,requests_count):
    try:
        with closing(sqlite3.connect(file,timeout=.05)) as db,db:
            db.execute("INSERT OR REPLACE INTO health19 VALUES(?,?,?,?,?)",
                       (int(time.time()*1000),selected,checked,limits,requests_count))
    except sqlite3.Error as exc:
        print('M1_HEALTH',type(exc).__name__)


DAY=86400000


def daily(db,ledger,end):
    start=end-DAY
    lines=['SKALPEL V39.0 · '+datetime.fromtimestamp(start/1000,timezone.utc).date().isoformat()+' UTC']
    counts=db.execute('SELECT sum(selected),sum(checked),sum(limits),sum(requests) FROM health19 WHERE bucket>=? AND bucket<?',
                      (start,end)).fetchone()
    if counts[0]:
        lines.append(f'Дані {100*counts[1]/counts[0]:.2f}% · ліміти {counts[2]} · HTTP {counts[3]}')
    if ledger and ledger.exists():
        with closing(sqlite3.connect(ledger.resolve().as_uri()+'?mode=ro',uri=True,timeout=.2)) as c:
            trades={(s,t):(p,r) for s,t,p,r in c.execute("""SELECT symbol,opened_ms,pnl,initial_risk FROM trades
                WHERE confirmed=1 AND initial_risk>0 AND pnl IS NOT NULL""")}
        vals=[]
        fx_vals=[]
        paths=[]
        for sym,t,raw in db.execute("SELECT symbol,opened,result FROM demo_paths WHERE closed>=? AND closed<? ORDER BY closed",(start,end)):
            if (sym,t) in trades:
                from forex_lab import is_fx
                if is_fx(sym,{}):
                    fx_vals.append(trades[sym,t])
                    continue
                vals.append(trades[sym,t])
            if raw and json.loads(raw)['state']=='done':
                paths.append(json.loads(raw))
        lines.append(f'Крипта DEMO · закрито {len(vals)}')
        lines.append(f'FX DEMO · закрито {len(fx_vals)} · {sum(p for p,r in fx_vals):+.2f} USDT')
        if vals:
            data=stats([p/r for p,r in vals])
            lines.append(f"PnL {sum(p for p,r in vals):+.2f} USDT · WR {data['win_pct']}% · PF(R) {data['pf'] if data['pf'] is not None else '—'}")
            lines.append(f"E {data['mean_r']}R · просадка {data['sequence_dd_r']}R")
        if paths:
            lines.append('MFE/MAE M15 '+ '/'.join(f'{sum(x[k] for x in paths)/len(paths):.2f}R' for k in ('mfe','mae')))
    groups=defaultdict(list)
    missed=total=amb=0
    for gate,context,raw in db.execute("""SELECT gate,context,t.result FROM samples s JOIN trials19 t USING(symbol,birth,side)
            WHERE t.start>=? AND t.start<? AND t.result IS NOT NULL""",(start-WINDOW*MIN,end-WINDOW*MIN)):
        base=json.loads(raw)['trials']['market']['1.65']
        total+=1
        amb+=base['ambiguous']
        groups['патерн '+json.loads(context)['pattern']].append(base['r'])
        groups['фільтр '+gate].append(base['r'])
        if gate not in ('ORDER_RETURNED','CONFIRMATION','PENDING') and base['r']>0:
            missed+=1
    lines.append('M1 · оціночні витрати 7,5 б.п. на сторону + funding')
    lines.append(f'M1 · завершено {total} · неоднозначні {amb} · прибуткові без входу за першою оцінкою {missed}')
    for prefix in ('патерн','фільтр'):
        items=sorted((sum(v)/len(v),k,len(v)) for k,v in groups.items() if k.startswith(prefix))
        for avg,k,n in (items if len(items)<=6 else items[:3]+items[-3:]):
            lines.append(f'{k} · {avg:+.2f}R (n={n})')
    if ledger:
        fx=ledger.with_name('fx_paper.db')
        if fx.is_file():
            try:
                with closing(sqlite3.connect(fx.resolve().as_uri()+'?mode=ro',uri=True,timeout=.1)) as f:
                    scans=dict(f.execute('SELECT reason,count(*) FROM scans WHERE bucket>=? AND bucket<? GROUP BY reason',(start,end)))
                    results=[json.loads(r[0])['trials']['market']['1.65']['r'] for r in f.execute(
                        'SELECT result FROM trials19 WHERE start>=? AND start<? AND result IS NOT NULL',(start-WINDOW*MIN,end-WINDOW*MIN))]
                    lines.append(f"FX paper · перевірок {sum(scans.values())} · вікон із сигналами {scans.get('PAPER',0)} · спред {scans.get('SPREAD',0)} · M1 {len(results)} · сума {sum(results):+.2f}R")
            except sqlite3.Error:
                lines.append('FX · немає даних')
    check=research.audit(db,stats,evaluate)
    for k,item in check['groups'].items():
        if k.startswith('entry/'):
            delta=item['budget_delta']
            if delta is not None:
                lines.append(f"M1 {k[6:]} · входи {item['fills']}/{item['n']} · Δ з витратами в ризику {delta:+.3f}R (n={item['budget_n']})")
    try:
        report = walk193.report(db)
        short = report['short']
        if short['n']:
            lines.append(f"SHORT RANGE_MTF_REV · накопичено {short['wins']}/{short['n']} у плюс · {short['mean']:+.3f}R · очікують {report['pending']}")
            lines.append(f"Walk-forward · завершено блоків SHORT {report['short_wf']['folds']} · усі {report['all_wf']['folds']}")
        if ledger:
            file=ledger.with_name('shadow193.db')
            if file.is_file():
                with closing(sqlite3.connect(file.resolve().as_uri()+'?mode=ro',uri=True,timeout=.1)) as secondary:
                    for key,v in shadow193.summary(secondary).items():
                        lines.append(f"{key} · накопичено {v['n']} · очікують {v['pending']} · середнє {v['mean'] if v['n'] else '—'}R")
    except (sqlite3.Error,ValueError,TypeError,KeyError):
        lines.append('V39.0 · немає даних')
    return '\n'.join(lines)


def start_worker(lab,token,chat,fx):
    def run():
        reported=None
        while True:
            try:
                now=int(time.time()*1000)
                shift=public31.defer(now)
                if shift:
                    # Only this background M1 thread waits. No retry budget is consumed.
                    time.sleep(shift)
                    continue
                end=now//DAY*DAY
                with closing(sqlite3.connect(lab.path,timeout=2)) as db:
                    schema(db)
                    with db:
                        if not db.execute("SELECT 1 FROM reports19 LIMIT 1").fetchone():
                            db.execute("INSERT INTO reports19 VALUES(?)",(str(end),))
                    if db.execute("SELECT 1 FROM sqlite_master WHERE name='demo_paths'").fetchone():
                        if token and chat and not db.execute("SELECT 1 FROM reports19 WHERE day=?",(str(end),)).fetchone():
                            note=daily(db,Path(lab.ledger),end)
                            res=requests.post(f'https://api.telegram.org/bot{token}/sendMessage',
                                              json=dict(chat_id=chat,text=note),timeout=8)
                            if res.ok and res.json().get('ok'):
                                with db:
                                    db.execute("INSERT OR IGNORE INTO reports19 VALUES(?)",(str(end),))
                    with db:
                        db.execute("DELETE FROM minute_cache WHERE start<?",(now-7*DAY,))
                        db.execute("DELETE FROM trials19 WHERE start<?",(now-90*DAY,))
                        db.execute("DELETE FROM health19 WHERE bucket<?",(now-90*DAY,))
                    try:
                        work(db,now)
                    except Exception as exc:
                        print('M1_RETRY',type(exc).__name__,getattr(exc,'sqlite_errorname','-'))
                    if db.execute("SELECT 1 FROM sqlite_master WHERE name='samples'").fetchone():
                        research.upgrade(db,experiment,limit=128 if reported is None else 8)
                        if reported!=now//900000:
                            data=research.audit(db,stats,evaluate)
                            groups=data.pop('groups')
                            print('M1_AUDIT',json.dumps(data))
                            for key,item in groups.items():
                                print('M1_GROUP',key,json.dumps(item))
                            try:
                                for key,part in walk193.report(db).items():
                                    print('WALK193',key,json.dumps(part))
                                print('EXECUTION193',json.dumps(execution_quality193.report(lab.ledger)))
                            except Exception as exc:
                                print('AUDIT193_ERROR',type(exc).__name__)
                    current=now//900000
                    try:
                        shadow193.tick(Path(lab.path).parent,now,schema,work,reported!=current)
                    except Exception as exc:
                        print('SHADOW193_RETRY',type(exc).__name__)
                    reported=current
            except Exception as exc:
                print('M1_RETRY',type(exc).__name__,getattr(exc,'sqlite_errorname','-'))
            time.sleep(60)
    threading.Thread(target=run,name='m1-research',daemon=True).start()
    threading.Thread(target=fx,name='fx-research',daemon=True).start()


if __name__=='__main__':
    import sys

    file=Path(sys.argv[1] if len(sys.argv)>1 else '/data/strategy_lab_v1.db')
    with closing(sqlite3.connect(file.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        print(json.dumps(compare(db),indent=2))
