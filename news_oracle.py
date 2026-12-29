import os
import time
import requests
from datetime import datetime, timezone

CRYPTOPANIC_API_KEY = os.getenv("CRYPTOPANIC_API_KEY")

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
    from fx_signals import snapshot
    from market_sources import labor_events
    events = {}
    for item in snapshot()+labor_events():
        if item['country']!='USD' or item['impact'] not in ('High','Medium'):
            continue
        stamp = int(datetime.fromisoformat(item['date']).timestamp()*1000)
        if abs(stamp-time.time()*1000)>7*86400000:
            continue
        title = item['title']
        events[stamp,title] = dict(t=stamp,k=_classify_event_code(title),title=title,
            f=str(item.get('forecast') or '—'),p=str(item.get('previous') or '—'),
            impact=item['impact'].upper())
    return sorted(events.values(),key=lambda x:x['t'])


def check_macro_volatility_window() -> dict:
    from fx_signals import snapshot,event_gate
    now = datetime.now(timezone.utc)
    events = get_us_macro_events()
    full = [e for e in snapshot() if e['country']=='USD']
    unknown = event_gate(full,'USD',now)=='CALENDAR_UNKNOWN'
    upcoming = [((ev['t']-now.timestamp()*1000)/60000,ev) for ev in events]
    danger = [(dt,e) for dt,e in upcoming if -15<=dt<=25 and e['impact']=='HIGH']
    near = danger or [(dt,e) for dt,e in upcoming if -30<=dt<=600]
    diff,event = min(near,key=lambda x:abs(x[0]),default=(None,None))
    return dict(in_danger_zone=unknown or bool(danger),unknown=unknown,
                minutes_to_event=round(diff,1) if event else None,next_event=event)


def get_news_sentiment(symbol: str) -> dict:
    """
    Оцінює новинний та макроекономічний фон для монети.
    """
    base_coin = symbol.split("/")[0].split(":")[0]
    macro_win = check_macro_volatility_window()

    if not CRYPTOPANIC_API_KEY:
        if macro_win["in_danger_zone"]:
            ev = macro_win["next_event"]
            if not ev or macro_win.get("unknown"):
                return {"score": 0.35, "status": "CAUTIOUS", "reason": "Calendar unavailable"}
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
