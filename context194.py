"""Public Bybit context, never a trading decision. All times are Unix ms."""
from itertools import combinations
import math
import re
import time

import numpy as np
import requests
import pressure38

from market_transport import PACER
from strategy_diagnostics import M15

_BASE = 'https://api.bybit.com/v5/market/'
_N = 96
_EDGE = .75
_FX = {'EURUSDUSDT', 'GBPUSDUSDT', 'USDJPYUSDT'}


def _number(value, positive=True):
    x = float(value)
    if not math.isfinite(x) or (positive and x <= 0):
        raise ValueError('number')
    return x


def _get(route, symbol, deadline, **args):
    if not PACER.acquire(deadline):
        raise TimeoutError
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    r = requests.get(_BASE+route, params=dict(category='linear', symbol=symbol, **args),
                     timeout=min(remaining, 3), allow_redirects=False)
    pressure38.public('context/'+route,r)
    if r.status_code in (403, 429):
        PACER.backoff(r, 0)
        raise TimeoutError
    r.raise_for_status()
    payload = r.json()
    code = str(payload['retCode'])
    if code == '10006':
        PACER.backoff(r, 0)
        raise TimeoutError
    if code != '0':
        raise ValueError('retCode')
    if not -2000 <= int(time.time()*1000)-int(payload['time']) <= 15000:
        raise ValueError('stale')
    return payload['result']


def _book(result, symbol):
    ts = int(result['ts'])
    if result['s'] != symbol or not -2000 <= int(time.time()*1000)-ts <= 15000:
        raise ValueError('book')
    bids, asks = [[(_number(p), _number(q)) for p, q in result[key]] for key in ('b', 'a')]
    if (not bids or not asks or bids[0][0] >= asks[0][0] or
            any(a[0] <= b[0] for a,b in zip(bids,bids[1:])) or
            any(a[0] >= b[0] for a,b in zip(asks,asks[1:]))):
        raise ValueError('levels')
    mid = (bids[0][0]+asks[0][0])/2
    low, high = mid*.999, mid*1.001
    bid = sum(p*q for p,q in bids if p>=low)
    ask = sum(p*q for p,q in asks if p<=high)
    _number(bid+ask,False)
    return dict(ts=ts, spread_bps=round((asks[0][0]-bids[0][0])/mid*10000,4),
                bid_10bps_usdt=round(bid,2), ask_10bps_usdt=round(ask,2),
                full_band=bids[-1][0]<=low and asks[-1][0]>=high,
                imbalance=round((bid-ask)/(bid+ask),4) if bid+ask else None)


def _funding(result, symbol):
    item, = result['list']
    stamp = int(item['nextFundingTime'])
    if item['symbol'] != symbol or stamp <= int(time.time()*1000):
        raise ValueError('ticker')
    # The current estimate is per settlement, not an annualized realized cost.
    return dict(rate_bps=round(_number(_number(item['fundingRate'],False)*10000,False),5),
                next_ms=stamp, oi_usdt=round(_number(item['openInterestValue']),2))


def _oi(result, symbol):
    if result['symbol'] != symbol:
        raise ValueError('symbol')
    seq = sorted((int(x['timestamp']), _number(x['openInterest'])) for x in result['list'])
    now = int(time.time()*1000)
    if len(seq)<5 or len({t for t,_ in seq})!=len(seq) or not 0<=now-seq[-1][0]<=2*M15:
        raise ValueError('stale')
    end, units = seq[-1]
    # Do not silently substitute a different horizon when an interval is absent.
    previous = dict(seq)[end-4*M15]
    return dict(ts=end, units=units, change_1h_pct=round(_number(100*(units/previous-1),False),5))


