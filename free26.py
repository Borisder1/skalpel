"""Public calendar for comparison only. Never write into the trading cache."""
from datetime import datetime, timedelta, timezone
import time
import requests

URL = 'https://biquote.io/api/calendar'
CODES = {'US':'USD','GB':'GBP','JP':'JPY','EU':'EUR','DE':'EUR',
         'FR':'EUR','IT':'EUR','ES':'EUR'}
UTC = timezone.utc
_due = 0.
_state = (0.,'очікування',())


def parse(rows,now):
    if not isinstance(rows,list) or not 0<len(rows)<500:
        raise ValueError('empty or truncated')
    events = {}
    for item in rows:
        code = CODES[item['countryCode']]
        dt = datetime.fromisoformat(item['time'].replace('Z','+00:00'))
        if dt.tzinfo is None or item['currency']!=code:
            raise ValueError('currency or time')
        dt = dt.astimezone(UTC)
        if not now-timedelta(days=2)<=dt<=now+timedelta(days=8):
            raise ValueError('outside request')
        severity = item['importance']
        if severity=='none' and item['type']=='holiday':
            severity = 'holiday'
        if severity not in ('low','medium','high','holiday') or (severity=='holiday' and item['type']!='holiday'):
            raise ValueError('importance')
        name = ' '.join(item['name'].split())[:100]
        if not name or not item['eventId']:
            raise ValueError('metadata')
        exact = item['timeMode']=='exact' and item['type']!='holiday'
        key = (code,dt,item['eventId'])
        value = (code,dt,name,exact,severity)
        if events.setdefault(key,value)!=value:
            raise ValueError('conflict')
    if not any(row[1]>=now for row in events.values()):
        raise ValueError('no future events')
    return tuple(sorted(events.values(),key=lambda row:row[1]))


def refresh(now,primary):
    global _due,_state
    clock = time.monotonic()
    if clock<_due:
        return
    _due = clock+900
    rows = ()
    try:
        params = dict(countries=','.join(CODES),limit=500)
        with requests.get(URL,params=params,timeout=(3,5),allow_redirects=False,stream=True) as resp:
            if resp.status_code!=200:
                status = 'HTTP '+str(resp.status_code)
                if resp.status_code==429:
                    from calendar26 import retry
                    _due = max(_due,clock+retry(resp.headers.get('Retry-After'),now))
                if resp.status_code in (401,403):
                    _due = clock+21600
            else:
                import json
                buf = bytearray()
                for chunk in resp.iter_content(16384):
                    if len(buf)+len(chunk)>1500000 or time.monotonic()-clock>12:
                        raise ValueError('budget')
                    buf.extend(chunk)
                sample = parse(json.loads(buf),now)
                times = {(c,t) for c,t,_,exact,_ in sample if exact}
                baseline = {(e['country'],datetime.fromisoformat(e['date'])) for e in primary
                            if e['impact']=='High' and e['country'] in CODES.values()
                            and now<=datetime.fromisoformat(e['date'])<now+timedelta(days=6)}
                match = f'{len(times & baseline)}/{len(baseline)}' if baseline else 'немає бази'
                codes = ','.join(sorted({c for c,t,_,_,_ in sample if t>=now}))
                status = f'{len(sample)} · {codes} · збіг часу й валюти High {match}'
                rows = sample
    except requests.RequestException:
        status = 'NETWORK_ERROR'
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
        status = 'INVALID_OR_INCOMPLETE'
    _state = (clock+900,status,rows)
    print('FREE26',status,flush=True)


def report(now):
    expiry,status,rows = _state
    lines = ['biquote · тест без ордерів · '+status]
    if time.monotonic()>=expiry:
        if rows:
            lines.append('Дані застаріли')
        return lines
    for code in ('USD','EUR','GBP','JPY'):
        for c,dt,title,exact,level in rows:
            if c==code and level=='high' and dt>=now and exact:
                lines.append(f'{c} · {dt:%d.%m %H:%M} UTC · {title}')
                break
    return lines


def schedule(primary):
    # Avoid blocking the FX scan on an optional third-party request.
    import threading
    if time.monotonic()<_due:
        return
    threading.Thread(target=refresh,args=(datetime.now(UTC),primary),
                     name='calendar-shadow',daemon=True).start()
