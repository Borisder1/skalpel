"""
SKALPEL V15.0 — Мультимодальний AI-Оракул & Генератор Прогнозу Руху (0 MB matplotlib!)
======================================================================================
1. Виправляє баг вибору аудіо-моделей (`-tts`, `-audio`) у Google Gemini API.
2. Використовує готовий легкий PNG від `chart_renderer.py` (Pillow) замість важкого `matplotlib`.
3. Підтримує ланцюжок безкоштовних провайдерів:
   - Google AI Studio (`GEMINI_API_KEY` — вже підключений на Render!)
   - OpenRouter Free Router (`OPENROUTER_API_KEY` -> модель `openrouter/free`)
   - Groq LPU (`GROQ_API_KEY`)
   - NVIDIA NIM (`NVIDIA_API_KEY` -> автопошук живих моделей через `/v1/models`)
   - Локальний Квантовий Генератор Сценарію (0 мс фолбек без залежності від інтернету/лімітів).
"""

import os
import audit27
import base64
import requests
import pandas as pd
from datetime import datetime

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
NVIDIA_API_KEY = os.getenv("NVIDIA_API_KEY", "")

_EXCLUDED_MODEL_SUBSTRINGS = (
    "tts", "audio", "speech", "whisper", "embed", "imagen", "veo", "aqa", "Moderation", "guard"
)

_PROVIDER_STATE = {
    "gemini_checked": False,
    "gemini_model": None,
    "groq_checked": False,
    "groq_model": None,
    "nvidia_checked": False,
    "nvidia_model": None,
}


def _is_clean_chat_or_vision_model(name: str) -> bool:
    low = name.lower()
    return not any(bad.lower() in low for bad in _EXCLUDED_MODEL_SUBSTRINGS)


def _find_gemini_model() -> str:
    if _PROVIDER_STATE["gemini_checked"]:
        return _PROVIDER_STATE["gemini_model"]
    _PROVIDER_STATE["gemini_checked"] = True
    if not GEMINI_API_KEY:
        return None
    try:
        r = requests.get(
            f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}",
            timeout=8,
        )
        if r.status_code == 200:
            models = r.json().get("models", [])
            candidates = []
            for m in models:
                name = m.get("name", "").replace("models/", "")
                methods = m.get("supportedGenerationMethods", [])
                if "generateContent" in methods and ("flash" in name or "pro" in name) and _is_clean_chat_or_vision_model(name):
                    candidates.append(name)
            # Пріоритет: стабільні flash моделі (не preview-tts!)
            preferred_order = ("gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash", "gemini-flash-latest")
            chosen = None
            for pref in preferred_order:
                for c in candidates:
                    if c == pref:
                        chosen = c
                        break
                if chosen:
                    break
            if not chosen and candidates:
                # Обираємо першу модель без preview, або першу валідну
                non_prev = [c for c in candidates if "preview" not in c]
                chosen = non_prev[0] if non_prev else candidates[0]
            if chosen:
                _PROVIDER_STATE["gemini_model"] = chosen
                print(f"[{datetime.now()}] 👁️ Підключено чисту мультимодальну модель Gemini: {chosen}")
                return chosen
    except Exception:
        pass
    return None


def _find_groq_model() -> str:
    if _PROVIDER_STATE["groq_checked"]:
        return _PROVIDER_STATE["groq_model"]
    _PROVIDER_STATE["groq_checked"] = True
    if not GROQ_API_KEY:
        return None
    try:
        headers = {"Authorization": f"Bearer {GROQ_API_KEY}"}
        r = requests.get("https://api.groq.com/openai/v1/models", headers=headers, timeout=8)
        if r.status_code == 200:
            for m in r.json().get("data", []):
                cid = m.get("id", "")
                if any(k in cid.lower() for k in ("vision", "pixtral", "llama-4-scout", "llama-3.2")) and _is_clean_chat_or_vision_model(cid):
                    _PROVIDER_STATE["groq_model"] = cid
                    return cid
    except Exception:
        pass
    return None


