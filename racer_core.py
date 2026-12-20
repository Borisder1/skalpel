import numpy as np
import pandas as pd
from strategy_diagnostics import matrix, required_volume
import dataclasses
from dataclasses import dataclass
from smc_core import analyze as analyze_smc


def calc_atr(df: pd.DataFrame, period: int = 14) -> np.ndarray:
    high, low, close = df["high"].values, df["low"].values, df["close"].values
    prev_close = np.roll(close, 1)
    prev_close[0] = close[0]
    tr = np.maximum(high - low, np.maximum(np.abs(high - prev_close), np.abs(low - prev_close)))
    atr = np.full(len(df), np.nan)
    if len(df) < period:
        return atr
    atr[period - 1] = np.mean(tr[:period])
    alpha = 1.0 / period
    for i in range(period, len(df)):
        atr[i] = atr[i - 1] * (1 - alpha) + tr[i] * alpha
    return atr


def calc_sma(arr: np.ndarray, period: int) -> np.ndarray:
    result = np.full(len(arr), np.nan)
    for i in range(period - 1, len(arr)):
        result[i] = np.mean(arr[i - period + 1 : i + 1])
    return result


def calc_ema(arr: np.ndarray, period: int) -> np.ndarray:
    result = np.full(len(arr), np.nan)
    if len(arr) < period:
        return result
    result[period - 1] = np.mean(arr[:period])
    alpha = 2.0 / (period + 1)
    for i in range(period, len(arr)):
        result[i] = (arr[i] - result[i - 1]) * alpha + result[i - 1]
    return result


def calc_rsi(close: np.ndarray, period: int = 14) -> np.ndarray:
    rsi = np.full(len(close), 50.0)
    if len(close) <= period:
        return rsi
    delta = np.diff(close)
    gains = np.where(delta > 0, delta, 0.0)
    losses = np.where(delta < 0, -delta, 0.0)
    avg_gain = np.mean(gains[:period])
    avg_loss = np.mean(losses[:period])
    for i in range(period, len(close)):
        g = gains[i - 1]
        l = losses[i - 1]
        avg_gain = (avg_gain * (period - 1) + g) / period
        avg_loss = (avg_loss * (period - 1) + l) / period
        if avg_loss <= 1e-10:
            rsi[i] = 100.0
        else:
            rs = avg_gain / avg_loss
            rsi[i] = 100.0 - (100.0 / (1.0 + rs))
    return rsi


