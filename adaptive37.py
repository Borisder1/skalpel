"""BTC H1 paired five-minute persistence experiment. Uses only completed V35 rows."""
from statistics import median
from replay35 import costs,DAY,H
from paths34 import avg


def review(rows,flows):
    eligible = []
    for h in rows:
        if h['bad'] or not h['closed']:
            continue
        paths = {k:costs(p,flows) for k,p in h['arms'].items()}
        if all(v is not None for v in paths.values()):
            eligible.append((h,paths))
    c = [(h,p) for h,p in eligible if 'C' in p]
    results = [p['C'][0] for _,p in c]
    differences = [p.get('C',[0])[0]-p.get('A',[0])[0] for _,p in eligible]
    lead = [(h['t']+H-h['arms']['C']['signal'])/60000 for h,p in c if 'A' in p]
    # The later survival label must never become an early entry rule.
    matched = [p['C'][0]-p['B'][0] for h,p in c if 'B' in p]
    report = dict(hours=len(eligible),excluded=len(rows)-len(eligible),n=len(c),
        net=avg(results),stress=avg([p['C'][1] for h,p in c]),
        without_best=avg(sorted(results)[:-1]),lost=len(c)-len(lead),
        lead=round(median(lead),2) if lead else None,
        per_hour_vs_A=avg(differences),paired_B=len(matched),wait_cost_delta=avg(matched))
    groups = {}
    for tag in ('long','short','fib','flow','both'):
        def passes(h):
            arm = h['arms']['C']
            return dict(long=h['side']==1,short=h['side']==-1,fib=arm['fib'],
                        flow=arm['footprint'],both=arm['fib'] and arm['footprint'])[tag]
        selected = [p['C'][0] for h,p in c if passes(h)]
        groups[tag] = dict(n=len(selected),net=avg(selected),
            per_hour=round(sum(selected)/len(eligible),6) if eligible else None)
    report['groups'] = groups
    return report


def publish(root,rows,flows,now):
    import json
    from pathlib import Path
    root = Path(root)
    file = root/'adaptive37.json'
    first = json.loads(file.read_text())['first'] if file.exists() else (now//DAY+1)*DAY
    state = dict(first=first,time=now,recent=review(rows,flows),
                 forward=review([h for h in rows if h['t']>=first],flows))
    tmp = file.with_suffix('.tmp')
    tmp.write_text(json.dumps(state,allow_nan=False))
    tmp.replace(file)
    print('ADAPT37',json.dumps(state,separators=(',',':')),flush=True)


def show(data,stamp):
    if not data:
        return 'V37 · Очікую BTC H1.'
    def f(x):
        return '—' if x is None else f'{x:+.3f}'
    out = ['V37 · BTC H1 · 5 хв без перерви · симуляція',stamp(data['time'])]
    for name,key in [('Останні 30 діб','recent'),('Нові години у вікні','forward')]:
        x = data[key]
        out.extend([f"{name} · годин {x['hours']} · угод {x['n']} · зникли {x['lost']}",
                    f"R/угоду {f(x['net'])} · стрес 1 {f(x['stress'])} · без найкращої {f(x['without_best'])}",
                    f"Проти закриття R/год {f(x['per_hour_vs_A'])}",
                    f"Зміна через очікування на спільних входах {f(x['wait_cost_delta'])}R"])
        for tag,item in x['groups'].items():
            out.append(f"{tag} · {item['n']} · {f(item['net'])} R/угоду")
    return '\n'.join(out)
