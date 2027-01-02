"""Bybit Demo external-position observer. Only allowed mutation is tightening an existing SL."""
from decimal import Decimal
import json
from pathlib import Path
import queue
import threading
import time

HOST = 'https://api-demo.bybit.com'
NOTICES = queue.Queue(maxsize=24)


def enabled(ex,cfg):
    return (cfg.get('use_demo') is True and cfg.get('dry_run') is False
            and cfg.get('base_url',HOST).rstrip('/') == HOST
            and ex.implode_hostname(ex.urls['api']['private']).rstrip('/') == HOST)


def number(value):
    v = Decimal(str(value or 0))
    if not v.is_finite() or v<0:
        raise ValueError('number')
    return v


def extract(info):
    side = {'Buy':1,'Sell':-1}[info['side']]
    idx = int(info['positionIdx'])
    if idx not in (0,1 if side==1 else 2):
        raise ValueError('side')
    entry,size,mark,sl,tp = [number(info.get(k)) for k in
                             ('avgPrice','size','markPrice','stopLoss','takeProfit')]
    if min(entry,size,mark)<=0:
        raise ValueError('geometry')
    return dict(symbol=info['symbol'],side=side,idx=idx,entry=str(entry),size=str(size),
                mark=str(mark),sl=str(sl),tp=str(tp),seq=str(info.get('seq') or ''),
                normal=info.get('positionStatus')=='Normal' and info.get('tpslMode')=='Full'
                and not number(info.get('trailingStop')))


def key(p):
    return f"{p['symbol']}:{p['idx']}:{p['side']}"


def fingerprint(p):
    return [p[k] for k in ('entry','size','seq')]


def assess(p,old,now):
    same = old and old['id']==fingerprint(p)
    record = dict(old) if same else dict(id=fingerprint(p),first=now,last=0,attempted=False)
    sign = p['side']
    entry,sl,mark = (number(p[k]) for k in ('entry','sl','mark'))
    status = 'WATCH'
    if not sl:
        status = 'NO_SL'
    elif sign*(mark-sl)<=0:
        status = 'CHECK_SL'
    elif record['attempted'] and not record.get('verified'):
        if (sl==number(record['target']) and number(p['tp'])==number(record['expected_tp'])):
            record['verified'] = True
            status = 'MOVED'
        else:
            status = 'VERIFY'
    elif sign*(sl-entry)>=0:
        status = 'PROTECTED'
    elif record['attempted']:
        status = 'VERIFY'
    elif not p['normal'] or not p['seq'].isdigit():
        status = 'OBSERVE'
    elif 'initial' not in record:
        record['initial'] = str(sl)
    elif number(record['initial'])!=sl:
        status = 'EDITED'
    elif sign*(mark-entry)>=abs(entry-sl):
        status = 'READY'
    record.update(position=p,status=status)
    return record


def fresh(ex,p):
    response = ex.private_get_v5_position_list(dict(category='linear',symbol=p['symbol']))
    result = response['result']
    if str(response['retCode'])!='0' or result.get('nextPageCursor'):
        raise ValueError('snapshot')
    found = [extract(i) for i in result['list'] if number(i['size']) and int(i['positionIdx'])==p['idx']]
    if len(found)!=1 or key(found[0])!=key(p) or fingerprint(found[0])!=fingerprint(p):
        raise ValueError('changed')
    return found[0]


def tighten(ex,cfg,symbol,row,save):
    p = row['position']
    if row['status']!='READY' or row['attempted'] or not enabled(ex,cfg):
        return
    market = ex.market(symbol)
    if not market.get('linear') or market.get('settle')!='USDT' or market['id']!=p['symbol']:
        return
    current = fresh(ex,p)
    if (current['tp']!=p['tp'] or current['sl']!=p['sl']
            or assess(current,row,0)['status']!='READY'):
        return
    tick = number(market['info']['priceFilter']['tickSize'])
    rounding = 'ROUND_CEILING' if p['side']==1 else 'ROUND_FLOOR'
    at_entry = (number(p['entry'])/tick).to_integral_value(rounding=rounding)*tick
    target = ex.price_to_precision(symbol,str(at_entry))
    level,entry = number(target),number(p['entry'])
    if (not level or level!=at_entry or p['side']*(level-number(p['sl']))<=0
            or p['side']*(number(current['mark'])-level)<=0
            or abs(level-entry)>=abs(entry-number(p['sl']))):
        return
    row.update(status='VERIFY',attempted=True,verified=False,
               expected_tp=current['tp'],target=str(target))
    save()  # ambiguous responses, restarts and timeouts must not repeat this request
    print('MANUAL37_SL_REQUEST',flush=True)
    res = ex.private_post_v5_position_trading_stop(dict(category='linear',symbol=p['symbol'],
        tpslMode='Full',positionIdx=p['idx'],stopLoss=str(target)))
    if str(res.get('retCode'))!='0':
        return
    after = fresh(ex,p)
    if number(after['sl'])==level and after['tp']==p['tp']:
        row.update(status='MOVED',position=after,verified=True)


