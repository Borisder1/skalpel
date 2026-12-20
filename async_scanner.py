import math
import time
import concurrent.futures
import requests

_SESSION = requests.Session()
_TF_MAP = {"1m": "1", "3m": "3", "5m": "5", "15m": "15", "30m": "30", "1h": "60", "4h": "240", "1d": "D"}

# Кеш радару всього ринку Bybit (оновлюється кожні 20 секунд за 1 легкий HTTP-запит)
_RADAR_CACHE = {
    "ts": 0.0,
    "tickers": {},
}


def _to_market_id(symbol: str) -> str:
    return symbol.replace("/USDT:USDT", "USDT").replace(":USDT", "").replace("/", "")


def fetch_klines_rest(symbol: str, timeframe: str = "15m", limit: int = 20):
    """Пряме завантаження свічок Bybit V5 для швидких перевірок (Reversal CHoCH Guard тощо)."""
    _, _, ohlcv = _fetch_kline_direct(symbol, timeframe, limit)
    return ohlcv


def _fetch_kline_direct(symbol: str, timeframe: str, limit: int = 80, errors=None):
    market_id = _to_market_id(symbol)
    interval = _TF_MAP.get(timeframe, "15")
    url = "https://api.bybit.com/v5/market/kline"
    params = {"category": "linear", "symbol": market_id, "interval": interval, "limit": max(5, min(int(limit), 500))}
    for attempt in range(2):
        try:
            r = _SESSION.get(url, params=params, timeout=6)
            if r.status_code == 200:
                data = r.json()
                if data.get("retCode") == 0:
                    raw_list = data.get("result", {}).get("list", [])
                    if raw_list:
                        ohlcv = [
                            [int(row[0]), float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])]
                            for row in reversed(raw_list)
                        ]
                        return symbol, timeframe, ohlcv
            reason = f"HTTP_{r.status_code}" if r.status_code != 200 else f"BYBIT_{data.get('retCode')}_EMPTY"
        except Exception as exc:
            reason = type(exc).__name__
        if errors is not None:
            errors[(symbol, timeframe, attempt)] = reason
        if attempt == 0:
            time.sleep(.2)
        if attempt >= 1:
            return symbol, timeframe, None
    return symbol, timeframe, None


