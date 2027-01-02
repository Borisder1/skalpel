"""Private, read-only V38 Telegram views."""
from datetime import datetime,timezone
import time

def when(t):
    return datetime.fromtimestamp(t/1000,timezone.utc).strftime('%d.%m %H:%M UTC')

def num(v):
    return '—' if v is None else f'{v:+.3f}'

def show(cmd,d):
    from pressure38 import report
    if cmd=='api38':
        from market_transport import PACER
        x=report()
        out=[f"V38 · {x['responses']} відповідей за {x['seconds']} с · пік за 5 с {x['peak5']}",
             f"Публічні запити · інтервал {PACER.snapshot()['interval_ms']} мс",
             '10006 / 429 / 403 · '+' / '.join(str(x['counts'].get(k,0)) for k in ('10006','429','403')),
             'Мінімум доступних запитів за заголовками']
        out.extend(f'{k} · {a}/{b}' for k,(a,b) in sorted(x['minimum'].items()))
        if not x['minimum']:
            out.append('Заголовків немає')
        out.extend(f'{k} · {n}' for k,n in sorted(x['counts'].items()))
        out.append('Локальне вікно до 1 год · не весь спільний IP'+(' · обрізано' if x['capped'] else ''))
        return '\n'.join(out)
    if not d:
        return 'V38 · очікую свіжі дані'
    now=time.time()*1000
    out=['V38 · симуляція · '+when(d['end'])]
    if now-d['end']>600000:
        out.append('⚠️ Застарілі дані')
    if cmd=='cross38':
        out.append('Дохідності H1 · кореляція з BTC · n у дужках')
        for s,x in d['cross'].items():
            out.append(s+' · '+ ' · '.join(f"{k} {num(x[key][1])} ({x[key][0]})"
                for k,key in [('7д','week'),('30д','month'),('BTC +1г','next_btc')]))
            probe=x['test']
            out.append(f"Після паузи 1г · проти {num(probe.get('inverse'))} · разом {num(probe.get('same'))} б.п. · n={probe['n']}")
        out.append('Гіпотези з витратами 15 б.п. · без funding.')
        out.append('CL — контракт на нафту. Зв’язок не означає причинності.')
    elif cmd=='news38':
        for name in ('fed','bybit'):
            source=d['news'].get(name)
            if source:
                if now-source["asof"]>3600000:
                    out.append(name+" · застаріле джерело")
                out.append(name+' · отримано '+when(source['asof']))
                out.extend(when(t)+' · '+title for t,title,_,_ in source['items'][:4])
            else:
                out.append(name+' · немає даних')
        out.append('Заплановані події · /calendar')
    elif cmd=='compare38':
        out.append('Від першого спостереження V38 · 60 хв, витрати 15 б.п.')
        for name,x in d['results'].items():
            if name=='regime':
                continue
            out.append(f"{name} · завершено {x['n']}/{x['total']} · пропуски {x['gaps']}")
            out.append(' · '.join(k+' '+num(v) for k,v in x.items() if k not in ('n','total','gaps')))
        for k,r in d['results']['regime'].items():
            if r['n']:
                out.append('Режим H1 '+k+' · перевага ручного '+num(r.get('advantage')))
        out.append('manual — твій напрям · bot — модель V38 · wait1/2 — затримка M5. Brier — похибка прогнозу. Це не PnL рахунку.')
    else:
        for sym,x in list(d['cards'].items())[:5]:
            out.append(sym+' · '+{-1:'SHORT',0:'WAIT',1:'LONG'}[x['side']]+' · '+x['reason'])
            out.append('Календар '+x['calendar']+' · новин за 6 год '+str(len(x['news'])))
            if x['model']:
                out.append(f"Аналоги H1 ↑ {x['model']['up']:.1%} · медіана {x['model']['median_bp']} б.п.")
            for key,v in x['frames'].items():
                if v:
                    out.append(f"{key} "+{-1:'↓',0:'↔',1:'↑'}[v['trend']]+
                        f" {v['support']:g}–{v['resistance']:g} "+
                        ' '.join(n+('↑' if v[n]>0 else '↓') for n in ('bos','sweep','flag') if v[n]))
            if x.get('flow'):
                out.append('CVD 1г '+num(x['flow'].get('cvd_1h'))+' · зміна OI % '+num(x['flow'].get('oi_1h_pct')))
        out.append('/compare38 · /cross38 · /news38 · /api38')
    if d['errors']:
        out.append('Дані недоступні · '+', '.join(list(d['errors'])[:8]))
    return '\n'.join(out)
