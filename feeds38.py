"""Read-only public context. Headlines are inert strings, never order instructions."""
import time
import re
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree
import requests
from market_transport import PACER
import pressure38


def fed():
    with requests.get('https://www.federalreserve.gov/feeds/press_monetary.xml',
                      timeout=6,allow_redirects=False,stream=True) as response:
        response.raise_for_status()
        raw=bytearray()
        for block in response.iter_content(8192):
            raw.extend(block)
            if len(raw)>500000:
                raise ValueError('oversize')
    if b'<!DOCTYPE' in raw.upper():
        raise ValueError('doctype')
    return [(int(parsedate_to_datetime(x.findtext('pubDate')).timestamp()*1000),
             x.findtext('title')) for x in ElementTree.fromstring(raw).findall('.//item')[:10]]


def bybit():
    if not PACER.acquire(time.monotonic()+2):
        raise TimeoutError
    res=requests.get('https://api.bybit.com/v5/announcements/index',
        params=dict(locale='en-US',limit=20),timeout=6,allow_redirects=False)
    pressure38.public('announcements',res)
    if res.status_code in (403,429):
        PACER.backoff(res,0)
    res.raise_for_status()
    payload=res.json()
    if str(payload['retCode'])=='10006':
        PACER.backoff(res,0)
    if str(payload['retCode'])!='0':
        raise ValueError('announcement')
    return [(int(x['publishTime']),x['title']) for x in payload['result']['list']
            if str(x.get('publishTime')).isdigit() and x.get('title')]


def collect(source,rows,now,previous):
    first={tuple(x[:2]):x[2] for x in previous.get('items',[])}
    items=[]
    for stamp,title in rows:
        clean=' '.join(str(title).split())[:150]
        if not clean or not 0<stamp<=now:
            continue
        category='FED' if source=='fed' else ('RISK' if re.search(
            'delist|suspend|maintenance|risk limit|margin requirement|incident',clean,re.I) else 'NOTICE')
        items.append([stamp,clean,first.get((stamp,clean),now),category])
    if not items:
        raise ValueError('empty')
    return dict(asof=now,items=sorted(items,reverse=True)[:20])


def tags(news,symbol,now):
    result=[]
    for source,data in news.items():
        if now-data.get('asof',0)>3600000:
            continue
        for stamp,title,seen,tag in data.get('items',[]):
            if 0<=now-stamp<=6*3600000 and seen<=now and (tag=='FED' or
                    re.search(r'\b'+re.escape(symbol[:-4])+r'(?:USDT)?\b',title,re.I)):
                result.append([source,tag,stamp,seen])
    return result[:8]
