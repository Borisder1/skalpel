"""Bybit Demo read-only audit. No order client, raw response or credential in reports."""
from collections import Counter, defaultdict
from contextlib import closing
import json
from math import fsum, isclose, isfinite
from pathlib import Path
import sqlite3
import threading
import time

HOST = 'https://api-demo.bybit.com'
DAY = 86400000
DAYS = 35
LIMIT = 100
ROUTES = ('v5/execution/list', 'v5/position/closed-pnl')


def number(v, positive=False):
    x = float(v)
    if not isfinite(x) or (positive and x <= 0):
        raise ValueError('number')
    return x


def ledger_rows(file):
    uri = Path(file).resolve().as_uri()+'?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=.25)) as db:
        db.row_factory = sqlite3.Row
        stop = 'stop_loss' if any(r[1]=='stop_loss' for r in db.execute('PRAGMA table_info(trades)')) else 'NULL'
        return [dict(r) for r in db.execute(f"""SELECT {stop} AS stop_loss,symbol,opened_ms,direction,initial_qty,
            entry_price,pnl,order_id,close_ids,factors_snapshot FROM trades
            WHERE confirmed=1 AND status IN ('WIN','LOSS','FLAT')
            AND length(order_id)>0 AND order_id NOT LIKE 'VIRTUAL_%'
            ORDER BY opened_ms DESC,id DESC LIMIT ?""", (LIMIT,))]


def pages(get, start, end):
    """Bounded seven-day windows. Never accept a partially paginated response."""
    while start <= end:
        stop = min(end, start+7*DAY-1)
        for route in ROUTES:
            params = dict(category='linear', startTime=start, endTime=stop, limit=100)
            if route == ROUTES[0]:
                params.update(settleCoin='USDT', execType='Trade')
            cursors = set()
            for _ in range(6):
                body = get(route, params.copy())
                if str(body.get('retCode')) != '0':
                    raise ValueError('api')
                block = body['result']
                if block.get('category') != 'linear' or not isinstance(block['list'], list):
                    raise ValueError('payload')
                for item in block['list']:
                    yield route, item
                cursor = block.get('nextPageCursor')
                if not cursor:
                    break
                if cursor in cursors:
                    raise ValueError('cursor')
                cursors.add(cursor)
                params['cursor'] = cursor
            else:
                raise ValueError('page limit')
        start = stop+1


def ids(row):
    linked = json.loads(row['close_ids'])
    if not isinstance(linked, list) or not linked:
        raise ValueError('no links')
    order_ids = [row['order_id'], *linked]
    if not all(isinstance(s, str) and s for s in order_ids):
        raise ValueError('bad link')
    return order_ids


def close_enough(a, b):
    return isclose(number(a, True), number(b, True), rel_tol=1e-6, abs_tol=1e-12)