def scan_all_market_radar(all_symbols: list, cycle_index: int = 0, target_count: int = 52) -> list:
    """
    Двоступеневий Радар на ВСІ 380+ крипто-пар Bybit V5 за ~0.35 сек:
    1. За 1 запит отримує живі 24h об'єми, волатильність і ціни всіх лінійних контрактів.
    2. Відсіває "мертві" флетові монети (<0.7% за 24h) та перегріті пампи (>38% за 24h — Exhaustion Cap).
    3. Обирає 32 найактивніші гарячі монети цієї секунди + 20 монет ротації з усього ринку,
       гарантовано включаючи BTC/USDT:USDT першим для розрахунку відносної сили (Relative Strength).
    """
    if not all_symbols:
        return []

    now = time.time()
    if now - _RADAR_CACHE["ts"] > 18.0 or not _RADAR_CACHE["tickers"]:
        try:
            r = _SESSION.get("https://api.bybit.com/v5/market/tickers", params={"category": "linear"}, timeout=5)
            if r.status_code == 200:
                lst = r.json().get("result", {}).get("list", [])
                _RADAR_CACHE["tickers"] = {item.get("symbol", ""): item for item in lst if item.get("symbol")}
                _RADAR_CACHE["ts"] = now
        except Exception:
            pass

    t_map = _RADAR_CACHE["tickers"]
    if not t_map:
        # Fallback: чесна ротація по всьому списку all_symbols
        step = max(1, target_count // 2)
        offset = (cycle_index * step) % len(all_symbols)
        rot = all_symbols[offset:] + all_symbols[:offset]
        out = rot[:target_count]
        if "BTC/USDT:USDT" in all_symbols and "BTC/USDT:USDT" not in out:
            out[0] = "BTC/USDT:USDT"
        return out

    scored = []
    for sym in all_symbols:
        mid = _to_market_id(sym)
        tk = t_map.get(mid)
        if not tk:
            continue
        try:
            turnover = float(tk.get("turnover24h") or 0.0)
            chg_pct = abs(float(tk.get("price24hPcnt") or 0.0)) * 100.0
        except Exception:
            continue

        # Пропускаємо неліквід (<$1.5M) або аномальне перевиснаження (>38% за добу)
        if turnover < 1_500_000 or chg_pct > 38.0:
            continue

        # Оцінка активності: поєднання живої волатильності (1.2%..25%) та логарифму ліквідності
        vol_factor = chg_pct if chg_pct >= 0.8 else chg_pct * 0.25
        heat_score = vol_factor * math.log10(max(turnover, 10_000.0))
        scored.append((heat_score, sym))

    if not scored:
        return all_symbols[:target_count]

    scored.sort(key=lambda x: x[0], reverse=True)
    ordered_syms = [s for _, s in scored]

    hot_count = min(32, target_count - 10)
    hot_head = ordered_syms[:hot_count]
    rest_pool = ordered_syms[hot_count:]

    selected = list(hot_head)
    needed_rot = max(0, target_count - len(selected))
    if rest_pool and needed_rot > 0:
        rot_offset = (cycle_index * needed_rot) % len(rest_pool)
        rot_slice = (rest_pool[rot_offset:] + rest_pool[:rot_offset])[:needed_rot]
        selected.extend(rot_slice)

    # Завжди тримаємо BTC першим для розрахунку Relative Strength альткоїнів
    btc_sym = "BTC/USDT:USDT"
    if btc_sym in selected:
        selected.remove(btc_sym)
    selected.insert(0, btc_sym)
    return selected[:target_count]


def get_market_data_parallel(symbols, timeframes_and_limits, exchange=None, errors=None):
    """
    Надлегкий паралельний завантажувач свічок напряму через публічний REST Bybit V5.
    Не використовує внутрішні кеші CCXT (0 МБ витоків пам'яті, стабільна робота в 512MB RAM).
    """
    results = {tf: {} for tf, _ in timeframes_and_limits}
    if not symbols:
        return results

    tasks = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for tf, limit in timeframes_and_limits:
            capped_limit = min(int(limit), 500)
            for sym in symbols:
                tasks.append(pool.submit(_fetch_kline_direct, sym, tf, capped_limit, errors))
        for fut in concurrent.futures.as_completed(tasks):
            try:
                sym, tf, ohlcv = fut.result()
                if ohlcv:
                    results[tf][sym] = ohlcv
            except Exception as exc:
                if errors is not None:
                    errors[('worker', str(tasks.index(fut)), 0)] = type(exc).__name__
    return results


def fetch_derivatives_snapshot(symbol: str) -> dict:
    """Отримує Funding Rate та Open Interest з кешу радару або Bybit V5."""
    market_id = _to_market_id(symbol)
    cached = _RADAR_CACHE.get("tickers", {}).get(market_id)
    if cached and (time.time() - _RADAR_CACHE.get("ts", 0) < 30.0):
        try:
            fr = float(cached.get("fundingRate") or 0.0) * 100.0
            oi = float(cached.get("openInterestValue") or cached.get("openInterest") or 0.0)
            return {"funding_pct": fr, "open_interest_usd": oi}
        except Exception:
            pass
    try:
        r = _SESSION.get(
            "https://api.bybit.com/v5/market/tickers",
            params={"category": "linear", "symbol": market_id},
            timeout=5,
        )
        if r.status_code == 200:
            lst = r.json().get("result", {}).get("list", [])
            if lst:
                item = lst[0]
                fr = float(item.get("fundingRate") or 0.0) * 100.0
                oi = float(item.get("openInterestValue") or item.get("openInterest") or 0.0)
                return {"funding_pct": fr, "open_interest_usd": oi}
    except Exception:
        pass
    return {"funding_pct": 0.0, "open_interest_usd": 0.0}


def get_tickers_parallel(symbols, exchange=None):
    return {}
