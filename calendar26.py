"""Observability and optional Trading Economics shadow probe. No order permissions."""
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import os
import time

import requests

UTC = timezone.utc
COUNTRIES = {'United States':'USD','United Kingdom':'GBP','Japan':'JPY',
             'Euro Area':'EUR','Germany':'EUR','France':'EUR','Italy':'EUR','Spain':'EUR'}
_next = 0.
_shadow = 'вимкнено'
_last = {}


def retry(value, now):
    try:
        seconds = int(value)
    except (ValueError,TypeError):
        try:
            seconds = int((parsedate_to_datetime(str(value))-now).total_seconds())+1
        except (ValueError,TypeError,OverflowError):
            seconds = 300
    return max(300,seconds)


def record(provider, status):
    _last[provider] = f'{status} · {datetime.now(UTC):%d.%m %H:%M} UTC'


def normalize(rows,start,end):
    if not isinstance(rows,list) or not 0<len(rows)<1000:
        raise ValueError('empty or possibly truncated')
    events = {}
    for row in rows:
        code = COUNTRIES[row['Country']]
        stamp = datetime.fromisoformat(row['Date'])
        stamp = stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)
        if not start<=stamp.date()<=end:
            raise ValueError('date')
        precision = str(row['DateSpan'])
        title = row['Event'].strip()
        if precision not in ('0','1') or not title:
            raise ValueError('metadata')
        impact = {'1':'Low','2':'Medium','3':'High'}[str(row['Importance'])]
        key = (stamp,code,title)
        if key in events and events[key]!=(impact,precision):
            raise ValueError('conflict')
        events[key] = (impact,precision)
    return events


def probe(now):
    global _next,_shadow
    key = os.getenv('TRADING_ECONOMICS_API_KEY','').strip()
    if not key or time.monotonic()<_next:
        return
    _next = time.monotonic()+3600
    start,end = now.date(),now.date()+timedelta(days=6)
    url = 'https://api.tradingeconomics.com/calendar/country/'+','.join(COUNTRIES).lower()
    try:
        res = requests.get(f'{url}/{start}/{end}',headers={'Authorization':key},
                           params={'f':'json'},timeout=5,allow_redirects=False)
        if res.status_code!=200:
            _shadow = 'HTTP '+str(res.status_code)
            if res.status_code in (401,403):
                _next = time.monotonic()+86400
            if res.status_code==429:
                _next = max(_next,time.monotonic()+retry(res.headers.get('Retry-After'),now))
        else:
            events = normalize(res.json(),start,end)
            codes = sorted({k[1] for k in events})
            estimated = sum(v[1]=='1' for v in events.values())
            _shadow = f'{len(events)} подій · {",".join(codes)} · приблизний час у {estimated}'
    except (requests.RequestException,ValueError,KeyError,TypeError,AttributeError,OverflowError):
        _shadow = 'помилка мережі або формату'
    record('TE',_shadow)
    print('TE26_SHADOW',_shadow,flush=True)


def report():
    import fx_signals as fx
    now = datetime.now(UTC)
    with fx._calendar_lock:
        expiry,rows = fx._cache
        source = fx._source
        entries = _last.copy()
    seconds = max(0,int(expiry-time.monotonic()))
    rows = rows if seconds and rows else []
    lines = ['📅 Економічний календар · '+now.strftime('%d.%m %H:%M UTC'),
             f"Джерело {source if rows else 'NONE'} · {len(rows)} подій",
             f"До завершення кешу або паузи {seconds} с",
             'Forex Factory · '+entries.get('FF','—'),
             'Finnhub · '+entries.get('FINNHUB','—'),
             'Trading Economics · тільки тест · '+entries.get('TE',_shadow)]
    for code in ('USD','EUR','GBP','JPY'):
        group = [e for e in rows if e['country']==code]
        state = fx.event_gate(group,code,now)
        future = sorted((datetime.fromisoformat(e['date']),e['title']) for e in group
                        if e['impact'] in ('High','Holiday') and datetime.fromisoformat(e['date'])>=now)
        lines.append(code+' · '+state)
        if future:
            dt,title = future[0]
            lines.append(f'{dt.astimezone(UTC):%d.%m %H:%M} UTC · {title[:75]}')
    import free26
    lines.extend(free26.report(now))
    lines.append('CALENDAR_UNKNOWN блокує новий вхід. Це перевірка календаря, не сигнал.')
    return '\n'.join(lines)