def calc_key_zones(df: pd.DataFrame, htf_df: pd.DataFrame, live_price: float, atr_val: float) -> dict:
    """
    V14 TimeToTrade AI + IQTrend Fusion:
    - 4H Key Support / Resistance (Supply / Demand)
    - POC / FVG Retest Zone (`BUY RETEST` / `SELL RETEST`)
    - Dealing Range Premium / Discount / Equilibrium Zone (0..100%)
    - Multi-Timeframe Structure Matrix (D1/4H, 1H, M30, M15)
    - Liquidity State (СНЯТА / ОЖИДАНИЕ)
    """
    atr_safe = max(float(atr_val or 0.0), live_price * 0.005, 1e-8)
    h4 = htf_df["high"].values[:-1] if len(htf_df)>1 else df["high"].values[:-1]
    l4 = htf_df["low"].values[:-1] if len(htf_df)>1 else df["low"].values[:-1]
    c4 = htf_df["close"].values if len(htf_df) > 0 else df["close"].values
    c15 = df["close"].values
    v15 = df["volume"].values
    h15 = df["high"].values
    l15 = df["low"].values
    o15 = df["open"].values

    # 1. 4H Key Support & Resistance levels above/below live_price
    recent_h4 = h4[-30:] if len(h4) >= 30 else h4
    recent_l4 = l4[-30:] if len(l4) >= 30 else l4

    above_highs = [float(x) for x in recent_h4 if float(x) > live_price + atr_safe * 0.3]
    below_lows = [float(x) for x in recent_l4 if float(x) < live_price - atr_safe * 0.3]

    res_level = min(above_highs) if above_highs else float(np.max(recent_h4))
    if res_level <= live_price:
        res_level = live_price + atr_safe * 2.5

    sup_level = max(below_lows) if below_lows else float(np.min(recent_l4))
    if sup_level >= live_price:
        sup_level = live_price - atr_safe * 2.5

    zone_half = atr_safe * 0.35
    res_zone = (res_level - zone_half, res_level + zone_half)
    sup_zone = (sup_level - zone_half, sup_level + zone_half)

    res_touches = sum(1 for x in recent_h4 if abs(float(x) - res_level) <= atr_safe * 0.8)
    sup_touches = sum(1 for x in recent_l4 if abs(float(x) - sup_level) <= atr_safe * 0.8)
    res_stars = "⭐⭐⭐" if res_touches >= 3 else ("⭐⭐" if res_touches == 2 else "⭐")
    sup_stars = "⭐⭐⭐" if sup_touches >= 3 else ("⭐⭐" if sup_touches == 2 else "⭐")

    # 2. Рівень відкату / ретесту (POC + FVG Retest level)
    win_c = c15[-24:] if len(c15) >= 24 else c15
    win_v = v15[-24:] if len(v15) >= 24 else v15
    poc_price = float(win_c[int(np.argmax(win_v))]) if len(win_v) > 0 else live_price
    mid_bar = float((h15[-2] + l15[-2]) / 2.0) if len(h15) >= 2 else live_price
    pullback_low = min(poc_price, mid_bar)
    pullback_high = max(poc_price, mid_bar)
    retest_level = float((pullback_low + pullback_high) / 2.0)

    # 3. Dealing Range & Premium / Discount Zone на ЗАКРИТИХ свічках (без перемальовки поточної свічки)
    closed_h15 = h15[-49:-1] if len(h15) >= 12 else h15
    closed_l15 = l15[-49:-1] if len(l15) >= 12 else l15
    range_h = float(np.max(closed_h15)) if len(closed_h15) > 0 else res_level
    range_l = float(np.min(closed_l15)) if len(closed_l15) > 0 else sup_level
    range_span = max(range_h - range_l, atr_safe)
    range_pct = float(np.clip(((live_price - range_l) / range_span) * 100.0, 0.0, 100.0))
    if range_pct <= 42.0:
        pd_zone = "DISCOUNT"
    elif range_pct >= 58.0:
        pd_zone = "PREMIUM"
    else:
        pd_zone = "EQUILIBRIUM"

    # 4. Multi-Timeframe Structure Matrix на ЗАКРИТИХ свічках (D1, 4H, 1H, M30, M15 — чесний тренд без спайк-ілюзій)
    mtf_matrix = matrix(df, htf_df)
    bull_count = sum(1 for v in mtf_matrix.values() if v == "BULLISH")
    bear_count = sum(1 for v in mtf_matrix.values() if v == "BEARISH")

    # 5. Liquidity State (чи було зняття ліквідності за останні 6 свічок)
    liq_state = "ОЖИДАНИЕ"
    if len(h15) >= 25:
        prev_h = float(np.max(h15[-24:-4]))
        prev_l = float(np.min(l15[-24:-4]))
        recent_max = float(np.max(h15[-4:]))
        recent_min = float(np.min(l15[-4:]))
        if recent_min < prev_l and live_price > prev_l:
            liq_state = "СНЯТА (LOW SWEEP)"
        elif recent_max > prev_h and live_price < prev_h:
            liq_state = "СНЯТА (HIGH SWEEP)"

    # 6. Перевірка ознак розвороту на 15m (Reversal Guard)
    reversal_signal = "NONE"
    if len(c15) >= 6:
        # Останні 2 закриті свічки (-3 та -2) проти тренду з пробоєм локального екстремуму
        last_closed_c = float(c15[-2])
        last_closed_o = float(o15[-2])
        prev_4_low = float(np.min(l15[-6:-2]))
        prev_4_high = float(np.max(h15[-6:-2]))
        if last_closed_c < last_closed_o and last_closed_c < prev_4_low and (last_closed_o - last_closed_c) > atr_safe * 0.55:
            reversal_signal = "BEARISH_CHOCH"
        elif last_closed_c > last_closed_o and last_closed_c > prev_4_high and (last_closed_c - last_closed_o) > atr_safe * 0.55:
            reversal_signal = "BULLISH_CHOCH"

    # 7. RSI(14) на останній закритій свічці
    rsi_arr = calc_rsi(c15, 14)
    rsi_val = float(rsi_arr[-2]) if len(rsi_arr) >= 2 else 50.0

    return {
        "res_level": res_level,
        "res_zone": res_zone,
        "res_stars": res_stars,
        "res_touches": res_touches,
        "sup_level": sup_level,
        "sup_zone": sup_zone,
        "sup_stars": sup_stars,
        "sup_touches": sup_touches,
        "pullback_zone": (pullback_low, pullback_high),
        "retest_level": retest_level,
        "poc_price": poc_price,
        "rsi": rsi_val,
        "dist_to_res_atr": (res_level - live_price) / atr_safe,
        "dist_to_sup_atr": (live_price - sup_level) / atr_safe,
        "pd_zone": pd_zone,
        "range_pct": round(range_pct, 1),
        "mtf_matrix": mtf_matrix,
        "mtf_bull_count": bull_count,
        "mtf_bear_count": bear_count,
        "liq_state": liq_state,
        "reversal_signal": reversal_signal,
    }


