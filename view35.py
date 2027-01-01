"""Private Telegram report formatting."""
from datetime import datetime, timezone


def fmt(x):
    return '—' if x is None else f'{x:+.3f}'


def show(cmd,stream,lab,stamp):
    action = cmd.split()[0]
    out = ['SKALPEL V35 · дослідження без ордерів']
    if action=='loss35':
        x = lab.get('loss35',{})
        if not x:
            return 'Очікуємо аудит Demo.'
        rows,c = x['rows'],x['counts']
        try:
            page = max(1,int(cmd.split()[1]))
        except (ValueError,IndexError):
            page = 1
        out += [f"Збиткових серед останніх 100 закритих · {len(rows)}",
            f"Досягли +1R · {c.get('one',0)} · від +0,5R до +1R · {c.get('half',0)}",
            f"Нижче +0,5R · {c.get('small',0)} · невідомо {c.get('unknown',0)}",
            'Дата UTC · результат · мінімум / максимум у R']
        for r in rows[(page-1)*15:page*15]:
            time = datetime.fromtimestamp(r['t']/1000,timezone.utc).strftime('%d.%m %H:%M') if r['t'] else '—'
            out.append(f"{time} {r['symbol'].split('/')[0]} {r['side']} · {r['net']:.2f} USDT · "
                       f"{fmt(r['mae'])} / {fmt(r['mfe'])}")
        out += ['Екстремуми за спостереженнями mark. Зміна стопа могла зачепити і прибуткові угоди.',
                f"Сторінка {page} · далі /loss35 {page+1}"]
    elif action=='m535':
        x = lab.get('lab35')
        if not x:
            return 'Завантажуємо вікна M1.'
        out += [f"Архів M1 · {x['n']} сигналів · відкинуто {x['excluded']}",
                'Входи · R на вхід / на сигнал / на сигнал з подвійними витратами']
        names = ('3R','5R','Збір ліквідності 3R','Відбір M5 за ранньою ціною 3R',
                 'M5 → 3R','Відбір M5 за ранньою ціною 5R','M5 → 5R','Ретест лімітом 3R','ATR → 3R')
        for label,v in zip(names,x['arms'].values()):
            out.append(f"{label} · {v['n']} · {fmt(v['trade'])} / {fmt(v['per'])} / {fmt(v['stress'])}")
        out.append('Рання ціна після відбору M5 доступна лише заднім числом. Ліміт моделюється без черги.')
    elif not stream:
        return 'Очікуємо перші публічні події BTCUSDT.'
    else:
        c,g,x = stream['counters'],stream['scanner'],stream['score']
        out += ['BTCUSDT Bybit · H1 з підтвердженим H4',stamp(stream['now']),
                f"Угоди потоку {c.get('trade',0)} · знімки книги {c.get('book',0)} · перепідключення {stream['retries']}",
                f"Сканер · цикли {g.get('cycles',0)} · прогалини {g.get('gaps',0)} · відновлено {g.get('recovered',0)}",
                f"Прострочено {g.get('expired',0)} · очікуємо {g['pending']} · пропущені M15 {g.get('missed_buckets',0)}",
                f"Придатні години за 30 днів {x['hours']}/{stream['observed']} · виключено {x['excluded']}",
                'A закриття · B перший сигнал · C після 5 хв без перерви',
                'R на угоду за базовими витратами та у трьох стрес-сценаріях']
        for key,v in x['models'].items():
            values = ' / '.join(map(fmt,v['expectancy'])) if v['n'] else '—'
            out.append(f"{key} · входів {v['n']} · зникло {v['lost']} · {values}")
        out.append('/m535 · /loss35 · /export35 · /v34 · /audit32')
    return '\n'.join(out)


def export(root):
    """Fixed source only. Never include the trade ledger, raw messages or credentials."""
    import gzip
    import io
    import json
    from edge34 import reader
    file = root/'capture35.db'
    if not file.exists():
        return
    buffer = io.BytesIO()
    with reader(file) as db,gzip.GzipFile(fileobj=buffer,mode='wb',compresslevel=1) as stream:
        if not db.execute('SELECT 1 FROM hours LIMIT 1').fetchone():
            return
        for t,x in db.execute('SELECT t,price*rate FROM marks WHERE rate IS NOT NULL ORDER BY t'):
            stream.write((json.dumps(['carry',t,x])+'\n').encode())
        for payload, in db.execute('SELECT payload FROM hours ORDER BY t'):
            stream.write(('["hour",'+payload+']\n').encode())
            if buffer.tell()>8*1024**2:
                raise ValueError('panel size')
    return buffer.getvalue()
