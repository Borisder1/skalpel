"""Pure scanner policy and bounded, one-outcome-per-symbol telemetry."""
from collections import Counter
import math
import numpy as np
import pandas as pd

M15 = 900_000
H4 = 16 * M15


def policy(config, level):
    vol = max(.68, level['vol'])
    return dict(config, adx_min=level['adx'], vol_mult=vol,
                vol_multiplier_min=vol, vol_min=vol, fvg_min_size=level['fvg'])


def required_volume(kind, base):
    return base * (.78 if 'RETEST' in kind else 1.0)


def quality(rows, step, now):
    if not rows:
        return 'MISSING'
    if len(rows) < 50:
        return 'SHORT_HISTORY'
    try:
        values = np.asarray(rows, dtype=float)
        if values.shape != (len(rows), 6) or not np.isfinite(values).all():
            return 'INVALID'
        t, o, h, l, c, v = values.T
        if t[-1] != now // step * step:
            return 'STALE'
        if np.any(np.diff(t) != step):
            return 'GAP'
        if (np.any(l <= 0) or np.any(v < 0) or np.any(h < np.maximum(o, c))
                or np.any(l > np.minimum(o, c))):
            return 'INVALID'
    except (TypeError, ValueError):
        return 'INVALID'
    return None


def matrix(df, htf):
    # Both source series include one forming candle. Exclude partial buckets.
    votes = {}
    for name, frame, minutes, count in (
        ('D1', htf, 1440, 6), ('H4', htf, 240, 1),
        ('H1', df, 60, 4), ('M30', df, 30, 2), ('M15', df, 15, 1)
    ):
        closed = frame.iloc[:-1].set_index('timestamp').close
        groups = closed.resample(f'{minutes}min')
        prices = groups.last()[groups.count() == count]
        if len(prices) < 14:
            votes[name] = 'UNKNOWN'
            continue
        slow = prices.iloc[-14:].mean()
        fast = prices.iloc[-5:].mean()
        votes[name] = ('BULLISH' if prices.iloc[-1] > slow and fast >= slow
                       else 'BEARISH' if prices.iloc[-1] < slow and fast <= slow
                       else 'NEUTRAL')
    return votes


class Funnel:
    def __init__(self, symbols):
        self.outcome = dict.fromkeys(symbols, 'UNCLASSIFIED')
        self.stages = Counter(selected=len(symbols))
        self.failures = Counter()
        self.near = []
        self.details = {}

    def check(self, symbol, direction, checks):
        # Each tuple is (actual, floor, near-miss tolerance in native units).
        failed = {}
        for name, (value, threshold, tolerance) in checks.items():
            if not math.isfinite(value) or not math.isfinite(threshold):
                self.outcome[symbol] = 'INVALID_METRIC'
                return False
            if value < threshold:
                self.failures[name] += 1
                failed[name] = (value, threshold, tolerance)
        self.details.setdefault(symbol, []).append(dict(side=direction, checks=checks))
        if not failed:
            return True
        name = next(iter(failed))
        value, threshold, tolerance = failed[name]
        self.outcome[symbol] = name
        if len(failed) == 1 and 0 < threshold - value <= tolerance:
            self.near.append(dict(symbol=symbol, side=direction, gate=name,
                                  actual=float(value), threshold=float(threshold),
                                  distance=float((threshold-value)/tolerance)))
        return False

    def summary(self):
        return dict(stages=dict(self.stages), outcomes=dict(Counter(self.outcome.values())),
                    failures=dict(self.failures),
                    near=sorted(self.near, key=lambda x: x['distance'])[:5])


class CandleClock:
    """Only finalize a healthy interval once, on seeing the next interval."""
    def __init__(self):
        self.current = None
        self.found = False
        self.regime = None

    def observe(self, ts, healthy, setups, regime, manager):
        result = {'changed': False}
        if not healthy or (self.current is not None and ts < self.current):
            return result
        if ts != self.current:
            if self.current is not None:
                result = manager.report_cycle(int(self.found), self.regime)
            self.found = False
            self.current = ts
        self.found |= setups > 0
        self.regime = regime
        return result


class Preview:
    """Track only newly born patterns. Rotation gaps are not failed confirmations."""
    def __init__(self):
        self.open = set()
        self.closed = set()
        self.total = self.confirmed = 0

    def observe(self, symbol, bucket, states, level):
        self.open = {k for k in self.open if k[0] >= bucket-M15}
        self.closed = {k for k in self.closed if k[0] >= bucket-M15}
        current, previous = states[-1], states[-2]
        if current.setup.valid and current.setup.born_bar == current.i:
            self.open.add((bucket, symbol, current.setup.dir, level))
        for side in (-1, 1):
            key = (bucket-M15, symbol, side, level)
            if key in self.open and key not in self.closed:
                self.total += 1
                self.closed.add(key)
                if (previous.setup.valid and previous.setup.born_bar == previous.i
                        and previous.setup.dir == side):
                    self.confirmed += 1