def calc_dmi(df: pd.DataFrame, period: int = 14):
    high, low, close = df["high"].values, df["low"].values, df["close"].values
    prev_high = np.roll(high, 1)
    prev_low = np.roll(low, 1)
    prev_close = np.roll(close, 1)
    prev_high[0], prev_low[0], prev_close[0] = high[0], low[0], close[0]
    tr = np.maximum(high - low, np.maximum(np.abs(high - prev_close), np.abs(low - prev_close)))
    plus_dm = np.where((high - prev_high > prev_low - low) & (high - prev_high > 0), high - prev_high, 0)
    minus_dm = np.where((prev_low - low > high - prev_high) & (prev_low - low > 0), prev_low - low, 0)

    tr_rma = np.full(len(df), np.nan)
    plus_dm_rma = np.full(len(df), np.nan)
    minus_dm_rma = np.full(len(df), np.nan)

    if len(df) >= period:
        tr_rma[period - 1] = np.mean(tr[:period])
        plus_dm_rma[period - 1] = np.mean(plus_dm[:period])
        minus_dm_rma[period - 1] = np.mean(minus_dm[:period])
        alpha = 1.0 / period
        for i in range(period, len(df)):
            tr_rma[i] = tr_rma[i - 1] * (1 - alpha) + tr[i] * alpha
            plus_dm_rma[i] = plus_dm_rma[i - 1] * (1 - alpha) + plus_dm[i] * alpha
            minus_dm_rma[i] = minus_dm_rma[i - 1] * (1 - alpha) + minus_dm[i] * alpha

    plus_di = 100 * plus_dm_rma / np.maximum(tr_rma, 1e-10)
    minus_di = 100 * minus_dm_rma / np.maximum(tr_rma, 1e-10)

    dx = 100 * np.abs(plus_di - minus_di) / np.maximum(plus_di + minus_di, 1e-10)
    adx = np.full(len(df), np.nan)
    if len(df) >= period * 2:
        adx[period * 2 - 1] = np.mean(dx[period : period * 2])
        alpha_adx = 1.0 / period
        for i in range(period * 2, len(df)):
            adx[i] = adx[i - 1] * (1 - alpha_adx) + dx[i] * alpha_adx

    return plus_di, minus_di, adx


@dataclass(slots=True)
class Setup:
    valid: bool = False
    dir: int = 0
    entry: float = np.nan
    sl: float = np.nan
    tp1: float = np.nan
    tp2: float = np.nan
    born_bar: int = -1
    setup_type: str = "IMPULSE"  # "IMPULSE" або "RETEST"
    retest_level: float = np.nan