def check(row, linked, trades, closes, now):
    opening, *exits = linked
    buy = {'LONG': 'Buy', 'SHORT': 'Sell'}[row['direction']]
    sell = 'Sell' if buy == 'Buy' else 'Buy'
    base, suffix = row['symbol'].split('/')
    if not base or suffix != 'USDT:USDT':
        return 'instrument', {}
    sym = base+'USDT'
    if any(not trades.get(k) for k in linked) or any(k not in closes for k in exits):
        return 'missing', {}
    seen = set()
    fees, exit_qty, pnl, exit_cash = [], [], [], []
    latest_entry, first_exit = 0, now+1
    for oid in linked:
        group = trades[oid]
        side = buy if oid == opening else sell
        for item in group:
            stamp = int(item['execTime'])
            if (not item['execId'] or item['execId'] in seen or
                    item['symbol'] != sym or item['side'] != side or
                    item['execType'] != 'Trade' or not row['opened_ms'] <= stamp <= now):
                return 'execution_mismatch', {}
            seen.add(item['execId'])
            if oid == opening:
                latest_entry = max(latest_entry, stamp)
            else:
                first_exit = min(first_exit, stamp)
            if item.get('feeCurrency') in ('USDT', '', None) and item.get('execFee') not in ('', None):
                fees.append(number(item['execFee']))
        qty = fsum(number(v['execQty'], True) for v in group)
        cash = fsum(number(v['execPrice'], True)*number(v['execQty'], True) for v in group)
        if oid == opening:
            entry, size = cash/qty, qty
            if (not isclose(qty, number(row['initial_qty'], True), rel_tol=1e-8)
                    or not close_enough(entry, row['entry_price'])):
                return 'entry_mismatch', {}
        else:
            leg = closes[oid]
            if (leg['symbol'] != sym or leg['side'] != side or
                    not row['opened_ms'] <= int(leg['updatedTime']) <= now or
                    not isclose(qty, number(leg['closedSize'], True), rel_tol=1e-8) or
                    not close_enough(cash/qty, leg['avgExitPrice']) or
                    not close_enough(entry, leg['avgEntryPrice'])):
                return 'exit_mismatch', {}
            exit_qty.append(qty)
            exit_cash.append(cash)
            pnl.append(number(leg['closedPnl']))
    if first_exit < latest_entry or not isclose(fsum(exit_qty), size, rel_tol=1e-8):
        return 'size_or_time', {}
    if not isclose(fsum(pnl), number(row['pnl']), rel_tol=0, abs_tol=1e-6):
        return 'pnl_mismatch', {}
    sign = 1 if buy == 'Buy' else -1
    result = dict(net=fsum(pnl), fills=len(seen), gross=sign*(fsum(exit_cash)-size*entry))
    if len(fees) == len(seen):
        result['fee'] = fsum(fees)
        result['turnover'] = size*entry+fsum(exit_cash)
    try:
        snap = json.loads(row.get('factors_snapshot') or '{}')
    except (ValueError, TypeError):
        snap = {}
    # Hold filled quantity and exits fixed. These are entry differences, not
    # a counterfactual path or another fee to debit from the exchange net.
    for name, key in [('plan', '_planned_entry'), ('quote', '_entry_quote')]:
        try:
            ref = number(snap[key], True)
            result[name] = number(sign*(entry/ref-1)*10000)
            result[name+'_cost'] = number(sign*(entry-ref)*size)
        except (ValueError, TypeError, KeyError, OverflowError):
            pass
    return 'matched', result


def summarize(rows, records, now, samples=None):
    selected, counts = [], Counter()
    for r in rows:
        try:
            linked = ids(r)
            counts.update(linked)
        except (TypeError, ValueError, KeyError):
            linked = []
        selected.append((r, linked))
    trades, closes, conflicts = defaultdict(list), {}, set()
    exec_ids = {}
    for route, v in records:
        oid = v['orderId']
        if oid not in counts:
            continue
        if route == ROUTES[0]:
            eid = v['execId']
            if eid in exec_ids:
                conflicts.update([oid, exec_ids[eid]])
            exec_ids[eid] = oid
            trades[oid].append(v)
        elif route == ROUTES[1]:
            if oid in closes:
                conflicts.add(oid)
            closes[oid] = v
        else:
            raise ValueError('route')
    reasons, verified = Counter(), []
    for r, linked in selected:
        try:
            if not linked:
                reasons['unlinked'] += 1
            elif any(counts[x] != 1 or x in conflicts for x in linked):
                reasons['duplicate'] += 1
            elif not now-DAYS*DAY <= r['opened_ms'] <= now:
                reasons['outside_window'] += 1
            else:
                code, result = check(r, linked, trades, closes, now)
                if code == 'matched':
                    verified.append(result)
                    if samples is not None:
                        samples.append(dict(symbol=r['symbol'].split('/')[0]+'USDT',
                            entry=float(r['entry_price']), side=1 if r['direction']=='LONG' else -1,
                            stop=r.get('stop_loss'), net=result['net'], gross=result['gross'],
                            start=max(int(x['execTime']) for x in trades[linked[0]]),
                            end=max(int(x['execTime']) for k in linked[1:] for x in trades[k])))
                else:
                    reasons[code] += 1
        except (KeyError, ValueError, TypeError, ArithmeticError):
            reasons['invalid'] += 1
    n = len(verified)
    def total(k):
        values = [a[k] for a in verified if k in a]
        return round(fsum(values), 8) if values else None
    status = ('EMPTY' if not rows else 'MATCHED' if n == len(rows) else 'PARTIAL' if n else 'UNVERIFIED')
    report = dict(asof=now, status=status, ledger=len(rows), matched=n, reasons=dict(reasons),
                  fills=sum(x['fills'] for x in verified), net=total('net'), gross=total('gross'),
                  fees=total('fee'), fee_n=sum('fee' in x for x in verified))
    if report['fee_n'] and total('turnover'):
        report['fee_bps35'] = round(10000*report['fees']/total('turnover'),6)
    adverse = [max(0.,x['quote']) for x in verified if 'quote' in x]
    if adverse:
        report['adverse_bps35'] = round(fsum(adverse)/len(adverse),6)
    for k in ('plan', 'quote'):
        bps = [a[k] for a in verified if k in a]
        report[k] = dict(n=len(bps), mean_bps=round(fsum(bps)/len(bps), 5) if bps else None,
                         adverse=sum(v>0 for v in bps), usdt=total(k+'_cost'))
    return report


