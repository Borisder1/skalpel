"""Non-blocking quote comparison. No access to exchange clients or order paths."""
from datetime import datetime, timezone
from math import isfinite
import threading
import time
import json

import requests

_pairs = ('EURUSD','GBPUSD','USDJPY')
_lock = threading.Lock()
_quotes = {}
_due = 0.
_bucket = None


def check(pair,tick,now,reference=None):
    if tick.get('symbol')!=pair or pair not in _pairs:
        raise ValueError('symbol')
    if tick.get('marketState')!='open' or tick.get('stale') is not False:
        return {'status':'CLOSED_OR_STALE'}
    stamp = datetime.fromisoformat(tick['timestamp'].replace('Z','+00:00'))
    if stamp.tzinfo is None or not -2<=now-stamp.timestamp()<=30 or not 0<=float(tick['quoteAgeSeconds'])<=30:
        return {'status':'STALE'}
    bid,ask = float(tick['bid']),float(tick['ask'])
    if not 0<bid<=ask or not isfinite(bid+ask):
        raise ValueError('price')
    pip = .01 if pair=='USDJPY' else .0001
    result = dict(status='REFERENCE',pips=round((ask-bid)/pip,3))
    if reference and 0<=now-reference[0]<=15 and abs(stamp.timestamp()-reference[0])<=15:
        _,mid,spread = reference
        if mid>0 and spread>=0 and isfinite(mid+spread):
            result.update(status='PAIRED',bybit_pips=spread,
                          delta_bps=round((2*mid/(ask+bid)-1)*10000,3))
    return result


def observe(symbol,ts,mid,spread):
    with _lock:
        _quotes[symbol[:-4]] = (ts,mid,spread)


def fetch():
    try:
        # Keep each request independent so a missing pair cannot poison the batch.
        for pair in _pairs:
            r = requests.get('https://biquote.io/api/'+pair,timeout=(3,4),allow_redirects=False)
            if r.status_code!=200:
                print('FX27_HTTP',r.status_code,flush=True)
                if r.status_code==429:
                    from calendar26 import retry
                    global _due
                    _due=max(_due,time.monotonic()+retry(r.headers.get('Retry-After'),datetime.now(timezone.utc)))
                break
            with _lock:
                ref = _quotes.get(pair)
            try:
                result = check(pair,r.json(),time.time(),ref)
            except (TypeError,ValueError,KeyError,AttributeError,OverflowError):
                result = {'status':'INVALID'}
            result['utc']=datetime.now(timezone.utc).isoformat(timespec='seconds')
            with _lock:
                _results[pair] = result
            print('FX27',pair,json.dumps(result),flush=True)
    except requests.RequestException:
        print('FX27_NETWORK',flush=True)


_results = {}


def schedule():
    global _bucket
    bucket = int(time.time())//900
    if bucket!=_bucket and time.monotonic()>=_due:
        _bucket = bucket
        threading.Thread(target=fetch,name='fx27',daemon=True).start()


def report():
    with _lock:
        data = _results.copy()
    lines = ['biquote · порівняння FX · без ордерів','Останнє вимірювання, не поточна ціна']
    for pair,r in data.items():
        lines.append(f"{pair} · {r['status']} · {r['utc']}")
        if 'pips' in r:
            lines.append(f"Спред {r['pips']} п. · Bybit {r.get('bybit_pips','—')} п. · різниця цін {r.get('delta_bps','—')} б.п.")
    return '\n'.join(lines)


def latest():
    """Read-only copy for the research collector. Does not trigger a quote request."""
    with _lock:
        return {k:v.copy() for k,v in _results.items()}
