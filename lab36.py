"""Read-only daily V36 replay. No REST, credentials, or order access."""
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import threading
import time

from edge34 import reader
from history21 import UNIVERSE
from sweep36 import DAY, STEP, TARGETS, observe, summarize

M5 = STEP//3


def flow_data(root, start, end):
    result = {}
    if not (root/'flow29.db').is_file():
        return result
    with reader(root/'flow29.db') as db:
        rows = db.execute("""SELECT bucket,sampled,payload FROM snapshots
            WHERE continuous=1 AND bucket>=? AND bucket<? AND bucket%?=?
            ORDER BY bucket""",(start,end,STEP,2*M5)).fetchall()
    for bucket, sampled, payload in rows:
        t = bucket+M5
        if not t <= sampled < t+STEP:
            continue
        for sym, item in json.loads(payload).items():
            v = item.get('delta')
            if (item.get('n',0)>0 and type(v) in (float,int) and math.isfinite(v)
                    and abs(v)<=1):
                result[sym,t] = v
    return result


def pack(data):
    return json.dumps(data,ensure_ascii=False,separators=(',',':'),allow_nan=False)


def run(root, now, pause=time.sleep):
    file = root/'sweep36.json'
    day = now//DAY*DAY
    previous = json.loads(file.read_text()) if file.exists() else {}
    launch = previous.get('launch',day)
    periods = previous.get('periods',{})
    def save():
        result = dict(launch=launch,asof=now,periods=periods)
        tmp = file.with_suffix('.tmp')
        tmp.write_text(pack(result))
        tmp.replace(file)
        return result
    if not previous:
        save()
    for key,start,end in [('base',launch-90*DAY,launch-30*DAY),
                          ('recent',launch-30*DAY,launch),
                          ('forward',launch+DAY,min(day,launch+61*DAY))]:
        if end<=start or periods.get(key,{}).get('end')==end:
            continue
        events = []
        flow = flow_data(root,start,end)
        for symbol in UNIVERSE:
            with reader(root/'archive21.db') as db:
                bars = db.execute("""SELECT t,o,h,l,c,v FROM bars
                    WHERE symbol=? AND t>=? AND t<? ORDER BY t""",
                    (symbol,start-24*STEP,end)).fetchall()
            events.extend(observe(symbol,bars,start,end,flow))
            pause(.12)
        periods[key] = dict(start=start,end=end,**summarize(events))
        save()
    return save()


def emit(report):
    for key,part in report['periods'].items():
        print('SWEEP36',key,pack({k:v for k,v in part.items() if k!='arms'}),flush=True)
        for r in TARGETS:
            print('GRID36',key+str(r),pack({k:v for k,v in part['arms'].items()
                                           if k.endswith(str(r))}),flush=True)


def start(root):
    def worker():
        time.sleep(35)
        while True:
            try:
                now = int(time.time()*1000)
                emit(run(Path(root),now))
                time.sleep((DAY-now%DAY)/1000+120)
            except Exception as exc:
                print('SWEEP36_WAIT',getattr(exc,'sqlite_errorname',type(exc).__name__),flush=True)
                time.sleep(600)
    threading.Thread(target=worker,name='sweep36',daemon=True).start()


def show(cmd,report,cache):
    out = ['V36 · симуляція · без ордерів','n · R/угоду · R/можливість · ×2 витрати R/можливість']
    def fmt(x):
        return '—' if x is None else f'{x:+.3f}'
    def line(label,x):
        return f"{label}  {x['n']}  "+'  '.join(fmt(x[k]) for k in ('trade','per','stress'))
    if cmd=='m536':
        out.append('Лише відібрані V35 · M1 з подіями funding')
        x = cache.get('m536')
        if x:
            out.append(f"Сигналів {x['n']} · невідомо серед усіх слотів {x['unknown']}")
            for r in TARGETS:
                for k,label in [('market','Одразу'),('same','Ті самі'),('confirm','M5')]:
                    out.append(line(label+str(r),x['arms'][k+str(r)]))
            out.append('Ті самі — початковий вхід для підмножини з M5.')
        else:
            out.append('Очікую повне завантаження M1.')
    else:
        out.append('6 пар · M15 · без funding · пропуск дає 0R')
        for k,name in [('base','Історія 60 днів'),('recent','Історія 30 днів'),('forward','Після запуску')]:
            data = report.get('periods',{}).get(k)
            if not data:
                out.append(name+' · очікую архів')
                continue
            date = datetime.fromtimestamp(data['end']/1000,timezone.utc).date()
            out.append(f"{name} до {date} UTC викл. · {data['n']}")
            if cmd=='v36':
                for mode,label in [('early','Рано'),('confirm','Підтв.'),('delay','+15 хв'),
                                   ('fib','Fib'),('matched','Є дані Δ'),('delta','За Δ')]:
                    out.append(line(label+' 3R',data['arms'][mode+'3']))
                out.append('Δ лише на покритих входах · 95% інтервал R/можливість для підтвердження')
                out.append(str(data['contrasts']['confirm-flat']['ci'] or 'мало днів'))
            else:
                for r in TARGETS:
                    for m,label in [('early','Рано'),('confirm','Підтв.'),('fib','Fib')]:
                        out.append(line(label+str(r),data['arms'][m+str(r)]))
    return '\n'.join(out)
