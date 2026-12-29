"""Frozen XRPUSDT experiment. Input is a copy of public data. Never routes orders."""
from collections import Counter
import json
from math import isfinite
from queue import Empty, Full, Queue
import time

from direction32 import HOUR, STEP, DAY, WARM, NAMES, prediction, vector
from paired33 import action, paired
from replay194 import _validated

SYMBOL = 'XRPUSDT'
WINDOW = 30 * DAY
GRACE = 5000
NOTIONAL = 100.
ROUND_TRIP = 13.
QUOTES = Queue(maxsize=8)
FIELDS = ('bid1Price', 'ask1Price', 'bid1Size', 'ask1Size')


class Ticker:
    """One instance per public socket. Apply deltas only after a snapshot."""
    def __init__(self):
        self.book = {}
        self.ready = False
        self.stamp = -1
        self.last = None

    def event(self, msg, now):
        if msg.get('topic') != 'tickers.' + SYMBOL:
            return
        try:
            stamp, data = int(msg['ts']), msg['data']
            if stamp < self.stamp:
                return
            if (not isinstance(data, dict) or data.get('symbol', SYMBOL) != SYMBOL or
                    stamp > now + 500):
                self.book.clear()
                return
            if msg['type'] == 'snapshot':
                self.book.clear()
            elif msg['type'] != 'delta' or not self.book:
                self.book.clear()
                return
            self.stamp = stamp
            self.book.update({key:data[key] for key in FIELDS if key in data})
            bid, ask, bq, aq = (float(self.book[key]) for key in FIELDS)
            if not (isfinite(bid+ask+bq+aq) and 0 < bid <= ask and min(bq, aq)>0):
                self.book.clear()
                return
            # Consume delayed deltas in order so the next fresh update has
            # complete fields. Never use a delayed message as the quote.
            if now-stamp > 1500:
                return
            if not self.ready:
                self.ready = True
                print('TICKER33_READY', flush=True)
            slot = stamp//HOUR*HOUR + STEP
            # One first qualifying quote per boundary, even when depth is too small.
            if slot <= stamp <= now < slot+GRACE and self.last != slot:
                self.last = slot
                QUOTES.put_nowait((slot, stamp, now, bid, ask, bq, aq))
        except (KeyError, TypeError, ValueError, OverflowError):
            self.book.clear()
        except Full:
            print('QUOTE33_BUSY', flush=True)


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS xrp33_model(
        id INTEGER PRIMARY KEY CHECK(id=1), start INTEGER NOT NULL, payload TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS xrp33_calls(
        t INTEGER PRIMARY KEY, seen INTEGER NOT NULL CHECK(t<=seen AND seen<t+900000),
        p REAL NOT NULL, plain REAL NOT NULL, prior REAL NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS xrp33_quotes(
        slot INTEGER PRIMARY KEY, stamp INTEGER NOT NULL, seen INTEGER NOT NULL,
        bid REAL NOT NULL, ask REAL NOT NULL, bq REAL NOT NULL, aq REAL NOT NULL,
        CHECK(slot<=stamp AND stamp<=seen AND seen<slot+5000),
        CHECK(bid>0 AND ask>=bid AND bq>0 AND aq>0))""")


def drain(db, now):
    with db:
        while True:
            try:
                row = QUOTES.get_nowait()
            except Empty:
                break
            db.execute("INSERT OR IGNORE INTO xrp33_quotes VALUES(?,?,?,?,?,?,?)", row)
        # Keep the entire two-window trial. A new model requires a new protocol.
        db.execute("""DELETE FROM xrp33_quotes WHERE slot<? AND NOT EXISTS
                      (SELECT 1 FROM xrp33_model WHERE slot BETWEEN start+? AND start+?)""",
                   (now-2*DAY, STEP, 2*WINDOW+STEP))


def clock():
    return int(time.time()*1000)


def observe(db, packet, fitted):
    symbol, t, rows, fx, _ = packet
    if symbol != SYMBOL or fx:
        return
    now = clock()
    if t % STEP or not t <= now < t+STEP:
        return
    item = db.execute("SELECT start,payload FROM xrp33_model WHERE id=1").fetchone()
    if not item:
        if (not fitted or fitted['through'] != fitted['cutoff'] or
                fitted['cutoff'] != t//DAY*DAY or fitted['n'] < WARM):
            return
        if len(fitted['w']) != len(NAMES) or len(fitted['no_fib']) != len(NAMES)-1:
            raise ValueError('features')
        frozen = {k:fitted[k] for k in ('w','no_fib','n','up','through')}
        frozen['features'] = list(NAMES)
        start = (now//HOUR+1)*HOUR
        with db:
            db.execute("INSERT OR IGNORE INTO xrp33_model VALUES(1,?,?)",
                       (start,json.dumps(frozen,allow_nan=False)))
        print('FREEZE33', start, frozen['through'], flush=True)
        return
    start, raw = item
    if t % HOUR or not start <= t < start+2*WINDOW:
        return
    if db.execute("SELECT 1 FROM xrp33_calls WHERE t=?", (t,)).fetchone():
        return
    frozen = json.loads(raw)
    if frozen['features'] != list(NAMES) or frozen['through'] > t:
        raise ValueError('frozen features')
    closed = _validated(rows[-33:])
    if len(closed) != 33 or closed[-1][0] != t-STEP:
        return
    x = vector(closed, 32)
    if x is None:
        return
    pred = prediction(frozen,x)
    seen = clock()
    if t <= seen < t+STEP:
        with db:
            db.execute("INSERT OR IGNORE INTO xrp33_calls VALUES(?,?,?,?,?)",
                       (t, seen, pred['p'], pred['plain'], pred['prior']))


def cohort(start, now, calls, quotes):
    # Nominal slots stay in the denominator even if the scanner misses XRP.
    stop = min(start+WINDOW, now-5*STEP-GRACE+1)
    counts, matched, lag = Counter(), [], []
    for t in range(start, stop, HOUR):
        counts['slots'] += 1
        if t not in calls:
            counts['no_prediction'] += 1
            continue
        p, plain, prior = calls[t]
        side = action(p)
        counts['signals'] += int(bool(side))
        first = quotes.get(t+STEP)
        last = quotes.get(t+5*STEP)
        if not first:
            counts['no_entry'] += 1
            continue
        _, bid, ask, bq, aq = first
        mid = (bid+ask)/2
        qty = NOTIONAL/mid
        if min(bq, aq) < qty:
            counts['thin_entry'] += 1
            continue
        counts['entry_ready'] += int(bool(side))
        if not last or min(last[3:]) < qty:
            counts['no_exit' if not last else 'thin_exit'] += 1
            counts['unpriced_signal'] += int(bool(side))
            continue
        _, end_bid, end_ask, _, _ = last
        lag.append(first[0]-t-STEP)
        # Both directions use the same initial midpoint notional. Bid/ask spread
        # is paid once, plus explicit fee and slippage assumptions for both legs.
        move = 10000*((end_bid+end_ask)/2-mid)/mid
        spread = 5000*((ask-bid)+(end_ask-end_bid))/mid
        matched.append(dict(t=t, p=p, plain=plain, prior=prior, side=side,
                            cost=spread+ROUND_TRIP, move=move))
    result = paired(matched)
    net = None
    if matched and not counts['unpriced_signal']:
        net = round(sum(x['side']*x['move']-x['cost'] for x in matched if x['side']) /
                    counts['slots'], 5)
    return dict(start=start, closed=now>=start+WINDOW+STEP+GRACE,
                counts=dict(counts), paired=result, per_slot=net, max_lag_ms=max(lag, default=None))


def report(db, now):
    row = db.execute('SELECT start,payload FROM xrp33_model WHERE id=1').fetchone()
    if not row:
        return {}
    start, raw = row
    calls = {t:ps for t,*ps in db.execute('SELECT t,p,plain,prior FROM xrp33_calls')}
    quotes = {t:q for t,*q in db.execute('SELECT slot,seen,bid,ask,bq,aq FROM xrp33_quotes')}
    return dict(start=start, through=json.loads(raw)['through'], predictions=len(calls),
                snapshots=sum(start+STEP <= t <= start+2*WINDOW+STEP for t in quotes),
                windows=[cohort(s, now, calls, quotes) for s in (start, start+WINDOW)])
