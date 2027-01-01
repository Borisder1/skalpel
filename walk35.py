"""Offline-only. Replay receipts or read a COPY of the compact hourly journal."""
import argparse
from collections import defaultdict
from contextlib import closing
import csv
from datetime import datetime, timezone
from decimal import Decimal
import gzip
import json
from math import isfinite
from pathlib import Path
import random
import sqlite3

from replay35 import Engine, ARMS, H, DAY, benchmark, costs

YEAR = 1767225600000
END = YEAR+365*DAY
FINAL = END-30*DAY


def inspect_trades(folder):
    """Check all public Bybit daily gzip archives. Trades cannot stand in for L1."""
    seen,missing,invalid = 0,[],[]
    for start in range(YEAR,END,DAY):
        d = datetime.fromtimestamp(start/1000,timezone.utc).date().isoformat()
        file = folder/f'BTCUSDT{d}.csv.gz'
        if not file.exists():
            missing.append(d)
            continue
        last = start
        try:
            n = 0
            with gzip.open(file,'rt') as stream:
                for v in csv.DictReader(stream):
                    t = int(Decimal(v['timestamp'])*1000)
                    price,qty = float(v['price']),float(v['size'])
                    if (not last<=t<start+DAY or not v['trdMatchID'] or v['symbol']!='BTCUSDT'
                            or v['side'] not in ('Buy','Sell') or not 0<min(price,qty)
                            or not isfinite(price+qty)):
                        raise ValueError('invalid')
                    last = t
                    n += 1
            if not n:
                raise ValueError('empty')
            seen += n
        except (ValueError,KeyError,TypeError,OSError,EOFError,ArithmeticError,csv.Error):
            invalid.append(d)
    return dict(validated_trades=seen,missing=missing,invalid=invalid,
                executable=False,requires='observed L1, receipt times, confirmed bars and settled funding')


def events(folder):
    for file in sorted(folder.glob('*.jsonl.gz')):
        with gzip.open(file,'rt') as source:
            for line in source:
                yield json.loads(line)


def replay(source,market,fee,slip,stop):
    engine = Engine(market,fee,slip)
    rows = []
    end = 0
    for event in source:
        now = event[2]
        if now>=stop:
            break
        if now<end:
            raise ValueError('unordered input')
        if now//H>end//H:
            rows.extend(engine.drain(now))
        end = now
        if event[0]=='gap' and event[3]=='startup':
            rows.extend(engine.drain(engine.last))
            engine = Engine(market,fee,slip)
        elif engine.last and now-engine.last>10000:
            engine.gap('outage',now)
        engine.push(event)
        if len(engine.hours)>2 or event[0]=='close':
            rows.extend(engine.drain(now))
    rows.extend(engine.drain(end))
    return rows


def panel(path,stop):
    rows,cash = [],{}
    with gzip.open(path,'rt') as stream:
        for line in stream:
            kind,*fields = json.loads(line)
            if kind=='carry':
                t,x = fields
                if t in cash or not isfinite(x):
                    raise ValueError('carry')
                if t<stop:
                    cash[t] = x
            elif kind=='hour':
                h, = fields
                if h['t']+2*H<=stop:
                    rows.append(h)
            else:
                raise ValueError('format')
    return rows,cash


def journal(path,stop):
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        hours = [json.loads(v) for v, in db.execute(
            'SELECT payload FROM hours WHERE t+?<=? ORDER BY t',(2*H,stop))]
        funds = dict(db.execute('SELECT t,price*rate FROM marks WHERE rate IS NOT NULL AND t<?',(stop,)))
    return hours,funds


def funding(file):
    cash = {}
    if file:
        with file.open() as src:
            for r in csv.DictReader(src):
                t = int(r['fundingRateTimestamp'])
                rate,price = float(r['fundingRate']),float(r['markPrice'])
                if t in cash or r['symbol']!='BTCUSDT' or not (abs(rate)<1 and isfinite(price) and price>0):
                    raise ValueError('funding')
                cash[t] = rate*price
    return cash


