"""One-off private Demo report repair. No ledger writes. Never imported by the worker."""
import json
import math
import os
from pathlib import Path
import time

from review20 import read

DAY = 86400000


def match(trades, records):
    result = {}
    seen = set()
    for r in trades:
        ids = json.loads(r['close_ids'])
        if not isinstance(ids,list) or not ids or not all(isinstance(i,str) and i for i in ids):
            continue
        if len(set(ids))!=len(ids) or seen.intersection(ids):
            raise ValueError('duplicate fill')
        seen.update(ids)
        rows = [x for x in records if x['orderId'] in ids]
        if len(rows)!=len(ids) or set(x['orderId'] for x in rows)!=set(ids):
            continue
        symbol = r['symbol'].split('/')[0]+'USDT'
        if any(x['symbol']!=symbol or int(x['updatedTime'])<=r['opened_ms'] for x in rows):
            continue
        pnl = math.fsum(float(x['closedPnl']) for x in rows)
        if not math.isclose(pnl,r['pnl'],abs_tol=1e-6,rel_tol=0):
            continue
        key = r['symbol']+'@'+str(r['opened_ms'])
        result[key] = dict(closed=max(int(x['updatedTime']) for x in rows),pnl=pnl,
                           legs=len(rows))
        fees = [x.get(k) for x in rows for k in ('openFee','closeFee')]
        if all(v is not None and math.isfinite(float(v)) for v in fees):
            result[key]['fee'] = round(math.fsum(map(float,fees)),8)
    return result


def sync():
    import ccxt
    root = Path('/data')
    file = root/'demo_closes20.json'
    now = int(time.time()*1000)
    trades = read(root/'skalpel_demo_v172.db',"""SELECT symbol,opened_ms,pnl,close_ids FROM trades
        WHERE confirmed=1 AND status IN ('WIN','LOSS','FLAT') AND close_ids IS NOT NULL
        AND opened_ms>0 AND length(order_id)>0 AND order_id NOT LIKE 'VIRTUAL_%'
        ORDER BY opened_ms DESC LIMIT 100""")
    trades = [r for r in trades if now-14*DAY<r['opened_ms']<=now]
    if not trades:
        return
    x = ccxt.bybit(dict(apiKey=os.environ['BYBIT_API_KEY'],secret=os.environ['BYBIT_API_SECRET'],
                        enableRateLimit=True,timeout=10000))
    x.enableDemoTrading(True)
    if x.urls['api']['private'].replace('{hostname}',x.hostname).rstrip('/')!='https://api-demo.bybit.com':
        raise ValueError('not demo')
    rows = []
    start = min(t['opened_ms'] for t in trades)
    while start<=now:
        end = min(start+7*DAY-1,now)
        params = dict(category='linear',startTime=start,endTime=end,limit=100)
        for _ in range(5):
            response = x.private_get_v5_position_closed_pnl(params)
            if str(response['retCode'])!='0':
                raise ValueError('incomplete history')
            rows.extend(response['result']['list'])
            cursor = response['result'].get('nextPageCursor')
            if not cursor:
                break
            if params.get('cursor')==cursor:
                raise ValueError('cursor stalled')
            params['cursor'] = cursor
        else:
            raise ValueError('pagination limit')
        start = end+1
    verified = match(trades, rows)
    if len(verified)!=len(trades):
        raise ValueError('incomplete matches')
    cache = json.loads(file.read_text()) if file.exists() else {}
    cache.update(verified)
    tmp = file.with_suffix('.tmp')
    with tmp.open('x') as out:
        os.chmod(tmp,0o600)
        json.dump(cache,out,allow_nan=False)
    tmp.replace(file)
    print('DEMO20_RECONCILED',len(verified),sum(x['legs'] for x in verified.values()))


if __name__=='__main__':
    try:
        sync()
    except Exception as exc:
        print('DEMO20_UNAVAILABLE',type(exc).__name__)
        raise SystemExit(1)
