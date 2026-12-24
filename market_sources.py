"""Public references and secondary economic calendars. No trading endpoints."""
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
import math
import os
import re
import time

import requests

UTC = timezone.utc
NY = ZoneInfo("America/New_York")
BLS = "https://www.bls.gov/schedule/news_release/bls.ics"
FINNHUB = "https://finnhub.io/api/v1/calendar/economic"
KRAKEN = "https://api.kraken.com/0/public/Depth"
_bls = (0, [])


def parse_bls(text):
    events = []
    text = re.sub(r'\r?\n[ \t]', '', text)
    for block in text.split('BEGIN:VEVENT')[1:]:
        block = block.split('END:VEVENT')[0]
        title = re.search(r'^SUMMARY:(.+)',block,re.M)
        date = re.search(r'^DTSTART(?:;TZID=([^:]+))?:(\d{8}T\d{6})(Z?)\s*$',block,re.M)
        if not title or not date:
            continue
        zone,raw,zulu = date.groups()
        if not zulu and zone not in ('America/New_York','US/Eastern','Eastern Standard Time',None):
            continue
        stamp = datetime.strptime(raw,'%Y%m%dT%H%M%S').replace(tzinfo=UTC if zulu else NY)
        events.append(dict(date=stamp.isoformat(),country='USD',title=title[1].strip(),impact='High'))
    return events


def labor_events():
    global _bls
    clock = time.monotonic()
    if clock >= _bls[0]:
        try:
            r = requests.get(BLS,timeout=4)
            if r.status_code==403:
                _bls = (clock+21600,[])
                print('BLS_SCHEDULE HTTP_403')
                return []
            r.raise_for_status()
            events = parse_bls(r.text)
            if not events:
                raise ValueError('empty schedule')
            _bls = (clock+21600,events)
            print('BLS_SCHEDULE',len(events))
        except (requests.RequestException,ValueError,TypeError):
            _bls = (clock+1800,[])
            print('BLS_SCHEDULE unavailable')
    return _bls[1]


def secondary(now):
    token = os.environ.get('FINNHUB_API_KEY')
    if not token:
        return []
    day = now.date()
    res = requests.get(FINNHUB,headers={'X-Finnhub-Token':token},timeout=5,
                       params={'from':str(day-timedelta(days=6)),'to':str(day+timedelta(days=6))},
                       allow_redirects=False)
    res.raise_for_status()
    events = []
    countries = {'US':'USD','GB':'GBP','UK':'GBP','EU':'EUR','JP':'JPY',
                 'DE':'EUR','FR':'EUR','IT':'EUR','ES':'EUR'}
    for item in res.json()['economicCalendar']:
        code = countries.get(item['country'])
        if not code:
            continue
        stamp = datetime.fromisoformat(item['time'])
        if not stamp.tzinfo:
            stamp = stamp.replace(tzinfo=UTC)
        impact = item['impact'].title()
        if impact not in ('Low','Medium','High','Holiday'):
            raise ValueError('unknown impact')
        events.append(dict(date=stamp.isoformat(),country=code,title=item['event'],impact=impact))
    return events


def reference(symbol, mid, quoted):
    pair = symbol[:-4]
    try:
        res = requests.get(KRAKEN,params={'pair':pair,'count':1},timeout=3)
        res.raise_for_status()
        data = res.json()
        if data['error'] or len(data['result'])!=1:
            return dict(status='NO_BOOK')
        name,book = next(iter(data['result'].items()))
        if name not in (pair,'Z'+pair[:3]+'Z'+pair[3:]):
            return dict(status='SYMBOL')
        bid,ask = book['bids'][0],book['asks'][0]
        b,a = float(bid[0]),float(ask[0])
        now = time.time()
        ages = [now-float(bid[2]),now-float(ask[2]),now-quoted]
        if not (0 < b <= a and math.isfinite(a) and all(-2<=x<=60 for x in ages)):
            return dict(status='STALE_OR_INVALID')
        return dict(status='OK',mid=(a+b)/2,age_s=round(max(ages),1),
                    spread_pips=round((a-b)/(.01 if pair=='USDJPY' else .0001),3),
                    bybit_delta_bps=round((2*mid/(a+b)-1)*10000,3))
    except (requests.RequestException,TypeError,KeyError,IndexError,ValueError,AttributeError):
        return dict(status='UNAVAILABLE')


def probe_calendar():
    """One public calendar entitlement check. Never log headers, bodies or tokens."""
    if not os.getenv('FINNHUB_API_KEY'):
        return {'status':'NOT_CONFIGURED'}
    try:
        now=datetime.now(UTC)
        events=secondary(now)
        current=[e for e in events if abs((datetime.fromisoformat(e['date'])-now).total_seconds())<=7*86400]
        return dict(status='DATA' if current else 'EMPTY',events=len(current),
                    currencies=sorted({e['country'] for e in current}))
    except requests.HTTPError as error:
        status=error.response.status_code if error.response is not None else None
        result=dict(status='HTTP_ERROR',code=status)
        if status in (401,403):
            try:
                message=str(error.response.json().get('error','')).lower()
                if 'access' in message:
                    result['reason']='ACCESS_DENIED'
                elif 'api key' in message or 'token' in message:
                    result['reason']='AUTH'
            except (ValueError,TypeError,AttributeError):
                pass
        return result
    except requests.RequestException:
        return {'status':'NETWORK_ERROR'}
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
        return {'status':'INVALID_RESPONSE'}


def probe_quote():
    """Compare a quote with calendar access without logging credentials or bodies."""
    token = os.getenv('FINNHUB_API_KEY')
    if not token:
        return dict(status='NOT_CONFIGURED')
    if (not token.isascii() or not token.isprintable() or ' ' in token
            or token.startswith(('http:', 'https:', '"', "'", 'FINNHUB_API_KEY='))):
        return dict(status='CHECK_FORMAT')
    try:
        res = requests.get('https://finnhub.io/api/v1/quote',
                           headers={'X-Finnhub-Token':token}, params={'symbol':'AAPL'},
                           timeout=5, allow_redirects=False)
        if res.status_code != 200:
            return dict(status='HTTP_ERROR', code=res.status_code)
        price = float(res.json()['c'])
        return dict(status='DATA' if 0 < price < float('inf') else 'EMPTY')
    except requests.RequestException:
        return dict(status='NETWORK_ERROR')
    except (ValueError, KeyError, TypeError, OverflowError):
        return dict(status='INVALID_RESPONSE')
