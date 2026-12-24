"""Private, read-only analytics. No access to exchange clients or order methods."""
from collections import Counter, deque
from datetime import datetime, timezone
from html import escape
import json
from pathlib import Path
from queue import Empty, Full, Queue
import threading
import time

import context194
import racer20
import review20
import panel20
import replay194
from market_transport import PACER
from minute_lab import public

DAY = 86400000
WATCH = ('BTCUSDT', 'ETHUSDT', 'SOLUSDT')
_inbox = Queue(2)
_window = deque(maxlen=100)


def observe(bucket, data, positions, total, scanned, outcomes, errors, limits):
    # Count all scans, including those skipped by the slower reporting thread.
    issues = Counter(v for v in outcomes.values() if str(v).startswith(('15m_', '4h_', 'BTC_DATA')))
    _window.append((total, scanned, limits, issues, Counter(errors.values())))
    target = sum(r[0] for r in _window)
    checked = sum(r[1] for r in _window)
    report = dict(cycles=len(_window), target=target, checked=checked,
                  coverage_pct=round(100*checked/target,3) if target else None,
                  limits=sum(r[2] for r in _window),
                  misses=sum((r[3] for r in _window), Counter()),
                  attempts_failed=sum((r[4] for r in _window), Counter()))
    print('QUALITY194', json.dumps(report))
    try:
        _inbox.put_nowait((bucket, {s:r[-98:] for s,r in data.items() if r},
                           positions, report))
    except Full:
        print('RESEARCH194_BUSY')


