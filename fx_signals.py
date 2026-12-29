"""Research on completed M15 candles. No private API access."""
from datetime import datetime, timezone, timedelta
from statistics import correlation, StatisticsError
from zoneinfo import ZoneInfo
import math
import json
from pathlib import Path
import time

import requests
import threading
import market_sources
import calendar26

LONDON = ZoneInfo("Europe/London")
NY = ZoneInfo("America/New_York")
UTC = timezone.utc
CALENDAR = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
_cache = (0, None)


def restore_calendar(directory):
    global _cache,_source
    file = Path(directory)/"fx_calendar191.json"
    try:
        age = time.time()-file.stat().st_mtime
        if 0 <= age < 900:
            events = json.loads(file.read_text(encoding="utf-8"))
            if isinstance(events,list) and event_gate(events,'USD',datetime.now(UTC))!='CALENDAR_UNKNOWN':
                _cache = (time.monotonic()+900-age,events)
                _source = "DISK"
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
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
    news = False
    for event in events:
        if not event['country'] or not event['title'] or event['impact'] not in ('Holiday','High','Medium','Low','Non-Economic'):
            return 'CALENDAR_UNKNOWN'
        when = datetime.fromisoformat(event["date"])
        if when.tzinfo is None:
            return "CALENDAR_UNKNOWN"
        current |= sunday <= when.astimezone(NY).date() < sunday+timedelta(days=7)
        if event["country"] not in (symbol[:3],symbol[3:6]):
            continue
        high = event["impact"] in ("High","Holiday") or any(
            t in event["title"].upper() for t in ("NON-FARM","NONFARM","NFP","CPI","FOMC","ECB"))
        if event["impact"] == "Holiday" and local.date() == when.astimezone(NY).date():
            news = True
        if high and abs((when-now).total_seconds()) <= 1800:
            news = True
    if news:
        return "NEWS"
    return "CLEAR" if current else "CALENDAR_UNKNOWN"


_calendar_lock = threading.RLock()
_calendar_file = None
_source = 'NONE'
_ff_retry = 0
_finn_retry = 0


def cached_events():
    """Non-blocking research snapshot. A busy or expired calendar is unknown."""
    if not _calendar_lock.acquire(blocking=False):
        return ()
    try:
        expiry, events = _cache
        if time.monotonic() >= expiry or not events:
            return ()
        return tuple(dict(item) for item in events)
    finally:
        _calendar_lock.release()


def snapshot(file=None):
    global _cache,_calendar_file,_source,_ff_retry,_finn_retry
    with _calendar_lock:
        if file:
            _calendar_file = file
        clock = time.monotonic()
        now = datetime.now(UTC)
        if clock >= _cache[0]:
            delay = 300
            for source in ('FF','FINNHUB'):
                try:
                    if source == 'FF':
                        if clock < _ff_retry:
                            continue
                        resp = requests.get(CALENDAR,timeout=5,allow_redirects=False)
                        if resp.status_code == 429:
                            delay = calendar26.retry(resp.headers.get('Retry-After'),now)
                            calendar26.record(source,'HTTP 429')
                            _ff_retry = clock+delay
                            print('CALENDAR_LIMIT',delay)
                            continue
                        resp.raise_for_status()
                        if resp.status_code!=200:
                            raise ValueError('unexpected response')
                        events = resp.json()
                    else:
                        if clock < _finn_retry:
                            continue
                        events = market_sources.secondary(now)
                    if not isinstance(events,list) or event_gate(events,'USD',now)=='CALENDAR_UNKNOWN':
                        calendar26.record(source,'немає актуальних подій')
                        continue
                    calendar26.record(source,'OK')
                    _cache = (clock+900,events)
                    _source = source
                    if _calendar_file:
                        save_calendar(_calendar_file,events)
                    print('CALENDAR_SOURCE',source,len(events))
                    break
                except requests.HTTPError as error:
                    res = error.response
                    code = res.status_code if res is not None else 0
                    calendar26.record(source,'HTTP '+str(code))
                    if source=='FINNHUB' and code in (401,403,429):
                        delay_s = 21600 if code!=429 else calendar26.retry(res.headers.get('Retry-After'),now)
                        _finn_retry = clock+delay_s
                    print('CALENDAR26_HTTP',source,code)
                except (requests.RequestException,ValueError,TypeError,KeyError,AttributeError,OverflowError):
                    calendar26.record(source,'помилка мережі або формату')
                    continue
            else:
                _cache = (clock+min(delay,300),None)
                _source = 'NONE'
                print('CALENDAR_SOURCE NONE')
        return _cache[1] or []


def calendar_gate(symbol, file=None):
    try:
        now = datetime.now(UTC)
        events = snapshot(file)
        if event_gate(events,symbol,now)=='NEWS':
            return 'NEWS'
        if file and event_gate(market_sources.labor_events(),symbol,now)=='NEWS':
            return 'NEWS'
        # An incomplete calendar can block but cannot grant permission.
        for code in (symbol[:3],symbol[3:6]):
            if code and event_gate([e for e in events if e['country']==code],symbol,now)!='CLEAR':
                return 'CALENDAR_UNKNOWN'
        return 'CLEAR'
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
        return 'CALENDAR_UNKNOWN'


def research_patterns(closed):
    """Shadow only. Never add these to the execution patterns() mapping."""
    if len(closed)<50:
        return {}
    prices = [b[4] for b in closed[-50:]]
    fast = sum(prices[-12:])/12
    slow = sum(prices)/50
    _,op,hi,lo,price = closed[-1][:5]
    prior = closed[-33:-1]
    from entry21 import opening_retest
    result = opening_retest(closed)
    if slow<fast and lo<=fast<price and price>op:
        result['FX20_TREND'] = 1
    elif slow>fast and hi>=fast>price and price<op:
        result['FX20_TREND'] = -1
    center = sum(b[4] for b in prior)/32
    sigma = (sum((b[4]-center)**2 for b in prior)/32)**.5
    if sigma>0 and abs(fast-slow)<.5*sigma:
        if lo<center-2*sigma<price and price>op:
            result['FX20_REVERT'] = 1
        elif hi>center+2*sigma>price and price<op:
            result['FX20_REVERT'] = -1
    return result
