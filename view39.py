"""Private Telegram reports."""
from datetime import datetime,timezone
from lab38 import clock, read


def fmt(x):
    return '—' if x is None else f'{x:+.3f}'


def stamp(ms):
    return datetime.fromtimestamp(ms/1000,timezone.utc).strftime('%d.%m %H:%M UTC')


def show(root,cmd):
    action,*args = cmd.split()
    out = ['V39 · дослідження без ордерів']
    if action=='flow39':
        x = read(root,'depth39.json')
        if x and 0<=clock()-x['time']<=10000:
            out += [stamp(x['time'])+' · BTCUSDT',
                'Дисбаланс 10 рівнів (+ bid / − ask) '+fmt(x['imbalance']),
                'Великі рівні ≥10 с за вибірками · '+(', '.join(x['walls']) or 'немає'),
                f"Ліквідації LONG {x['long']} / SHORT {x['short']} BTC · "+
                ('5 хв' if x['complete'] else 'неповне вікно')]
        else:
            out.append('Немає свіжого стакана')
        out.append('Реакція BTC після новин і дисбалансу · /events39')
    elif action=='events39':
        x = read(root,'events39.json')
        if x:
            out += [stamp(x['asof'])+f" · пропуски {x['gaps']}",
                    'BTC від наступного відкриття M5 · б.п. (n) · без витрат',
                    '5 / 15 / 30 / 60 / 240 хв']
            for name,g in sorted(x['groups'].items()):
                out.append(name+' · '+' / '.join(
                    f"{fmt(g[h]['avg'])}({g[h]['n']})" if h in g else '—'
                    for h in ('5','15','30','60','240')))
            out.append('Вікна перетинаються. Новини від першого отримання, причинність не доведена.')
    else:
        x = read(root,'study39.json')
        if x:
            out += [f"Звірено {x['matched']}/{x['ledger']} · готово {x['done']} · повтор {x['retry']}",
                    'Звірка '+stamp(x['asof'])]
            if action=='loss39':
                rows = sorted([r for r in x['cache'].values() if r['label']!='win'],
                              key=lambda r:-r['start'])
                page = max(1,int(args[0])) if args and args[0].isdigit() and len(args[0])<5 else 1
                out.append('MFE / MAE у R · тільки повні хвилини до виходу')
                for r in rows[(page-1)*8:page*8]:
                    out.extend([stamp(r['start'])+' '+r['symbol']+(' LONG' if r['side']==1 else ' SHORT'),
                        f"{r['net']:+.2f} USDT · {r['regime']} · {r['label']}",
                        f"{fmt(r['mfe'])} / {fmt(r['mae'])} · {r['minutes']} хв"+(' · обрізано' if r['capped'] else '')])
                if page*8<len(rows):
                    out.append(f'Далі /loss39 {page+1}')
            else:
                out.extend(['Вхід наступної хвилини · до 8 год · 15 б.п. без funding',
                            'Ціль · середнє R / без найкращої / PF / неоднозначні'])
                for name,group in x['groups'].items():
                    out.append(name+' · n='+str(group['2']['n']))
                    for target,r in group.items():
                        out.append(f"{target}R · {fmt(r['avg'])} / {fmt(r['ex'])} / {fmt(r['pf'])} / {r['ambiguous']}")
                out.append('/loss39 · /flow39 · /events39')
    if len(out)==1:
        out.append('Триває збір даних')
    return '\n'.join(out)