def snapshot(raw_symbol):
    if (not isinstance(raw_symbol,str) or not re.fullmatch('[A-Z0-9]{1,32}USDT',raw_symbol)
            or raw_symbol in _FX):
        return {'status':'INVALID_SYMBOL'}
    deadline = time.monotonic()+8
    output = dict(symbol=raw_symbol)
    errors = {}
    for key, route, params, parser in (
            ('liquidity','orderbook',dict(limit=50),_book),
            ('funding','tickers',{},_funding),
            ('oi','open-interest',dict(intervalTime='15min',limit=7),_oi)):
        try:
            output[key] = parser(_get(route,raw_symbol,deadline,**params),raw_symbol)
        except (TimeoutError,requests.RequestException) as exc:
            errors[key] = type(exc).__name__
            break
        except (KeyError,TypeError,ValueError,IndexError,ArithmeticError) as exc:
            errors[key] = type(exc).__name__
    if errors:
        output['errors'] = errors
    output['status'] = 'OK' if not errors else 'PARTIAL' if any(k in output for k in ('oi','funding','liquidity')) else 'UNAVAILABLE'
    return output


def _returns(rows, bucket):
    # The current open bucket is a marker, never a source of prices.
    if len(rows)<_N+2 or int(rows[-1][0])!=bucket:
        raise ValueError('short or stale')
    closed = rows[-_N-2:-1]
    if any(row[0]!=bucket-(_N+1-i)*M15 for i,row in enumerate(closed)):
        raise ValueError('gap')
    returns = np.diff(np.log([_number(x[4]) for x in closed]))
    returns -= returns.mean()
    scale = np.linalg.norm(returns)
    if scale < 1e-12:
        raise ValueError('constant')
    return returns/scale


def correlations(data, positions):
    """Signed correlations measure aligned directional exposure, not portfolio VaR."""
    if not isinstance(data,dict) or not isinstance(positions,(tuple,list)):
        return dict(status='INVALID_INPUT')
    bucket = int(time.time()*1000)//M15*M15
    values = {}
    for sym,rows in data.items():
        if not isinstance(sym,str) or sym.split('/')[0]+'USDT' in _FX:
            continue
        try:
            values[sym] = _returns(rows,bucket)
        except (TypeError,KeyError,IndexError,ValueError,ArithmeticError):
            pass
    names = sorted(values)
    index = {s:i for i,s in enumerate(names)}
    if names:
        matrix = np.stack([values[s] for s in names])
        rho = np.clip(matrix @ matrix.T,-1,1)
    pairs = [(float(rho[i,j]),a,b) for (a,i),(b,j) in combinations(index.items(),2)
             if abs(rho[i,j])>=_EDGE]
    pairs.sort(key=lambda t:-abs(t[0]))
    nodes, missing = [], 0
    for pos in positions:
        if not isinstance(pos,dict):
            missing += 1
            continue
        symbol = pos.get('symbol')
        side = str(pos.get('side','')).lower()
        if not isinstance(symbol,str) or symbol not in index or side not in ('buy','long','sell','short'):
            missing += 1
            continue
        nodes.append((symbol,1 if side in ('buy','long') else -1))
    # Connected components can contain indirectly related members.
    components = [{i} for i in range(len(nodes))]
    peak = None
    for (i,(a,sign)),(j,(b,other)) in combinations(enumerate(nodes),2):
        aligned = float(rho[index[a],index[b]])*sign*other
        peak = aligned if peak is None else max(peak,aligned)
        if aligned >= _EDGE:
            merged = components[i]|components[j]
            for k in merged:
                components[k] = merged
    clusters = [[nodes[k][0]+(' LONG' if nodes[k][1]>0 else ' SHORT') for k in sorted(group)]
                for i,group in enumerate(components) if len(group)>1 and i==min(group)]
    return dict(status='INSUFFICIENT' if len(names)<2 else 'PARTIAL' if missing or len(names)<len(data) else 'OK',
                end_ms=bucket, bars=_N, threshold=_EDGE, valid=len(names), excluded=len(data)-len(names),
                pairs=len(pairs), top=[[a,b,round(v,4)] for v,a,b in pairs[:3]],
                matched=len(nodes), unmatched=missing, peak=round(peak,4) if peak is not None else None,
                clusters=clusters)
