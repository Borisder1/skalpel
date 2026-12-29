"""Private reports for the five V31 commands."""
from datetime import datetime, timezone


def fmt(x):
    return '—' if x is None else f'{x:+.3f}'


def show(cmd, state, replay):
    def get(key):
        return state.get(key, {}).get('data', {})

    def stamp(key):
        return state.get(key, {}).get('utc', 'очікуємо дані')

    lines = ['SKALPEL V31 · дослідження · без зміни ордерів']
    when = replay.get('utc','—')
    if cmd=='api31':
        s = get('PACE31')
        lines += [stamp('PACE31'), f"До 100 циклів · зібрано {s.get('cycles',0)}",
                  'Свічки REST · ліміти / запити за часом відправки']
        for k, label in [('M15','Межа M15'),('M5','Інші M5'),('other','Решта')]:
            lines.append(f"{label} · {s.get(k+'_limited',0)}/{s.get(k,0)}")
        lines += [f"Повторів {s.get('retries',0)} · відкладено {s.get('deferred',0)} · HTTP 403 {s.get('forbidden',0)}",
                  f"З потоку M15 · {s.get('ws15',0)}",
                  'Вікна M15 від −5 до +35 с, M5 від −5 до +20 с.',
                  f"З них у перші 180 с H4 · {s.get('h4_limited',0)}/{s.get('h4_window',0)}"]
    elif cmd=='range31':
        f = get('BOX31')
        lines += ['Відскок до середини діапазону · M15',stamp('BOX31'),
                  f"Перевірено {f.get('checked',0)} · планів за 90 діб {f.get('plans',0)}",
                  'Нові · кількість / середнє R / витрати ×2']
        for k in ('LONG','SHORT'):
            a = f.get(k,{})
            lines.append(f"{k} · {a.get('n',0)} / {fmt(a.get('mean'))} / {fmt(a.get('stress'))}")
        counts = f.get('status',{})
        for name,title in [('pending','Очікують'),('missing','Немає даних'),('cost','Дорого'),
                           ('geometry','Ціль або стоп'),('ambiguous','Неоднозначні')]:
            lines.append(f"{title} · {counts.get(name,0)}")
        lines.append('Архів окремо · кількість / середнє R / витрати ×2')
        for k in sorted(x for x in state if x.startswith('BOXH31_')):
            a = get(k)['all']
            lines.append(f"{k[7:]} · {a['n']} / {fmt(a['mean'])} / {fmt(a['stress'])}")
        lines.append('7,5 б.п. на бік. Фандинг і глибина книги не враховані.')
    elif cmd=='sides31':
        lines += ['Закриття Demo · '+stamp('DEMO31'),
                  'Плюсові / усі · USDT · збиткові за рухом у плюс до закриття',
                  'Групи <0,5R / 0,5–1R / від 1R за повними M1']
        for key,d in get('DEMO31').items():
            lines.append(f"{key} · {d['wins']}/{d['n']} · {d['net']:+.2f} · "
                         f"{d['below_half']}/{d['half_to_one']}/{d['above_one']} (виміряно {d['measured']} з {d['losses']})")
        lines+=['Крипто M1 · симуляції V30 · '+when,
                'Ціна − витрати − фандинг = чистий результат у R']
        for key,d in replay.get('sides31',{}).items():
            lines.append(f"{key} · {d['n']} · {fmt(d['price'])} − ({fmt(d['charges'])}) − ({fmt(d['carry'])}) = {fmt(d['net'])}")
            lines.append('ATR і витрати · '+fmt(d['atr_cost'])+'R на можливість')
            for gate,r in d['weak'].items():
                lines.append(f"{gate} · {r['n']} · {fmt(r['mean'])}R")
        lines.append('Групи сигналів за записаною умовою. Причинність не встановлена.')
    elif cmd=='risk31':
        d = get('RISK31')
        lines += [stamp('RISK31'), f"{d.get('status','—')} · {d.get('n',0)} закриттів",
                  'Сума / просадка за закриттями в USDT · половина / чверть позицій за кількістю']
        for k,r in d.get('arms',{}).items():
            title = {'actual':'Demo','half29':'Половина V29','staged':'Ступені V31'}[k]
            lines.append(f"{title} · {r['net']:+.2f} / {r['dd']:.2f} · {r['half']} / {r['quarter']}")
        lines.append('Кожна збиткова група закриттів додає рівень, прибуткова знімає один. 0–1 повний розмір, 2 половина, 3 чверть. Лінійна оцінка.')
    else:
        t = replay.get('trial31',{})
        lines += ['Нові вікна M1 · '+when,
                  f"{t.get('status','очікуємо')} · {t.get('n',0)}/{t.get('goal',100)}",
                  'Одна спроба на весь ринок за 8 годин. Часові вікна не перекриваються.']
        if t:
            start = datetime.fromtimestamp(t['first']/1000,timezone.utc)
            lines += [start.strftime('Від %d.%m %H:%M UTC'),
                      f"Зареєстровано {t['slots']} · очікують {t['states'].get('pending',0)} · днів із результатами {t['days']}",
                      f"Пропуски {t['states'].get('missing',0)} · неоднозначні {t['states'].get('ambiguous',0)} · некоректні {t['states'].get('invalid',0)}",
                      f"База {fmt(t['base'])}R · ATR і витрати {fmt(t['per'])}R · Δ {fmt(t['delta'])}R",
                      f"Входів {t['admitted']} · подвоєні витрати {fmt(t['stress'])}R на можливість"]
        lines += ['REVIEW означає ручну перевірку. Автопереходу в Demo немає.',
                  '/range31 · /sides31 · /risk31 · /api31']
    return '\n'.join(lines)
