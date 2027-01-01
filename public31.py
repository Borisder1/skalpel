"""Public scanner pacing and timing, isolated from account and order routines."""
from collections import Counter, deque
import json
from threading import Lock

_LOCK = Lock()
_RECENT = deque(maxlen=100)
M5 = 300_000
M15 = 3 * M5
H4 = 16 * M15
H1 = 4 * M15
H1_SETTLE = 50_000
H1_WINDOW = 120_000
H4_SETTLE = 95_000
H4_WINDOW = 180_000


def scan_wait(ms, normal):
    """Apply the hourly quiet window even when the ordinary guard crosses a close."""
    target = ms + round(normal * 1000)
    return normal + max(0, H4_SETTLE - target % H4, H1_SETTLE - target % H1) / 1000


def dispatch_budget(ms, nominal):
    """Allow a cold 52 x 2 batch at 500 ms per request plus 8 s of headroom."""
    if ms % M15 < 35000 or ms % H4 < H4_WINDOW or ms % H1 < H1_WINDOW:
        nominal = max(nominal, 60)
    return min(65, max(40, nominal))


def scanner_budget(ms, nominal, count, frames):
    # Only the full dual-frame public scanner batch at a four-hour rollover.
    if ms % H4 < H4_WINDOW and count >= 50 and set(frames)=={'15m','4h'}:
        return 85
    return dispatch_budget(ms, nominal)


class Recovery:
    """Keep the first missing timestamp per pair within a single scanner M15."""
    def __init__(self):
        self.bucket = None
        self.pending = {}

    def order(self, symbols, ms):
        bucket = ms // M15
        if self.bucket != bucket:
            self.pending.clear()
            self.bucket = bucket
        # Stable priority for HTTP submission only. Never change radar membership
        # or the order in which the caller evaluates trading rules.
        return sorted(symbols, key=lambda s: (s != 'BTC/USDT:USDT', self.pending.get(s, float('inf'))))

    def observe(self, ms, outcomes, fresh):
        if self.bucket != ms // M15:
            self.pending.clear()
            return dict(recheck=0, recovered=0, pending_data=0)
        revisited = self.pending.keys() & outcomes.keys()
        recovered = revisited & fresh
        for sym in recovered:
            del self.pending[sym]
        for sym, code in outcomes.items():
            if code in ('15m_MISSING', '4h_MISSING'):
                # Without age, two early subsets can alternate indefinitely.
                self.pending.setdefault(sym, ms)
        while len(self.pending) > 320:
            self.pending.pop(next(iter(self.pending)))
        return dict(recheck=len(revisited), recovered=len(recovered),
                    pending_data=len(self.pending))


def phase(ms):
    """Use UTC dispatch time, including the last five seconds before a boundary."""
    if (ms + 5000) % M15 < 40000:
        return 'M15'
    if (ms + 5000) % M5 < 25000:
        return 'M5'
    return 'other'


def floor(ms):
    if ms % H4 < H4_WINDOW:
        return .50
    if ms % H1 < H1_WINDOW:
        return .38
    return {'M15': .38, 'M5': .30, 'other': .20}[phase(ms)]


def defer(ms):
    """Seconds to the next quiet slot for background-only work."""
    h4_offset = (ms + 5000) % H4 - 5000
    if h4_offset < H4_WINDOW:
        return (H4_WINDOW - h4_offset) / 1000
    hour = (ms + 5000) % H1 - 5000
    if hour < H1_WINDOW:
        return (H1_WINDOW - hour) / 1000
    period = phase(ms)
    if period == 'other':
        return 0.
    step, seconds = (M15, 35) if period == 'M15' else (M5, 20)
    return (seconds*1000 + 5000 - (ms+5000) % step)/1000


def record(rows, errors, hits):
    """Each tuple contains a dispatch stamp, interval, attempt, duration, result."""
    ordered = sorted(rows)
    fields = Counter(ws15=hits, deferred=sum(x == 'DEFERRED' for x in errors.values()))
    for stamp, _, attempt, _, status in ordered:
        band = phase(stamp)
        fields[band] += 1
        # H4 is an overlapping subset. Keep phase totals comparable to V31.
        if stamp % H4 < H4_WINDOW:
            fields['h4_window'] += 1
            fields['h4_limited'] += int(status in (429, 10006))
        fields['retries'] += int(attempt > 0)
        if status in (429, 10006):
            fields[band + '_limited'] += 1
        if status == 403:
            fields['forbidden'] += 1
    with _LOCK:
        _RECENT.append(fields)
    # No URLs, response content, headers, IDs or symbol names in the timeline.
    origin = ordered[0][0] if ordered else None
    offsets = [[t-origin, tf, n, ms, code] for t, tf, n, ms, code in ordered]
    print('HTTP31', json.dumps(dict(start=origin, totals=dict(fields), attempts=offsets),
                                separators=(',', ':')), flush=True)


def snapshot():
    with _LOCK:
        rows = list(_RECENT)
    counts = Counter()
    for row in rows:
        counts.update(row)
    return dict(cycles=len(rows), **dict(counts))
