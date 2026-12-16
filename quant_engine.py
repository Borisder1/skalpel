"""
Квантове Ядро (Quantitative Scoring Engine)
============================================
Локальний математичний модуль для миттєвої оцінки якості торгових сигналів.
Замінює зовнішній NVIDIA AI — працює за 0ms, без API, без таймаутів.

Оцінює кожен сигнал по 8 зважених факторах та повертає score 0.0-1.0.
Підтримує самонавчання: аналізує WIN/LOSS угоди і коригує ваги.
"""

import json
import os
import math
import time
import requests
from datetime import datetime
from news_oracle import get_news_sentiment

# Файл для збереження оптимізованих ваг
# Persistent Disk для збереження навчених ваг AI
_data_dir = "/data" if os.path.isdir("/data") else os.path.dirname(os.path.abspath(__file__))
WEIGHTS_FILE = os.path.join(_data_dir, "quant_weights.json")

# Кеш для макроекономічних показників (DXY, Crude Oil, Gold)
MACRO_CACHE = {
    "data": None,
    "last_fetched": 0.0
}

# V14.3: Інституційно збалансовані ваги (захист структури та R:R від виродження)
DEFAULT_WEIGHTS = {
    "smc_structure":    0.20,   # SMC структурна конфлюенція (BOS/CHoCH/OB)
    "htf_confluence":   0.18,   # HTF конфлюенція (4H/1H тренд)
    "rr_quality":       0.16,   # Risk:Reward якість
    "adx_strength":     0.12,   # ADX сила тренду
    "volume_confirm":   0.10,   # Об'єм підтвердження
    "fvg_size":         0.08,   # FVG розмір
    "impulse_quality":  0.06,   # Імпульс / Ретест свічки
    "session_quality":  0.04,   # Якість торгової сесії
    "macro_confluence": 0.03,   # Макро конфлюенція
    "news_sentiment":   0.03,   # Новинний / USD макро-фон
}

CALIBRATION_VERSION = "V17_0_R_EMPIRICAL"

# Кеш емпіричної пам'яті з SQLite (оновлюється раз на 60 сек, <40 KB RAM)
_EMPIRICAL_CACHE = {
    "ts": 0.0,
    "by_coin": {},
    "by_pattern": {},
    "by_regime_dir": {},
    "global_avg_r": 0.0,
}

# V14.3: Індивідуальні нижні межі для ключових структурних факторів, щоб самонавчання ніколи не обнулило базу SMC
CORE_WEIGHT_FLOORS = {
    "smc_structure": 0.14,
    "htf_confluence": 0.13,
    "rr_quality": 0.12,
    "adx_strength": 0.08,
    "volume_confirm": 0.07,
}
WEIGHT_MIN = 0.03   # Мінімум 3% для другорядних факторів
WEIGHT_MAX = 0.24   # Максимум 24% — жоден фактор не монополізує оцінку


def _enforce_weight_bounds(weights: dict) -> dict:
    """V14.3: Примусово тримає інституційні мінімуми для ядра SMC та нормалізує суму до 1.0."""
    merged = DEFAULT_WEIGHTS.copy()
    for k, v in (weights or {}).items():
        if k in merged:
            merged[k] = float(v)
    for k in merged:
        floor = CORE_WEIGHT_FLOORS.get(k, WEIGHT_MIN)
        merged[k] = max(floor, min(WEIGHT_MAX, merged[k]))
    total = sum(merged.values())
    if total > 0:
        merged = {k: v / total for k, v in merged.items()}
    return merged


import db_logger

def _load_model_state() -> tuple[dict, float, dict]:
    """Завантажує ваги, адаптивний score_bias та статистику навчання V17.0."""
    if os.path.exists(WEIGHTS_FILE):
        try:
            with open(WEIGHTS_FILE, "r") as f:
                data = json.load(f)
            if data.get("calibration_version") == CALIBRATION_VERSION:
                w = _enforce_weight_bounds(data.get("weights", DEFAULT_WEIGHTS))
                bias = float(max(-0.16, min(0.05, float(data.get("score_bias", 0.0)))))
                return w, bias, (data.get("stats") or {})
        except Exception:
            pass

    clean_w = _enforce_weight_bounds(DEFAULT_WEIGHTS.copy())
    init_stats = {"total_learned": 0, "wins_learned": 0, "losses_learned": 0, "avg_r_ema": 0.0, "type": CALIBRATION_VERSION}
    try:
        _save_weights(clean_w, init_stats, score_bias=0.0)
        print(f"[QuantEngine] ✅ Виконано чисту інституційну калібровку ваг {CALIBRATION_VERSION}")
    except Exception:
        pass
    return clean_w, 0.0, init_stats


