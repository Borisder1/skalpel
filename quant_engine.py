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

CALIBRATION_VERSION = "V14_3_INSTITUTIONAL"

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

def _load_weights() -> dict:
    """Завантажує оптимізовані ваги з перевіркою версії калібрування V14.3."""
    if os.path.exists(WEIGHTS_FILE):
        try:
            with open(WEIGHTS_FILE, "r") as f:
                data = json.load(f)
            if data.get("calibration_version") == CALIBRATION_VERSION:
                return _enforce_weight_bounds(data.get("weights", DEFAULT_WEIGHTS))
        except Exception:
            pass

    # Одноразова авто-рекалібровка при переході на V14.3 (очищує старий перекіс ваг з V11/V12)
    clean_w = _enforce_weight_bounds(DEFAULT_WEIGHTS.copy())
    try:
        _save_weights(clean_w, {"total_learned": 0, "wins_learned": 0, "losses_learned": 0, "type": CALIBRATION_VERSION})
        print(f"[QuantEngine] ✅ Виконано чисту інституційну калібровку ваг {CALIBRATION_VERSION}")
    except Exception:
        pass
    return clean_w


def _save_weights(weights: dict, stats: dict = None):
    """Зберігає оптимізовані ваги в БД і файл із тегом версії калібрування."""
    data = {
        "calibration_version": CALIBRATION_VERSION,
        "weights": weights,
        "updated_at": datetime.now().isoformat(),
        "stats": stats or {},
    }
    temp = WEIGHTS_FILE + ".tmp"
    with open(temp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(temp, WEIGHTS_FILE)
    
    # Зберігаємо в AI Memory (DB)
    try:
        report = f"Ваги оновлено після навчання. Всього навчено угод: {stats.get('total_learned', 0)}"
        db_logger.save_ai_memory("LEARNING", weights, "UNKNOWN", 0.0, report)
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

    # V10.2: Калібровано під реальні TP R:R (1.0/1.5)
    # RR1 >= 1.0 і RR2 >= 1.5 = хороший сетап
    score1 = _clamp(rr1 / 1.5)          # 0-1.5 RR → 0.0-1.0
    score2 = _clamp(rr2 / 2.5)          # 0-2.5 RR → 0.0-1.0
    return _clamp(score1 * 0.4 + score2 * 0.6)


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


def _score_impulse(is_impulse: bool, body_to_atr_ratio: float) -> float:
    """Оцінює якість імпульсної свічки."""
    if not is_impulse:
        return 0.35  # V10.2: Піднято з 0.2 (сетап вже підтверджений racer_core)
    return _clamp(0.6 + body_to_atr_ratio * 0.25)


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



def _get_symbol_affinity_bonus(symbol: str) -> tuple[float, str]:
    """
    Скіл самонавчання по монетах (Per-Coin Win-Rate Memory):
    Аналізує реальну історію монети в БД. Якщо монета стабільно дає прибуток (WR >= 65% за 3+ угод) —
    дає бонус +0.04. Якщо монета хронічно збиткова (WR <= 35% за 4+ угод) — штраф -0.05.
    """
    if not symbol:
        return 0.0, ""
    try:
        with db_logger.get_db_conn() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) as total,
                       SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as wins
                FROM trades
                WHERE symbol = ? AND status IN ('WIN', 'LOSS')
                """,
                (symbol,),
            ).fetchone()
            if row and row[0] and int(row[0]) >= 3:
                total = int(row[0])
                wins = int(row[1] or 0)
                wr = wins / total
                if wr >= 0.65:
                    return 0.04, f" | 🏆 Топ-монета (WR {wr:.0%} за {total} угод)"
                elif total >= 4 and wr <= 0.35:
                    return -0.05, f" | ⚠️ Слабка історія монети (WR {wr:.0%})"
    except Exception:
        pass
    return 0.0, ""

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
) -> dict:
    """
    Миттєво оцінює якість сетапу по 8 факторах.
    
    Returns:
        {
            "score": float (0.0-1.0),
            "factors": dict з індивідуальними оцінками,
            "verdict": str ("AUTO_EXECUTE" | "MANUAL_CONFIRM" | "SKIP"),
            "rationale": str (людсько-зрозуміле пояснення),
        }
    """
    weights = _load_weights()

    is_long = direction == "LONG"
    bos_aligned = bos_bull if is_long else bos_bear
    choch_aligned = choch_bull if is_long else choch_bear
    fvg_naked = bull_fvg if is_long else bear_fvg
    is_impulse = is_impulse_bull if is_long else is_impulse_bear
    
    # Отримуємо новинний фон
    news = get_news_sentiment(symbol)
    news_score = 0.5
    if is_long and news["status"] == "BULLISH": news_score = 1.0
    elif not is_long and news["status"] == "BEARISH": news_score = 1.0
    elif is_long and news["status"] == "BEARISH": news_score = 0.1
    elif not is_long and news["status"] == "BULLISH": news_score = 0.1
    
    # V10.2: Виправлена метрика імпульсу (використовуємо спрощений підхід)
    body_to_atr = 0.8 if is_impulse else 0.3

    # Рахуємо всі 9 факторів
    factors = {
        "rr_quality":       _score_rr_quality(entry, sl, tp1, tp2, direction),
        "volume_confirm":   _score_volume(rel_vol, vol_threshold),
        "adx_strength":     _score_adx(adx, adx_threshold),
        "fvg_size":         _score_fvg_size(fvg_size_atr, fvg_min),
        "htf_confluence":   _score_htf_confluence(True, direction, is_htf_bullish, is_htf_bearish),
        "session_quality":  _score_session(session),
        "smc_structure":    _score_smc_structure(bos_aligned, choch_aligned, ob_active, fvg_naked),
        "impulse_quality":  _score_impulse(is_impulse, body_to_atr),
        "macro_confluence": _score_macro_confluence(direction),
        "news_sentiment":   news_score,
    }

    # Зважена сума
    total_score = sum(factors[k] * weights.get(k, 0.0) for k in factors)
    
    # V11: Confluence Bonus — тільки для справді виняткових сетапів
    high_factors = sum(1 for v in factors.values() if v >= 0.85)
    if high_factors >= 6:
        total_score += 0.05
    elif high_factors >= 4:
        total_score += 0.03
        
    aff_bonus, aff_note = _get_symbol_affinity_bonus(symbol)
    mtf_bonus = 0.0
    mtf_note = ""
    if isinstance(key_zones, dict):
        pd_zone = key_zones.get("pd_zone", "EQUILIBRIUM")
        aligned_cnt = int(key_zones.get("mtf_bull_count", 3) if is_long else key_zones.get("mtf_bear_count", 3))
        if aligned_cnt >= 4:
            mtf_bonus += 0.04
            mtf_note += f" | 🧭 MTF {aligned_cnt}/5"
        elif aligned_cnt <= 2:
            mtf_bonus -= 0.06
            mtf_note += f" | ⚠️ MTF слабкий ({aligned_cnt}/5)"
        if (is_long and pd_zone == "DISCOUNT") or (not is_long and pd_zone == "PREMIUM"):
            mtf_bonus += 0.03
            mtf_note += f" | 🎯 Зона {pd_zone}"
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

    return {
        "score": round(total_score, 4),
        "factors": {k: round(v, 4) for k, v in factors.items()},
        "verdict": verdict,
        "rationale": rationale,
    }


# ─── САМОНАВЧАННЯ ──────────────────────────────────────────────

def learn_from_trade(factors_snapshot: dict, outcome: str, pnl: float):
    """
    V14.3 Стабілізоване самонавчання з L2-регуляризацією до DEFAULT_WEIGHTS:
    - Не знищує базові ваги SMC/R:R під час ринкових просадок.
    - Коригує ваги пропорційно відхиленню фактора від середнього (0.55) із м'яким поверненням до еталону.
    """
    weights = _load_weights()
    lr = 0.012 if outcome == "WIN" else 0.008
    sign = 1.0 if outcome == "WIN" else -1.0

    for factor_name, factor_score in (factors_snapshot or {}).items():
        if factor_name not in weights:
            continue
        centered = float(factor_score) - 0.55
        # Оновлюємо у бік факторів, що дали результат, + 5% L2-тяжіння до інституційного еталону DEFAULT_WEIGHTS
        target_prior = DEFAULT_WEIGHTS.get(factor_name, 0.10)
        weights[factor_name] += lr * sign * centered + 0.05 * lr * (target_prior - weights[factor_name])

    weights = _enforce_weight_bounds(weights)
    
    # Рахуємо статистику
    stats_file = WEIGHTS_FILE
    stats = {}
    if os.path.exists(stats_file):
        try:
            with open(stats_file) as f:
                stats = json.load(f).get("stats", {})
        except Exception:
            pass
    
    stats["total_learned"] = stats.get("total_learned", 0) + 1
    stats["wins_learned"] = stats.get("wins_learned", 0) + (1 if outcome == "WIN" else 0)
    stats["losses_learned"] = stats.get("losses_learned", 0) + (1 if outcome == "LOSS" else 0)
    stats["last_learn"] = datetime.now().isoformat()
    
    _save_weights(weights, stats)
    print(f"[QuantEngine] 🧠 Навчання: {outcome} PnL={pnl:+.2f} | Оновлено ваги ({stats['total_learned']} угод)")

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

