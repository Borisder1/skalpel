"""Private read-only Telegram terminal. No exchange credentials or trading client."""
import io
import json
from pathlib import Path
import queue
import re
import threading
import time
from datetime import datetime, timezone

import requests

BUTTONS = ((('📡 Радар','radar'),('💱 Forex','fx')),
           (('📓 Demo','journal'),('🔬 Тести','lab')),
           (('📈 BTC 1h','chart BTCUSDT 1h'),('📊 ETH 1h','chart ETHUSDT 1h')),
           (('🧪 Повтор','replay'),('📉 Збитки','losses'),('🩺 Ризик','health28')),
           (('📊 Входи','pairs'),('💡 Ідеї','ideas'),('⏳ Вперед','forward')),
           (('🔬 V39','v39'),('📉 Розбір R','loss39')),
           (('📚 Стакан BTC','flow39'),('📰 Реакція BTC','events39')),
           (('🧭 V38','v38'),('⚖️ Ручні й модель','compare38')),
           (('🌐 Ринки','cross38'),('📰 Новини','news38'),('📡 API','api38')),
           (('🛡 Ручні Demo','manual'),('⏱ BTC 5 хв','v37')),
           (('🔬 V36','v36'),('🎯 2–5R','grid36'),('🕔 Sweep M5','m536')),
           (('🕒 V35','v35'),('🔬 M5 та 5R','m535'),('📉 Розбір Demo','loss35')),
           (('🎯 Цілі R','v34'),('🔎 BTC_RS','rs34'),('💱 FX 8 год','fx34')),
           (('🧪 V33','v33'),('⚖️ З Fib і без','ab33'),('🟣 XRP','xrp33')),
           (('💱 Рух FX','fx33'),('🕯 Свічки','api33')),
           (('🔬 V32','v32'),('🔍 Звірка','audit32'),('🧭 Прогноз','forecast')),
           (('📐 Точність','edge32'),('📚 Історія','history32')),
           (('🔬 V31','v31'),('↔️ Боковик','range31'),('📊 Сторони','sides31')),
           (('⚖️ Ризик','risk31'),('🛰 API','api31')),
           (('🛡 V30','v30'),('📏 Стопи','stops'),('⚖️ FX пари','fxcompare')),
           (('🧭 Режими','regimes'),('📊 Потік M5','flowtest')),
           (('🎯 M5','m5'),('🌊 Потік','flow'),('💱 Ціна FX','fxcost'),('📉 Ризик','risk29')),
           (('🔎 Причини','reasons'),('📐 Періоди','walk')),
           (('💰 PnL','pnl'),('🔍 Фільтри','gates')),
           (('📐 Моделі','ml'),('💹 Спреди','quotes'),('🤖 API','usage')),
           (('🩺 Стан','panel'),('📅 Календар','calendar')))
COMMANDS = {cmd.split()[0] for row in BUTTONS for _,cmd in row} | {'export35','v24','v25','v26','v27','v28','v29','status','ml'}
JOBS = queue.Queue(maxsize=4)
OWNER = ''


def authorized(update,owner):
    cb = update.get('callback_query') or {}
    msg = cb.get('message') or update.get('message') or {}
    chat = msg.get('chat',{})
    sender = (cb or msg).get('from',{})
    return bool(owner and chat.get('type')=='private' and str(chat.get('id'))==owner
                and str(sender.get('id'))==owner and not sender.get('is_bot'))


def route(update):
    cb = update.get('callback_query') or {}
    msg = cb.get('message') or update.get('message') or {}
    if cb:
        data = cb.get('data','')
        if not data.startswith('v25:'):
            return False
        cmd = data[4:]
    else:
        words = msg.get('text','').strip().split()
        if not words or not words[0].startswith('/'):
            return False
        cmd = words[0][1:].split('@')[0].lower()
        if cmd not in COMMANDS:
            return False
        cmd = ' '.join([cmd]+words[1:])[:100]
    if (authorized(update,OWNER)
            and (cb or 0 <= time.time()-msg.get('date',0) < 180)):
        try:
            JOBS.put_nowait((cmd,cb.get('id')))
        except queue.Full:
            pass
    return True


def stamp(ms):
    if not ms:
        return '—'
    label = datetime.fromtimestamp(ms/1000,timezone.utc).strftime('%d.%m %H:%M UTC')
    return label + (' · застаріло' if time.time()-ms/1000 > 1200 else '')


def read(root,name):
    try:
        return json.loads((root/name).read_text())
    except (OSError,ValueError):
        return {}


def ram():
    for a,b in [('memory.current','memory.max'),('memory/memory.usage_in_bytes','memory/memory.limit_in_bytes')]:
        try:
            used,limit = [int((Path('/sys/fs/cgroup')/p).read_text())/2**20 for p in (a,b)]
            if 0 < limit < 1e6:
                return f'{used:.0f}/{limit:.0f} МіБ'
        except (OSError,ValueError):
            continue
    return 'див. Render Metrics'