@dataclass(slots=True)
class RacerBar:
    i: int
    timestamp: pd.Timestamp
    o: float
    h: float
    l: float
    c: float
    v: float
    atr: float
    vol_ma: float
    adx: float
    adx_threshold: float
    rel_vol: float
    fvg_size_atr: float
    is_sideways: bool
    is_htf_bullish: bool
    is_htf_bearish: bool
    setup: Setup
    raw_fvg_size_atr: float = 0.0
    bull_size: float = 0.0
    bear_size: float = 0.0
    bull_fvg: bool = False
    bear_fvg: bool = False
    is_impulse_bull: bool = False
    is_impulse_bear: bool = False
    bos_bull: bool = False
    bos_bear: bool = False
    choch_bull: bool = False
    choch_bear: bool = False
    ob_active: bool = False
    pinbar_bull: bool = False
    pinbar_bear: bool = False
    sweep_bull: bool = False
    sweep_bear: bool = False
    session: str = "Off"


def gap_retest(high, low, close, i, direction):
    for k in range(max(2, i - 8), i):
        if direction == 1 and low[k] > high[k - 2]:
            if (low[i] <= low[k] and close[i] > high[k - 2]
                    and all(v > low[k] for v in low[k + 1:i])):
                return True
        if direction == -1 and high[k] < low[k - 2]:
            if (high[i] >= high[k] and close[i] < low[k - 2]
                    and all(v < high[k] for v in high[k + 1:i])):
                return True
    return False