LABELS = {'NO_SL':'⚠️ SL у позиції не видно. Перевір захист.',
          'CHECK_SL':'⚠️ Ціна біля SL або за ним. Перевір позицію.',
          'PROTECTED':'SL вже на вході або краще.',
          'VERIFY':'⚠️ Перевір SL і TP на біржі. Повторного запиту не буде.',
          'OBSERVE':'Лише нагляд. Не підтверджено режим повного SL.',
          'EDITED':'SL змінено вручну. Автоперенесення призупинено.',
          'READY':'+1R. Очікую повторної перевірки.',
          'WATCH':'Нагляд. Перенесення SL після +1R.',
          'MOVED':'SL перенесено до входу. TP перевірено. Зв’язок TP/SL може зникнути.'}


def describe(row,now):
    p = row['position']
    side = 'LONG' if p['side']==1 else 'SHORT'
    return (f"{p['symbol']} {side} · нагляд {(now-row['first'])//60} хв\n"
            f"Вхід {p['entry']} · Mark {p['mark']}\nSL {p['sl']} · TP {p['tp']}\n"
            + LABELS[row['status']])


def show(data,now):
    if not data or now-data['time']>60:
        return 'V37 · Немає свіжої звірки ручних позицій.'
    rows = data['rows']
    return 'V37 · Bybit Demo · окремий нагляд\n'+(
        '\n'.join(describe(r,now) for r in rows.values()) if rows else 'Зовнішніх позицій немає.')


def watch(root,ex,cfg,positions,occupied,pending,now=None):
    if not enabled(ex,cfg):
        return
    now = int(time.time()) if now is None else now
    file = Path(root)/'manual37.json'
    old = json.loads(file.read_text())['rows'] if file.exists() else {}
    rows,links = {},{}
    for pos in positions:
        sym = pos['symbol']
        if sym in occupied or sym in pending or not sym.endswith(':USDT'):
            continue
        p = extract(pos['info'])
        k = key(p)
        if k in rows:
            raise ValueError('duplicate')
        rows[k] = assess(p,old.get(k),now)
        links[k] = sym
    def save():
        tmp = file.with_suffix('.tmp')
        tmp.write_text(json.dumps(dict(time=now,rows=rows),allow_nan=False))
        tmp.replace(file)
    save()
    used = False
    for k,row in rows.items():
        if not used and row['status']=='READY' and not pending:
            used = True
            try:
                tighten(ex,cfg,links[k],row,save)
            except Exception as exc:
                print('MANUAL37_CHECK',type(exc).__name__,flush=True)
        status = row['status']
        cooldown = 900 if status in ('NO_SL','VERIFY','CHECK_SL') else 3600
        if status=='PROTECTED' and row.get('notified')=='MOVED':
            row['notified']='PROTECTED'
        if row.get('notified')!=status or now-row['last']>=cooldown:
            if not NOTICES.full():
                NOTICES.put_nowait('SKALPEL V37 · ручна Demo\n'+describe(row,now))
                row.update(last=now,notified=status)
    for k in old.keys()-rows.keys():
        if not NOTICES.full():
            NOTICES.put_nowait('V37 · Поза окремим наглядом — '+old[k]['position']['symbol']+
                               '. Перевір стан на біржі.')
    save()
    if rows or old:
        print('MANUAL37',json.dumps(dict(watched=len(rows),states=[r['status'] for r in rows.values()])),flush=True)


def start(token,owner):
    owner = str(owner or '').strip()
    if not token or not owner.isdigit():
        return
    def deliver():
        import telegram25
        while True:
            msg = NOTICES.get()
            try:
                telegram25.post(token,'sendMessage',dict(chat_id=owner,text=msg,protect_content=True))
                print('MANUAL37_SENT',flush=True)
            except Exception as exc:
                print('MANUAL37_SEND_FAILED',type(exc).__name__,flush=True)
    threading.Thread(target=deliver,name='manual37-notices',daemon=True).start()