def sides(row):
    return ', '.join(('LONG' if v==1 else 'SHORT')+' '+k
                     for k,v in row.get('signals',{}).items() if v in (-1,1)) or 'без сигналу'


def report(root,cmd):
    if cmd.split() and cmd.split()[0] in ('v39','loss39','flow39','events39'):
        import view39
        return view39.show(root,cmd)
    if cmd in ('v38','api38','compare38','news38','cross38'):
        import view38
        return view38.show(cmd,read(root,'context38.json'))
    if cmd=='manual':
        import manual37
        return manual37.show(read(root,'manual37.json'),int(time.time()))
    if cmd=='v37':
        import adaptive37
        return adaptive37.show(read(root,'adaptive37.json'),stamp)
    if cmd in ('v36','grid36','m536'):
        from lab36 import show
        return show(cmd,read(root,'sweep36.json'),read(root,'replay28.json'))
    if cmd.split() and cmd.split()[0] in ('v35','m535','loss35'):
        from view35 import show
        return show(cmd,read(root,'capture35.json'),read(root,'replay28.json'),stamp)
    if cmd in ('v34','rs34','fx34'):
        from view34 import show
        return show(cmd,read(root,'edge34.json'),stamp)
    if cmd in ('v33','ab33','xrp33','fx33','api33'):
        from view33 import show
        return show(cmd,read(root,'forecast32.json'))
    if cmd in ('v32','forecast','history32','edge32','audit32'):
        import view32
        return view32.report(cmd,read(root,'forecast32.json'),read(root,'demo32.json'))
    if cmd in ('v31','range31','sides31','risk31','api31'):
        from view31 import show
        return show(cmd,read(root,'research194.json'),read(root,'replay28.json'))
    if cmd in ('v30','stops','fxcompare','regimes','flowtest'):
        from view30 import show
        return show(cmd,read(root,'research194.json'),read(root,'replay28.json'))
    if cmd=='forward':
        new=read(root,'research194.json').get('FORWARD29',{}).get('data')
        if new and new.get('groups'):
            from forward29 import render
            return render(new)
    if cmd in ('v29','m5','flow','fxcost','risk29'):
        from view29 import render
        return render(cmd,read(root,'research194.json'),read(root,'replay28.json'),read(root,'tape29.json'))
    if cmd.split()[0] in ('replay','losses','health28','reasons','walk','v28','pairs','ideas','forward'):
        import lab28
        return lab28.report(cmd,read(root,'research194.json'),read(root,'replay28.json'),read(root,'research24.json'))
    if cmd in ('pnl','gates','usage'):
        import audit27
        return audit27.render(read(root,'research194.json'),cmd)
    if cmd=='quotes':
        import fx27
        return fx27.report()
    if cmd=='calendar':
        import calendar26
        return calendar26.report()
    if cmd=='radar':
        snap = read(root,'screen24.json')
        items = snap.get('items',{})
        hits = [s+' · '+sides(r) for s,r in items.items() if r.get('signals')]
        return (f"📡 M15 · симуляція · {stamp(snap.get('end'))}\n"
                + (f"Пари із сигналом {len(hits)}/{len(items)}\n"+'\n'.join(hits[:40])
                   if items else 'Немає даних сканування'))
    if cmd=='ml':
        lab = read(root,'research24.json')
        lines = ['Локальна модель · контрольна вибірка · '+stamp(lab.get('utc')),
                 'Δ Brier > 0 означає меншу похибку за частоту успіхів на навчанні.',
                 'n — сигнали, можуть перетинатися. Це не прибуток.']
        for sym,r in lab.get('research',{}).items():
            score = r.get('local_ml') or {}
            gain = score.get('gain')
            value = f'{gain:+.5f}' if gain is not None else 'замало даних'
            lines.append(f"{sym} · n={score.get('n','—')} · {value}")
            compare = score.get('models27',{})
            if compare.get('n'):
                lines.append(f"Без перекриття n={compare['n']} · Δ логіт {compare['logit']} · Δ групи {compare['bins']} · {compare['status']}")
        if not lab.get('research'):
            lines.append('Очікуємо розрахунок')
        return '\n'.join(lines)
    if cmd=='lab':
        lab = read(root,'research24.json')
        rows = lab.get('research',{})
        lines = ['🔬 Симуляція · /ml · '+stamp(lab.get('utc')),
                 f"Розраховано {len(rows)}/{len(lab.get('status',{}))} · пройшли відбір / перевірено"]
        for s,r in rows.items():
            t = r.get('test') or {}
            lines.append(f"{s} {r['passed']}/{r['grid']} · {r['status']} · контроль n={t.get('n','—')} · середнє R {t.get('mean','—')}")
        return '\n'.join(lines)
    state = read(root,'research194.json')

    def data(k):
        return state.get(k,{}).get('data',{})

    def updated(k):
        return state.get(k,{}).get('utc','очікуємо дані')

    if cmd=='journal':
        trades = data('DEMO20').get('trades')
        if trades is None:
            return 'Журнал Demo ще не завантажено'
        pnl = sum(t['pnl'] for t in trades)
        lines = ['📓 Bybit Demo · '+updated('DEMO20'),
                 f'Закриті за часом входу (до 100) · {len(trades)} · {pnl:+.2f} USDT',
                 f"Прибуткових {sum(t['pnl']>0 for t in trades)}"]
        for t in trades[:10]:
            lines.append(f"{t['symbol']} {t['direction']} {t['pnl']:+.2f}")
        return '\n'.join(lines)
    if cmd=='fx':
        cat = data('CATALOG23')
        lines = ['💱 Bybit FX · дослідження M15 · '+cat.get('status','очікуємо каталог')]
        for s in cat.get('symbols',[]):
            r = data('FX23_'+s)
            lines.append(s+' · '+stamp(r.get('asof')))
            lines.append((f"{r['session']} · спред {r.get('spread_bps') if r.get('spread_bps') is not None else '—'} б.п. · {sides(r)}"
                          if 'session' in r else 'дані недоступні'))
        return '\n'.join(lines)
    q,p = data('QUALITY194'),data('PORTFOLIO20')
    return '\n'.join(['SKALPEL V39.0  /  Bybit Demo','RAM воркера · '+ram(),
        'V36 /v36 · /grid36 · /m536',
        'V35 /v35 · /m535 · /loss35',
        'V34 /v34 · /rs34 · /fx34',
        'V33 /v33 · /ab33 · /xrp33 · /fx33 · /api33',
        'V32 /v32 · /forecast · /audit32 · /edge32 · /history32',
        'V31 /v31 · /range31 · /sides31 · /risk31 · /api31',
        'V30 /v30 · /stops · /regimes · /fxcompare · /flowtest',
        'V29 /m5 · /flow · /fxcost · /risk29',
        'V28.1 /pairs · /ideas · /forward',
        'V28 /replay · /losses · /reasons · /walk · /health28',
        'Demo /pnl · симуляції /gates · моделі /ml',
        'Календар /calendar · FX /quotes · AI /usage',
        'Сканер · '+updated('QUALITY194'),
        f"Охоплення {q.get('checked','—')}/{q.get('target','—')} · {q.get('coverage_pct','—')}% за {q.get('cycles','—')} циклів",
        f"Ліміти API {q.get('limits','—')} · пропуски "+str(q.get('misses',{})),
        f"Позицій {p.get('n','—')} · відомий ризик {p.get('known_usdt','—')} USDT · невідомий у {p.get('unknown','—')}",
        'Графік · /chart BTCUSDT 1h','5m · 15m · 1h · 4h · 1d',
        'Панель лише для перегляду · /panel'])


