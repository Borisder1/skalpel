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
