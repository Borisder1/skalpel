"""Private owner views of the read-only trial."""
from datetime import datetime, timezone


def fmt(v):
    return '—' if v is None else f'{v:+.3f}'


def show(cmd,state,stamp):
    lines = ['SKALPEL V34 · симуляції без ордерів']
    if not state:
        return '\n'.join(lines+['Очікуємо дані.'])
    first = datetime.fromtimestamp(state['first']/1000,timezone.utc)
    lines += ['Оновлено '+stamp(state['asof']),f'Старт {first:%d.%m %H:%M} UTC']
    if cmd=='fx34':
        lines += ['Однакові сигнали FX · у базисних пунктах',
                  'Спред + 13 б.п. · без фінансування · вікна перетинаються']
        if not state.get('fx'):
            lines.append('Архів недоступний.')
        for key,x in state.get('fx',{}).items():
            c = x['counts']
            lines.append(('Історія' if key=='history' else 'Нові')+
                f" · очікуємо {c.get('pending',0)} · пропуски {c.get('missing',0)+c.get('invalid',0)}")
            for h,a in x['hours'].items():
                lines.append(f"{h} год · плюс {a['wins']}/{a['n']} · рух понад витрати {a['above']} · "
                             f"середнє {fmt(a['net'])} · подвійні витрати {fmt(a['stress'])}")
        return '\n'.join(lines)
    if cmd=='rs34':
        lines += ['Ціль 2R · пропуск при відносній силі нижче −1,5%',
                  'Середні R на сигнал · пропуск дає 0']
    else:
        lines += ['Ціна в R до стопа · результат у R з витратами',
                  'Середнє на сигнал · стрес за подвійних витрат · просадка за входами',
                  'Без дня = сума R у стресі без найкращого дня.',
                  'Захист і M5 мають ціль 2R. Пропущений вхід дає 0.',
                  {'COLLECT':'Триває збір','INCOMPLETE':'Неповні дані','COMPLETE':'Вікна закрито'}[state['status']]]
    for k,data in state['crypto'].items():
        c = data['counts']
        label = 'Історія' if k=='history' else '30 днів · '+k
        lines.append(f"\n{label} · готово {c.get('done',0)} · очікуємо {c.get('pending',0)} · "
                     f"пропуски {c.get('missing',0)+c.get('invalid',0)}")
        if cmd=='rs34':
            lines.append(f"Без оцінки BTC_RS · {data.get('unknown_rs',0)}")
            for side,a in data.get('rs',{}).items():
                lines.append(f"{side} · відсіяно {a['rejected']}/{a['n']} · {fmt(a['base'])} → "
                             f"{fmt(a['filtered'])} · Δ {fmt(a['delta'])} · Δ стрес {fmt(a['stress_delta'])}")
        else:
            for name,a in data.get('arms',{}).items():
                title = {'protect':'Захист +1R','confirm':'Після M5','cheap':'Витрати до 20%'}.get(name,name)
                tag = {'THIN':'мала вибірка','REVIEW':'перевірити','REJECT':'відхилено'}.get(a.get('status'),'')
                lines.append(f"{title} · ціль {a['tp']} · плюс {a['wins']}/{a['n']} · "
                             f"{fmt(a['per'])} · стрес {fmt(a['stress'])} · просадка {a['dd']:.2f}R · "
                             f"без дня {fmt(a['ex_best'])}R {tag}")
    lines.append('Дані не є результатом рахунку. /v34 · /rs34 · /fx34')
    return '\n'.join(lines)
