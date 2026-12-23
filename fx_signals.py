"""Research on completed M15 candles. No private API access."""
from datetime import datetime, timezone, timedelta
from statistics import correlation, StatisticsError
from zoneinfo import ZoneInfo
import math
import json
from pathlib import Path
import time

import requests

LONDON = ZoneInfo("Europe/London")
NY = ZoneInfo("America/New_York")
UTC = timezone.utc
CALENDAR = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
_cache = (0, None)


def restore_calendar(directory):
    global _cache
    file = Path(directory)/"fx_calendar191.json"
    try:
        age = time.time()-file.stat().st_mtime
        if 0 <= age < 900:
            events = json.loads(file.read_text(encoding="utf-8"))
            if isinstance(events,list) and events:
                _cache = (time.monotonic()+900-age,events)
    except (OSError,ValueError):
        pass
    return file


def save_calendar(file, events):
    temp = file.with_suffix(".tmp")
    try:
        temp.write_text(json.dumps(events), encoding="utf-8")
        temp.replace(file)
    except OSError:
        print("FX_CALENDAR_CACHE_WRITE_FAILED")


def patterns(closed):
    ts, op, hi, lo, price = closed[-1][:5]
    london = datetime.fromtimestamp(ts/1000, LONDON)
    ny = london.astimezone(NY)
    found = {}

    def sweep(name, bars):
        bottom, top = min(b[3] for b in bars), max(b[2] for b in bars)
        if lo < bottom < price and price > op:
            found[name] = 1
        elif hi > top > price and price < op:
            found[name] = -1

    sweep("FX_SWEEP", closed[-21:-1])
    if london.weekday() < 5 and 8 <= london.hour < 12:
        midnight = london.replace(hour=0, minute=0, second=0, microsecond=0)
        start = int(midnight.timestamp()*1000)
        asia = [b for b in closed[:-1] if start <= b[0] < start+7*3600000]
        if len(asia) == 28:
            sweep("ASIA_SWEEP", asia)
            bottom, top = min(b[3] for b in asia), max(b[2] for b in asia)
            prev = closed[-2][4]
            if london.hour < 11 and bottom <= prev <= top:
                if price > top and price > op:
                    found["LONDON_BREAK"] = 1
                elif price < bottom and price < op:
                    found["LONDON_BREAK"] = -1
    if ny.weekday() < 5 and 8 <= ny.hour < 12:
        sweep("NY_REVERSAL", closed[-17:-1])
        sign = found.get("NY_REVERSAL")
        if sign and sign*(price-(hi+lo)/2) <= 0:
            del found["NY_REVERSAL"]
    return found


def basket(frames, symbols):
    if len(symbols) < 3 or set(frames) != set(symbols):
        return {}
    returns = {}
    for symbol in symbols:
        rows = frames[symbol][-34:-1]
        if len(rows) != 33 or rows[-1][0] != frames[symbols[0]][-2][0]:
            return {}
        sign = 1 if symbol.startswith("USD") else -1
        returns[symbol] = [sign*math.log(b[4]/a[4]) for a,b in zip(rows, rows[1:])]
    result = {}
    for s, values in returns.items():
        others = [v for k,v in returns.items() if k != s]
        try:
            corr = [correlation(values, v) for v in others]
        except StatisticsError:
            continue
        result[s] = dict(usd_bps=round(10000*sum(sum(v[-4:]) for v in others)/len(others), 4),
                         correlation=round(max(map(abs,corr)), 4))
    return result


def event_gate(events, symbol, now):
    if not events:
        return "CALENDAR_UNKNOWN"
    local = now.astimezone(NY)
    sunday = local.date()-timedelta(days=(local.weekday()+1)%7)
    current = False
    for event in events:
        when = datetime.fromisoformat(event["date"])
        if when.tzinfo is None:
            return "CALENDAR_UNKNOWN"
        current |= sunday <= when.astimezone(NY).date() < sunday+timedelta(days=7)
        if event["country"] not in (symbol[:3],symbol[3:6]):
            continue
        high = event["impact"] in ("High","Holiday") or any(
            t in event["title"].upper() for t in ("NON-FARM","NONFARM","NFP","CPI","FOMC","ECB"))
        if event["impact"] == "Holiday" and local.date() == when.astimezone(NY).date():
            return "NEWS"
        if high and abs((when-now).total_seconds()) <= 1800:
            return "NEWS"
    return "CLEAR" if current else "CALENDAR_UNKNOWN"


def calendar_gate(symbol, file=None):
    global _cache
    clock = time.monotonic()
    try:
        if clock >= _cache[0]:
            _cache = (clock+300, None)
            resp = requests.get(CALENDAR,timeout=5)
            if resp.status_code == 429:
                delay = int(resp.headers.get("Retry-After","300"))
                _cache = (clock+max(delay,300), None)
                return "CALENDAR_UNKNOWN"
            resp.raise_for_status()
            events = resp.json()
            if event_gate(events,symbol,datetime.now(UTC)) == "CALENDAR_UNKNOWN":
                return "CALENDAR_UNKNOWN"
            _cache = (clock+900, events)
            if file:
                save_calendar(file,events)
        return event_gate(_cache[1],symbol,datetime.now(UTC))
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return "CALENDAR_UNKNOWN"
