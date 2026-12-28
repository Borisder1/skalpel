"""Private, read-only presentation of bounded research summaries."""
from datetime import datetime,timezone
import time


def fmt(x):
    return '—' if x is None else f'{x:+.4f}'


def render(cmd,state,replay,feed):
    if cmd=='risk29':
        r=state.get('RISK29',{}).get('data',{})
        if r.get('status')!='SHADOW':
            return 'V29 · немає повної історії закриттів'
        return '\n'.join(['V29 · симуляція ризику · USDT',
            'Після двох збиткових закриттів поспіль наступні входи у половинному розмірі до незбиткового закриття.',
            f"Угод {r['n']} · зменшено {r['reduced']}",
            f"Результат {r['net'][0]:+.2f} → {r['net'][1]:+.2f}",
            f"Просадка за закриттями {r['dd'][0]:.2f} → {r['dd'][1]:.2f}",
            'Лінійне масштабування без зміни ордерів.'])
    if cmd in ('v29','m5'):
        lines=['V29 · прогноз підтвердження M5 до 30 хв · '+replay.get('utc','—')]
        result=replay.get('model29')
        if not result:
            return lines[0]+' · очікуємо повний кеш'
        lines.append(f"Вікон без накладання на парі {result['spaced']} · прогнозів до входу {result['saved']}")
        for key,title in [('history','Перевірка на наступних періодах'),('forward','Записані до входу')]:
            r=result[key]
            lines.append(f"{title} · n={r['n']} · Δ Brier {fmt(r['brier_gain'])}")
            if r['eligible']:
                lines.append(f"Поріг 60% · {r['taken']}/{r['eligible']} · обрані {fmt(r['mean'])}R")
                lines.append(f"База {fmt(r['base'])}R · Δ з пропусками {fmt(r['delta'])}R")
                lines.append(f"Режими · n={r['policy_n']} · Δ {fmt(r['policy_delta'])}R")
        lines.extend(['Додатна Δ Brier означає меншу похибку прогнозу підтвердження.',
            'M1 · 8 год · симуляція. /flow · /fxcost · /risk29 · /forward'])
        return '\n'.join(lines)
    if not feed:
        return 'V29 · очікуємо публічний потік'
    stamp=feed['asof']
    ok=feed['connected'] and 0<=time.time()-stamp/1000<=150
    lines=['V29 · '+datetime.fromtimestamp(stamp/1000,timezone.utc).strftime('%d.%m %H:%M UTC')+
           (' · підключено' if ok else ' · немає свіжого потоку')]
    if cmd=='fxcost':
        lines+=['FX · 24 год · сесії Лондона і Нью-Йорка · б.п.',
                'Поточний спред / медіана / сценарій входу й виходу']
        for k,r in feed['fx'].items():
            lines.append(f"{k[:-4]} · {r['n']} · {fmt(r['now'] if ok else None)} / {fmt(r['median'])} / {fmt(r['scenario'])}")
            lines.append('Оцінка funding за період '+fmt(r['funding'] if ok else None))
        checks=state.get('FX22',{}).get('data',{})
        for symbol in feed['fx']:
            sessions=[r for k,r in checks.items() if k.startswith(symbol+'/') and not k.endswith('/OFF')]
            n=sum(r['n'] for r in sessions)
            if n:
                lines.append(f"{symbol[:-4]} · за 7 днів у сесіях відсіяно за спредом {sum(r['reasons'].get('SPREAD',0) for r in sessions)}/{n}")
        lines.append('Сценарій = медіана спреду + 2 × (5,5 комісія + 1 ковзання). Без funding. Тариф оцінний.')
    else:
        lines+=['Поточні 5 хв · дельта обсягу в монетах · дисбаланс від −1 до +1',
                f"Вікна без відомих розривів за добу {feed['continuous']}/{feed['samples']} · збоїв від запуску {feed['interruptions']}"]
        if ok:
            for k,r in feed['crypto'].items():
                lines.append(f"{k} · {r['n']} угод · ΔV {fmt(r['cvd'])} · дисбаланс {fmt(r['delta'])}")
                lines.append(f"CVD за 1 год {fmt(r.get('cvd_1h'))} · OI {fmt(r.get('oi'))} · 1 год {fmt(r['oi_1h_pct'])}% · funding {fmt(r.get('funding'))} б.п.")
        lines.append('Часткове вікно. Пропущені угоди не відновлюються.')
    return '\n'.join(lines)
