"""Standalone read-only web terminal. No database or exchange credentials."""
from collections import deque
from datetime import timedelta
import hmac
import os
from pathlib import Path
import threading
import time
from flask import Flask,request,session,abort,jsonify,Response
import markets24 as markets
from access24 import key

app=Flask(__name__,static_folder=None)
app.config.update(SECRET_KEY=key('cookie'),SESSION_COOKIE_NAME='__Host-skalpel',
                  SESSION_COOKIE_SECURE=True,SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE='Strict',PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
                  SESSION_REFRESH_EACH_REQUEST=False,MAX_CONTENT_LENGTH=750000)
attempts=deque()
lock=threading.Lock()
latest={}


@app.after_request
def secure(response):
    response.headers.update({'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
        'Referrer-Policy':'no-referrer','X-Frame-Options':'DENY',
        'Content-Security-Policy':"default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"})
    return response


@app.before_request
def guard():
    if request.method=='POST' and not request.is_json:
        abort(415)
    if request.path.startswith('/api/') and not session.get('view'):
        abort(401)


@app.get('/health')
def health():
    return 'ok'


@app.get('/')
def home():
    return Response(Path(__file__).with_name('terminal24.html').read_text(),mimetype='text/html')


@app.get('/terminal.js')
def script():
    return Response(Path(__file__).with_name('terminal24.js').read_text(),mimetype='application/javascript')


@app.post('/login')
def login():
    with lock:
        now=time.monotonic()
        while attempts and attempts[0]<now-60:
            attempts.popleft()
        if len(attempts)>=20:
            abort(429)
        attempts.append(now)
    body=request.get_json()
    if not isinstance(body,dict) or not hmac.compare_digest(str(body.get('code','')).strip().encode(),key('viewer').encode()):
        abort(401)
    session.clear()
    session.permanent=True
    session['view']=True
    return '',204


@app.post('/logout')
def logout():
    session.clear()
    return '',204


@app.post('/publish')
def publish():
    global latest
    if not hmac.compare_digest(request.headers.get('Authorization','').encode(),('Bearer '+key('upload')).encode()):
        abort(403)
    body=request.get_json()
    if (not isinstance(body,dict) or set(body)-{'screen'}!={'utc','fx','research','status','fee'}
            or not isinstance(body['research'],dict) or not isinstance(body['utc'],int)):
        abort(400)
    latest=body
    return '',204


@app.get('/api/report')
def report():
    return jsonify(latest)


@app.get('/api/<kind>')
def data(kind):
    symbol=request.args.get('symbol','')
    tf=request.args.get('tf','')
    try:
        if kind=='catalog':
            return jsonify(markets.catalog())
        if kind=='ecb':
            return jsonify(markets.ecb())
        if kind not in ('chart','flow') or symbol not in markets.catalog() or (kind=='chart' and tf not in markets.INTERVALS):
            return jsonify(error='symbol'),400
        return jsonify(markets.chart(symbol,tf) if kind=='chart' else markets.flow(symbol))
    except Exception as exc:
        print('SOURCE24',kind,type(exc).__name__,flush=True)
        return jsonify(error='source_unavailable'),503


def source_check():
    """Smoke test public sources once per worker boot, without an account."""
    try:
        symbols=markets.catalog()
        print('CATALOG24',len(symbols),sorted(s for s in symbols if symbols[s]=='FX'),flush=True)
        for symbol in ['BTCUSDT',next((s for s in symbols if symbols[s]=='FX'),'')]:
            if not symbol:
                continue
            try:
                view=markets.chart(symbol,'1h')
                flow=markets.flow(symbol)
                print('CHART24',symbol,len(view['rows']),bool(flow['flow']),flush=True)
            except Exception as exc:
                print('CHART24_SKIP',symbol,type(exc).__name__,flush=True)
    except Exception as exc:
        print('CATALOG24_SKIP',type(exc).__name__,flush=True)
    try:
        print('CROSSES24',len(markets.ecb()),flush=True)
    except Exception as exc:
        print('CROSSES24_SKIP',type(exc).__name__,flush=True)


if os.getenv('SKALPEL24_CHECK')=='1':
    threading.Thread(target=source_check,daemon=True).start()