def reader(key, secret):
    import ccxt
    import requests
    api = ccxt.bybit(dict(apiKey=key, secret=secret))
    api.enableDemoTrading(True)

    def get(route, params):
        if route not in ROUTES or api.implode_hostname(api.urls['api']['private']).rstrip('/') != HOST:
            raise ValueError('scope')
        req = api.sign(route, 'private', 'GET', params)
        if req['method'] != 'GET' or req['url'].split('?', 1)[0] != HOST+'/'+route:
            raise ValueError('target')
        # A separate, non-redirecting request. Never send order instructions.
        res = requests.get(req['url'], headers=req['headers'], timeout=(3, 7), allow_redirects=False)
        import pressure38
        pressure38.public('audit/'+route,res)
        if res.status_code != 200:
            raise ValueError('http')
        data = res.json()
        time.sleep(1.25)
        return data
    return get


def run(root, ledger, key, secret):
    time.sleep(12)
    last, due, retry = None, 0., 0.
    while True:
        try:
            rows = ledger_rows(ledger)
            now = int(time.time()*1000)
            signature = tuple((r['order_id'], r['close_ids'], r['pnl']) for r in rows)
            if time.monotonic() >= retry and (last != signature or time.monotonic() >= due):
                first = min((int(r['opened_ms']) for r in rows if r['opened_ms']), default=now+1)
                records = pages(reader(key, secret), max(first-1000, now-DAYS*DAY), now) if rows else ()
                samples = []
                report = summarize(rows, records, now, samples)
                publish(root, report)
                try:
                    import study39
                    study39.write(root, 'matched39', dict(asof=now, ledger=len(rows), rows=samples))
                except Exception as exc:
                    print('MATCH39_WAIT', type(exc).__name__, flush=True)
                last = signature
                due = time.monotonic() + (21600 if report['status'] in ('EMPTY','MATCHED') else 3600)
                retry = time.monotonic()+300
        except Exception as exc:
            # No exception message: an HTTP library may include signed request data.
            retry = due = time.monotonic()+1800
            try:
                publish(root, dict(status='UNAVAILABLE', reason=type(exc).__name__, asof=int(time.time()*1000)))
            except OSError:
                pass
            time.sleep(1800)
            continue
        time.sleep(120)


def publish(root, report):
    raw = json.dumps(report, allow_nan=False, separators=(',', ':'))
    dest = root/'demo32.json'
    tmp = dest.with_suffix('.tmp')
    tmp.write_text(raw, encoding='utf8')
    tmp.replace(dest)
    print('DEMO32', raw, flush=True)


def start(root, ledger, ex, config):
    if (config.get('use_demo') is not True or config.get('dry_run') is not False
            or config.get('base_url','').rstrip('/') != HOST
            or ex.implode_hostname(ex.urls['api']['private']).rstrip('/') != HOST
            or not ex.apiKey or not ex.secret):
        print('DEMO32_DISABLED', flush=True)
        return
    threading.Thread(target=run, args=(Path(root), ledger, ex.apiKey, ex.secret),
                     daemon=True, name='audit-demo32').start()