def _find_nvidia_model() -> str:
    if _PROVIDER_STATE["nvidia_checked"]:
        return _PROVIDER_STATE["nvidia_model"]
    _PROVIDER_STATE["nvidia_checked"] = True
    if not NVIDIA_API_KEY:
        return None
    try:
        headers = {"Authorization": f"Bearer {NVIDIA_API_KEY}"}
        r = requests.get("https://integrate.api.nvidia.com/v1/models", headers=headers, timeout=8)
        if r.status_code == 200:
            models = [m.get("id", "") for m in r.json().get("data", [])]
            for kw in ("nemotron", "llama-3.3", "qwen", "mistral", "gemma"):
                for mid in models:
                    if kw in mid.lower() and _is_clean_chat_or_vision_model(mid):
                        _PROVIDER_STATE["nvidia_model"] = mid
                        print(f"[{datetime.now()}] 🧠 Знайдено живу модель NVIDIA NIM: {mid}")
                        return mid
    except Exception:
        pass
    return None


def build_local_forecast_ua(direction: str, entry: float, sl: float, tp1: float, tp2: float, key_zones: dict = None) -> str:
    """Миттєвий детермінований прогноз руху ринку українською мовою (працює завжди за 0 мс)."""
    kz = key_zones or {}
    is_long = str(direction).upper() in ("LONG", "BUY")
    pd_zone = kz.get("pd_zone", "EQUILIBRIUM")
    mtf_cnt = kz.get("mtf_bull_count", 4) if is_long else kz.get("mtf_bear_count", 4)
    retest = kz.get("retest_level")
    rsi = float(kz.get("rsi", 50.0))

    move_verb = "ріст" if is_long else "зниження"
    zone_desc = "дисконт-зоні покупок" if (is_long and pd_zone == "DISCOUNT") else (
        "преміум-зоні продажів" if (not is_long and pd_zone == "PREMIUM") else "рівновазі діапазону"
    )
    retest_part = ""
    if retest and ((is_long and sl < float(retest) < entry) or ((not is_long) and entry < float(retest) < sl)):
        retest_part = f" можливий короткий тест FVG ({float(retest):.4g}) →"

    return (
        f"MTF {mtf_cnt}/5 ТФ у {zone_desc} (RSI {rsi:.0f}):{retest_part} очікуємо {move_verb} до TP1 (фіксація 40% + Б/У) та імпульс до TP2."
    )


