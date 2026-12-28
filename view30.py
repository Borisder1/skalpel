"""Private research views. No execution capabilities."""
from datetime import datetime,timezone


def value(x):
    return '—' if x is None else f'{x:+.4f}'


def show(cmd,state,replay):
    lines=['SKALPEL V30 · симуляції · без нових ордерів']
    if cmd=='fxcompare':
        r=state.get('FX30',{})
        lines+=['7 днів · до '+r.get('utc','—'),'ACTIVE у сесії · OFF поза сесією',
                'Зіставлено / перевірено · спред Bybit / джерела в піпсах · медіана абсолютного відхилення цін у б.п.']
        for k,t in sorted(r.get('data',{}).items()):
            row=f"{k} · {t['n']}/{t['total']}"
            if t['n']:
                row+=f" · {t['bybit']:.2f} / {t['other']:.2f} · {t['basis']:.2f}"
            lines.append(row)
        lines.append('Різні ринки й умови виконання. Тільки довідкові котирування.')
    elif cmd=='flowtest':
        f=replay.get('flow30',{})
        lines+=['Оцінка M5 · CVD і відкритий інтерес · '+f.get('status','—'),
                replay.get('utc','—'),
                f"Записано {f.get('saved',0)} · зіставлено {f.get('matched',0)}"]
        for sym,(vol,oi) in f.get('inputs',{}).items():
            lines.append(f'{sym} · CVD {vol:+.3f} · OI {oi:+.3f}% за годину')
        for k,r in f.get('models',{}).items():
            lines.append(f"{k} · n={r['n']} · Δ Brier {value(r['brier_gain'])} · Δ на можливість {value(r['delta'])}R")
        lines+=['asset · власний потік. btc_proxy · BTC як загальний індикатор.',
                'Додатна Δ Brier означає зменшення похибки порівняно з V29.']
    elif cmd in ('stops','regimes'):
        lines+=['M1 · до 8 год · '+replay.get('utc','—')]
        if cmd=='stops':
            lines+=['Входи · R на можливість / витрати ×2 · Δ до бази',
                    'fixed · початковий стоп. atr · адаптивний. cost · витрати до 20% стопа.']
        for label,r in [('crypto',replay.get('crypto',{}).get('stops30')),
                        ('fx',replay.get('fx',{}).get('stops30')),
                        ('нові crypto',replay.get('future30',{}).get('report'))]:
            if not r:
                continue
            lines.append(f"{label} · даних {r['raw']} · придатні {r['n']} · неоднозначні {r['amb']}")
            if cmd=='regimes':
                for k,v in r['regimes'].items():
                    lines.append(f"{k} · {v['n']} · {value(v['mean'])}R · днів у мінусі {v['losing_days']}/{v['days']} · {v['status']}")
            elif r['n']:
                for k,v in r['arms'].items():
                    lines.append(f"{k} · {v['n']} · {value(v['per'])} / {value(v['stress'])} · {value(v['delta'])}")
        lines.append('Ціль 2 початкові цінові R, без часткових виходів. Окремий тест.')
    else:
        rec=state.get('GUARD30',{})
        g=rec.get('data',{})
        q=state.get('QUALITY194',{}).get('data',{})
        lines+=['Нагляд за Demo · '+rec.get('utc','—'),
                f"{g.get('status','—')} · закрито {g.get('n',0)} · збиткових поспіль {g.get('streak','—')}",
                f"Середнє R за 10 останніх / попередніх · {value(g.get('recent'))} / {value(g.get('prior'))}",
                'Прапорці · '+(', '.join(g.get('flags',[])) or '—'),
                'STREAK · 3 збитки поспіль. LOSS · середнє ≤ −0,25R. DRIFT · падіння на 0,25R і від’ємне середнє.',
                f"Сканер · {q.get('checked','—')}/{q.get('target','—')} · лімітів {q.get('limits','—')}",
                '/stops · /regimes · /flowtest · /fxcompare']
        first=replay.get('future30',{}).get('start')
        if first:
            lines.append('Нові випробування від '+datetime.fromtimestamp(first/1000,timezone.utc).strftime('%d.%m %H:%M UTC'))
    return '\n'.join(lines)
