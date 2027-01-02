"""Process-local rolling Bybit counters. Never retain URLs, bodies or request headers."""
from collections import Counter,deque
from threading import Lock
from time import monotonic
import re

lock = Lock()
history = deque(maxlen=20000)
started = monotonic()


def note(route,status,headers,code=None):
    try:
        if not re.fullmatch('[a-z0-9_/-]{1,60}',route):
            route='other'
        def value(k):
            raw=headers.get(k,headers.get(k.lower()))
            return int(raw) if str(raw).isdigit() else None
        row=(monotonic(),route,int(status),str(code)=='10006',
             value('X-Bapi-Limit-Status'),value('X-Bapi-Limit'))
        with lock:
            history.append(row)
    except Exception:
        pass


def public(route,response):
    try:
        limited=re.search(rb'"retCode"\s*:\s*"?10006\b',response.content[:512])
        note(route,response.status_code,response.headers,10006 if limited else None)
    except Exception:
        pass


def attach(ex):
    original=ex.on_rest_response
    def observe(code,reason,url,method,response_headers,response_body,request_headers,request_body):
        try:
            route=url.split('?',1)[0].split('/v5/')[-1]
            kind='demo/'+route if '/v5/' in url else 'demo/other'
            limited=re.search(r'"retCode"\s*:\s*"?10006\b',response_body[:512])
            note(kind,code,response_headers,10006 if limited else None)
        except Exception:
            pass
        return original(code,reason,url,method,response_headers,response_body,request_headers,request_body)
    ex.on_rest_response=observe


def report():
    now=monotonic()
    with lock:
        rows=[r for r in history if r[0]>now-3600]
    totals=Counter()
    left=peak=0
    endpoints={}
    for i,(t,name,status,limited,remain,cap) in enumerate(sorted(rows,key=lambda x:x[0])):
        totals[name]+=1
        if status in (429,403):
            totals[str(status)]+=1
        if limited:
            totals['10006']+=1
        if remain is not None and cap and (name not in endpoints or remain<endpoints[name][0]):
            endpoints[name]=[remain,cap]
    times=sorted(r[0] for r in rows)
    for i,t in enumerate(times):
        while times[left]<=t-5:
            left+=1
        peak=max(peak,i-left+1)
    return dict(seconds=min(3600,int(now-started)),responses=len(rows),peak5=peak,
                capped=len(rows)==history.maxlen,counts=dict(totals),minimum=endpoints)
