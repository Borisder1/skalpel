"""Private Telegram views. Only public-market statistics from a local snapshot."""
from collections import Counter
import time

from view32 import fmt, ts


def ablation(pairs):
    out = ['Однакові години UTC · б.п. на прогноз за вирахуванням витрат',
           'Напрямків / прогнозів · модель / без Fib / базова частота',
           'Змінені рішення · Δ Brier на користь Fib · правильний напрям / прибуткові']
    for symbol,r in sorted(pairs.items()):
        a, b, prior = r['full'], r['plain'], r['prior']
        out.append(f"{symbol} · {a['calls']}/{r['n']} · {fmt(a['net'])} / {fmt(b['net'])} / {fmt(prior['net'])}")
        out.append(f"  {r['changed']} · {fmt(r['fib_gain'],6)} · {a['correct']} / {a['wins']}")
    if not pairs:
        out.append('Очікуємо завершені часові вікна.')
    out += ['Пропуск усіх входів дає 0. Пропуски моделі залишаються у знаменнику.',
            'Тільки завершені активні прогнози V32, усі стани календаря. Без фандингу.']
    return out


def fx_costs(pairs):
    out = ['Forex · сесія на час входу · медіани у б.п.',
           'Витрати / модуль руху за 1 год · рух більший за витрати / усі']
    for symbol,r in sorted(pairs.items()):
        for s,row in sorted(r.get('sessions',{}).items()):
            out.append(f"{symbol} · {s} · {row['cost']:.2f} / {row['move']:.2f} · {row['over']}/{row['n']}")
    if len(out)==2:
        out.append('Очікуємо завершені сесійні прогнози.')
    return out + ['Оцінка витрат на відкриття й закриття охоплює 13 б.п. і спред при прогнозі.',
                  'Рух в обидва боки. Напрямок та виконання тут не оцінюємо.']


def trial(x):
    out = ['XRPUSDT · фіксовані ваги та пороги 56% і 44%']
    if not x:
        return out+['Очікуємо першу придатну модель.']
    out += [f"Навчання до {ts(x['through'])} UTC · прогнозів {x['predictions']} · котирувань {x['snapshots']}"]
    for title, window in zip(('Тест','Повтор'),x['windows']):
        c, p = Counter(window['counts']), window['paired']
        status = 'завершено' if window['closed'] else 'очікуємо' if not c['slots'] else 'збір'
        out += [f"{title} · від {ts(window['start'])} UTC · {status}",
                f"Оцінено {p['n']}/{c['slots']} год · без прогнозу {c['no_prediction']}",
                f"Немає ціни вхід/вихід {c['no_entry']}/{c['no_exit']} · мало обсягу {c['thin_entry']}/{c['thin_exit']}",
                f"Доступний вхід за напрямком {c['entry_ready']}/{c['signals']} · без оцінки виходу {c['unpriced_signal']}"]
        if not p['n']:
            continue
        a = p['full']
        out += [f"Б.п. на оцінену годину · модель {fmt(a['net'])} · без Fib {fmt(p['plain']['net'])} · база {fmt(p['prior']['net'])} · пауза 0",
                f"Б.п. на всі години {fmt(window['per_slot'])} · на сигнал {fmt(a['net_call'])}",
                f"Витрати ×2 на оцінену годину {fmt(a['stress'])} · просадка {a['dd']:.2f} б.п.",
                f"З прибутком {a['wins']}/{a['calls']} · днів із сигналами {a['call_days']} · сума без найкращого дня {fmt(a['ex_best'])}",
                f"Δ Brier до бази {fmt(p['gain'],6)} · до моделі без Fib {fmt(p['fib_gain'],6)}"]
    return out+['Перші придатні bid/ask біля межі, умовні 100 USDT, спред та 13 б.п. за обидва боки. Без фандингу.',
                'Якщо вихід за сигналом невідомий, підсумок на всі години недоступний. Фактичних виконань тут немає.']


def candles(records):
    out = ['Перший цикл у межах 120 с після закриття M15',
           'З потоку до початку циклу / вибрано · збіг OHLCV / розбіжності / без перевірки']
    for kind in ('H4','H1','M15'):
        group = [r for r in records if r['kind']==kind]
        sums = Counter()
        for row in group:
            sums.update({k:v for k,v in row.items() if isinstance(v,int)})
        out.append(f"{kind} · {len(group)} циклів · {sums['observed']}/{sums['selected']} · "
                   f"{sums['matched']}/{sums['different']}/{sums['unverified']}")
    if records:
        out.append('Остання межа · '+ts(records[-1]['t'])+' UTC')
    return out+['Групи взаємовиключні. До 96 меж від запуску. Для торгівлі закриті свічки й надалі надходять через REST.']


def show(cmd, book, now=None):
    now = int(time.time()*1000) if now is None else now
    out = ['SKALPEL V33 · дослідження без ордерів']
    if 'asof' not in book or 'paired33' not in book:
        return '\n'.join(out+['Очікуємо новий знімок V33.'])
    out.append(ts(book['asof'])+' UTC'+(' · дані застаріли' if now-book['asof']>180000 else ''))
    pairs = book['paired33']
    if cmd=='ab33':
        out += ablation(pairs)
    elif cmd=='fx33':
        out += fx_costs(pairs)
    elif cmd=='xrp33':
        out += trial(book.get('xrp33',{}))
    elif cmd=='api33':
        out += candles(book.get('close33',[]))
    else:
        out += [f"Пар із завершеними прогнозами {len(pairs)} · годин за парами {sum(v['n'] for v in pairs.values())}",
                '/ab33 · внесок Fibonacci після витрат',
                '/xrp33 · дві окремі вибірки за котируваннями',
                '/fx33 · витрати та рух валютних пар у сесіях',
                '/api33 · перевірка закритих свічок',
                '/audit32 · звірка закритих угод Bybit Demo']
    return '\n'.join(out)[:3700]
