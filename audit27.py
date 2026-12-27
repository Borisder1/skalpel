"""Read-only summaries. PnL is the ledger's reconciled closedPnl, never subtract fees twice."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from statistics import fmean, median
from threading import Lock
import json
import math

_calls = Counter()
_lock = Lock()


def attempt(provider):
    with _lock:
        _calls[provider] += 1


def usage():
    with _lock:
        return dict(_calls)


def avg(values):
    return round(fmean(values),5) if values else None


def summary(rows):
    pnl = [float(t['pnl']) for t in rows]
    if not all(map(math.isfinite,pnl)):
        raise ValueError('nonfinite pnl')
    good = [x for x in pnl if x>0]
    bad = [x for x in pnl if x<0]
    risk = [float(t['pnl'])/t['initial_risk'] for t in rows
            if (t.get('initial_risk') or 0)>0 and math.isfinite(t['initial_risk'])]
    fees = [t['fee'] for t in rows if t.get('fee') is not None]
    closed = defaultdict(list)
    for t in rows:
        if t.get('closed'):
            closed[t['closed']].append(t['pnl'])
    total = peak = dd = 0.
    for stamp in sorted(closed):
        total += math.fsum(closed[stamp])
        peak = max(peak,total)
        dd = max(dd,peak-total)
    n = len(rows)
    timed = sum(map(len,closed.values()))
    return dict(n=n,w=len(good),l=len(bad),flat=n-len(good)-len(bad),
                net=round(math.fsum(pnl),5),gross_win=round(math.fsum(good),5),
                gross_loss=round(math.fsum(bad),5),avg_win=avg(good),avg_loss=avg(bad),
                pf=round(sum(good)/-sum(bad),4) if bad else None,
                mean=avg(pnl),mean_r=avg(risk),risk_n=len(risk),
                dd=round(dd,5) if timed==n and n else None,timed=timed,
                fee_n=len(fees),known_fee=round(math.fsum(fees),5) if fees else None,
                without_best=round(math.fsum(pnl)-max(pnl),5) if n>1 else None)


def demo(rows):
    result = {'all':summary(rows)}
    groups = defaultdict(list)
    for t in rows:
        base = t['symbol'].split('/')[0]
        fx = base in ('EURUSD','GBPUSD','USDJPY')
        groups[('FX/' if fx else 'crypto/')+t['direction']].append(t)
    for key,group in groups.items():
        result[key] = summary(group)
    if len(rows)>10 and all(t.get('closed') for t in rows):
        result['last10'] = summary(sorted(rows,key=lambda t:t['closed'])[-10:])
    return result


def exits(rows):
    # Complete minutes only. A favorable excursion is not a guaranteed fill.
    pairs = [(r['pnl'],r['path']['mfe']) for r in rows if
             (r.get('path') or {}).get('state')=='done']
    losses = [m for p,m in pairs if p<0]
    return dict(measured=len(pairs),losses=len(losses),loss_after_half=sum(m>=.5 for m in losses),
                loss_after_one=sum(m>=1 for m in losses),
                loss_after_two=sum(m>=2 for m in losses),median_loss_mfe=median(losses) if losses else None)


def trials(file):
    from review20 import read
    rows = read(file,"""SELECT s.symbol,s.start,s.gate,s.side,t.result FROM samples s
        LEFT JOIN trials19 t USING(symbol,birth,side)
        ORDER BY s.start DESC,s.symbol,s.birth,s.side LIMIT 1500""")
    groups = defaultdict(list)
    counts = Counter()
    for row in reversed(rows):
        if row['result'] is None:
            counts['unresolved'] += 1
            continue
        try:
            t = json.loads(row['result'])['trials']['market']['1.65']
            if t['ambiguous'] is not False:
                counts['ambiguous'] += 1
                continue
            value = float(t['budget_r'])
            if not math.isfinite(value):
                raise ValueError()
            day = datetime.fromtimestamp(row['start']/1000,timezone.utc).date()
            groups[row['side']+'/'+row['gate']].append((day,row['symbol'],row['start'],value))
        except (ValueError,TypeError,KeyError,OverflowError,OSError):
            counts['invalid'] += 1
    stats = {}
    for key,items in groups.items():
        # One observation per symbol per eight-hour trial horizon within each group.
        free = {}
        spaced = []
        days = defaultdict(list)
        for day,symbol,start,value in items:
            if start>=free.get(symbol,0):
                free[symbol] = start+8*3600000
                spaced.append(value)
                days[day].append(value)
        values = [i[-1] for i in items]
        daily = [fmean(v) for v in days.values()]
        stats[key] = dict(n=len(items),wins=sum(v>0 for v in values),
                          mean=avg(values),spaced_n=len(spaced),spaced=avg(spaced),
                          days=len(days),positive_days=sum(x>0 for x in daily),
                          status='COLLECT' if len(spaced)<30 or len(days)<10 else 'REVIEW')
    return dict(rows=len(rows),excluded=dict(counts),groups=stats)


def render(state,cmd):
    def get(label):
        return state.get(label,{}).get('data',{})
    def val(x):
        return '—' if x is None else str(x)
    if cmd=='pnl':
        lines=['Bybit Demo · до 100 закритих за часом входу',
               state.get('PNL27',{}).get('utc','очікуємо журнал')]
        for k,r in get('PNL27').items():
            lines.extend([f"{k} · {r['n']} · + / − / 0  {r['w']} / {r['l']} / {r['flat']}",
                          f"PnL {r['net']} USDT · PF {val(r['pf'])}",
                          f"Середній + {val(r['avg_win'])} / − {val(r['avg_loss'])} USDT",
                          f"На угоду {val(r['mean'])} USDT · {val(r['mean_r'])}R ({r['risk_n']})",
                          f"Просадка за закриттями {val(r['dd'])} USDT · час {r['timed']}/{r['n']}",
                          f"Відомі комісії {val(r['known_fee'])} USDT ({r['fee_n']}/{r['n']})",
                          f"Без найкращої {val(r['without_best'])} USDT"])
        e = get('EXITS27')
        if e:
            lines.append(f"Повні M1 · виміряно {e['measured']} · зі збитком {e['losses']} · з них після +1R за ціною {e['loss_after_one']}")
        lines.append('Комісії окремо не віднімаються. Відкриті позиції виключені.')
        return '\n'.join(lines)
    if cmd=='gates':
        report=get('GATES27')
        lines=['Крипто · симуляції M1 · вхід market · тригер 1.65',
               'Зафіксований результат перевірки, не причина збитку.',
               'Рядків '+str(report.get('rows','—'))+' · виключено '+str(report.get('excluded',{}))]
        for k,r in sorted(report.get('groups',{}).items(),key=lambda x:-x[1]['n']):
            lines.append(f"{k} · {r['mean']}R ({r['n']}) · без перекриття в групі {r['spaced']}R ({r['spaced_n']}) · днів {r['days']} · {r['status']}")
        return '\n'.join(lines)
    return ('Зовнішні виклики генерації від запуску · рівень застосунку\n'+
            (str(usage()) if usage() else 'Викликів у відстежуваних функціях немає')+
            '\nБез внутрішніх повторів SDK. Вартість визначає провайдер. /ml працює локально.')