def png(rows,symbol,tf,f):
    from PIL import Image,ImageDraw,ImageFont
    img = Image.new('RGB',(900,510),'#0c1523')
    d = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=16)
    d.text((24,16),f"SKALPEL    /    {symbol}   {tf}     {rows[-1][4]:.8g}    {f['regime'].upper()}    ATR {f['atr']:.5g}",font=font)
    low,high = min(r[3] for r in rows),max(r[2] for r in rows)
    def y(v):
        return round(373-306*(v-low)/(high-low or 1))
    for k in range(6):
        v = low+(high-low)*k/5
        d.line((22,y(v),778,y(v)),'#233348')
        d.text((785,y(v)-9),f'{v:.7g}',font=font,fill='#a8bfd3')
    for v in (f['low'],f['high']):
        d.line((22,y(v),778,y(v)),'#bd9449')
    vmax = max(r[5] for r in rows) or 1
    for i,(ts,o,h,l,c,v) in enumerate(rows):
        x = 30+15*i
        color = '#28dbad' if c>=o else '#ff6b78'
        d.line((x,y(h),x,y(l)),color,width=2)
        d.rectangle((x-5,min(y(o),y(c)),x+5,max(y(o),y(c))),color)
        d.rectangle((x-5,458-int(64*v/vmax),x+5,458),color)
        if i%12==0:
            d.text((x-12,472),datetime.fromtimestamp(ts/1000,timezone.utc).strftime('%d.%m %H:%M'),font=font)
    d.text((820,472),'UTC',font=font)
    buf = io.BytesIO()
    img.save(buf,format='PNG')
    return buf.getvalue()