def analyze_racer(df: pd.DataFrame, htf_df: pd.DataFrame, config: dict, *, trace=None, omit=None):
    n = len(df)
    o, h, l, c, v = df["open"].values, df["high"].values, df["low"].values, df["close"].values, df["volume"].values
    ts = df["timestamp"].values

    atr = calc_atr(df, 14)
    vol_ma = calc_sma(v, 20)
    _, _, adx = calc_dmi(df, config.get("adx_len", 14))

    smc_states = analyze_smc(
        df,
        htf_df,
        swing_len=2,
        liquidity_lookback=int(config.get("liq_lookback", 20)),
        atr_len=14,
        rel_vol_threshold=float(config.get("vol_multiplier_min", config.get("vol_mult", 1.0))),
        min_adr_pct=0.0,
    )

    bars = []

    last_sweep_high = np.nan
    last_sweep_low = np.nan
    last_sweep_high_bar = -1
    last_sweep_low_bar = -1
    traded_ob_born_indices = set()

    current_setup = Setup()

    liq_lookback = config.get("liq_lookback", 20)
    adx_min = config.get("adx_min", 12)
    adx_adaptive_window = config.get("adx_adaptive_window", 20)
    adx_adaptive_factor = config.get("adx_adaptive_factor", 0.7)
    vol_mult = config.get("vol_mult", config.get("vol_multiplier_min", 1.0))
    vol_min = float(config.get("vol_min", config.get("vol_multiplier_min", vol_mult)))
    fvg_min_size = config.get("fvg_min_size", 0.05)
    sl_atr_mult = config.get("sl_atr_mult", 0.95)
    tp1_rr = config.get("tp1_rr", 3.0)
    tp2_rr = config.get("tp2_rr", 4.8)

    for i in range(n):
        adx_lb = max(0, i - adx_adaptive_window + 1)
        adx_slice = adx[adx_lb : i + 1]
        _valid = adx_slice[~np.isnan(adx_slice)] if len(adx_slice) > 0 else np.array([])
        adx_avg = float(np.mean(_valid)) if len(_valid) >= 3 else np.nan
        adaptive_adx_thresh = (
            max(float(adx_min), float(adx_avg) * float(adx_adaptive_factor)) if not np.isnan(adx_avg) else float(adx_min)
        )
        is_side = adx[i] < adaptive_adx_thresh if not np.isnan(adx[i]) else True
        rel_vol = v[i] / max(vol_ma[i], 1e-10) if not np.isnan(vol_ma[i]) and vol_ma[i] > 0 else 0.0
        bar = RacerBar(
            i=i,
            timestamp=pd.Timestamp(ts[i]),
            o=o[i],
            h=h[i],
            l=l[i],
            c=c[i],
            v=v[i],
            atr=atr[i],
            vol_ma=vol_ma[i],
            adx=adx[i],
            adx_threshold=adaptive_adx_thresh,
            rel_vol=rel_vol,
            fvg_size_atr=0.0,
            is_sideways=is_side,
            is_htf_bullish=smc_states[i].htf_trend == 1 if i < len(smc_states) else False,
            is_htf_bearish=smc_states[i].htf_trend == -1 if i < len(smc_states) else False,
            setup=Setup(),
        )

        if i < 20:
            bars.append(bar)
            continue

        liq_start = max(0, i - liq_lookback)
        highest_high = np.max(h[liq_start:i])
        lowest_low = np.min(l[liq_start:i])

        swept_high = h[i] > highest_high and c[i] < highest_high
        swept_low = l[i] < lowest_low and c[i] > lowest_low

        if swept_high:
            last_sweep_high = h[i]
            last_sweep_high_bar = i
        if swept_low:
            last_sweep_low = l[i]
            last_sweep_low_bar = i

        bull_fvg = i >= 2 and l[i] > h[i - 2]
        bear_fvg = i >= 2 and h[i] < l[i - 2]

        if bull_fvg:
            bar.fvg_size_atr = float((l[i] - h[i - 2]) / max(atr[i], 1e-10))
        elif bear_fvg:
            bar.fvg_size_atr = float((l[i - 2] - h[i]) / max(atr[i], 1e-10))

        body_size = abs(c[i] - o[i])
        is_impulse_bull = c[i] > o[i] and body_size > atr[i] * 0.45 and rel_vol >= vol_min * 0.9
        is_impulse_bear = c[i] < o[i] and body_size > atr[i] * 0.45 and rel_vol >= vol_min * 0.9
        bar.bull_fvg = bull_fvg
        bar.bear_fvg = bear_fvg
        bar.is_impulse_bull = is_impulse_bull
        bar.is_impulse_bear = is_impulse_bear

        smc = smc_states[i] if i < len(smc_states) else None
        bos_bull = bool(smc and smc.structure.bos_bull)
        bos_bear = bool(smc and smc.structure.bos_bear)
        choch_bull = bool(smc and smc.structure.choch_bull)
        choch_bear = bool(smc and smc.structure.choch_bear)
        ob_bull = bool(smc and smc.ob.valid and smc.ob.bullish)
        ob_bear = bool(smc and smc.ob.valid and (not smc.ob.bullish))
        fvg_bull_naked = bool(smc and smc.bull_fvg)
        fvg_bear_naked = bool(smc and smc.bear_fvg)
        bar.bos_bull = bos_bull
        bar.bos_bear = bos_bear
        bar.choch_bull = choch_bull
        bar.choch_bear = choch_bear
        bar.ob_active = bool((ob_bull or ob_bear))
        bar.session = smc.session if smc else "Off"

        if current_setup.valid and i > current_setup.born_bar:
            if i - current_setup.born_bar > 4:
                current_setup = Setup()
            elif current_setup.dir == 1 and (l[i] <= current_setup.sl or h[i] >= current_setup.tp1):
                current_setup = Setup()
            elif current_setup.dir == -1 and (h[i] >= current_setup.sl or l[i] <= current_setup.tp1):
                current_setup = Setup()

        # V17.0 TRUE SMC PATTERN ENGINE (Pin-Bar + Zone-Touch Retest + Liquidity Sweep + Anti-Top-Chasing):
        cs = smc.candles if (smc and hasattr(smc, "candles")) else None
        lower_wick = min(o[i], c[i]) - l[i]
        upper_wick = h[i] - max(o[i], c[i])
        pin_bull = bool((cs and cs.bull_confirm) or (lower_wick >= max(body_size * 1.25, atr[i] * 0.28) and c[i] >= o[i]))
        pin_bear = bool((cs and cs.bear_confirm) or (upper_wick >= max(body_size * 1.25, atr[i] * 0.28) and c[i] <= o[i]))
        bar.pinbar_bull = pin_bull
        bar.pinbar_bear = pin_bear

        recent_bos_bull = bos_bull or choch_bull or any((bars[k].bos_bull or bars[k].choch_bull) for k in range(max(0, i - 10), i))
        recent_bos_bear = bos_bear or choch_bear or any((bars[k].bos_bear or bars[k].choch_bear) for k in range(max(0, i - 10), i))
        recent_sweep_bull = not np.isnan(last_sweep_low) and (i - last_sweep_low_bar) <= 5
        recent_sweep_bear = not np.isnan(last_sweep_high) and (i - last_sweep_high_bar) <= 5
        bar.sweep_bull = recent_sweep_bull
        bar.sweep_bear = recent_sweep_bear

        recent_bull_fvg = bull_fvg or any(bars[k].bull_fvg for k in range(max(0, i - 8), i))
        recent_bear_fvg = bear_fvg or any(bars[k].bear_fvg for k in range(max(0, i - 8), i))
        bar.raw_fvg_size_atr = bar.fvg_size_atr
        window_fvg = max([bar.raw_fvg_size_atr] + [bars[k].raw_fvg_size_atr for k in range(max(0, i - 8), i)])
        bar.fvg_size_atr = window_fvg
        bar.bull_size = max([bar.raw_fvg_size_atr if bull_fvg else 0.] +
                            [x.raw_fvg_size_atr for x in bars[-8:] if x.bull_fvg])
        bar.bear_size = max([bar.raw_fvg_size_atr if bear_fvg else 0.] +
                            [x.raw_fvg_size_atr for x in bars[-8:] if x.bear_fvg])

        # Справжня перевірка ДОТИКУ ціни до зони Order Block / FVG (усуває баг "Fake Retest", коли свічка висіла в повітрі!)
        ob_untraded = bool(smc and smc.ob.valid and smc.ob.born_index not in traded_ob_born_indices and smc.ob.born_index < i)
        bull_zone_high = float(smc.ob.high) if (ob_bull and ob_untraded and not np.isnan(smc.ob.high)) else np.nan
        bull_zone_low = float(smc.ob.low) if (ob_bull and ob_untraded and not np.isnan(smc.ob.low)) else np.nan
        bear_zone_low = float(smc.ob.low) if (ob_bear and ob_untraded and not np.isnan(smc.ob.low)) else np.nan
        bear_zone_high = float(smc.ob.high) if (ob_bear and ob_untraded and not np.isnan(smc.ob.high)) else np.nan

        # Exact overlap with an older OB, or first revisit of an unfilled gap.
        bull_ob_hit = bool(l[i] <= bull_zone_high and c[i] > bull_zone_low)
        bear_ob_hit = bool(h[i] >= bear_zone_low and c[i] < bear_zone_high)
        touched_bull_zone = bull_ob_hit or gap_retest(h, l, c, i, 1)
        touched_bear_zone = bear_ob_hit or gap_retest(h, l, c, i, -1)

        is_bull_retest = bool(
            touched_bull_zone
            and (c[i] > o[i] or pin_bull)
            and (body_size >= atr[i] * 0.22 or lower_wick >= atr[i] * 0.30)
        )
        is_bear_retest = bool(
            touched_bear_zone
            and (c[i] < o[i] or pin_bear)
            and (body_size >= atr[i] * 0.22 or upper_wick >= atr[i] * 0.30)
        )

        # Анти-клімакс фільтр: не купувати на виснажених свічках після 1.8 ATR без ретесту
        two_bar_move = abs(c[i] - o[max(0, i - 1)])

        # Dealing Range на попередніх 48 ЗАКРИТИХ свічках (не купувати в глибокому Premium >64% і не шортити в Discount <36%)
        dr_slice_h = h[max(0, i - 48) : i] if i >= 5 else h[: i + 1]
        dr_slice_l = l[max(0, i - 48) : i] if i >= 5 else l[: i + 1]
        dr_high = float(np.max(dr_slice_h))
        dr_low = float(np.min(dr_slice_l))
        dr_pct = ((c[i] - dr_low) / max(dr_high - dr_low, atr[i])) * 100.0

        # Для миттєвого входу по імпульсу вимагаємо свіже зняття ліквідності (Sweep) або свіжий CHoCH/BOS з PinBar/Engulf,
        # а для ретесту достатньо підтвердженого відскоку від зони OB/FVG (навіть на спокійнішому об'ємі 0.75 * vol_min)
        retest_min = required_volume('RETEST', vol_min)
        # HTF is mutually exclusive. Evaluate every independent gate for that side.
        if trace is not None and i == n - 2:
            trace.outcome[trace.symbol] = "HTF_NEUTRAL"
        if bar.is_htf_bullish or bar.is_htf_bearish:
            long = bar.is_htf_bullish
            retest = is_bull_retest if long else is_bear_retest
            sweep = recent_sweep_bull if long else recent_sweep_bear
            recent = recent_bos_bull if long else recent_bos_bear
            trend = 1 if long else -1
            structure = recent or sweep or (retest and smc and smc.structure.trend == trend)
            zone = (recent_bull_fvg or ob_bull) if long else (recent_bear_fvg or ob_bear)
            impulse = (is_impulse_bull and (sweep or choch_bull or bos_bull) if long
                       else is_impulse_bear and (sweep or choch_bear or bos_bear))
            structural = structure and zone and (retest or impulse)
            if trace is not None and i == n - 2:
                trace.stages["htf"] += 1
                if structural:
                    trace.stages["pattern"] += 1
                else:
                    trace.outcome[trace.symbol] = ("STRUCTURE" if not structure else
                                                   "ZONE" if not zone else "TRIGGER")
            if not structural or not np.isfinite(adx[i]) or not atr[i] > 0:
                bar.setup = dataclasses.replace(current_setup)
                bars.append(bar)
                continue
            floor = retest_min if retest else vol_min
            checks = {
                "EXTENSION": (-two_bar_move / atr[i], -1.85, .1),
                "ADX": (adx[i], adaptive_adx_thresh, 2.),
                "VOL": (rel_vol, floor, floor * .10),
                "RANGE": (-dr_pct, -64., 5.) if long else (dr_pct, 36., 5.),
                "FVG": (bar.bull_size if long else bar.bear_size, fvg_min_size, .02),
            }
            if trace is not None and i == n - 2:
                passed = trace.check(trace.symbol, "LONG" if long else "SHORT", checks)
                if passed:
                    trace.outcome[trace.symbol] = "STRUCTURAL_SL"
            else:
                passed = all(x >= threshold for key, (x, threshold, _) in checks.items()
                             if key != omit)
            if passed and long:
                swing_low = float(np.min(l[max(0, i - 5) : i + 1]))
                if recent_sweep_bull and not np.isnan(last_sweep_low):
                    swing_low = min(swing_low, float(last_sweep_low))
                # Справжній структурний рівень стопа:
                # - На RETEST / PINBAR_RETEST: за хвостом самої свічки відбою l[i] (та l[i-1]) + буфер 0.22 ATR!
                # - На IMPULSE: за нижнім краєм FVG (h[i-2]) або свічею імпульсу l[i] — і якщо свічка розтягнулась >1.58 ATR від FVG, пропускаємо спайк і чекаємо RETEST!
                if is_bull_retest:
                    retest_wick_low = float(min(l[i], l[max(0, i - 1)]))
                    ob_eq = float(0.5 * (smc.ob.low + smc.ob.high)) if bull_ob_hit else retest_wick_low
                    anchor_low = min(retest_wick_low, max(ob_eq, float(c[i]) - atr[i] * 1.35))
                    max_allowed_atr = 1.65
                else:
                    fvg_origin_low = float(h[i - 2]) if bull_fvg else (
                        float(0.5 * (smc.ob.low + smc.ob.high)) if (smc and smc.ob.valid and not np.isnan(smc.ob.low)) else swing_low
                    )
                    anchor_low = min(fvg_origin_low, float(l[i]))
                    max_allowed_atr = 1.55

                entry_price = float(c[i])
                struct_sl = float(anchor_low) - atr[i] * 0.22
                struct_dist = entry_price - struct_sl if struct_sl < entry_price else atr[i] * sl_atr_mult

                if struct_dist <= atr[i] * max_allowed_atr:
                    min_sl_dist = max(atr[i] * 0.85, entry_price * 0.0062)
                    max_sl_dist = max(min_sl_dist, atr[i] * max_allowed_atr)
                    risk = float(np.clip(struct_dist, min_sl_dist, max_sl_dist))
                    sl_price = float(entry_price - risk)
                    tp1_price = float(entry_price + risk * tp1_rr)
                    tp2_price = float(entry_price + risk * tp2_rr)
                    if is_bull_retest and pin_bull:
                        s_type = "PINBAR_RETEST"
                    elif is_bull_retest:
                        s_type = "BUY RETEST"
                    elif recent_sweep_bull:
                        s_type = "SWEEP_REVERSAL"
                    else:
                        s_type = "BUY IMPULSE"
                    if is_bull_retest and bull_ob_hit:
                        traded_ob_born_indices.add(smc.ob.born_index)
                    current_setup = Setup(True, 1, entry_price, sl_price, tp1_price, tp2_price, i, s_type, float(anchor_low))

            # SHORT SETUP (1: Pin-Bar/Zone Retest, 2: Sweep Reversal, 3: Clean Non-Extended Displacement)
            elif passed:
                swing_high = float(np.max(h[max(0, i - 5) : i + 1]))
                if recent_sweep_bear and not np.isnan(last_sweep_high):
                    swing_high = max(swing_high, float(last_sweep_high))
                if is_bear_retest:
                    retest_wick_high = float(max(h[i], h[max(0, i - 1)]))
                    ob_eq = float(0.5 * (smc.ob.low + smc.ob.high)) if bear_ob_hit else retest_wick_high
                    anchor_high = max(retest_wick_high, min(ob_eq, float(c[i]) + atr[i] * 1.35))
                    max_allowed_atr = 1.65
                else:
                    fvg_origin_high = float(l[i - 2]) if bear_fvg else (
                        float(0.5 * (smc.ob.low + smc.ob.high)) if (smc and smc.ob.valid and not np.isnan(smc.ob.high)) else swing_high
                    )
                    anchor_high = max(fvg_origin_high, float(h[i]))
                    max_allowed_atr = 1.55

                entry_price = float(c[i])
                struct_sl = float(anchor_high) + atr[i] * 0.22
                struct_dist = struct_sl - entry_price if struct_sl > entry_price else atr[i] * sl_atr_mult

                if struct_dist <= atr[i] * max_allowed_atr:
                    min_sl_dist = max(atr[i] * 0.85, entry_price * 0.0062)
                    max_sl_dist = max(min_sl_dist, atr[i] * max_allowed_atr)
                    risk = float(np.clip(struct_dist, min_sl_dist, max_sl_dist))
                    sl_price = float(entry_price + risk)
                    tp1_price = float(entry_price - risk * tp1_rr)
                    tp2_price = float(entry_price - risk * tp2_rr)
                    if is_bear_retest and pin_bear:
                        s_type = "PINBAR_RETEST"
                    elif is_bear_retest:
                        s_type = "SELL RETEST"
                    elif recent_sweep_bear:
                        s_type = "SWEEP_REVERSAL"
                    else:
                        s_type = "SELL IMPULSE"
                    if is_bear_retest and bear_ob_hit:
                        traded_ob_born_indices.add(smc.ob.born_index)
                    current_setup = Setup(True, -1, entry_price, sl_price, tp1_price, tp2_price, i, s_type, float(anchor_high))

        bar.setup = dataclasses.replace(current_setup)
        bars.append(bar)

    return bars
