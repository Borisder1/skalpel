"""Measure, never supply, M15 closed candles from the existing public socket."""
from collections import Counter, deque
import json
import math
from threading import Lock

from strategy_diagnostics import M15, H4, quality

LOCK = Lock()
RECENT = deque(maxlen=96)


def confirmed(msg, now):
    """First seconds after a close only. Reject forming or replayed data."""
    try:
        v, = msg['data']
        if msg.get('type') != 'snapshot' or v['confirm'] is not True or str(v['interval']) != '15':
            return
        start, end, trade, ts = (int(a) for a in (v['start'],v['end'],v['timestamp'],msg['ts']))
        boundary = now//M15*M15
        o,h,l,c,vol = (float(v[k]) for k in ('open','high','low','close','volume'))
        if (start != boundary-M15 or end != boundary-1 or not start <= trade <= end
                or not boundary <= ts <= now < boundary+120000 or now-ts>3000
                or not math.isfinite(o+h+l+c+vol) or not 0<l<=min(o,c)<=max(o,c)<=h or vol<0):
            return
        return now, (start,o,h,l,c,vol)
    except (ValueError,TypeError,KeyError,OverflowError):
        return


def arrival(msg, now, event):
    """Classify confirmed messages by their intended boundary without relaxing validation."""
    try:
        boundary = int(msg['data'][0]['start'])+M15
        ts = int(msg['ts'])
        if event:
            return boundary,'accepted'
        if ts<boundary or now<boundary:
            return boundary,'early'
        if ts>now:
            return boundary,'ahead'
        if now-ts>3000:
            return boundary,'late'
        return boundary,'invalid'
    except (ValueError,TypeError,KeyError,IndexError,OverflowError):
        return None


def prepare(feed, symbols, ms):
    """Freeze only evidence already present before the first batch starts."""
    from kline30 import name
    bucket = ms//M15*M15
    with LOCK:
        if ms-bucket >= 120000 or (RECENT and RECENT[-1]['t'] >= bucket):
            return
    before = {}
    arrivals = Counter()
    with feed.lock:
        for symbol in symbols:
            sym = name(symbol)
            record = feed.arrivals34.get(sym)
            if record and record[0]==bucket:
                arrivals[record[1]] += 1
            event = feed.closed33.get(sym)
            anchor = feed.anchor.get(sym)
            if event and bucket <= event[0] <= ms and event[1][0] == bucket-M15:
                before[symbol] = (event, anchor is not None and bucket-M15 <= anchor < bucket)
    print("ARRIVALS34",json.dumps(dict(t=bucket,selected=len(symbols),**arrivals)),flush=True)
    return bucket, ms, tuple(symbols), before


def finish(batch, rest):
    if not batch:
        return
    bucket, ms, symbols, before = batch
    result = Counter(selected=len(symbols), observed=len(before))
    for symbol in symbols:
        rows = rest.get(symbol)
        if quality(rows, M15, ms):
            result['no_rest'] += 1
            if symbol in before:
                result['unverified'] += 1
        elif symbol in before:
            (_, candle), anchored = before[symbol]
            if tuple(rows[-2]) == candle:
                result['matched'] += 1
                result['anchored'] += int(anchored)
            else:
                result['different'] += 1
    kind = 'H4' if not bucket%H4 else 'H1' if not bucket%(4*M15) else 'M15'
    record = dict(t=bucket, kind=kind, start_ms=ms-bucket, **result)
    with LOCK:
        if RECENT and RECENT[-1]['t'] >= bucket:
            return
        RECENT.append(record)
    print('CLOSE33', json.dumps(record, separators=(',',':')), flush=True)


def snapshot():
    with LOCK:
        return list(RECENT)