def interval(rows,flows,key):
    """Paired UTC-day bootstrap of change in R per eligible hour relative to A."""
    blocks = defaultdict(list)
    for h in rows:
        if h['bad'] or not h['closed']:
            continue
        scores = {k:costs(p,flows) for k,p in h['arms'].items()}
        if any(s is None for s in scores.values()):
            continue
        blocks[h['t']//DAY].append(scores.get(key,[0])[0]-scores.get('A',[0])[0])
    if len(blocks)<10:
        return None
    days = [(sum(v),len(v)) for v in blocks.values()]
    rng = random.Random(3501)
    draws = []
    for _ in range(1000):
        batch = rng.choices(days,k=len(days))
        draws.append(sum(x for x,_ in batch)/sum(n for _,n in batch))
    draws.sort()
    return [draws[24],draws[974]]


def eligible(key,model,control,coverage):
    return bool(key!='A' and coverage>=.95 and control['n']>=200 and model['n']>=200
        and model['expectancy'][0]>0 and model['expectancy'][1]>0
        and model['pf'] is not None and model['pf']>=1.2 and model['vanished']<=.10
        and model['lead_min'] is not None and model['lead_min']>=10
        and model['dd']<=1.1*control['dd'])


def window(rows,a,b):
    # Every arm must mature before the split. No reuse of an unfinished path.
    return [h for h in rows if a<=h['t'] and h['t']+2*H<=b]


def score(rows,flows,expected):
    out = benchmark(rows,flows)
    coverage = out['hours']/expected
    for k,m in out['models'].items():
        m['delta_ci95'] = interval(rows,flows,k)
        m['review'] = eligible(k,m,out['models']['A'],coverage)
    out.update(expected=expected,coverage=coverage,absent=expected-len(rows))
    out['sides'] = {name:benchmark(rows,flows,direction=s) for s,name in [(1,'LONG'),(-1,'SHORT')]}
    out['ablation'] = {}
    for flag in ('fib','footprint'):
        with_filter = benchmark(rows,flows,flag)
        for k,r in with_filter['models'].items():
            r['delta_per'] = r['per']-out['models'][k]['per'] if r['per'] is not None else None
        out['ablation'][flag] = with_filter
    return out


def select(train,valid,flows):
    # Thresholds and features are fixed. Only select a timing policy before OOS.
    a,b = benchmark(train,flows),benchmark(valid,flows)
    if a['hours']<.95*(90*24-1) or b['hours']<.95*(30*24-1):
        return None
    candidates = [k for k in ARMS if all(x['models'][k]['n']>=20 and
                  x['models'][k]['expectancy'][1]>0 for x in (a,b))]
    return max(candidates,key=lambda k:a['models'][k]['per'],default=None)


def study(rows,flows,first=YEAR,final=FINAL,unlock=False):
    if len(set(r['market'] for r in rows))>1:
        raise ValueError('mixed markets')
    stamps = [h['t'] for h in rows]
    if stamps!=sorted(set(stamps)) or any(t%H for t in stamps):
        raise ValueError('duplicate or unordered hours')
    folds = []
    pooled = []
    # Anchor last test to the final holdout so no partial test folds are pooled.
    cuts = list(reversed(range(final-30*DAY,first+120*DAY-1,-30*DAY)))
    if unlock:
        cuts.append(final)
    for t in cuts:
        train = window(rows,t-120*DAY,t-30*DAY)
        valid = window(rows,t-30*DAY,t)
        chosen = select(train,valid,flows)
        test = window(rows,t,t+30*DAY)
        result = score(test,flows,719)
        folds.append(dict(start=t,choice=chosen,score=result,
            selected=result['models'][chosen] if chosen else None,holdout=t==final))
        if t<final:
            pooled.extend(test)
    return dict(folds=folds,holdout='opened' if unlock else 'sealed',
                pooled=score(pooled,flows,719*((final-first-120*DAY)//(30*DAY))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--journal',type=Path)
    source.add_argument('--panel',type=Path)
    source.add_argument('--events',type=Path)
    source.add_argument('--inspect-trades',type=Path)
    parser.add_argument('--market',choices=['linear','spot'],default='linear')
    parser.add_argument('--funding',type=Path)
    parser.add_argument('--fee-bps',type=float,default=5.5)
    parser.add_argument('--slip-bps',type=float,default=2.)
    parser.add_argument('--first',type=int,default=YEAR,help='UTC ms for day 1 of a 365-day panel')
    parser.add_argument('--unlock-holdout',action='store_true')
    args = parser.parse_args()
    if args.inspect_trades:
        print(json.dumps(inspect_trades(args.inspect_trades)))
        return
    if args.first%DAY:
        parser.error('UTC day required')
    final = args.first+335*DAY
    stop = final+(30*DAY if args.unlock_holdout else 0)
    if args.journal or args.panel:
        if args.market!='linear' or args.funding:
            parser.error('journal includes its own linear funding')
        rows,flows = journal(args.journal,stop) if args.journal else panel(args.panel,stop)
    else:
        if args.market=='spot' and args.funding:
            parser.error('spot does not use funding')
        rows = replay(events(args.events),args.market,args.fee_bps,args.slip_bps,stop)
        flows = funding(args.funding)
    if not window(rows,args.first,stop):
        parser.error('no mature observations in requested period')
    print(json.dumps(study(rows,flows,args.first,final,args.unlock_holdout),allow_nan=False))


if __name__=='__main__':
    main()
