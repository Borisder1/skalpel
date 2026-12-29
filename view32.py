"""Private read-only summaries. Never print order IDs, account fields or payloads."""
from datetime import datetime, timezone
import time

STEP = 900000
NAMES = dict(hour='рух за 1 год', four_hour='рух за 4 год', location='позиція в каналі',
             wick='тінь свічки',channel20='пробій',newton='Ньютон',sweep='збір ліквідності',
             bb_rsi='BB/RSI',london='Лондон',atr_band='межа ATR',fib='Fibonacci')
GATE = {'CLEAR':'календар без події', 'NEWS':'поруч важлива подія', 'UNKNOWN':'календар неповний'}


def ts(ms):
    return datetime.fromtimestamp(ms/1000,timezone.utc).strftime('%d.%m %H:%M')


def fmt(x, digits=2):
    return '—' if x is None else f'{x:+.{digits}f}'


def line(item, now):
    t = item['t']
    if not t<=now<t+STEP:
        return 'Прогноз застарів · '+ts(t)+' UTC'
    side = {1:'LONG', -1:'SHORT', 0:'ПАУЗА'}[item['side']]
    if not item['active']:
        side = 'поза сесією'
    elif item['gate']!='CLEAR':
        side = 'пауза через календар'
    terms = [NAMES.get(k,k)+(' ↑' if v>0 else ' ↓') for k,v in item['basis'] if v]
    event = ' · '+ts(item['event'])+' UTC' if item.get('event') else ''
    return (f"{side} · P(↑) {100*item['p']:.1f}% · без Fib {100*item['plain']:.1f}%\n"
            f"{ts(t+STEP)}–{ts(t+5*STEP)} UTC · {GATE[item['gate']]}{event}\n"
            +(' · '.join(terms) or 'без домінантного фактора'))


def caption(book, symbol, now):
    item = book.get('latest',{}).get(symbol)
    if not item or not item['t'] <= now < item['t']+STEP:
        return ''
    return '\nМодель M15 → 1 год · дослідження\n'+line(item,now)


def report(cmd, book, demo, now=None):
    now = int(time.time()*1000) if now is None else now
    if cmd=='audit32':
        out = ['SKALPEL V32 · звірка Bybit Demo', 'До 100 останніх закриттів · до 35 діб']
        if not demo:
            return '\n'.join(out+['Очікуємо відповідь біржі.'])
        out += [ts(demo['asof'])+' UTC · '+demo['status']]
        if now-demo['asof']>7*3600000:
            out.append('Звірка застаріла')
        if 'matched' not in demo:
            return '\n'.join(out+['Виконання не перевірені.'])
        out += [f"Збігів {demo['matched']}/{demo['ledger']} · виконань {demo['fills']}",
                f"Підтверджений результат {fmt(demo['net'])} USDT",
                f"Рух ціни {fmt(demo['gross'])} USDT",
                f"Комісії {fmt(demo['fees'])} USDT · дані для {demo['fee_n']} угод"]
        for k,name in [('plan','Від плану'),('quote','Від котирування')]:
            r=demo[k]
            out.append(f"{name} · {r['n']} · {fmt(r['mean_bps'])} б.п. · {fmt(r['usdt'])} USDT")
        if demo['reasons']:
            out.append('Без збігу · '+', '.join(k+' '+str(n) for k,n in demo['reasons'].items()))
        out += ['Додатна різниця входу — гірша ціна. Комісії і різниця не віднімаються повторно.',
                'Порівняння при тій самій кількості та виходах. Оцінка лише закритих позицій.']
        return '\n'.join(out)
    out = ['SKALPEL V32 · дослідження без ордерів']
    if not book:
        return '\n'.join(out+['Очікуємо дані. /audit32 · /forecast · /edge32 · /history32'])
    out.append(ts(book['asof'])+' UTC')
    if now-book['asof']>180000:
        out.append('Знімок застарів')
    if cmd=='forecast':
        out += ['Модель оцінює шанс закриття вище відкриття через годину.',
                'Поріг 56% для напрямку. Імовірності ще не підтверджені.',
                'Стрілки показують внесок фактора в оцінку.']
        for sym,a in sorted(book['latest'].items(),key=lambda kv:(not kv[1]['fx'],kv[0])):
            out.append(sym+' · '+line(a,now))
        if not book['latest']:
            out.append('Чекаємо на закриті свічки та архів.')
    elif cmd=='history32':
        out += ['Архів M15 · тест за останні 30 діб до дати навчання UTC',
                'Входи/прогнози · Δ Brier проти частоти росту · внесок Fib · б.п. після витрат',
                'Додатний Δ Brier — менша помилка моделі.']
        for sym,r in sorted(book['history'].items()):
            out.append(f"{sym} до {ts(r['through'])} · {r['calls']}/{r['n']} · {fmt(r['gain'],4)} · {fmt(r['fib_gain'],4)} · {fmt(r['net'])}")
        out += ['Пропуск дає 0. Крипта 15 б.п., FX 13 б.п. за обидві сторони. Архів без спреду FX і фандингу.']
    elif cmd=='edge32':
        out += ['Нові прогнози лише на початку години UTC. Періоди одного інструмента не перетинаються.',
                'Входи/прогнози · дні · Δ Brier · б.п. / витрати ×2 / лише CLEAR']
        for group,r in sorted(book['scores'].items()):
            out.append(f"{group} · {r['screen']} · {r['calls']}/{r['n']} · {r['days']} · {fmt(r['gain'],4)} · {fmt(r['net'])} / {fmt(r['stress'])} / {fmt(r['clear_only'])}")
        out += ['Додатний Δ Brier — краще за попередню частоту росту. REVIEW означає лише ручну оцінку.',
                'Результати на можливість. Групи календаря входять у підсумок. FX враховує знімок спреду. Фандинг не врахований.']
    else:
        n = book['counts']
        out += [f"Прогнози за годинною сіткою · завершено {n.get('done',0)} · очікують {n.get('pending',0)} · пропуски {n.get('missing',0)}",
                f"Навчено моделей за парами · {len(book.get('history',{}))}",
                f"Bybit Demo · {demo.get('status','очікуємо')} · {demo.get('matched','—')}/{demo.get('ledger','—')}",
                '/audit32 · звірка виконань', '/forecast · прогноз на 1 год і календар',
                '/edge32 · перевірка прогнозів', '/history32 · історія та внесок Fibonacci']
    return '\n'.join(out)[:3700]