def ask_vision_oracle(
    df: pd.DataFrame,
    symbol: str,
    png_bytes: bytes = None,
    direction: str = "LONG",
    entry: float = 0.0,
    sl: float = 0.0,
    tp1: float = 0.0,
    tp2: float = 0.0,
    key_zones: dict = None,
) -> tuple[str, str]:
    """
    Повертає кортеж: (verdict: "BULLISH"|"BEARISH"|"NEUTRAL", forecast_ua: str).
    Якщо png_bytes вже згенеровано chart_renderer-ом — використовує його повторно без зайвих витрат CPU/RAM!
    """
    fallback_forecast = build_local_forecast_ua(direction, entry, sl, tp1, tp2, key_zones)

    if df is None or df.empty or len(df) < 12:
        return "NEUTRAL", fallback_forecast

    gemini_model = _find_gemini_model()
    groq_model = _find_groq_model()
    nvidia_model = _find_nvidia_model()

    if not (gemini_model or groq_model or OPENROUTER_API_KEY or nvidia_model):
        return "NEUTRAL", fallback_forecast

    try:
        if not png_bytes:
            from chart_renderer import render_signal_chart_png
            last_c = float(df["close"].iloc[-1])
            e_p = entry or last_c
            s_p = sl or (e_p * 0.985)
            t1_p = tp1 or (e_p * 1.015)
            t2_p = tp2 or (e_p * 1.03)
            png_bytes = render_signal_chart_png(df, symbol, direction, e_p, s_p, t1_p, t2_p, key_zones=key_zones)

        if not png_bytes:
            return "NEUTRAL", fallback_forecast

        b64_image = base64.b64encode(png_bytes).decode("utf-8")

        # 1. Google Gemini Flash (вже підключений у користувача на Render — найкращий безкоштовний Vision!)
        if gemini_model:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{gemini_model}:generateContent?key={GEMINI_API_KEY}"
            prompt = (
                f"Ти інституційний SMC-трейдер. Проаналізуй цей 15m графік {symbol} (план: {direction}). "
                f"Напиши ПЕРШИМ словом BULLISH, BEARISH або NEUTRAL, поставивши вертикальну риску '|', "
                f"а після неї одне коротке речення українською (до 140 символів): куди піде ціна і чому."
            )
            payload = {
                "contents": [{
                    "parts": [
                        {"text": prompt},
                        {"inline_data": {"mime_type": "image/png", "data": b64_image}},
                    ]
                }],
                "generationConfig": {"temperature": 0.2, "maxOutputTokens": 90},
            }
            audit27.attempt('Gemini')
            resp = requests.post(url, json=payload, timeout=10)
            if resp.status_code == 200:
                raw_txt = (
                    resp.json().get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "").strip()
                )
                if raw_txt:
                    parts = raw_txt.split("|", 1)
                    head = parts[0].upper()
                    verdict = "BULLISH" if "BULL" in head else ("BEARISH" if "BEAR" in head else "NEUTRAL")
                    comment = parts[1].strip() if len(parts) > 1 and len(parts[1].strip()) > 10 else fallback_forecast
                    return verdict, comment[:180]
            elif resp.status_code in (400, 403, 404):
                _PROVIDER_STATE["gemini_model"] = None

        # 2. OpenRouter Free Auto-Router (openrouter/free — ніколи не ламається при ротації безкоштовних моделей)
        if OPENROUTER_API_KEY:
            audit27.attempt('OpenRouter')
            resp = requests.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={"Authorization": f"Bearer {OPENROUTER_API_KEY}", "Content-Type": "application/json"},
                json={
                    "model": "openrouter/free",
                    "messages": [{
                        "role": "user",
                        "content": f"Symbol {symbol}, setup {direction}, entry {entry}, SL {sl}, TP1 {tp1}, TP2 {tp2}. Reply: BULLISH|BEARISH|NEUTRAL | short 1-sentence Ukrainian market forecast.",
                    }],
                    "max_tokens": 80,
                },
                timeout=9,
            )
            if resp.status_code == 200:
                raw_txt = resp.json().get("choices", [{}])[0].get("message", {}).get("content", "").strip()
                parts = raw_txt.split("|", 1)
                head = parts[0].upper()
                verdict = "BULLISH" if "BULL" in head else ("BEARISH" if "BEAR" in head else "NEUTRAL")
                comment = parts[1].strip() if len(parts) > 1 and len(parts[1].strip()) > 10 else fallback_forecast
                return verdict, comment[:180]

        # 3. NVIDIA NIM авто-модель (якщо ключ заданий і модель доступна)
        if nvidia_model:
            audit27.attempt('NVIDIA vision')
            resp = requests.post(
                "https://integrate.api.nvidia.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {NVIDIA_API_KEY}", "Content-Type": "application/json"},
                json={
                    "model": nvidia_model,
                    "messages": [{
                        "role": "user",
                        "content": f"SMC setup {symbol} {direction}, entry={entry}, sl={sl}, tp1={tp1}, tp2={tp2}. Reply format: BULLISH or BEARISH | 1 short sentence in Ukrainian.",
                    }],
                    "max_tokens": 80,
                    "temperature": 0.2,
                },
                timeout=9,
            )
            if resp.status_code == 200:
                raw_txt = resp.json().get("choices", [{}])[0].get("message", {}).get("content", "").strip()
                parts = raw_txt.split("|", 1)
                head = parts[0].upper()
                verdict = "BULLISH" if "BULL" in head else ("BEARISH" if "BEAR" in head else "NEUTRAL")
                comment = parts[1].strip() if len(parts) > 1 and len(parts[1].strip()) > 10 else fallback_forecast
                return verdict, comment[:180]
    except Exception:
        pass

    return "NEUTRAL", fallback_forecast
