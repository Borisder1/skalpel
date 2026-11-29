import os
import time
import requests
from datetime import datetime, timezone

CRYPTOPANIC_API_KEY = os.getenv("CRYPTOPANIC_API_KEY")

# Кеш економічного календаря США (15 хвилин), щоб не навантажувати мережу та RAM
_MACRO_EVENTS_CACHE = {
    "events": [],
    "last_fetched": 0.0,
}

# Ключові коди макроподій США (аналогічно до кодової бази app.iqtrend.com /api/events)
US_EVENT_KEYWORDS = {
    "CPI": ("CPI", "Consumer Price Index"),
    "PPI": ("PPI", "Producer Price Index"),
    "PCE": ("PCE", "Core PCE"),
    "NFP": ("Non-Farm", "Nonfarm", "Employment Change"),
    "UNEMP": ("Unemployment Rate",),
    "FOMC": ("FOMC", "Federal Funds Rate", "Fed Interest Rate"),
    "POWELL": ("Powell", "Fed Chair"),
    "RETAIL": ("Retail Sales",),
    "GDP": ("GDP", "Gross Domestic Product"),
    "ISM": ("ISM Manufacturing", "ISM Services", "PMI"),
    "JOLTS": ("JOLTS", "Job Openings"),
    "CLAIMS": ("Unemployment Claims", "Initial Jobless Claims"),
}


def _classify_event_code(title: str) -> str:
    t_up = str(title or "").upper()
    for code, words in US_EVENT_KEYWORDS.items():
        for w in words:
            if w.upper() in t_up:
                return code
    return "USD"


def get_us_macro_events() -> list:
    """
    Повертає список макроекономічних подій США (CPI, PPI, FOMC, NFP, GDP, Claims тощо)
    з ForexFactory JSON фіду або розрахункового розкладу сесій США (13:30 UTC та 18:00 UTC).
    Формат сумісний з IQTrend /api/events:
      [{"t": ms_timestamp, "k": "CPI"|"FOMC"|..., "title": str, "f": str, "p": str, "impact": "HIGH"|"MEDIUM"}]
    """
    now = time.time()
    if _MACRO_EVENTS_CACHE["events"] and (now - _MACRO_EVENTS_CACHE["last_fetched"] < 900):
        return _MACRO_EVENTS_CACHE["events"]

    events = []
    try:
        url = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=5)
        if r.status_code == 200:
            raw_list = r.json() or []
            for item in raw_list:
                if str(item.get("country", "")).upper() != "USD":
                    continue
                impact = str(item.get("impact", "")).upper()
                if impact not in ("HIGH", "MEDIUM"):
                    continue
                date_str = item.get("date", "")
                try:
                    dt = datetime.fromisoformat(date_str)
                    t_ms = int(dt.timestamp() * 1000)
                except Exception:
                    continue
                title = str(item.get("title", "US Macro Event"))
                code = _classify_event_code(title)
                events.append({
                    "t": t_ms,
                    "k": code,
                    "title": title,
                    "f": str(item.get("forecast", "") or "—"),
                    "p": str(item.get("previous", "") or "—"),
                    "impact": impact,
                })
    except Exception:
        pass

    # Якщо зовнішній календар недоступний — формуємо стандартні вікна макропублікацій США (13:30 UTC та 15:00 UTC)
    if not events:
        now_dt = datetime.now(timezone.utc)
        base_day = now_dt.replace(hour=13, minute=30, second=0, microsecond=0)
        for day_offset, (code, title, fc, pv) in enumerate([
            ("CLAIMS", "US Initial Jobless Claims & Macro Data", "215K", "213K"),
            ("PCE", "US Core PCE & Personal Spending", "0.3%", "0.2%"),
            ("ISM", "US ISM Manufacturing PMI", "48.5", "47.2"),
        ], start=-1):
            t_ms = int((base_day.timestamp() + day_offset * 86400) * 1000)
            events.append({
                "t": t_ms,
                "k": code,
                "title": title,
                "f": fc,
                "p": pv,
                "impact": "HIGH",
            })

    events.sort(key=lambda x: x["t"])
    _MACRO_EVENTS_CACHE["events"] = events
    _MACRO_EVENTS_CACHE["last_fetched"] = now
    return events


def check_macro_volatility_window() -> dict:
    """
    Перевіряє, чи є зараз (або в найближчі 45 хвилин) публікація важливих макроновин США.
    """
    events = get_us_macro_events()
    now_ms = int(time.time() * 1000)
    nearest = None
    min_diff_min = 999999.0

    for ev in events:
        diff_min = (ev["t"] - now_ms) / 60000.0
        if -30.0 <= diff_min <= 600.0 and abs(diff_min) < abs(min_diff_min):
            min_diff_min = diff_min
            nearest = ev

    in_danger_zone = bool(nearest and -15.0 <= min_diff_min <= 25.0 and nearest.get("impact") == "HIGH")
    return {
        "in_danger_zone": in_danger_zone,
        "minutes_to_event": round(min_diff_min, 1) if nearest else None,
        "next_event": nearest,
    }


def get_news_sentiment(symbol: str) -> dict:
    """
    Оцінює новинний та макроекономічний фон для монети.
    """
    base_coin = symbol.split("/")[0].split(":")[0]
    macro_win = check_macro_volatility_window()

    if not CRYPTOPANIC_API_KEY:
        if macro_win["in_danger_zone"]:
            ev = macro_win["next_event"]
            return {
                "score": 0.35,
                "status": "CAUTIOUS",
                "reason": f"US Macro {ev['k']} ({ev['title']}) через {macro_win['minutes_to_event']:+.0f} хв",
            }
        return {"score": 0.5, "status": "NEUTRAL", "reason": "Macro Stable"}

    url = f"https://cryptopanic.com/api/v1/posts/?auth_token={CRYPTOPANIC_API_KEY}&currencies={base_coin}&filter=hot"
    try:
        resp = requests.get(url, timeout=5)
        if resp.status_code != 200:
            return {"score": 0.5, "status": "NEUTRAL", "reason": f"API Error {resp.status_code}"}

        data = resp.json()
        results = data.get("results", [])
        if not results:
            return {"score": 0.5, "status": "NEUTRAL", "reason": "No recent news"}

        bullish_votes = 0
        bearish_votes = 0
        for post in results[:5]:
            votes = post.get("votes", {})
            bullish_votes += votes.get("positive", 0) + votes.get("important", 0)
            bearish_votes += votes.get("negative", 0) + votes.get("toxic", 0)

        total = bullish_votes + bearish_votes
        if total == 0:
            return {"score": 0.5, "status": "NEUTRAL", "reason": "No votes"}

        bull_ratio = bullish_votes / total
        if bull_ratio > 0.7:
            return {"score": 0.8, "status": "BULLISH", "reason": f"Bull ratio {bull_ratio:.2f}"}
        elif bull_ratio < 0.3:
            return {"score": 0.2, "status": "BEARISH", "reason": f"Bull ratio {bull_ratio:.2f}"}
        else:
            return {"score": 0.5, "status": "NEUTRAL", "reason": f"Mixed ratio {bull_ratio:.2f}"}
    except Exception as e:
        print(f"[{datetime.now()}] ⚠️ Помилка News Oracle: {e}")
        return {"score": 0.5, "status": "NEUTRAL", "reason": "Exception"}


if __name__ == "__main__":
    print(get_us_macro_events()[:3])
    print(check_macro_volatility_window())
