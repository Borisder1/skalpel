from datetime import datetime


def ask_kimi_reflection(trades_context: str) -> dict:
    """
    V17.0 Дієвий локальний квантовий аналізатор серій збитків (0 мс, 0 RAM).
    Не просто пише текст, а повертає реальні директиви охолодження напрямку (block_direction, cooldown_sec, threshold_bump).
    """
    ctx = str(trades_context or "")
    shorts = ctx.count("SHORT")
    longs = ctx.count("LONG")
    block_dir = None
    cooldown_sec = 0
    thresh_bump = 0.03

    if shorts >= 3:
        block_dir = "SHORT"
        cooldown_sec = 5400  # 90 хв паузи на SHORT при шорт-сквізі
        thresh_bump = 0.04
        rec = "3+ стопи на SHORT: ринок відкуповує дно. Активовано 90-хвилинний блок нових SHORT та підвищено поріг Score +4%."
        regime = "SHORT_SQUEEZE / BOUNCE"
    elif longs >= 3:
        block_dir = "LONG"
        cooldown_sec = 5400  # 90 хв паузи на LONG при зливі ринку
        thresh_bump = 0.04
        rec = "3+ стопи на LONG: ринок під тиском продавців. Активовано 90-хвилинний блок нових LONG та підвищено поріг Score +4%."
        regime = "RESISTANCE_REJECTION"
    else:
        cooldown_sec = 2700
        thresh_bump = 0.05
        rec = "Пилкоподібний боковик (CHOP). Активовано підвищення порогу Score +5% на 45 хвилин."
        regime = "CHOP"

    print(f"[{datetime.now()}] 🧠 Дієва Quant-рефлексія V17.0: {regime} | block={block_dir} ({cooldown_sec}s) | +thresh={thresh_bump}")
    return {
        "regime": regime,
        "reasoning": "Аналіз виконано локальним ядром V17.0.",
        "recommendation": rec,
        "block_direction": block_dir,
        "cooldown_sec": cooldown_sec,
        "threshold_bump": thresh_bump,
    }


def persistent_guard(conn, stats, now):
    """Reuse absolute expiries, including expired ones. One decision per closing trade.

    Scanner is the single writer under the service's process lock. Preserve
    outstanding directional pauses across a win, restart or change of direction.
    """
    import json
    import math
    row = conn.execute("SELECT value FROM runtime WHERE name='reflection193'").fetchone()
    state = json.loads(row[0]) if row else dict(
        last=None, until={'LONG':0.,'SHORT':0.}, bump={'val':0.,'until':0.})
    if not all(math.isfinite(x) and x>=0 for x in [
            state['until']['LONG'],state['until']['SHORT'],state['bump']['val'],state['bump']['until']]):
        raise ValueError('invalid reflection state')
    trades = stats['trades']
    if not trades:
        return state,None
    latest=trades[-1]
    key=[stats['total_trades'],latest['time'],latest['symbol'],latest['direction']]
    if key==state['last']:
        return state,None
    directions=[]
    for trade in reversed(trades):
        if float(trade['pnl'])>=0:
            break
        if trade['direction'] not in ('SHORT','LONG'):
            raise ValueError('invalid trade direction')
        directions.append(trade['direction'])
    signal=None
    if len(directions)>=3:
        signal=ask_kimi_reflection(' '.join(directions))
        signal['losses']=len(directions)
        direction=signal['block_direction']
        expiry=now+signal['cooldown_sec']
        if direction:
            state['until'][direction]=max(state['until'][direction],expiry)
        state['bump']=dict(val=signal['threshold_bump'],until=expiry)
    state['last']=key
    conn.execute("INSERT OR REPLACE INTO runtime(name,value,updated) VALUES('reflection193',?,?)",
                 (json.dumps(state,allow_nan=False),now))
    return state,signal
