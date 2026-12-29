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
import history21
import study22
import discovery23
import universe23
import entry21
import racer20
import audit27
import review20
import replay194
from market_transport import PACER
import public31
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
        if name in WATCH and 'ranking' in data:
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


def _cutoff22(file):
    if not file.exists():
        _write(file,str(int(time.time()*1000)))
    value = int(file.read_text())
    if not 0 < value <= int(time.time()*1000):
        raise ValueError('invalid cutoff')
    return value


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
    universe = universe23.Universe(root)
    universe.next = int(time.time()*1000)+35000
    done = set()
    btc = None
    horizon = None
    reviewed = 0.
    next_study = 0.
    cutoff_file = root/'short22.start'
    cutoff = None
    # Give the first scanner batch priority and separate historical page bursts.
    next_history = time.monotonic()+35
    context_due = None
    next29=0
    closed29={}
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
                try:
                    from lab24 import screen
                    _write(root/'screen24.json',json.dumps(screen(candles,int(time.time()*1000)),allow_nan=False))
                except Exception as exc:
                    print('SCREEN24_SKIP',type(exc).__name__)
                # Preserve closed rows across the rotating scan. Never promote a forming bar later.
                for code in history21.UNIVERSE:
                    sym=code[:-4]+'/USDT:USDT'
                    closed=[r for r in candles.get(sym,[]) if r and r[0]<bucket]
                    if closed and closed[-1][0]==bucket-900000:
                        closed29[sym]=closed
                        try:
                            import forecast32
                            forecast32.offer(code, bucket, closed)
                        except Exception as exc:
                            print('CRYPTO32_SKIP', type(exc).__name__)
                if time.monotonic()>=next29 and bucket==int(time.time()*1000)//900000*900000:
                    try:
                        import forward29
                        catalog=list(universe.symbols) or state.get('CATALOG23',{}).get('data',{}).get('symbols',[])
                        r29=forward29.update(root,closed29,bucket,catalog)
                        state['FORWARD29']=dict(utc=datetime.now(timezone.utc).isoformat(timespec='seconds'),data=r29)
                        for market,g in r29['groups'].items():
                            print('LIVE29',market,json.dumps(g,separators=(',',':')),flush=True)
                        next29=time.monotonic()+(140 if not universe.symbols or any(
                            g['lag'] for g in r29['groups'].values()) else 300)
                    except Exception as exc:
                        print('FORWARD29_SKIP',type(exc).__name__,flush=True)
                        next29=time.monotonic()+90
                record('PACER22',PACER.snapshot())
                record('PACE31',public31.snapshot())
                try:
                    import range31
                    current_ms = int(time.time()*1000)
                    if current_ms//900000*900000 == bucket:
                        record('BOX31',range31.tick(root,candles,bucket,current_ms))
                except Exception as exc:
                    print('BOX31_SKIP',type(exc).__name__,flush=True)
                dirty = True
                risk = review20.portfolio(positions,cfg['risk_cap'])
                record('PORTFOLIO20',risk)
                if bucket != last and bucket == int(time.time()*1000)//900000*900000:
                    last = bucket
                    record('CORR194',context194.correlations(candles,positions))
                    context_due = bucket
                    record('CONTEXT194',dict(status='COOLDOWN'))
            except Empty:
                pass
            # Keep the optional context job for this interval until the rush passes.
            stamp = int(time.time()*1000)
            if (context_due == stamp//900000*900000 and not public31.defer(stamp)
                    and PACER.interval <= .25 and PACER.pause <= time.monotonic()):
                context_due = None
                record('CONTEXT194',context194.snapshot('BTCUSDT'))
                dirty = True
            day = int(time.time()*1000)//DAY*DAY
            if horizon != day:
                horizon = day
                done.clear()
                btc = None
                for stale in list(state):
                    if stale.startswith(('ENTRY21_','RACER20_','ABL22_')) or stale in WATCH:
                        state.pop(stale)
                retry.clear()
                for sym in history21.UNIVERSE:
                    state.pop('LAB23_'+sym,None)
            if time.monotonic()>=reviewed:
                reviewed = time.monotonic()+120
                try:
                    demo = review20.report(root,ledger,cache,
                              PACER.interval<=.25 and PACER.pause<=time.monotonic() and not public31.defer(int(time.time()*1000)))
                    state['DEMO20'] = dict(utc=datetime.now(timezone.utc).isoformat(timespec='seconds'),data=demo)
                    record('DRIFT20',demo['drift'])
                    try:
                        record('PNL27',audit27.demo(demo['trades']))
                        import lab28
                        record('DRIFT28',lab28.drift(demo['trades']))
                        record('EXITS27',audit27.exits(demo['trades']))
                        record('GATES27',audit27.trials(root/'strategy_lab_v1.db'))
                    except Exception as exc:
                        print('AUDIT27_SKIP',type(exc).__name__)
                    try:
                        import audit31
                        record('RISK31',audit31.risk(demo['trades']))
                        record('DEMO31',audit31.breakdown(demo['trades']))
                    except Exception as exc:
                        print('AUDIT31_SKIP',type(exc).__name__,flush=True)
                    try:
                        import study29
                        record('RISK29',study29.risk(demo['trades']))
                        print('COLLECT29',study29.collect(root,state,int(time.time()*1000)),flush=True)
                    except Exception as exc:
                        print('RISK29_SKIP',type(exc).__name__)
                    try:
                        import stops30
                        record('GUARD30',stops30.monitor(demo['trades']))
                    except Exception as exc:
                        print('GUARD30_SKIP',type(exc).__name__)
                    print('CLOSES201',sum(r['closed'] is not None for r in demo['trades']),
                          len(demo['trades']),sum('fee' in r for r in demo['trades']))
                    for market,file in [('CRYPTO','strategy_lab_v1.db'),('FX','fx_paper.db')]:
                        try:
                            record('PAIRED20_'+market,review20.forward(root/file))
                            record('FORWARD21_'+market,entry21.forward(root/file,market=='FX'))
                        except Exception as exc:
                            print('PAIRED20_SKIP',market,type(exc).__name__)
                    _write(root/'paths20.json',json.dumps(cache))
                    dirty = True
                except Exception as exc:
                    print('DEMO20_SKIP',type(exc).__name__)
            if time.monotonic() >= next_study:
                next_study = time.monotonic()+300
                try:
                    if cutoff is None:
                        cutoff = _cutoff22(cutoff_file)
                    record('SHORT22',study22.recovery(root/'strategy_lab_v1.db',cutoff))
                    dirty = True
                except Exception as exc:
                    print('SHORT22_SKIP',type(exc).__name__)
                try:
                    record('FX22',study22.forex(root/'fx_paper.db',int(time.time()*1000)))
                    dirty = True
                except Exception as exc:
                    print('FX22_SKIP',type(exc).__name__)
                try:
                    import evidence30
                    record('FX30',evidence30.compare_fx(root,int(time.time()*1000)))
                    dirty=True
                except Exception as exc:
                    print('FX30_SKIP',type(exc).__name__)
            if PACER.interval <= .4 and PACER.pause <= time.monotonic() and not public31.defer(int(time.time()*1000)):
                now_ms = int(time.time()*1000)
                if now_ms >= universe.next:
                    try:
                        universe.tick(now_ms, public, record)
                        dirty = True
                    except Exception as exc:
                        print('UNIVERSE23_SKIP',type(exc).__name__)
            for symbol in history21.UNIVERSE:
                now=time.monotonic()
                if now<next_history or PACER.interval>.4 or PACER.pause>now or public31.defer(int(time.time()*1000)):
                    break
                if symbol in done or retry.get(symbol,0)>now:
                    continue
                # A page may fail. Keep all earlier validated pages for the next attempt.
                next_history=now+5
                try:
                    rows=history21.advance(root/'archive21.db',symbol,day,public)
                    if rows is None:
                        break
                    if symbol=='BTCUSDT':
                        btc=rows
                    if btc is None:
                        retry[symbol]=now+60
                        break
                    if symbol in WATCH:
                        record(symbol,dict(replay194.run(rows[-5304:]),end_ms=day))
                    paired={}
                    result=racer20.run(rows,btc,cfg,paired=paired)
                    record('RACER20_'+symbol,dict(result,end_ms=day))
                    paired.update(bars=len(rows),end_ms=day)
                    # Keep full period tables in the private file and bound log size.
                    for side,study in paired.pop('study22').items():
                        record('ABL22_'+symbol+'_'+side,study)
                    key='ENTRY21_'+symbol
                    state[key]=dict(utc=datetime.now(timezone.utc).isoformat(timespec='seconds'),data=paired)
                    print(key,json.dumps(dict(counts=paired['counts'],groups=paired['groups'])))
                    try:
                        record('LAB23_'+symbol,discovery23.replay(rows))
                    except Exception as exc:
                        print('DISCOVERY23_SKIP',symbol,type(exc).__name__)
                    try:
                        import range31
                        record('BOXH31_'+symbol,range31.archive(rows))
                    except Exception as exc:
                        print('BOXH31_SKIP',symbol,type(exc).__name__,flush=True)
                    done.add(symbol)
                    dirty=True
                except Exception as exc:
                    retry[symbol]=time.monotonic()+120
                    code = exc.args[1] if (isinstance(exc,RuntimeError) and len(exc.args)==2
                                           and isinstance(exc.args[1],int)) else None
                    print('ARCHIVE21_DEFER',symbol,type(exc).__name__,code)
                break
            if dirty:
                _write(path,json.dumps(state))
                if not announced:
                    print('SNAPSHOT25_READY')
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
    try:
        import tape29
        tape29.start(Path(root))
    except Exception as exc:
        print('TAPE29_SKIP',type(exc).__name__)