def chart(root,cmd):
    from markets24 import INTERVALS,normalize
    from minute_lab import PACER,public
    from engine24 import frame
    args = cmd.split()
    symbol = args[1].upper().replace('/','') if len(args)>1 else 'BTCUSDT'
    tf = args[2].lower() if len(args)>2 else '1h'
    fx = read(root,'research194.json').get('CATALOG23',{}).get('data',{}).get('symbols',[])
    allowed = {'BTCUSDT','ETHUSDT',*fx,*read(root,'screen24.json').get('items',{})}
    if len(args)>3 or tf not in INTERVALS or symbol not in allowed or not re.fullmatch('[A-Z0-9]{2,28}USDT',symbol):
        return 'Оберіть пару з радара або Forex. Приклад /chart BTCUSDT 1h',None
    if PACER.pause>time.monotonic() or PACER.interval>.4:
        return 'Bybit обмежує запити. Спробуйте пізніше.',None
    interval,step = INTERVALS[tf]
    raw = public('kline',dict(category='linear',symbol=symbol,interval=interval,limit=55))
    rows = normalize(raw,step,int(time.time()*1000))[-50:]
    f = frame(rows,49,step,symbol in fx)
    end = datetime.fromtimestamp((rows[-1][0]+step)/1000,timezone.utc)
    caption = (f'{symbol} · {tf} · закриття {end:%d.%m %H:%M} UTC\n'
               f"Діапазон попередніх 24 свічок {f['low']:.8g} – {f['high']:.8g}\n"
               f"Дослідження · {sides(f)} · без ордера")
    try:
        from view32 import caption as note32
        caption += note32(read(root,'forecast32.json'),symbol,int(time.time()*1000))
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
        pass
    return caption,png(rows,symbol,tf,f)


def post(token,method,payload,photo=None):
    url = 'https://api.telegram.org/bot'+token+'/'+method
    if method=='sendDocument':
        kwargs = dict(data=payload,files={'document':('BTC35.jsonl.gz',photo,'application/gzip')})
    else:
        kwargs = dict(data=payload,files={'photo':('chart.png',photo,'image/png')}) if photo else dict(json=payload)
    response = requests.post(url,timeout=12,allow_redirects=False,**kwargs)
    if response.status_code!=200 or not response.json().get('ok'):
        raise RuntimeError('telegram')
    if method!='answerCallbackQuery' and not response.json()['result']['message_id']:
        raise RuntimeError('delivery')


def send(token,text,photo=None):
    keys = {'inline_keyboard':[[dict(text=k,callback_data='v25:'+v) for k,v in row] for row in BUTTONS]}
    payload = dict(chat_id=OWNER,protect_content=True,reply_markup=json.dumps(keys,ensure_ascii=False,separators=(',',':')))
    if photo:
        post(token,'sendPhoto',dict(payload,caption=text),photo)
    else:
        post(token,'sendMessage',dict(payload,text=text if len(text)<3800 else text[:3750]+'\n… список скорочено'))


def run(root,token):
    last_chart = -100.
    while True:
        cmd,cb = JOBS.get()
        try:
            if cb:
                try:
                    post(token,'answerCallbackQuery',dict(callback_query_id=cb))
                except Exception:
                    pass
            action = cmd.split()[0]
            photo = None
            if action=='export35' and not cb:
                from view35 import export
                payload = export(root)
                if payload:
                    post(token,'sendDocument',dict(chat_id=OWNER,protect_content=True),payload)
                    continue
                text = 'Ще немає завершених годин для експорту.'
            elif action=='chart':
                if time.monotonic()-last_chart<10:
                    text = 'Між графіками зачекайте 10 секунд.'
                else:
                    last_chart = time.monotonic()
                    try:
                        text,photo = chart(root,cmd)
                    except Exception as exc:
                        print('TG25_CHART_SKIP',type(exc).__name__,flush=True)
                        text = 'Графік недоступний. Перевірте дані або повторіть пізніше.'
            else:
                text = report(root,cmd if action in ('losses','loss35','loss39') else action)
            send(token,text,photo)
            kind = 'photo' if photo else 'text'
            print('TG25_SENT',kind,flush=True)
            if cb is None and (cmd=='panel' or photo):
                (root/('.tg25-'+kind)).touch()
        except Exception as exc:
            print('TG25_ERROR',type(exc).__name__,flush=True)
        finally:
            JOBS.task_done()
            time.sleep(1.2)


def start(root,token,owner):
    global OWNER
    owner = str(owner or '').strip()
    if not owner.isdigit() or not token:
        print('TG25_DISABLED',flush=True)
        return
    root = Path(root)
    OWNER = owner
    if not (root/'.tg25-text').exists():
        JOBS.put_nowait(('panel',None))
    if not (root/'.tg25-photo').exists():
        JOBS.put_nowait(('chart BTCUSDT 1h',None))
    threading.Thread(target=run,args=(root,token),daemon=True,name='telegram25').start()
    print('TG25_READY',flush=True)