def history(symbol, end, capture=None):
    if end % DAY or end > int(time.time()*1000):
        raise ValueError('expected completed UTC day')
    rows = []
    step = replay194.STEP
    cursor = end - 5304*step
    while cursor < end:
        if PACER.pause > time.monotonic() or PACER.interval > .25:
            raise TimeoutError('yield to scanner')
        stop = min(cursor+1000*step, end)
        page = public('kline', dict(category='linear', symbol=symbol, interval='15',
                                   start=cursor, end=stop-1, limit=(stop-cursor)//step))
        if [int(x[0]) for x in reversed(page)] != list(range(cursor,stop,step)):
            raise ValueError('incomplete page')
        rows.extend(x[:6] for x in reversed(page))
        cursor = stop
        if cursor < end:
            time.sleep(1.5)
    result = replay194.run(rows)
    if capture is not None:
        capture[symbol] = rows
    return result


def dashboard(state):
    html = ['''<!doctype html><html lang="uk"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="refresh" content="120"><title>SKALPEL · 19.4</title>
    <style>body{background:#101820;color:#dee9f2;font:16px system-ui;margin:5% auto;
    max-width:1100px;padding:1rem}h2,b{color:#62dfbc}section{background:#192733;
    padding:1rem;border-radius:12px;margin:12px 0;overflow:auto}td,th{text-align:left;
    padding:.45rem}table{width:100%}pre{white-space:pre-wrap;overflow-wrap:anywhere}</style>
    <h1>SKALPEL · 19.4</h1>Дослідження • без ордерів • UTC
    <p>Окремі моделі M15. Витрати 7,5 б.п. на сторону, без funding.
    Рейтинг за тестовими даними. Вибір моделі лише за попереднім вікном.</p>''']
    for name, item in state.items():
        data = item['data']
        html.append('<section><b>'+escape(name)+'</b> · '+escape(item['utc']))
        if 'ranking' in data:
            html.append('<table><tr><th>Правило<th>Угод<th>Середнє R<th>PF<th>Неоднозначні</tr>')
            for row in data['ranking'] + [dict(rule='Walk-forward', **data['selected'])]:
                html.append('<tr>'+''.join('<td>'+escape(str(row[k] if row[k] is not None else '—'))+'</td>'
                                           for k in ('rule','n','mean','pf','amb'))+'</tr>')
            html.append('</table>')
            data = dict(Monte_Carlo=data['mc'], split=data['split'])
        html.append('<pre>'+escape(json.dumps(data,indent=2,ensure_ascii=False))+'</pre></section>')
    return ''.join(html)+'</html>'


def _write(path, content):
    tmp = path.with_suffix(path.suffix+'.tmp')
    tmp.write_text(content, encoding='utf8')
    tmp.replace(path)


def _worker(root, ledger, cfg):
    path = root/'research194.json'
    state = {}
    try:
        cached = json.loads(path.read_text())
        state = {k:v for k,v in cached.items() if k in WATCH and 'ranking' in v['data'] and 'utc' in v}
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        pass
    try:
        cache = json.loads((root/'paths20.json').read_text())
        if not isinstance(cache,dict):
            cache = {}
    except (OSError,ValueError):
        cache = {}
    captured = {}
    horizon = None
    reviewed = 0.
    # Give the first scanner batch priority and separate historical page bursts.
    next_history = time.monotonic()+35
    announced = False
    last = None
    retry = {}

    def record(label, data):
        state[label] = dict(utc=datetime.now(timezone.utc).isoformat(timespec='seconds'), data=data)
        if label != 'QUALITY194':
            print('REPLAY194 '+label if label in WATCH else label, json.dumps(data))

    while True:
        try:
            dirty = False
            try:
                bucket, candles, positions, report = _inbox.get(timeout=5)
                record('QUALITY194',report)
                dirty = True
                risk = review20.portfolio(positions,cfg['risk_cap'])
                record('PORTFOLIO20',risk)
                if bucket != last and bucket == int(time.time()*1000)//900000*900000:
                    last = bucket
                    record('CORR194',context194.correlations(candles,positions))
                    if PACER.interval <= .25 and PACER.pause <= time.monotonic():
                        record('CONTEXT194',context194.snapshot('BTCUSDT'))
                    else:
                        record('CONTEXT194',dict(status='COOLDOWN'))
            except Empty:
                pass
            day = int(time.time()*1000)//DAY*DAY
            if horizon != day:
                horizon = day
                captured.clear()
                retry.clear()
            if time.monotonic()>=reviewed:
                reviewed = time.monotonic()+120
                try:
                    demo = review20.report(root,ledger,cache,
                              PACER.interval<=.25 and PACER.pause<=time.monotonic())
                    state['DEMO20'] = dict(utc=datetime.now(timezone.utc).isoformat(timespec='seconds'),data=demo)
                    record('DRIFT20',demo['drift'])
                    print('CLOSES201',sum(r['closed'] is not None for r in demo['trades']),
                          len(demo['trades']),sum('fee' in r for r in demo['trades']))
                    for market,file in [('CRYPTO','strategy_lab_v1.db'),('FX','fx_paper.db')]:
                        try:
                            record('PAIRED20_'+market,review20.forward(root/file))
                        except Exception as exc:
                            print('PAIRED20_SKIP',market,type(exc).__name__)
                    _write(root/'paths20.json',json.dumps(cache))
                    dirty = True
                except Exception as exc:
                    print('DEMO20_SKIP',type(exc).__name__)
            for symbol in WATCH:
                if (time.monotonic()<next_history or PACER.interval>.25 or PACER.pause>time.monotonic()):
                    break
                if (symbol in captured
                        or retry.get(symbol,0)>time.monotonic()):
                    continue
                next_history = time.monotonic()+35
                try:
                    record(symbol,dict(history(symbol,day,captured),end_ms=day))
                    dirty = True
                except Exception as exc:
                    retry[symbol] = time.monotonic()+(120 if isinstance(exc,TimeoutError) else 900)
                    print('REPLAY194_DEFER',symbol,type(exc).__name__)
                break
            if 'BTCUSDT' in captured:
                for symbol,rows in captured.items():
                    key = 'RACER20_'+symbol
                    if state.get(key,{}).get('data',{}).get('end_ms')==day or retry.get(key,0)>time.monotonic():
                        continue
                    try:
                        result = racer20.run(rows,captured['BTCUSDT'],cfg)
                        record(key,dict(result,end_ms=day))
                        dirty = True
                    except Exception as exc:
                        print('RACER20_SKIP',symbol,type(exc).__name__)
                        retry[key]=time.monotonic()+3600
                    break
            if dirty:
                _write(path,json.dumps(state))
                _write(root/'research194.html',dashboard({k:v for k,v in state.items() if k!='DEMO20'}))
                _write(root/'panel20.html',panel20.render(state))
                if not announced:
                    print('PANEL20_READY')
                    announced = True
        except Exception as exc:
            print('RESEARCH194_RETRY',type(exc).__name__)
            time.sleep(5)


def start(root, ledger, config):
    keys = ('liq_lookback','adx_adaptive_window','adx_adaptive_factor','sl_atr_mult','tp1_rr','tp2_rr')
    cfg = {k:config[k] for k in keys if k in config}
    # Warning threshold only. No configuration or credential objects cross this boundary.
    cfg['risk_cap'] = float(config.get('allocated_capital_usd',30000))*.01
    threading.Thread(target=_worker,args=(Path(root),ledger,cfg),daemon=True,name='research194').start()
