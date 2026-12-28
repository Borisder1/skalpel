"""Public scanner pacing and timing, isolated from account and order routines."""
from collections import Counter, deque
import json
from threading import Lock

_LOCK = Lock()
_RECENT = deque(maxlen=100)
M5 = 300_000
M15 = 3 * M5


def phase(ms):
    """Use UTC dispatch time, including the last five seconds before a boundary."""
    if (ms + 5000) % M15 < 40000:
        return 'M15'
    if (ms + 5000) % M5 < 25000:
        return 'M5'
    return 'other'


def floor(ms):
    return {'M15': .38, 'M5': .30, 'other': .20}[phase(ms)]


def defer(ms):
    """Seconds to the next quiet slot for background-only work."""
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
