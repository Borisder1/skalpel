"""Public scanner traffic only. No credentials or order clients."""
from collections import OrderedDict, Counter
import math
import random
import threading
import time
import requests
from kline30 import feed
import public31

from strategy_diagnostics import M15, H4, quality


class Pacer:
    def __init__(self):
        self.lock = threading.Lock()
        self.next = self.pause = 0.
        self.interval = .20
        self.recover_after = 0.
        self.last_limit = -math.inf
        self.pressure = 0
        self.limits = 0

    def snapshot(self):
        with self.lock:
            return dict(interval_ms=round(self.interval*1000), limits=self.limits,
                        pressure=self.pressure, pause_s=round(max(0.,self.pause-time.monotonic()),2))

    def acquire(self, deadline, *, scanner=False):
        while True:
            with self.lock:
                now = time.monotonic()
                target = max(self.next, self.pause, now)
                if target >= deadline:
                    return False
                if target == now:
                    gap = self.interval
                    if scanner:
                        gap = max(gap, public31.floor(int(time.time()*1000)))
                    self.next = now + gap
                    return True
            time.sleep(target-now)

    def backoff(self, response, attempt):
        delay = 2 ** attempt + random.uniform(.2, .8)
        headers = getattr(response, 'headers', {})
        for key in ('Retry-After', 'X-Bapi-Limit-Reset-Timestamp'):
            try:
                value = float(headers.get(key))
                if key.startswith('X-'):
                    value = value / 1000 - time.time()
                if math.isfinite(value):
                    delay = max(delay, value)
            except (ValueError, TypeError):
                pass
        if response.status_code == 403:
            delay = max(600, delay)
        with self.lock:
            now = time.monotonic()
            self.limits += 1
            # Concurrent responses within one second form one pressure event.
            if now-self.last_limit >= 1:
                self.pressure = min(4,self.pressure+1) if now-self.last_limit <= 120 else 1
                self.interval = min(.5, self.interval + .025*self.pressure)
                self.last_limit = now
            delay = max(delay, 2**(self.pressure-1))
            self.pause = max(self.pause, now+delay)
            self.recover_after = max(self.recover_after, now+300)

    def recover(self):
        with self.lock:
            now = time.monotonic()
            if now >= max(self.pause, self.recover_after):
                self.interval = max(.20, self.interval-.025)
                self.pressure = 0
                self.recover_after = now + 60


PACER = Pacer()


class History:
    def __init__(self, capacity=320):
        self.lock = threading.Lock()
        self.rows = OrderedDict()
        self.capacity = capacity

    def get(self, key):
        with self.lock:
            if key in self.rows:
                self.rows.move_to_end(key)
                return self.rows[key]

    def put(self, key, rows):
        with self.lock:
            self.rows[key] = rows
            self.rows.move_to_end(key)
            while len(self.rows) > self.capacity:
                self.rows.popitem(last=False)


CACHE = History()


def load(symbol, tf, limit, fetch, errors, deadline):
    start = time.monotonic()
    key = symbol, tf, limit
    step = {'15m': M15, '4h': H4}.get(tf)
    old = CACHE.get(key) if step and limit >= 50 else None
    now = int(time.time()*1000)
    bucket = now // step * step if step else 0
    # H4 tail is a timestamp marker only. Consumers exclude the forming H4.
    if tf == '4h' and old and old[-1][0] == bucket:
        return old, 'hit', 0
    delta = (bucket-old[-1][0])//step if old else limit
    incremental = old and len(old) == limit and 0 <= delta < limit-5
    # Never infer a closed candle from a previously forming one.
    if tf=='15m' and incremental and delta==0:
        tail=feed.tail(symbol,old[-1],now)
        if tail is not None:
            rows=old[:-1]+[tail]
            if not quality(rows,step,int(time.time()*1000)):
                return rows,'ws15',0
    size = max(5, delta+3) if incremental else limit
    for attempt in range(2):
        _, _, rows = fetch(symbol, tf, size, errors, deadline=deadline, attempt=attempt)
        if rows and step and limit >= 50:
            if incremental and rows[0][0] <= old[-1][0]:
                rows = ([r for r in old if r[0] < rows[0][0]] + rows)[-limit:]
            issue = quality(rows, step, int(time.time()*1000))
            if not issue:
                CACHE.put(key, rows)
                if tf=='15m':
                    feed.refreshed(symbol,int(time.time()*1000))
            elif attempt == 0 and issue != 'SHORT_HISTORY':
                errors[symbol, tf, attempt] = issue
                size, incremental = limit, False
                time.sleep(.25)
                continue
        if rows or time.monotonic() >= deadline:
            break
        if errors.get((symbol, tf, attempt)) in ('DEFERRED','HTTP_403','BYBIT_10001_EMPTY'):
            break
        if attempt == 0:
            time.sleep(random.uniform(.25,.55))
    return rows, ('delta' if incremental else 'full'), round(1000*(time.monotonic()-start))


class Alert:
    def __init__(self):
        self.bad = 0
        self.last = -math.inf

    def due(self, bad):
        self.bad = self.bad+1 if bad else 0
        now = time.monotonic()
        if self.bad >= 3 and now-self.last >= 1800:
            self.last = now
            return True
        return False


def eligible(selected, evaluated, btc_ok, regime, outcomes):
    fatal = {'ERROR','INVALID_INDICATOR','INVALID_ATR','INVALID_METRIC','ROLLOVER','UNCLASSIFIED'}
    return bool(selected and evaluated / selected >= .95 and btc_ok and
                regime != 'UNKNOWN' and not fatal.intersection(outcomes))


class Reference:
    """Compare BTC perpetual last prices only. No data enters the decision path."""
    def __init__(self):
        self.next = 0.

    def sample(self, bybit, timestamp):
        if time.monotonic() < self.next:
            return 'SKIP'
        self.next = time.monotonic()+300
        try:
            if not 0 <= time.time()-timestamp <= 15:
                return 'STALE_BYBIT'
            response = requests.get('https://fapi.binance.com/fapi/v2/ticker/price',
                                    params={'symbol':'BTCUSDT'}, timeout=2)
            if response.status_code != 200:
                return f'HTTP_{response.status_code}'
            data = response.json()
            price = float(data['price'])
            base = float(bybit)
            if (data['symbol'] != 'BTCUSDT' or not math.isfinite(price+base)
                    or min(price,base) <= 0 or abs(data['time']/1000-timestamp)>15):
                return 'INVALID_OR_STALE'
            return {'btc_perp_delta_bps': round((price/base-1)*10000,2)}
        except Exception as exc:
            return type(exc).__name__


def next_scan_delay(normal, started_ms, finished_ms, errors):
    """Retry through the normal guarded loop only after a crossed M15 boundary."""
    if finished_ms // M15 != started_ms // M15 and not (set(errors.values()) - {'STALE'}):
        return min(normal, 3)
    return normal


def boundary_delay(now_ms, symbols, interval):
    """Align the next public OHLCV batch. Never sleep inside the order supervisor."""
    elapsed = now_ms % M15
    settle = 2500
    if elapsed < settle:
        return (settle-elapsed)/1000
    # Two frames per symbol, including a possible cold H4 cache.
    budget = min(65000, math.ceil(1000 * (2*symbols*interval + 8)))
    remaining = M15-elapsed
    return (remaining+settle)/1000 if remaining <= budget else 0.