def _load_weights() -> dict:
    """Сумісний гетер ваг для API Веб-Терміналу."""
    w, _, _ = _load_model_state()
    return w


def _save_weights(weights: dict, stats: dict = None, score_bias: float = 0.0):
    """Зберігає оптимізовані ваги та адаптивний score_bias у файл і AI Memory (DB)."""
    data = {
        "calibration_version": CALIBRATION_VERSION,
        "weights": weights,
        "score_bias": round(float(score_bias), 5),
        "updated_at": datetime.now().isoformat(),
        "stats": stats or {},
    }
    temp = WEIGHTS_FILE + ".tmp"
    with open(temp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(temp, WEIGHTS_FILE)
    
    try:
        report = f"V17 R-Learning: learned={stats.get('total_learned', 0)} | bias={score_bias:+.3f} | ema_R={stats.get('avg_r_ema', 0.0):+.2f}R"
        db_logger.save_ai_memory("LEARNING", weights, "UNKNOWN", float(stats.get("avg_r_ema", 0.0)), report)
    except Exception as e:
        print(f"[QuantEngine] Помилка збереження в AI Memory: {e}")


def _sigmoid(x: float, center: float = 0.5, steepness: float = 10.0) -> float:
    """Сігмоїдне згладжування для плавних переходів."""
    try:
        return 1.0 / (1.0 + math.exp(-steepness * (x - center)))
    except OverflowError:
        return 0.0 if x < center else 1.0


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


# ─── ФАКТОРИ ОЦІНКИ ────────────────────────────────────────────

def _score_rr_quality(entry: float, sl: float, tp1: float, tp2: float, direction: str) -> float:
    """Оцінює якість Risk:Reward."""
    if direction == "LONG":
        risk = max(entry - sl, 1e-10)
        reward1 = tp1 - entry
        reward2 = tp2 - entry
    else:
        risk = max(sl - entry, 1e-10)
        reward1 = entry - tp1
        reward2 = entry - tp2

    rr1 = reward1 / risk
    rr2 = reward2 / risk

    # V16.0: Калібровано під TradingView Ruler 1:3.0 (TP1) та 1:4.8 (TP2)
    score1 = _clamp(rr1 / 3.0)          # 3.0R → 1.0
    score2 = _clamp(rr2 / 4.8)          # 4.8R → 1.0
    return _clamp(score1 * 0.45 + score2 * 0.55)


def _score_volume(rel_vol: float, vol_threshold: float) -> float:
    """Оцінює підтвердження об'ємом."""
    if rel_vol <= 0:
        return 0.0
    # rel_vol = 1.0 = середній, 2.0 = подвійний
    ratio = rel_vol / max(vol_threshold, 0.1)
    return _clamp(_sigmoid(ratio, center=1.0, steepness=3.0))


def _score_adx(adx_value: float, adx_threshold: float) -> float:
    """Оцінює силу тренду через ADX."""
    if adx_value <= 0 or math.isnan(adx_value):
        return 0.0
    # V10.2: Покращений діапазон (швидше росте до 1.0)
    excess = adx_value - adx_threshold
    if excess < 0:
        return _clamp(0.3 + 0.3 * (adx_value / max(adx_threshold, 1)))
    # excess 0-20 → 0.6-1.0 (швидше ніж /40)
    return _clamp(0.6 + excess / 25.0)


def _score_fvg_size(fvg_size_atr: float, fvg_min: float) -> float:
    """Оцінює розмір FVG відносно ATR."""
    if fvg_size_atr <= 0:
        return 0.0
    ratio = fvg_size_atr / max(fvg_min, 0.01)
    return _clamp(_sigmoid(ratio, center=1.0, steepness=4.0))


def _score_htf_confluence(is_htf_aligned: bool, direction: str, is_htf_bullish: bool, is_htf_bearish: bool) -> float:
    """Оцінює конфлюенцію з HTF трендом."""
    if direction == "LONG" and is_htf_bullish:
        return 1.0
    elif direction == "SHORT" and is_htf_bearish:
        return 1.0
    elif (direction == "LONG" and is_htf_bearish) or (direction == "SHORT" and is_htf_bullish):
        return 0.1  # Проти HTF тренду = дуже слабкий сигнал
    return 0.4  # Нейтральний HTF


def _score_session(session: str) -> float:
    """Оцінює якість торгової сесії."""
    session_scores = {
        "London": 0.9,
        "NewYork": 1.0,
        "LondonNewYork": 1.0,
        "Tokyo": 0.65,
        "Sydney": 0.55,
        "Asia": 0.65,    # V10.2: FIX — calc_sessions() повертає "Asia", не "Tokyo"
        "Off": 0.5,
    }
    return session_scores.get(session, 0.5)


def _score_smc_structure(bos_aligned: bool, choch_aligned: bool, ob_aligned: bool, fvg_naked: bool) -> float:
    """Оцінює якість SMC структури."""
    import feature_manager
    score = 0.0
    
    if feature_manager.manager.is_enabled("smc_quality_grading"):
        # Phase 7.1: Advanced Grading A+/A/B/C
        if bos_aligned and ob_aligned and fvg_naked:
            score += 0.45  # A: Full setup
        elif choch_aligned and fvg_naked:
            score += 0.40
        else:
            if bos_aligned: score += 0.30
            if choch_aligned: score += 0.25
            if ob_aligned: score += 0.20
            if fvg_naked: score += 0.15
        # 1.2x multiplier for sweep + choch combo if implemented
    else:
        # Standard grading
        if bos_aligned:
            score += 0.35
        if choch_aligned:
            score += 0.25
        if ob_aligned:
            score += 0.25
        if fvg_naked:
            score += 0.15
            
    return _clamp(score)


def _score_impulse(is_impulse: bool, body_to_atr_ratio: float, setup_type: str = "", pinbar_aligned: bool = False, sweep_aligned: bool = False) -> float:
    """V17.0: Високо оцінює підтверджені патерни (Pin-Bar Retest, Zone Retest, Sweep Reversal), не штрафуючи ретести!"""
    st = str(setup_type or "").upper()
    if "PINBAR" in st or (pinbar_aligned and "RETEST" in st):
        return 0.94
    if "SWEEP" in st or (sweep_aligned and is_impulse):
        return 0.92
    if "RETEST" in st:
        return 0.86
    if pinbar_aligned or sweep_aligned:
        return 0.84
    if not is_impulse:
        return 0.55
    return _clamp(0.62 + body_to_atr_ratio * 0.22)


# ─── МАКРО-КОНФЛЮЕНЦІЯ (Correlation) ──────────────────────────

def get_macro_context() -> dict:
    """Отримує макроекономічний контекст з Yahoo Finance із кешуванням на 10 хвилин."""
    now = time.time()
    if MACRO_CACHE["data"] and (now - MACRO_CACHE["last_fetched"] < 600):
        return MACRO_CACHE["data"]

    headers = {"User-Agent": "Mozilla/5.0"}
    assets = {
        "DXY": "DX-Y.NYB",
        "Oil": "CL=F",
        "Gold": "GC=F",
        "BTC": "BTC-USD"
    }
    
    result_data = {}
    for name, ticker in assets.items():
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=5d&interval=1h"
        try:
            r = requests.get(url, headers=headers, timeout=5)
            data = r.json()
            res = data.get("chart", {}).get("result")
            if res:
                quotes = res[0]["indicators"]["quote"][0]
                closes = [c for c in quotes.get("close", []) if c is not None]
                if len(closes) >= 2:
                    current_price = closes[-1]
                    sma = sum(closes) / len(closes)
                    trend = "BULL" if current_price > sma else "BEAR"
                    result_data[name] = trend
                else:
                    result_data[name] = "NEUTRAL"
            else:
                result_data[name] = "NEUTRAL"
        except Exception:
            result_data[name] = "NEUTRAL"
            
    MACRO_CACHE["data"] = result_data
    MACRO_CACHE["last_fetched"] = now
    return result_data


def _score_macro_confluence(direction: str) -> float:
    """Оцінює макро-кореляцію (DXY, Oil, Gold) залежно від напрямку."""
    macro = get_macro_context()
    dxy = macro.get("DXY", "NEUTRAL")
    oil = macro.get("Oil", "NEUTRAL")
    gold = macro.get("Gold", "NEUTRAL")
    
    score = 0.0
    
    # 1. DXY (вага 40%): Слабкий DXY = Bullish для BTC
    if direction == "LONG":
        if dxy == "BEAR": score += 0.4
        elif dxy == "NEUTRAL": score += 0.2
    else:
        if dxy == "BULL": score += 0.4
        elif dxy == "NEUTRAL": score += 0.2
        
    # 2. Нафта (вага 30%): Падіння нафти = дефляційний імпульс (Bullish)
    if direction == "LONG":
        if oil == "BEAR": score += 0.3
        elif oil == "NEUTRAL": score += 0.15
    else:
        if oil == "BULL": score += 0.3
        elif oil == "NEUTRAL": score += 0.15
        
    # 3. Золото (вага 30%): Ріст золота = захист від девальвації (Bullish для крипти як цифрового золота)
    if direction == "LONG":
        if gold == "BULL": score += 0.3
        elif gold == "NEUTRAL": score += 0.15
    else:
        if gold == "BEAR": score += 0.3
        elif gold == "NEUTRAL": score += 0.15
        
    # 4. BTC Market Neutrality
    btc = macro.get("BTC", "NEUTRAL")
    if direction == "LONG" and btc == "BEAR":
        score *= 0.3  # V10.2: Мультиплікатор замість від'ємного штрафу (не йде в мінус)
    elif direction == "SHORT" and btc == "BULL":
        score *= 0.5
    
    return _clamp(score)  # V10.2: Гарантовано 0.0-1.0 (без негативу)



def _refresh_empirical_cache():
    """Оновлює 60-секундний кеш R-очікування по монетах, патернах та режимах (Реальні 1.0x + Віртуальні 0.40x)."""
    now = time.time()
    if (now - _EMPIRICAL_CACHE["ts"]) < 60.0:
        return
    _EMPIRICAL_CACHE["ts"] = now
    by_coin = {}
    by_pat = {}
    by_reg = {}
    tot_w = 0.0
    tot_wr = 0.0
    try:
        with db_logger.get_db_conn() as conn:
            rows = conn.execute(
                """
                SELECT symbol, direction, status, pnl, factors_snapshot, initial_risk
                FROM trades
                WHERE status IN ('WIN', 'LOSS', 'VIRTUAL_WIN', 'VIRTUAL_LOSS')
                  AND pnl IS NOT NULL AND initial_risk > 0 AND confirmed=1
                ORDER BY id DESC LIMIT 180
                """
            ).fetchall()
        for sym, direc, st, pnl, f_str, initial_risk in rows:
            w = 1.0 if st in ("WIN", "LOSS") else 0.40
            r_val = max(-1.5, min(5.0, float(pnl or 0.0) / initial_risk))
            tot_w += w
            tot_wr += w * r_val

            c_acc = by_coin.setdefault(sym, [0.0, 0.0])
            c_acc[0] += w
            c_acc[1] += w * r_val

            s_type = ""
            reg = ""
            if f_str:
                try:
                    fd = json.loads(f_str)
                    if isinstance(fd, dict):
                        s_type = str(fd.get("_setup_type") or "")
                        reg = str(fd.get("_btc_regime") or "")
                except Exception:
                    pass
            if s_type:
                p_acc = by_pat.setdefault((direc, s_type), [0.0, 0.0])
                p_acc[0] += w
                p_acc[1] += w * r_val
            if reg:
                r_acc = by_reg.setdefault((direc, reg), [0.0, 0.0])
                r_acc[0] += w
                r_acc[1] += w * r_val
    except Exception:
        pass

    _EMPIRICAL_CACHE["by_coin"] = by_coin
    _EMPIRICAL_CACHE["by_pattern"] = by_pat
    _EMPIRICAL_CACHE["by_regime_dir"] = by_reg
    _EMPIRICAL_CACHE["global_avg_r"] = (tot_wr / tot_w) if tot_w > 0 else 0.0


def _get_empirical_memory_adjustment(symbol: str, direction: str, setup_type: str = "", btc_regime: str = "") -> tuple[float, str]:
    """
    V17.0 Справжня Емпірична Пам'ять (Real + Night Virtual Expectancy):
    - Враховує не голий % дрібних плюсів (+$5), а реальне математичне очікування в R (pnl / initial_risk)!
    - Штрафує збиткові монети вже після 2 стопів (або серії нічних VIRTUAL_LOSS) на -0.10..-0.18!
    - Підсилює патерни та монети з позитивним R-очікуванням (+0.04..+0.06).
    """
    _refresh_empirical_cache()
    adj = 0.0
    notes = []

    if symbol and symbol in _EMPIRICAL_CACHE["by_coin"]:
        w_sum, r_sum = _EMPIRICAL_CACHE["by_coin"][symbol]
        avg_r = r_sum / max(w_sum, 1e-6)
        if w_sum >= 1.8 and avg_r <= -0.45:
            pen = -0.16 if avg_r <= -0.75 else -0.11
            adj += pen
            notes.append(f"⚠️ Монета {avg_r:+.2f}R")
        elif w_sum >= 2.4 and avg_r >= 0.45:
            adj += 0.04
            notes.append(f"🏆 Монета {avg_r:+.2f}R")

    if setup_type and (direction, setup_type) in _EMPIRICAL_CACHE["by_pattern"]:
        w_sum, r_sum = _EMPIRICAL_CACHE["by_pattern"][(direction, setup_type)]
        avg_r = r_sum / max(w_sum, 1e-6)
        if w_sum >= 4.0 and avg_r <= -0.35:
            adj -= 0.08
            notes.append(f"⚠️ Патерн {setup_type} {avg_r:+.2f}R")
        elif w_sum >= 4.0 and avg_r >= 0.35:
            adj += 0.04
            notes.append(f"🎯 Патерн {setup_type} {avg_r:+.2f}R")

    if btc_regime and (direction, btc_regime) in _EMPIRICAL_CACHE["by_regime_dir"]:
        w_sum, r_sum = _EMPIRICAL_CACHE["by_regime_dir"][(direction, btc_regime)]
        avg_r = r_sum / max(w_sum, 1e-6)
        if w_sum >= 6.0 and avg_r <= -0.40:
            adj -= 0.06

    adj = max(-0.24, min(0.08, adj))
    note_str = (" | " + " · ".join(notes)) if notes else ""
    return adj, note_str

# ─── ГОЛОВНА ФУНКЦІЯ СКОРИНГУ ──────────────────────────────────

def score_setup(
    # Ціни сетапу
    entry: float,
    sl: float,
    tp1: float,
    tp2: float,
    direction: str,
    # Технічні дані з RacerBar
    adx: float = 0.0,
    adx_threshold: float = 12.0,
    rel_vol: float = 0.0,
    vol_threshold: float = 0.7,
    fvg_size_atr: float = 0.0,
    fvg_min: float = 0.08,
    atr: float = 0.0,
    # SMC/HTF дані
    is_htf_bullish: bool = False,
    is_htf_bearish: bool = False,
    session: str = "Off",
    bos_bull: bool = False,
    bos_bear: bool = False,
    choch_bull: bool = False,
    choch_bear: bool = False,
    ob_active: bool = False,
    bull_fvg: bool = False,
    bear_fvg: bool = False,
    is_impulse_bull: bool = False,
    is_impulse_bear: bool = False,
    # Додатково
    symbol: str = "",
    key_zones: dict = None,
    setup_type: str = "",
    btc_regime: str = "",
    pinbar_aligned: bool = False,
    sweep_aligned: bool = False,
) -> dict:
    """
    V17.0: Оцінює сетап за 10 факторами + адаптивний score_bias + Емпірична R-пам'ять монет і патернів з SQLite.
    """
    weights, score_bias, _ = _load_model_state()

    is_long = direction == "LONG"
    bos_aligned = bos_bull if is_long else bos_bear
    choch_aligned = choch_bull if is_long else choch_bear
    fvg_naked = bull_fvg if is_long else bear_fvg
    is_impulse = is_impulse_bull if is_long else is_impulse_bear
    
    news = get_news_sentiment(symbol)
    news_score = 0.5
    if is_long and news["status"] == "BULLISH": news_score = 1.0
    elif not is_long and news["status"] == "BEARISH": news_score = 1.0
    elif is_long and news["status"] == "BEARISH": news_score = 0.1
    elif not is_long and news["status"] == "BULLISH": news_score = 0.1
    
    body_to_atr = 0.8 if is_impulse else 0.45

    factors = {
        "rr_quality":       _score_rr_quality(entry, sl, tp1, tp2, direction),
        "volume_confirm":   _score_volume(rel_vol, vol_threshold),
        "adx_strength":     _score_adx(adx, adx_threshold),
        "fvg_size":         _score_fvg_size(fvg_size_atr, fvg_min),
        "htf_confluence":   _score_htf_confluence(True, direction, is_htf_bullish, is_htf_bearish),
        "session_quality":  _score_session(session),
        "smc_structure":    _score_smc_structure(bos_aligned, choch_aligned or sweep_aligned, ob_active, fvg_naked),
        "impulse_quality":  _score_impulse(is_impulse, body_to_atr, setup_type=setup_type, pinbar_aligned=pinbar_aligned, sweep_aligned=sweep_aligned),
        "macro_confluence": _score_macro_confluence(direction),
        "news_sentiment":   news_score,
    }

    total_score = sum(factors[k] * weights.get(k, 0.0) for k in factors) + score_bias
    
    # Стриманий бонус конфлюенції (без штучного роздування всіх оцінок до 0.95)
    high_factors = sum(1 for v in factors.values() if v >= 0.85)
    if high_factors >= 7:
        total_score += 0.03
    elif high_factors >= 5:
        total_score += 0.015
        
    aff_bonus, aff_note = _get_empirical_memory_adjustment(symbol, direction, setup_type=setup_type, btc_regime=btc_regime)
    mtf_bonus = 0.0
    mtf_note = ""
    if setup_type:
        mtf_note += f" | 🧩 {setup_type}"
    if isinstance(key_zones, dict):
        pd_zone = key_zones.get("pd_zone", "EQUILIBRIUM")
        aligned_cnt = int(key_zones.get("mtf_bull_count", 3) if is_long else key_zones.get("mtf_bear_count", 3))
        if aligned_cnt >= 4:
            mtf_bonus += 0.025
            mtf_note += f" | 🧭 MTF {aligned_cnt}/5"
        elif aligned_cnt <= 2:
            mtf_bonus -= 0.08
            mtf_note += f" | ⚠️ MTF слабкий ({aligned_cnt}/5)"
        if (is_long and pd_zone == "DISCOUNT") or (not is_long and pd_zone == "PREMIUM"):
            mtf_bonus += 0.025
            mtf_note += f" | 🎯 {pd_zone}"
    total_score = _clamp(total_score + aff_bonus + mtf_bonus)

    # Вердикт
    if total_score >= 0.70:  # V10.2: калібрований поріг
        verdict = "AUTO_EXECUTE"
    elif total_score >= 0.40:
        verdict = "MANUAL_CONFIRM"
    else:
        verdict = "SKIP"

    # Генеруємо rationale
    top_factors = sorted(factors.items(), key=lambda x: x[1], reverse=True)[:3]
    weak_factors = sorted(factors.items(), key=lambda x: x[1])[:2]
    
    factor_names_ua = {
        "rr_quality": "R:R",
        "volume_confirm": "Об'єм",
        "adx_strength": "ADX тренд",
        "fvg_size": "FVG",
        "htf_confluence": "HTF конфлюенція",
        "session_quality": "Сесія",
        "smc_structure": "SMC структура",
        "impulse_quality": "Імпульс",
        "macro_confluence": "Макро тренд",
    }
    
    strong = ", ".join(f"{factor_names_ua.get(k, k)}={v:.0%}" for k, v in top_factors)
    weak = ", ".join(f"{factor_names_ua.get(k, k)}={v:.0%}" for k, v in weak_factors)
    
    rationale = f"Score {total_score:.0%} | Сильні: {strong} | Слабкі: {weak}{aff_note}{mtf_note}"

    factors_out = {k: round(v, 4) for k, v in factors.items()}
    factors_out["_predicted_score"] = round(total_score, 4)
    if setup_type:
        factors_out["_setup_type"] = str(setup_type)
    if btc_regime:
        factors_out["_btc_regime"] = str(btc_regime)

    return {
        "score": round(total_score, 4),
        "factors": factors_out,
        "verdict": verdict,
        "rationale": rationale,
    }


# ─── САМОНАВЧАННЯ (V17.0 R-MULTIPLE ONLINE CALIBRATION) ────────

def learn_from_trade(factors_snapshot: dict, outcome: str, pnl: float, is_virtual: bool = False, *, initial_risk: float):
    """
    V17.0 Чесне самонавчання за R-мультиплікатором (pnl / initial_risk), а не фейковим ярликом WIN на +$3:
    - Коригує як ваги факторів, так і адаптивний зсув score_bias [-0.16, +0.05].
    - Враховує нічні віртуальні угоди з вагою 0.40x, а реальні Bybit угоди з вагою 1.0x.
    """
    if not math.isfinite(initial_risk) or initial_risk <= 0 or not math.isfinite(pnl):
        raise ValueError("Invalid training sample")
    weights, score_bias, stats = _load_model_state()
    snap = factors_snapshot or {}

    r_mult = max(-1.5, min(5.0, float(pnl or 0.0) / initial_risk))
    # Цільова корисність: -1.0R -> 0.18 | +0.05R (мікро-Б/У +$4) -> 0.47 (НЕ перемога!) | +2.5R -> 0.96
    target_utility = _sigmoid(r_mult, center=0.15, steepness=1.35)
    pred_score = float(snap.get("_predicted_score", 0.76))
    err = target_utility - pred_score

    sample_w = 0.40 if is_virtual else 1.00
    lr_w = 0.016 * sample_w
    lr_b = 0.020 * sample_w

    for factor_name, factor_val in snap.items():
        if factor_name.startswith("_") or factor_name not in weights:
            continue
        centered = float(factor_val) - 0.52
        target_prior = DEFAULT_WEIGHTS.get(factor_name, 0.10)
        weights[factor_name] += lr_w * err * centered + 0.04 * lr_w * (target_prior - weights[factor_name])

    weights = _enforce_weight_bounds(weights)
    score_bias = max(-0.16, min(0.05, score_bias + lr_b * err + 0.03 * lr_b * (0.0 - score_bias)))
    # Інвалідуємо кеш емпіричної пам'яті, щоб нова угода одразу враховувалась у наступному циклі
    _EMPIRICAL_CACHE["ts"] = 0.0

    prev_ema = float(stats.get("avg_r_ema", 0.0))
    stats["avg_r_ema"] = round(prev_ema + (r_mult - prev_ema) * .08 * sample_w, 4)
    stats["total_learned"] = int(stats.get("total_learned", 0)) + 1
    if is_virtual:
        stats["virtual_trades_learned"] = int(stats.get("virtual_trades_learned", 0)) + 1
    else:
        stats["real_trades_learned"] = int(stats.get("real_trades_learned", 0)) + 1
    stats["wins_learned"] = int(stats.get("wins_learned", 0)) + (1 if r_mult >= 0.35 else 0)
    stats["losses_learned"] = int(stats.get("losses_learned", 0)) + (1 if r_mult < 0.0 else 0)
    stats["last_learn"] = datetime.now().isoformat()

    _save_weights(weights, stats, score_bias=score_bias)
    mode_tag = "VIRTUAL" if is_virtual else "REAL"
    print(f"[QuantEngine] 🧠 R-Навчання ({mode_tag}): PnL={pnl:+.2f}$ ({r_mult:+.2f}R) | bias={score_bias:+.3f} | ema={stats['avg_r_ema']:+.2f}R ({stats['total_learned']} угод)")

def optimize_weights_from_history(limit: int = 500):
    """
    Batch optimization of weights using historical trades.
    """
    db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "trades_history.db")
    if not os.path.exists(db_path):
        print("[QuantEngine] ❌ БД не знайдено для оптимізації.")
        return
        
    import sqlite3
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    cursor.execute("""
        SELECT pnl, factors_snapshot 
        FROM trades 
        WHERE status IN ('CLOSED', 'VIRTUAL_CLOSED')
          AND factors_snapshot IS NOT NULL
        ORDER BY id DESC LIMIT ?
    """, (limit,))
    
    trades = cursor.fetchall()
    conn.close()
    
    if not trades:
        print("[QuantEngine] ⚠️ Немає історії для оптимізації.")
        return
        
    weights = _load_weights()
    wins = 0
    losses = 0
    
    # Prepare data for MLPRegressor
    import numpy as np
    try:
        from sklearn.neural_network import MLPRegressor
    except ImportError:
        print("[QuantEngine] ⚠️ scikit-learn не знайдено, використовується лінійна оптимізація.")
        MLPRegressor = None

    X = []
    y = []
    factor_names = list(weights.keys())

    for row in trades:
        try:
            pnl = float(row['pnl'])
            factors = json.loads(row['factors_snapshot'])
            if not factors: continue
            
            outcome = "WIN" if pnl > 0 else "LOSS"
            if outcome == "WIN": wins += 1
            else: losses += 1
            
            # Vectorize features
            vec = [float(factors.get(name, 0.5)) for name in factor_names]
            X.append(vec)
            y.append(1.0 if outcome == "WIN" else 0.0)
            
        except Exception:
            continue

    if MLPRegressor and len(X) > 50:
        # Neural Network Optimization
        X_arr = np.array(X)
        y_arr = np.array(y)
        
        # Train lightweight MLP
        model = MLPRegressor(hidden_layer_sizes=(16, 8), max_iter=500, random_state=42)
        model.fit(X_arr, y_arr)
        
        # Infer weights via feature permutation/probing
        baseline = np.full((1, len(factor_names)), 0.5)
        base_pred = model.predict(baseline)[0]
        
        new_weights = {}
        for i, f_name in enumerate(factor_names):
            probe = baseline.copy()
            probe[0, i] = 1.0
            pred = model.predict(probe)[0]
            # How much does maximizing this factor increase probability of win?
            importance = max(0.01, pred - base_pred)
            new_weights[f_name] = importance
            
        # Normalize extracted weights
        total_imp = sum(new_weights.values())
        if total_imp > 0:
            weights = {k: v / total_imp for k, v in new_weights.items()}
        print(f"[QuantEngine] 🧠 Навчання через Neural Network завершено.")
    else:
        # Fallback to linear if no sklearn or not enough data
        lr = 0.01
        for row in trades:
            try:
                pnl = float(row['pnl'])
                factors = json.loads(row['factors_snapshot'])
                if not factors: continue
                outcome = "WIN" if pnl > 0 else "LOSS"
                for f_name, f_score in factors.items():
                    if f_name not in weights: continue
                    if outcome == "WIN":
                        if f_score > 0.6: weights[f_name] += lr * f_score
                        elif f_score < 0.3: weights[f_name] -= lr * 0.5
                    else:
                        if f_score > 0.6: weights[f_name] -= lr * 0.3
                        elif f_score < 0.3: weights[f_name] += lr * 0.2
            except Exception: pass
            
        # Normalize
    for k in weights: weights[k] = max(0.02, weights[k])
    total = sum(weights.values())
    weights = {k: v / total for k, v in weights.items()}
    
    stats = {
        "total_learned": len(trades),
        "wins_learned": wins,
        "losses_learned": losses,
        "last_learn": datetime.now().isoformat(),
        "type": "BATCH_OPTIMIZATION"
    }
    
    _save_weights(weights, stats)
    print(f"[QuantEngine] 🧠 Batch-Оптимізація завершена ({len(trades)} угод: {wins} W / {losses} L).")


if __name__ == "__main__":
    # Тест: оцінка фіктивного сетапу
    result = score_setup(
        entry=100.0, sl=98.0, tp1=103.0, tp2=105.0,
        direction="LONG",
        adx=25.0, adx_threshold=15.0,
        rel_vol=1.5, vol_threshold=0.7,
        fvg_size_atr=0.15, fvg_min=0.08,
        atr=2.0,
        is_htf_bullish=True, is_htf_bearish=False,
        session="NewYork",
        bos_bull=True, bos_bear=False,
        choch_bull=True, choch_bear=False,
        ob_active=True,
        bull_fvg=True, bear_fvg=False,
        is_impulse_bull=True, is_impulse_bear=False,
        symbol="BTC/USDT:USDT",
    )
    print(f"Score: {result['score']}")
    print(f"Verdict: {result['verdict']}")
    print(f"Rationale: {result['rationale']}")
    print(f"Factors: {json.dumps(result['factors'], indent=2)}")

