import os
import time
import threading
import json
import ccxt
import numpy as np
import requests
import http.server
import socketserver
from ccxt.base.errors import RateLimitExceeded, BadSymbol
from json import JSONDecodeError
import pandas as pd
from datetime import datetime, timezone
from dotenv import load_dotenv
from racer_core import analyze_racer, calc_key_zones
from telegram_notifier import (
    send_telegram_message,
    send_signal,
    send_signal_with_buttons,
    poll_telegram_callbacks,
    send_position_opened,
    send_position_closed,
    send_tp1_notification,
    format_tabular_signal,
    format_tabular_order_opened,
    format_tabular_position_closed,
    format_tabular_virtual_opened,
    format_tabular_tp1,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
)
from db_logger import init_db, log_trade, update_trade_status, get_open_trades, get_trade_by_order_id, update_breakeven_status, is_blacklisted, blacklist_symbol, get_symbol_loss_count, cleanup_expired_blacklist, get_active_blacklist
from ai_signal_agent import generate_ai_signal
from quant_engine import score_setup, learn_from_trade
from adaptive_filters import AdaptiveFilterManager
from pnl_tracker import record_trade, get_summary
from ops_dashboard import record_cycle, record_event, build_24h_report
from regime_filter import check_market_regime
from logging_config import setup_file_logging

LOG_FILE = setup_file_logging("bot")

GLOBAL_LIVE_STATE = {
    "balance": 30000.0,
    "allocated_capital": 30000.0,
    "pool_net_pnl": 0.0,
    "pool_roi_pct": 0.0,
    "pool_realized_pnl": 0.0,
    "pool_unrealized_pnl": 0.0,
    "bybit_demo_balance": 0.0,
    "free_margin": 30000.0,
    "regime": "UNKNOWN",
    "bias": "NEUTRAL",
    "filter_status": "",
    "open_positions": [],
    "updated_at": "",
}


def get_or_init_capital_pool(config: dict = None) -> dict:
    """
    V17.0 Виділений Капітальний Пул $30,000 (із загального Bybit Demo балансу):
    Зберігає точку відліку в /data/capital_pool.json, щоб бот чітко знав свій стартовий банк ($30,000.00),
    рахував точний прибуток/збиток, % ROI та захищав ризик саме від $30,000!
    """
    cfg = config or {}
    alloc = float(cfg.get("allocated_capital_usd", 30000.0) or 30000.0)
    reset_id = str(cfg.get("pool_reset_id", "V17_0_30K_POOL"))
    p_dir = "/data" if os.path.isdir("/data") else os.path.dirname(os.path.abspath(__file__))
    pool_file = os.path.join(p_dir, "capital_pool.json")

    if os.path.exists(pool_file):
        try:
            with open(pool_file, "r", encoding="utf-8") as pf:
                pdata = json.load(pf)
            if pdata.get("pool_reset_id") == reset_id and float(pdata.get("allocated_capital_usd", 0)) == alloc:
                return pdata
        except Exception:
            pass

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    pdata = {
        "pool_reset_id": reset_id,
        "allocated_capital_usd": alloc,
        "pool_epoch_ts": now_str,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        tmp = pool_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as wf:
            json.dump(pdata, wf, indent=2, ensure_ascii=False)
        os.replace(tmp, pool_file)
        print(f"[CapitalPool] 🏦 Ініціалізовано виділений пул ${alloc:,.2f} USDT (відлік: {now_str})")
    except Exception as e_pf:
        print(f"[CapitalPool] ⚠️ Не вдалося зберегти capital_pool.json: {e_pf}")
    return pdata


def get_trading_pool_state(config: dict = None, open_positions: list = None, actual_bybit_free: float = None, actual_bybit_total: float = None) -> dict:
    """Повертає актуальний стан виділеного пулу $30,000 (реалізований + плаваючий PnL, вільна маржа пулу, % ROI)."""
    pinfo = get_or_init_capital_pool(config)
    alloc = float(pinfo.get("allocated_capital_usd", 30000.0))
    epoch_ts = str(pinfo.get("pool_epoch_ts", "2026-12-15 00:00:00"))
    lev = max(1.0, float((config or {}).get("leverage", 3.0) or 3.0))

    realized_pnl = 0.0
    pool_trades = 0
    pool_wins = 0
    try:
        from db_logger import get_db_conn
        with get_db_conn() as conn:
            r = conn.execute(
                """
                SELECT COALESCE(SUM(pnl), 0.0), COUNT(*), SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END)
                FROM trades
                WHERE status IN ('WIN', 'LOSS') AND timestamp >= ?
                """,
                (epoch_ts,),
            ).fetchone()
            if r:
                realized_pnl = float(r[0] or 0.0)
                pool_trades = int(r[1] or 0)
                pool_wins = int(r[2] or 0)
    except Exception:
        pass

    unrealized_pnl = 0.0
    locked_margin = 0.0
    for pos in (open_positions or []):
        try:
            contracts = float(pos.get("contracts") or pos.get("info", {}).get("size") or 0.0)
            ep = float(pos.get("entryPrice") or pos.get("info", {}).get("entryPrice") or 0.0)
            upnl = float(pos.get("unrealizedPnl") or pos.get("info", {}).get("unrealisedPnl") or 0.0)
            unrealized_pnl += upnl
            if contracts > 0 and ep > 0:
                locked_margin += (contracts * ep) / lev
        except Exception:
            pass

    pool_equity = max(1000.0, alloc + realized_pnl + unrealized_pnl)
    pool_free = max(0.0, pool_equity - locked_margin)
    if actual_bybit_free is not None and actual_bybit_free > 0:
        pool_free = min(pool_free, float(actual_bybit_free))
    net_pnl = pool_equity - alloc
    roi_pct = (net_pnl / alloc) * 100.0 if alloc > 0 else 0.0
    return {
        "allocated_capital": round(alloc, 2),
        "pool_epoch_ts": epoch_ts,
        "pool_equity": round(pool_equity, 2),
        "pool_free_usdt": round(pool_free, 2),
        "pool_realized_pnl": round(realized_pnl, 2),
        "pool_unrealized_pnl": round(unrealized_pnl, 2),
        "pool_net_pnl": round(net_pnl, 2),
        "pool_roi_pct": round(roi_pct, 2),
        "pool_trades": pool_trades,
        "pool_wins": pool_wins,
        "bybit_demo_balance": round(float(actual_bybit_total or 0.0), 2),
    }


def build_api_state_payload() -> dict:
    """Формує легкий JSON-стан бота для Головної Сторінки Веб-Терміналу (0 МБ зайвої RAM)."""
    payload = {
        "live": GLOBAL_LIVE_STATE,
        "summary": {"total_trades": 0, "wins": 0, "losses": 0, "win_rate": 0.0, "profit_factor": 0.0, "net_pnl": 0.0},
        "best_trades": [],
        "recent_trades": [],
        "open_trades": [],
        "top_coins": [],
        "ai_weights": {},
    }
    try:
        from db_logger import get_db_conn
        pinfo = get_or_init_capital_pool()
        epoch_ts = str(pinfo.get("pool_epoch_ts", "2026-12-15 00:00:00"))
        with get_db_conn() as conn:
            # Спочатку перевіряємо статистику поточного виділеного пулу $30,000; якщо пул щойно стартував (0 угод) — показуємо чистий 0.00$ старт пулу!
            row = conn.execute(
                """
                SELECT COUNT(*) as total,
                       SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as wins,
                       SUM(CASE WHEN pnl <= 0 THEN 1 ELSE 0 END) as losses,
                       SUM(CASE WHEN pnl > 0 THEN pnl ELSE 0 END) as gross_win,
                       SUM(CASE WHEN pnl < 0 THEN ABS(pnl) ELSE 0 END) as gross_loss,
                       SUM(pnl) as net_pnl
                FROM trades
                WHERE status IN ('WIN', 'LOSS') AND timestamp >= ?
                """,
                (epoch_ts,),
            ).fetchone()
            if row and row[0]:
                total = int(row[0] or 0)
                wins = int(row[1] or 0)
                losses = int(row[2] or 0)
                gw = float(row[3] or 0.0)
                gl = float(row[4] or 0.0)
                net = float(row[5] or 0.0)
                payload["summary"] = {
                    "total_trades": total,
                    "wins": wins,
                    "losses": losses,
                    "win_rate": round((wins / total * 100.0) if total > 0 else 0.0, 1),
                    "profit_factor": round((gw / gl) if gl > 0 else (9.99 if gw > 0 else 0.0), 2),
                    "net_pnl": round(net, 2),
                }

            best_rows = conn.execute(
                """
                SELECT symbol, direction, entry_price, stop_loss, take_profit_2, pnl, status, timestamp, quant_score
                FROM trades
                WHERE status IN ('WIN', 'LOSS') AND pnl > 0
                ORDER BY pnl DESC LIMIT 10
                """
            ).fetchall()
            payload["best_trades"] = [
                {
                    "symbol": r[0], "direction": r[1], "entry": float(r[2] or 0),
                    "sl": float(r[3] or 0), "tp": float(r[4] or 0), "pnl": round(float(r[5] or 0), 2),
                    "status": r[6], "timestamp": r[7], "score": round(float(r[8] or 0.72) * 100, 0),
                }
                for r in best_rows
            ]

            rec_rows = conn.execute(
                """
                SELECT symbol, direction, entry_price, stop_loss, take_profit_2, pnl, status, timestamp, quant_score
                FROM trades
                WHERE status IN ('WIN', 'LOSS')
                ORDER BY id DESC LIMIT 25
                """
            ).fetchall()
            payload["recent_trades"] = [
                {
                    "symbol": r[0], "direction": r[1], "entry": float(r[2] or 0),
                    "sl": float(r[3] or 0), "tp": float(r[4] or 0), "pnl": round(float(r[5] or 0), 2),
                    "status": r[6], "timestamp": r[7], "score": round(float(r[8] or 0.72) * 100, 0),
                }
                for r in rec_rows
            ]

            open_rows = conn.execute(
                """
                SELECT symbol, direction, entry_price, stop_loss, take_profit_1, take_profit_2, status, timestamp, quant_score, breakeven_activated
                FROM trades
                WHERE status = 'OPEN'
                ORDER BY id DESC LIMIT 15
                """
            ).fetchall()
            payload["open_trades"] = [
                {
                    "symbol": r[0], "direction": r[1], "entry": float(r[2] or 0),
                    "sl": float(r[3] or 0), "tp1": float(r[4] or 0), "tp2": float(r[5] or 0),
                    "status": r[6], "timestamp": r[7], "score": round(float(r[8] or 0.72) * 100, 0),
                    "be": int(r[9] or 0),
                }
                for r in open_rows
            ]

            coin_rows = conn.execute(
                """
                SELECT symbol, COUNT(*) as cnt,
                       SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as w,
                       SUM(pnl) as net
                FROM trades
                WHERE status IN ('WIN', 'LOSS') AND ABS(pnl) <= 650
                GROUP BY symbol
                HAVING cnt >= 2
                ORDER BY net DESC LIMIT 12
                """
            ).fetchall()
            payload["top_coins"] = [
                {
                    "symbol": r[0], "trades": int(r[1]), "wins": int(r[2] or 0),
                    "wr": round((int(r[2] or 0) / int(r[1]) * 100.0), 1),
                    "net_pnl": round(float(r[3] or 0.0), 2),
                }
                for r in coin_rows
            ]
    except Exception as e_api:
        payload["error"] = str(e_api)

    # Підтягуємо верифіковану біржову історію з /data/bybit_closed_pnl.json ТІЛЬКИ для таблиці best_trades (не перезаписуючи чистий лічильник пулу $30,000!)
    try:
        pnl_json_path = os.path.join(_data_dir, "bybit_closed_pnl.json")
        if os.path.exists(pnl_json_path):
            with open(pnl_json_path, "r", encoding="utf-8") as jf:
                jdata = json.load(jf)
            jtrades = jdata.get("trades", []) if isinstance(jdata, dict) else []
            if jtrades and not payload["best_trades"]:
                sorted_best = sorted(jtrades, key=lambda x: float(x.get("closed_pnl", 0)), reverse=True)[:10]
                payload["best_trades"] = [
                    {
                        "symbol": t.get("symbol", ""),
                        "direction": "LONG" if str(t.get("side", "")).lower() == "sell" else "SHORT",
                        "entry": float(t.get("entry_price", 0)),
                        "sl": 0.0,
                        "tp": float(t.get("exit_price", 0)),
                        "pnl": round(float(t.get("closed_pnl", 0)), 2),
                        "status": "WIN",
                        "timestamp": t.get("updated_time", ""),
                        "score": 84,
                    }
                    for t in sorted_best if float(t.get("closed_pnl", 0)) > 0
                ]
            if jtrades and len(payload["recent_trades"]) < 5:
                payload["recent_trades"] = [
                    {
                        "symbol": t.get("symbol", ""),
                        "direction": "LONG" if str(t.get("side", "")).lower() == "sell" else "SHORT",
                        "entry": float(t.get("entry_price", 0)),
                        "sl": 0.0,
                        "tp": float(t.get("exit_price", 0)),
                        "pnl": round(float(t.get("closed_pnl", 0)), 2),
                        "status": "WIN" if float(t.get("closed_pnl", 0)) >= 0 else "LOSS",
                        "timestamp": t.get("updated_time", ""),
                        "score": 78,
                    }
                    for t in jtrades[:25]
                ]
    except Exception:
        pass

    try:
        from quant_engine import _load_weights
        payload["ai_weights"] = _load_weights()
    except Exception:
        pass
    try:
        from news_oracle import get_us_macro_events, check_macro_volatility_window
        payload["macro_events"] = get_us_macro_events()[-12:]
        payload["macro_window"] = check_macro_volatility_window()
    except Exception:
        payload["macro_events"] = []
        payload["macro_window"] = {}
    return payload


def start_health_server():
    """Фоновий HTTP-сервер для проходження health check на Render та роздачі Веб-Терміналу і /api/state."""
    port = int(os.environ.get("PORT", 10000))
    
    class HealthHandler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/health":
                self.send_response(200)
                self.send_header("Content-type", "text/plain")
                self.end_headers()
                self.wfile.write(b"OK")
            elif self.path.startswith("/api/state"):
                data = build_api_state_payload()
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-type", "application/json; charset=utf-8")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(body)
            elif self.path.startswith("/") or self.path.startswith("/terminal"):
                term_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web_terminal.html")
                if os.path.exists(term_path):
                    self.send_response(200)
                    self.send_header("Content-type", "text/html; charset=utf-8")
                    self.end_headers()
                    with open(term_path, "rb") as tf:
                        self.wfile.write(tf.read())
                else:
                    self.send_response(200)
                    self.send_header("Content-type", "text/plain")
                    self.end_headers()
                    self.wfile.write(b"OK")
            else:
                self.send_response(404)
                self.end_headers()
                
        def log_message(self, format, *args):
            pass
            
    def _run():
        try:
            socketserver.TCPServer.allow_reuse_address = True
            with socketserver.TCPServer(("", port), HealthHandler) as httpd:
                print(f"[{datetime.now()}] 🏥 Health & Web Terminal сервер запущено на порту {port}")
                httpd.serve_forever()
        except Exception as e:
            print(f"[{datetime.now()}] ⚠️ Не вдалося запустити Health-сервер: {e}")
            
    threading.Thread(target=_run, name="health-server", daemon=True).start()


load_dotenv()

API_KEY = os.getenv("BYBIT_API_KEY")
API_SECRET = os.getenv("BYBIT_API_SECRET")

# V11.2: Persistent Disk для конфігу
_data_dir = "/data" if os.path.isdir("/data") else os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(_data_dir, 'active_config.json')

# V11.3 fix: Завжди оновлюємо /data/active_config.json з git-версії при старті
_script_config = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'active_config.json')
if CONFIG_PATH != _script_config and os.path.exists(_script_config):
    try:
        import shutil
        shutil.copy(_script_config, CONFIG_PATH)
        print(f"[startup] ✅ active_config.json оновлено з git → {CONFIG_PATH}")
    except Exception as e:
        print(f"[startup] ⚠️ Не вдалося оновити active_config.json до /data: {e}")

TIMEFRAME = "15m"
MIN_CANDLES_REQUIRED = 50
DEBUG_PAIRS = set()  # V10.2: Вимкнено для продакшн (було BEAT, BILL)

# V9.0: Module-level daily loss counter (thread-safe via GIL)
_daily_loss_counter = {"count": 0, "day": None}


def format_signal(signal: dict) -> str:
    def fmt_price(p: float) -> str:
        if p >= 1:
            return f"{p:.4f}"
        elif p >= 0.01:
            return f"{p:.5f}"
        elif p >= 0.001:
            return f"{p:.6f}"
        else:
            return f"{p:.8f}"

    direction = signal["direction"]
    symbol = signal["symbol"].replace("/USDT:USDT", "")
    emoji = "🟢 LONG" if direction == "LONG" else "🔴 SHORT"
    entry = float(signal["entry"])
    sl = float(signal["sl"])
    tp1 = float(signal["tp1"])
    tp2 = float(signal["tp2"])
    risk = abs(entry - sl)
    reward = abs(tp1 - entry)
    rr = round(reward / risk, 1) if risk > 0 else 0
    atr_val = float(signal.get("atr", 0) or 0)
    atr_str = f"{atr_val:.6f}" if atr_val < 0.001 else f"{atr_val:.4f}"
    return (
        f"⚡ <b>{emoji} | {symbol}</b>\n"
        f"━━━━━━━━━━━━━━━\n"
        f"📍 Вхід:  <b>{fmt_price(entry)}</b>\n"
        f"🛡 SL:    <b>{fmt_price(sl)}</b>\n"
        f"🎯 TP1:  <b>{fmt_price(tp1)}</b>\n"
        f"🎯 TP2:  <b>{fmt_price(tp2)}</b>\n"
        f"━━━━━━━━━━━━━━━\n"
        f"📊 R:R = 1:{rr} | ATR={atr_str}\n"
        f"🕐 {datetime.now().strftime('%H:%M %d.%m')}"
    )


def calc_dynamic_tp(direction: str, entry: float, sl: float, adx: float, rel_vol: float, is_impulse: bool, default_tp1_rr: float = 3.00, default_tp2_rr: float = 4.80):
    risk = max(abs(entry - sl), 1e-10)
    
    # V16.0 TradingView Asymmetric Ruler Model (Ризик $100 -> Заробіток 1:3 до 1:5 = +$300..+$500!):
    # Жодних ранніх зрізань по $28! На +1.35R переводимо 100% об'єму в Безубиток (+0.22R),
    # на TP1 (1:3.0) фіксуємо 60% великого профіту, а 40% Runner іде до TP2 (1:4.6..1:5.0)!
    if adx >= 25.0 and is_impulse:
        tp1_rr = 3.20
        tp2_rr = 5.00
        regime_label = f"🚀 ТРЕНД 1:5 (ADX {adx:.1f})"
        reasoning = f"Сильний тренд (ADX={adx:.1f}). Б/У на +1.35R (0% зрізу), фіксація 60% на 1:{tp1_rr:.1f} (+${tp1_rr*100:.0f} темп), 40% Runner до 1:{tp2_rr:.1f} (+${tp2_rr*100:.0f} темп)."
    elif adx < 18.0 or rel_vol < 0.80:
        tp1_rr = 2.80
        tp2_rr = 4.20
        regime_label = f"🎯 СТРУКТУРА 1:4.2 (ADX {adx:.1f})"
        reasoning = f"Чиста структура SMC (ADX={adx:.1f}). Б/У на +1.35R, основна ціль 1:{tp1_rr:.1f}, макро-ціль 1:{tp2_rr:.1f}."
    else:
        tp1_rr = 3.00
        tp2_rr = 4.60
        regime_label = f"💎 СТАНДАРТ 1:3 → 1:4.6 (ADX {adx:.1f})"
        reasoning = f"Модель TradingView Ruler: Ризик ~$100 → Б/У на +1.35R → TP1 1:{tp1_rr:.1f} (60%) → TP2 1:{tp2_rr:.1f} (40%)."

    if direction == "LONG":
        tp1_price = entry + risk * tp1_rr
        tp2_price = entry + risk * tp2_rr
    else:
        tp1_price = entry - risk * tp1_rr
        tp2_price = entry - risk * tp2_rr

    return tp1_price, tp2_price, tp1_rr, tp2_rr, regime_label, reasoning

# Зберігаємо стан для кожної пари (остання свічка, де знайдено сетап)
last_setup_bars = {}
last_order_times = {}
# FIXED: глобальні обмеження ризику депозиту.
MAX_DAILY_LOSS_PCT = 25.0
MAX_SESSION_DRAWDOWN_PCT = 20.0
MIN_ORDER_INTERVAL_SEC = 1.2

def safe_api_call(fn, *args, retries=3, base_sleep=1.0, **kwargs):
    # FIXED: retry/backoff wrapper для нестабільного Bybit API.
    for attempt in range(1, retries + 1):
        try:
            return fn(*args, **kwargs)
        except RateLimitExceeded:
            time.sleep(base_sleep * attempt)
        except Exception:
            if attempt >= retries:
                raise
            time.sleep(base_sleep * attempt)
    return None

def calculate_kelly_risk(base_risk_pct: float, quant_score: float) -> float:
    """Розраховує ризик за спрощеним критерієм Келлі на основі квантової оцінки."""
    score = float(quant_score or 0.65)
    # Якщо сигнал дуже слабкий, ріжемо ризик навпіл
    if score < 0.5:
        return base_risk_pct * 0.5
    # Множник від 0.8 до 2.5 (експоненційний ріст при високій впевненості)
    multiplier = (score / 0.65) ** 2
    # Hard Cap: Келлі не може перевищувати базовий ризик більше ніж у 2.5 рази або 2.0% абсолютно
    kelly_risk = base_risk_pct * multiplier
    return min(max(kelly_risk, 0.1), 2.0)

def extract_usdt_equity(balance: dict, fallback: float = 10000.0) -> float:
    """Return account equity/total balance, not free margin.

    Risk guards must use equity/total. Using `free` falsely shows huge DD when
    margin is locked in open orders/positions.
    """
    if not isinstance(balance, dict):
        return fallback

    usdt = balance.get("USDT") or {}
    for key in ("total", "equity", "free"):
        try:
            value = float(usdt.get(key) or 0.0)
            if value > 0:
                return value
        except (TypeError, ValueError):
            pass

    info = balance.get("info") or {}
    result = info.get("result") or {}
    accounts = result.get("list") or []
    for account in accounts:
        for key in ("totalEquity", "totalWalletBalance", "walletBalance"):
            try:
                value = float(account.get(key) or 0.0)
                if value > 0:
                    return value
            except (TypeError, ValueError):
                pass
        for coin in account.get("coin", []) or []:
            if str(coin.get("coin", "")).upper() == "USDT":
                for key in ("equity", "walletBalance", "usdValue"):
                    try:
                        value = float(coin.get(key) or 0.0)
                        if value > 0:
                            return value
                    except (TypeError, ValueError):
                        pass

    return fallback


def build_runtime_config(base_config: dict, dry_cycles_without_setups: int) -> dict:
    """V16.1: М'яка адаптація тільки після повних 15-30 хв тиші (36+ циклів по 25с), без просідання в шум ADX<14."""
    cfg = dict(base_config)

    if dry_cycles_without_setups >= 36:
        cfg["vol_mult"] = max(0.75, float(cfg.get("vol_mult", 0.90)) - 0.05)
    if dry_cycles_without_setups >= 54:
        cfg["fvg_min_size"] = max(0.05, float(cfg.get("fvg_min_size", 0.08)) - 0.02)
    if dry_cycles_without_setups >= 72:
        cfg["adx_thresh"] = max(14, int(cfg.get("adx_thresh", 16)) - 1)
        cfg["adx_min"] = max(14.0, float(cfg.get("adx_min", 14.0)))
        cfg["vol_multiplier_min"] = max(0.65, float(cfg.get("vol_multiplier_min", cfg.get("vol_mult", 0.85))) - 0.05)

    return cfg



def select_symbols_for_scan(exchange, symbols: list, config: dict, cycle_index: int) -> list:
    """Режим розвідки: використовує вже відсортовані за 24h об'ємом топ-ліквідні пари та ротує хвіст списку (0 зайвих API/RAM викликів)."""
    max_symbols = int(config.get("max_symbols", 40))
    scout_top_n = int(config.get("scout_top_n", 25))
    rotate_step = int(config.get("rotate_step", 15))

    if not symbols:
        return []

    ranked = list(symbols)

    head = ranked[:max(0, min(scout_top_n, max_symbols))]
    tail_pool = ranked[len(head):]

    if not tail_pool or len(head) >= max_symbols:
        return ranked[:max_symbols]

    rotation_offset = (cycle_index * max(1, rotate_step)) % len(tail_pool)
    rotated_tail = tail_pool[rotation_offset:] + tail_pool[:rotation_offset]
    tail_needed = max_symbols - len(head)

    return head + rotated_tail[:tail_needed]

def load_dynamic_config():
    """Динамічно завантажує налаштування стратегії з active_config.json."""
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, 'r') as f:
                return json.load(f)
        except JSONDecodeError as e:
            print(f"Помилка завантаження active_config.json: {e}")
            # Fallback: інколи після ручного merge в файлі залишається зайвий хвіст.
            # Підхоплюємо перший валідний JSON-об'єкт, щоб бот не падав/не втрачав runtime-конфіг.
            try:
                with open(CONFIG_PATH, 'r') as f:
                    raw = f.read()
                decoder = json.JSONDecoder()
                parsed, idx = decoder.raw_decode(raw.lstrip())
                if isinstance(parsed, dict):
                    print(
                        f"[{datetime.now()}] ⚠️ active_config.json містить зайві дані після JSON (позиція {idx}). "
                        "Використовуємо перший валідний об'єкт."
                    )
                    # Самолікування: перезаписуємо файл чистим JSON, щоб прибрати помилку назавжди.
                    try:
                        temp_path = CONFIG_PATH + ".tmp"
                        with open(temp_path, 'w') as wf:
                            json.dump(parsed, wf, ensure_ascii=False, indent=4)
                            wf.write("\n")
                        os.replace(temp_path, CONFIG_PATH)
                        print(f"[{datetime.now()}] 🛠 active_config.json автоматично очищено від зайвих даних.")
                    except Exception as write_error:
                        print(f"[{datetime.now()}] ⚠️ Не вдалося авто-відновити active_config.json: {write_error}")
                    return parsed
            except Exception as fallback_error:
                print(f"[{datetime.now()}] ⚠️ Fallback-парсинг active_config.json не вдався: {fallback_error}")
        except Exception as e:
            print(f"Помилка завантаження active_config.json: {e}")
    
    # Дефолтні налаштування
    return {
        "use_demo": True,
        "base_url": "https://api-demo.bybit.com",
        "api_key": "",
        "api_secret": "",
        "dry_run": True,
        "fib_level": 0.5,
        "sl_atr_mult": 1.0,
        "tp1_rr": 1.0,
        "tp2_rr": 2.5,
        "risk_pct": 0.5,
        "leverage": 3.0,
        "max_position_notional_pct": 30.0,
        "liq_lookback": 20,
        "adx_thresh": 15,
        "adx_min": 12,
        "adx_adaptive_window": 20,
        "adx_adaptive_factor": 0.7,
        "vol_mult": 1.0,
        "vol_multiplier_min": 0.8,
        "fvg_min_size": 0.08,
        "max_symbols": 120,
        "symbol_offset": 0,
        "scout_top_n": 40,
        "rotate_step": 20,
    }

def get_all_usdt_symbols(exchange, max_symbols=None):
    """Отримує активні USDT крипто-ф'ючерси на Bybit, відсортовані за 24h об'ємом (ліквідністю)."""
    print(f"[{datetime.now()}] Завантаження списку монет з Bybit...")
    exchange.load_markets()
    
    # Відсіємо TradFi / US Stocks perps, які вимагають окремої угоди (110126) та не є криптою
    EXCLUDED_TRADFI = {
        'AAPL', 'TSLA', 'AMZN', 'MSFT', 'GOOGL', 'GOOG', 'META', 'NVDA', 'BABA',
        'ARM', 'AMAT', 'AAOI', 'ASTS', 'ALAB', 'AEHR', 'ANET', 'AAL', 'ABBV', 'ADBE',
        'AMGN', 'APLD', 'ASML', 'ATH', 'AWE', 'AXTI', 'B2', 'B3', 'BAC', 'BAN', 'BBX',
        'COIN', 'MSTR', 'PLTR', 'AMD', 'INTC', 'NFLX', 'DIS', 'PYPL', 'UBER', 'HOOD',
        '4STOCK', 'GME', 'AMC', 'CRCL', 'QQQ', 'TQQQ', 'SQQQ', 'SNXX', 'SPY', 'IWM',
        'DIA', 'SOXX', 'UVXY', 'VIX', 'TLT', 'EEM', 'GLD', 'SLV', 'USO', 'UNG',
        'SOXL', 'SOXS', 'KORU', 'TNA', 'TZA', 'LABU', 'LABD', 'NVDL', 'NVDU', 'TSLL', 'TSLQ', 'CONL',
        'MSTU', 'MSTX', 'MSTZ', 'UPRO', 'SPXL', 'SPXS', 'SPXU', 'FNGU', 'FNGD', 'YINN', 'YANG', 'TECL',
        'TECS', 'BITX', 'IBIT', 'ETHA', 'FBTC', 'GBTC', 'XLE', 'XLF', 'XLK', 'ARKK', 'SMH', 'KWEB',
        'FXI', 'EWZ', 'EWJ', 'EWY', 'HYG', 'LQD', 'GDX', 'GDXJ', 'URA', 'NUGT', 'DUST', 'BOIL', 'KOLD',
        'UCO', 'SCO', 'ORCL', 'CRM', 'AVGO', 'MU', 'QCOM', 'TSM', 'SMCI', 'JPM', 'WMT', 'NKE', 'SBUX',
        'RIVN', 'LCID', 'NIO', 'XPEV', 'SHOP', 'SNOW', 'RBLX', 'SOFI', 'MARA', 'RIOT', 'CLSK', 'IREN',
        'CORZ', 'BITF', 'CIFR', 'WULF', 'GLXY', 'BMNR', 'SBET', 'CRWV', 'OKLO', 'RKLB', 'IONQ', 'RGTI',
        'QBTS', 'HIMS', 'CVNA', 'SNDK', 'WDC', 'STX', 'DELL', 'HPQ', 'IBM', 'CSCO', 'ORCL', 'SAP', 'NOW', 'PANW', 'CRWD', 'ZS', 'DDOG', 'NET', 'MDB', 'TEAM', 'WDAY', 'ADSK', 'SNPS', 'CDNS', 'KLAC', 'LRCX', 'MRVL', 'ON', 'MPWR', 'SWKS', 'QRVO', 'TXN', 'ADI', 'NXPI', 'MCHP', 'GFS', 'UMC', 'ASX', 'CL', 'NBIS', 'GC', 'SI', 'HG', 'NG', 'BZ', 'WTI', 'BRENT', 'SPX', 'NDX', 'DJI', 'XAU', 'XAG', 'XAUT', 'PAXG_STOCK', 'USOIL', 'UKOIL', 'NATGAS',
        'SKHYNIX', 'SKHY', 'SPCX', 'ANT', 'OPENAI', 'ANTHROPIC', 'STRIPE', 'XAI', 'DATABRICKS', 'DISCORD', 'KRAKEN',
        'SAMSUNG', 'HYUNDAI', 'TOYOTA', 'SONY', 'XIAOMI', 'TENCENT', 'MEITUAN', 'JD', 'BIDU', 'PDD', 'BYD', 'BILI', 'SPOT',
        'MUU', 'MUD', 'AMDL', 'AMDD', 'PLTU', 'PLTD', 'GGLL', 'GGLS', 'MSFU', 'MSFD', 'AMZU', 'AMZD', 'AAPU', 'AAPD',
        'METU', 'METD', 'NFXL', 'NFXS', 'BRKU', 'AVL', 'AVS', 'TSMX', 'SMCX', 'NVDL', 'NVDS', 'TSLL', 'TSLS', 'CONL',
        'DOGE', '1000PEPE', 'ENA', 'ACE', 'WLD', 'ELSA', 'TRUMP', 'FIGHT', 'WIF'
    }
    raw_symbols = []
    for symbol, market in exchange.markets.items():
        if market.get('linear') and market.get('quote') == 'USDT' and market.get('type') == 'swap':
            if market.get('active'):
                base = market.get('base', '')
                m_info = market.get('info') or {}
                sub_t = str(m_info.get('subType') or m_info.get('contractType') or '').lower()
                # Відсікаємо Pre-IPO та акційні деривативи на рівні метаданих Bybit
                if 'stock' in sub_t or 'equity' in sub_t or 'pre' in sub_t:
                    continue
                if base not in EXCLUDED_TRADFI:
                    raw_symbols.append(symbol)
    
    print(f"[{datetime.now()}] Знайдено {len(raw_symbols)} USDT крипто-пар. Ранжуємо за 24h об'ємом...")
    try:
        tickers = exchange.fetch_tickers(params={'category': 'linear'})
        def get_turnover(sym):
            t = tickers.get(sym, {}) if isinstance(tickers, dict) else {}
            info = t.get('info', {}) if isinstance(t, dict) else {}
            return float(info.get('turnover24h') or t.get('quoteVolume') or 0.0)
        symbols = sorted(raw_symbols, key=get_turnover, reverse=True)
        symbols = [s for s in symbols if get_turnover(s) >= 1_000_000]
        if symbols:
            top_preview = ", ".join([s.split("/")[0] for s in symbols[:8]])
            print(f"[{datetime.now()}] 🔝 Топ-ліквідні крипто-пари: {top_preview}...")
        else:
            symbols = sorted(raw_symbols)
    except Exception as e_vol:
        print(f"[{datetime.now()}] ⚠️ Не вдалося відсортувати за об'ємом: {e_vol}")
        symbols = sorted(raw_symbols)

    if max_symbols:
        print(f"[{datetime.now()}] Обмежуємо сканування до {max_symbols} пар (щоб не впиратись у Rate Limit).")
        symbols = symbols[:max_symbols]

    # V13 MEMORY DIET: Видаляємо з пам'яті CCXT 3800+ зайвих спотових/опціонних ринків та важкі сирі поля info (~120MB економії RAM!)
    try:
        keep_set = set(symbols)
        for k in list(exchange.markets.keys()):
            if k not in keep_set:
                m_obj = exchange.markets.pop(k, None)
                if m_obj and m_obj.get("id") in getattr(exchange, "markets_by_id", {}):
                    exchange.markets_by_id.pop(m_obj.get("id"), None)
            else:
                info = exchange.markets[k].get("info")
                if isinstance(info, dict):
                    exchange.markets[k]["info"] = {
                        "lotSizeFilter": info.get("lotSizeFilter", {}),
                        "priceFilter": info.get("priceFilter", {}),
                    }
        if hasattr(exchange, "currencies"):
            exchange.currencies = {}
        if hasattr(exchange, "tickers"):
            exchange.tickers = {}
        exchange.last_json_response = None
        exchange.last_http_response = None
        import gc
        gc.collect()
    except Exception as e_trim:
        print(f"[{datetime.now()}] ⚠️ Market memory trim warning: {e_trim}")

    print(f"[{datetime.now()}] Знайдено {len(symbols)} ліквідних USDT пар для сканування (пам'ять CCXT оптимізовано)!")
    return symbols

def init_bybit(config: dict):
    """Ініціалізація Bybit для демо-торгівлі за допомогою API-ключів."""
    use_demo = bool(config.get("use_demo", True))
    base_url = config.get("base_url") or ("https://api-demo.bybit.com" if use_demo else "https://api.bybit.com")
    # Path A v2: Пріоритет ключів — ENV VARS > bybit_keys.json > config
    # Render Dashboard env vars завжди мають найвищий пріоритет
    api_key = API_KEY  # з os.getenv("BYBIT_API_KEY")
    api_secret = API_SECRET  # з os.getenv("BYBIT_API_SECRET")
    key_source = "Environment Variables"
    
    # Fallback: якщо env vars пусті — пробуємо bybit_keys.json
    if not api_key or not api_secret:
        keys_file = os.path.join(_data_dir, "bybit_keys.json")
        if os.path.exists(keys_file):
            try:
                with open(keys_file, 'r', encoding='utf-8') as kf:
                    kdata = json.load(kf)
                    if kdata.get("api_key") and kdata.get("api_secret"):
                        api_key = kdata["api_key"].strip()
                        api_secret = kdata["api_secret"].strip()
                        key_source = keys_file
            except Exception as e_kf:
                print(f"[{datetime.now()}] ⚠️ Не вдалося прочитати {keys_file}: {e_kf}")
    
    # Fallback: якщо і json пустий — пробуємо config
    if not api_key or not api_secret:
        api_key = config.get("api_key") or ""
        api_secret = config.get("api_secret") or ""
        if api_key:
            key_source = "active_config.json"
    
    if api_key:
        print(f"[{datetime.now()}] 🔑 API ключі завантажено з: {key_source} (Key: ...{api_key[-4:]})")
    else:
        print(f"[{datetime.now()}] ⚠️ API ключі не знайдено в жодному джерелі!")
    
    # Синхронізуємо bybit_keys.json з env vars
    if API_KEY and API_SECRET:
        _kf_path = os.path.join(_data_dir, "bybit_keys.json")
        try:
            with open(_kf_path, 'w', encoding='utf-8') as kf:
                json.dump({"api_key": API_KEY, "api_secret": API_SECRET}, kf, indent=2)
            print(f"[{datetime.now()}] 💾 bybit_keys.json синхронізовано з env vars")
        except Exception:
            pass

    if use_demo:
        print(f"[{datetime.now()}] ⚠️ DEMO MODE — реальні гроші не використовуються ({base_url})")
    else:
        print(f"[{datetime.now()}] 🔴 LIVE MODE — реальні гроші! ({base_url})")

    exchange_params = {
        'enableRateLimit': True,
        'timeout': 15000,
        'urls': {'api': base_url},
        'options': {
            'defaultType': 'linear',
            'fetchMarkets': ['linear'],
            'adjustForTimeDifference': True,
            'recvWindow': 20000
        }
    }
    
    if api_key and api_secret:
        exchange_params['apiKey'] = api_key
        exchange_params['secret'] = api_secret
        print(f"[{datetime.now()}] API-ключі виявлені. Авторизуємось на Bybit.")
    else:
        print(f"[{datetime.now()}] API-ключі відсутні. Використовуємо публічний доступ.")

    exchange = ccxt.bybit(exchange_params)
    
    # Активуємо режим Demo Trading для безпеки
    try:
        if use_demo:
            exchange.enableDemoTrading(True)
            print(f"[{datetime.now()}] 🟢 Успішно активовано BYBIT DEMO TRADING.")
    except Exception as e:
        print(f"[{datetime.now()}] ⚠️ Не вдалося активувати Demo Trading: {e}")

    try:
        exchange.load_time_difference()
    except Exception as e:
        print(f"Попередження при синхронізації часу: {e}")
        
    return exchange

def fetch_data(exchange, symbol, timeframe, limit=100):
    """Отримує OHLCV дані з біржі."""
    ohlcv = exchange.fetch_ohlcv(symbol, timeframe, limit=limit)
    df = pd.DataFrame(ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    if len(df) < MIN_CANDLES_REQUIRED:
        print(f"[{datetime.now()}] ⚠️ Пропускаємо {symbol} {timeframe}: мало свічок ({len(df)})")
        return None
    return df

def validate_trade_levels(direction: str, entry: float, sl: float, tp1: float, tp2: float) -> tuple[bool, str]:
    """Перевіряє, що SL/TP стоять з правильного боку від entry для Bybit TP/SL."""
    entry = float(entry)
    sl = float(sl)
    tp1 = float(tp1)
    tp2 = float(tp2)
    if direction == "LONG":
        if not (sl < entry < tp1 <= tp2):
            return False, f"LONG levels invalid: SL({sl}) < entry({entry}) < TP1({tp1}) <= TP2({tp2}) не виконується"
    elif direction == "SHORT":
        if not (tp2 <= tp1 < entry < sl):
            return False, f"SHORT levels invalid: TP2({tp2}) <= TP1({tp1}) < entry({entry}) < SL({sl}) не виконується"
    else:
        return False, f"unknown direction={direction}"
    return True, "ok"


def _get_recent_equity_shield_multiplier() -> float:
    """
    V16 Gentle Anti-Martingale Shield:
    Тільки якщо останні 3 закриті реальні угоди поспіль були в мінус — м'яко знижуємо ризик на 20% (~$78 замість $96),
    щоб базові угоди завжди мали повноцінну одиницю ризику 1R = ~$100 (і приносили +$300..+$500 на 1:3..1:5!).
    """
    try:
        from db_logger import get_db_conn
        with get_db_conn() as conn:
            rows = conn.execute(
                "SELECT pnl FROM trades WHERE status IN ('WIN', 'LOSS') ORDER BY id DESC LIMIT 3"
            ).fetchall()
            if len(rows) >= 3 and all(float(r[0] or 0) < 0 for r in rows):
                return 0.80
    except Exception:
        pass
    return 1.0


def execute_demo_order(exchange, symbol, direction, entry, sl, tp1, tp2, risk_pct, leverage=3.0, max_position_notional_pct=30.0, max_trade_risk_usd=96.0, tp3=None):
    """Виставляє ордер на Bybit Demo з фіксованим ризиком 1R = ~$100 (разом із комісією) та цілями 1:3 - 1:5."""
    try:
        levels_ok, levels_reason = validate_trade_levels(direction, entry, sl, tp1, tp2)
        if not levels_ok:
            print(f"[{datetime.now()}] ⛔ Пропускаємо {symbol}: {levels_reason}")
            send_telegram_message(f"⛔ <b>{symbol}</b>: некоректні SL/TP — ордер не створено.<br><code>{levels_reason}</code>")
            return None

        # 0. Перевірка Order Book Imbalance (HFT Level 2 Filter)
        try:
            ob = safe_api_call(exchange.fetch_order_book, symbol, limit=50)
            if ob:
                bids = ob.get('bids', [])
                asks = ob.get('asks', [])
                current_price = float(bids[0][0]) if (bids and direction == "SHORT") else (float(asks[0][0]) if (asks and direction == "LONG") else float(entry))
                
                # Рахуємо об'єм в межах 1% від поточної ціни
                bid_vol = sum(amount for price, amount in bids if price >= current_price * 0.99)
                ask_vol = sum(amount for price, amount in asks if price <= current_price * 1.01)
                
                if direction == "LONG" and bid_vol > 0 and (ask_vol / bid_vol) >= 3.0:
                    cancel_reason = f"Order Book Imbalance: Ask стіна в {ask_vol/bid_vol:.1f}x більша за Bids"
                    print(f"[{datetime.now()}] 🛡 Скасовано {symbol}: {cancel_reason}")
                    send_telegram_message(f"🛡 <b>{symbol}</b>: LONG скасовано.<br><code>{cancel_reason}</code>")
                    return None
                elif direction == "SHORT" and ask_vol > 0 and (bid_vol / ask_vol) >= 3.0:
                    cancel_reason = f"Order Book Imbalance: Bid стіна в {bid_vol/ask_vol:.1f}x більша за Asks"
                    print(f"[{datetime.now()}] 🛡 Скасовано {symbol}: {cancel_reason}")
                    send_telegram_message(f"🛡 <b>{symbol}</b>: SHORT скасовано.<br><code>{cancel_reason}</code>")
                    return None
        except Exception as e_ob:
            print(f"[{datetime.now()}] ⚠️ Помилка отримання стакану для {symbol}: {e_ob}")

        # 1. V17.0: Беремо виділений пул $30,000 (замість гігантського $303k Bybit Demo), щоб бот точно розумів свій капітал і масштабував ризик пропорційно!
        balance_info = safe_api_call(exchange.fetch_balance) or {}
        actual_free_usdt = float((balance_info.get('USDT') or {}).get('free', 0.0) or 0.0)
        actual_total_usdt = extract_usdt_equity(balance_info, fallback=30000.0)
        pool_state = get_trading_pool_state(
            config={"allocated_capital_usd": 30000.0, "leverage": leverage},
            open_positions=None,
            actual_bybit_free=actual_free_usdt if actual_free_usdt > 0 else None,
            actual_bybit_total=actual_total_usdt,
        )
        pool_equity = float(pool_state["pool_equity"])
        free_usdt = float(pool_state["pool_free_usdt"]) if float(pool_state["pool_free_usdt"]) > 0 else 30000.0

        # 2. V17.0 Пропорційний Ризик 1R від пулу $30,000 (0.30% бази = $90, Kelly масштабує від ~$70 до макс $98 разом із комісією 0.11%):
        price_diff = abs(entry - sl)
        if price_diff <= 0:
            return None

        fee_per_unit = float(entry) * 0.0011
        effective_loss_per_unit = price_diff + fee_per_unit

        risk_pct = min(max(float(risk_pct), 0.15), 0.45)
        risk_amount = pool_equity * (risk_pct / 100.0)

        max_trade_risk = min(float(max_trade_risk_usd or 98.0), 105.0)
        shield_mult = _get_recent_equity_shield_multiplier()
        effective_cap = max_trade_risk * shield_mult
        risk_amount = min(risk_amount * shield_mult, effective_cap)
        shield_note = " [Shield -20%]" if shield_mult < 1.0 else ""
        print(f"[{datetime.now()}] 🏦 Пул $30k ({pool_equity:,.2f}$ | {pool_state['pool_roi_pct']:+.2f}%) -> 1R Ризик: {risk_amount:.2f}${shield_note}")

        qty = risk_amount / effective_loss_per_unit
        leverage = min(max(float(leverage), 1.0), 10.0)
        max_position_notional_pct = min(max(float(max_position_notional_pct), 1.0), 100.0)
        hard_notional_cap = max(2500.0, float(max_trade_risk) * 115.0)
        max_notional = min(free_usdt * (max_position_notional_pct / 100.0) * leverage, hard_notional_cap)
        if entry > 0 and qty * entry > max_notional:
            qty = max_notional / entry
            print(f"[{datetime.now()}] 🧯 Qty capped by V16.1 notional shield: {symbol} max_notional={max_notional:.2f} USDT")
        
        # Отримуємо специфікації монети та форматуємо ціну/кількість до точності біржі
        price_str = exchange.price_to_precision(symbol, entry)
        market = exchange.market(symbol)
        qty_str = exchange.amount_to_precision(symbol, qty)
        
        qty_val = float(qty_str)
        if qty_val <= 0:
            qty_str = exchange.amount_to_precision(symbol, qty * 10)
            qty_val = float(qty_str)

        # V15 CRITICAL FIX (усуває помилку SAHARA 10001): для ринкового ордера Bybit перевіряє maxMktOrderQty (який удвічі менший за maxOrderQty)!
        amount_limits = (market.get("limits", {}) or {}).get("amount", {}) or {}
        lot_filter = (market.get("info", {}) or {}).get("lotSizeFilter", {}) or {}
        min_qty = amount_limits.get("min") or lot_filter.get("minOrderQty")
        max_candidates = [
            float(x) for x in (
                lot_filter.get("maxMktOrderQty"),
                lot_filter.get("maxOrderQty"),
                amount_limits.get("max"),
            ) if x is not None and float(x) > 0
        ]
        max_qty = min(max_candidates) * 0.98 if max_candidates else None
        if max_qty is not None and max_qty > 0 and qty_val > max_qty:
            print(f"[{datetime.now()}] ⚖️ Ліміт контракту Bybit maxMktOrderQty для {symbol}: обмежуємо {qty_val} -> {max_qty:.0f}")
            qty_val = max_qty
            qty_str = exchange.amount_to_precision(symbol, qty_val)
        if min_qty is not None and float(min_qty) > 0 and qty_val < float(min_qty):
            qty_val = float(min_qty)
            qty_str = exchange.amount_to_precision(symbol, qty_val)
        if float(qty_str) <= 0:
            return None
            
        side = 'buy' if direction == "LONG" else 'sell'
        
        # Ставимо на біржі фінальний тейк на TP2 (1:4.6..1:5.0 макро-ціль!), щоб 40% Runner дожимав повний тренд 1:5!
        final_tp = float(tp2)
        params = {
            'takeProfit': exchange.price_to_precision(symbol, final_tp),
            'stopLoss': exchange.price_to_precision(symbol, sl),
            'tpslMode': 'Full'
        }
        
        # Встановлюємо контрольоване плече перед угодою
        try:
            exchange.set_leverage(leverage, symbol)
        except Exception:
            pass # Плече вже встановлене
            
        print(f"[{datetime.now()}] 📤 Відправляємо ордер на DEMO: {symbol} {direction}")
        print(f"[{datetime.now()}] 🛒 ДЕМО-ОРДЕР: {side.upper()} {qty_str} {symbol} по {price_str} (SL: {sl:.4f}, TP: {tp2:.4f})")
        
        now_ts = time.time()
        # FIXED: анти-дубль ордера по одному символу.
        if (now_ts - last_order_times.get(symbol, 0.0)) < MIN_ORDER_INTERVAL_SEC:
            return None
        # Path A Reboot: Market Order для гарантованого виконання на DEMO
        order = safe_api_call(
            exchange.create_order,
            symbol=symbol,
            type='market',
            side=side,
            amount=float(qty_str),
            params=params
        )
        if not order:
            return None
        if isinstance(order, dict):
            order["_bot_amount"] = qty_str
            order["_bot_leverage"] = leverage
            order["_bot_max_notional"] = max_notional
        last_order_times[symbol] = now_ts
        
        # Сповіщення в Telegram відправляється через єдиний табельний шаблон у send_position_opened
        return order
    except Exception as e:
        err_msg = str(e)
        if "110126" in err_msg:
            print(f"[{datetime.now()}] 🚫 {symbol} вимагає TradFi угоди (110126). Додаємо у вічний Blacklist (10 років).")
            blacklist_symbol(symbol, "TradFi Agreement Required (110126)", hours=87600)
        else:
            print(f"⚠️ Помилка виставлення демо-ордера на {symbol}: {e}")
            send_telegram_message(f"❌ <b>Помилка ордера {symbol}:</b> {e}")
        return None


def get_open_positions(exchange):
    positions = safe_api_call(exchange.fetch_positions) or []
    return [p for p in positions if float(p.get("contracts") or p.get("positionAmt") or p.get("info", {}).get("size") or 0) != 0]

def get_open_orders(exchange, symbol=None):
    """Повертає відкриті ордери (опційно по символу)."""
    try:
        if symbol:
            return safe_api_call(exchange.fetch_open_orders, symbol=symbol) or []
        return safe_api_call(exchange.fetch_open_orders) or []
    except Exception:
        return []

def fetch_closed_pnl_bybit(exchange, symbol):
    """Отримує історію закритих PnL для символу з Bybit V5 API."""
    try:
        market = exchange.market(symbol)
        market_id = market['id']
        params = {
            'category': 'linear',
            'symbol': market_id,
            'limit': 20
        }
        response = safe_api_call(exchange.private_get_v5_position_closed_pnl, params)
        if response and isinstance(response, dict) and str(response.get('retCode')) == '0':
            records = response.get('result', {}).get('list', [])
            if isinstance(records, list):
                records.sort(key=lambda x: int(x.get("updatedTime") or x.get("createdTime") or 0))
                return records
    except Exception as e:
        print(f"[{datetime.now()}] ⚠️ Помилка fetch_closed_pnl_bybit для {symbol}: {e}")
    return []

def has_same_direction_open_order(orders, direction: str) -> bool:
    side_target = "buy" if direction == "LONG" else "sell"
    for o in orders:
        side = str(o.get("side") or o.get("info", {}).get("side", "")).lower()
        if side == side_target:
            return True
    return False


def can_open_position(symbol: str, direction: str, open_positions: list, open_orders: list, config: dict, notify_tg: bool = False) -> bool:
    # 1. Check if any position (LONG or SHORT) is already open for this symbol to prevent opposite direction orders and Bybit SL errors in One-Way Mode
    symbol_positions = [p for p in open_positions if p.get("symbol") == symbol]
    if symbol_positions:
        p = symbol_positions[0]
        side = str(p.get("side") or p.get("info", {}).get("side", "")).upper()
        msg = f"⛔ Позиція {side} вже відкрита для {symbol} — пропускаємо новий {direction} ордер"
        print(f"[{datetime.now()}] {msg}")
        if notify_tg:
            send_telegram_message(msg)
        return False
            
    # 2. Check global portfolio max concurrent positions and active limit orders limits separately
    max_positions = int(config.get("max_concurrent_positions", 5))
    max_orders = int(config.get("max_active_orders", 15))
    
    if len(open_positions) >= max_positions:
        msg = f"⛔ Досягнуто ліміт відкритих позицій портфеля ({len(open_positions)}/{max_positions}) — пропускаємо {symbol}"
        print(f"[{datetime.now()}] {msg}")
        if notify_tg:
            send_telegram_message(msg)
        return False
        
    if len(open_orders) >= max_orders:
        msg = f"⛔ Досягнуто ліміт активних ордерів портфеля ({len(open_orders)}/{max_orders}) — пропускаємо {symbol}"
        print(f"[{datetime.now()}] {msg}")
        if notify_tg:
            send_telegram_message(msg)
        return False
        
    return True


def safe_cancel_order(exchange, order_id, symbol):
    """Безпечно скасовує ордер на Bybit, не допускаючи крашу при OrderNotFound."""
    try:
        return safe_api_call(exchange.cancel_order, order_id, symbol)
    except ccxt.OrderNotFound:
        print(f"[{datetime.now()}] ℹ️ Ордер {order_id} ({symbol}) вже не існує на Bybit (можливо, заповнений або скасований).")
        return None
    except Exception as e:
        print(f"[{datetime.now()}] ⚠️ Не вдалося скасувати ордер {order_id} ({symbol}): {e}")
        return None


def cancel_stale_orders(exchange, config: dict):
    """
    Скасовує ТІЛЬКИ невиконані вхідні лімітні ордери (не чіпаючи StopLoss / TakeProfit умовні ордери активних позицій!).
    Усуває критичний баг ZRO/USDT, коли через 90 хв скасовувався біржовий TP/SL відкритої позиції!
    """
    open_orders = get_open_orders(exchange)
    if not open_orders:
        return

    try:
        active_pos_symbols = {p.get("symbol") for p in (get_open_positions(exchange) or []) if p.get("symbol")}
    except Exception:
        active_pos_symbols = set()

    max_age_sec = int(config.get("max_order_age_seconds", 7200))
    now_ts = time.time()

    # Відсіюємо захисні TP/SL ордери (reduceOnly, stopOrderType, stopPrice, або монети з вже відкритою позицією)
    entry_orders = []
    for o in open_orders:
        sym = o.get("symbol")
        info = o.get("info") or {}
        is_protective = bool(
            sym in active_pos_symbols
            or o.get("reduceOnly")
            or str(info.get("reduceOnly", "")).lower() == "true"
            or o.get("stopPrice")
            or o.get("triggerPrice")
            or info.get("stopOrderType")
            or info.get("triggerPrice")
        )
        if not is_protective:
            entry_orders.append(o)

    if not entry_orders:
        return

    symbols_to_check = list(set(o.get("symbol") for o in entry_orders if o.get("symbol")))
    tickers = {}
    if symbols_to_check:
        try:
            tickers = exchange.fetch_tickers(symbols_to_check)
        except Exception as e:
            print(f"[{datetime.now()}] ⚠️ Помилка отримання тикерів для перевірки SL: {e}")

    for o in entry_orders:
        symbol = o.get("symbol")
        order_id = o.get("id")
        timestamp = o.get("timestamp")  # milliseconds
        
        if not symbol or not order_id:
            continue
            
        # 1. Перевірка за часом життя
        if timestamp:
            age_sec = now_ts - (timestamp / 1000.0)
            if age_sec > max_age_sec:
                print(f"[{datetime.now()}] 🕒 Ордер {order_id} ({symbol}) застарів ({age_sec:.0f}s > {max_age_sec}s). Скасовуємо.")
                safe_cancel_order(exchange, order_id, symbol)
                send_telegram_message(f"🕒 <b>Скасовано застарілий ордер</b>\nМонета: <b>{symbol}</b>\nВік: {age_sec/60:.1f} хв")
                update_trade_status(symbol=symbol, status="CANCELLED", pnl=0.0, order_id=order_id)
                continue
                
        # 2. Перевірка пробиття Stop Loss до входу
        trade = get_trade_by_order_id(order_id)
        if trade and tickers.get(symbol):
            current_price = float(tickers[symbol].get("last") or tickers[symbol].get("close") or 0.0)
            sl = float(trade.get("stop_loss") or 0.0)
            direction = str(trade.get("direction")).upper()
            
            if current_price > 0 and sl > 0:
                if direction == "LONG" and current_price <= sl:
                    print(f"[{datetime.now()}] 🛑 Ціна {current_price} пробила SL {sl} для LONG {symbol} до входу. Скасовуємо ордер {order_id}.")
                    safe_cancel_order(exchange, order_id, symbol)
                    send_telegram_message(f"🛑 <b>Скасовано ордер (SL пробито до входу)</b>\nМонета: <b>{symbol}</b>\nЦіна: {current_price} | SL: {sl}")
                    update_trade_status(symbol=symbol, status="CANCELLED", pnl=0.0, order_id=order_id)
                elif direction == "SHORT" and current_price >= sl:
                    print(f"[{datetime.now()}] 🛑 Ціна {current_price} пробила SL {sl} для SHORT {symbol} до входу. Скасовуємо ордер {order_id}.")
                    safe_cancel_order(exchange, order_id, symbol)
                    send_telegram_message(f"🛑 <b>Скасовано ордер (SL пробито до входу)</b>\nМонета: <b>{symbol}</b>\nЦіна: {current_price} | SL: {sl}")
                    update_trade_status(symbol=symbol, status="CANCELLED", pnl=0.0, order_id=order_id)


def set_bybit_position_sl(exchange, symbol, direction, new_sl):
    """Встановлює новий Stop Loss (Безубиток) для позиції на Bybit V5 API."""
    try:
        market = exchange.market(symbol)
        params = {
            'category': 'linear',
            'symbol': market['id'],
            'stopLoss': str(exchange.price_to_precision(symbol, new_sl)),
            'tpslMode': 'Full',
            'positionIdx': 0
        }
        fn = getattr(exchange, 'private_post_v5_position_trading_stop', None) or getattr(exchange, 'privatePostV5PositionTradingStop', None)
        if fn:
            return safe_api_call(fn, params)
        return None
    except Exception as e:
        print(f"[{datetime.now()}] ⚠️ Не вдалося встановити SL для {symbol} на Bybit: {e}")
        return None

def manage_active_positions(exchange, positions: list, config: dict) -> list:
    """
    V11.2: Активний менеджер позицій на Bybit.
    Перевіряє:
    1) Збиток <= -$300 (або max_position_loss_usd)
    2) Прибуток >= +20% від об'єму (notional size)
    3) Таймаут 4 години (14400 секунд)
    Повертає список символів, які були закриті.
    """
    closed_symbols = []
    if not positions:
        return closed_symbols

    for pos in positions:
        try:
            symbol = pos.get("symbol")
            if not symbol:
                continue
            
            contracts = float(pos.get("contracts") or pos.get("info", {}).get("size") or 0.0)
            entry_price = float(pos.get("entryPrice") or pos.get("info", {}).get("entryPrice") or 0.0)
            unrealized_pnl = float(pos.get("unrealizedPnl") or pos.get("info", {}).get("unrealisedPnl") or 0.0)
            side = str(pos.get("side") or pos.get("info", {}).get("side", "")).lower()
            
            if contracts <= 0 or entry_price <= 0:
                continue
                
            position_notional = contracts * entry_price
            
            # Параметри з конфігу (з дефолтами)
            max_loss_usd = float(config.get("max_position_loss_usd", 300.0))
            take_profit_pct = float(config.get("take_profit_pct_of_size", 20.0))
            max_age_seconds = float(config.get("max_position_age_seconds", 14400.0))
            
            should_close = False
            close_reason = ""
            
            # 1. Перевіряємо жорсткий стоп по сумі
            if unrealized_pnl <= -max_loss_usd:
                should_close = True
                close_reason = f"збиток {unrealized_pnl:.2f} USDT <= -{max_loss_usd} USDT"
                
            # 2. Перевіряємо фіксацію прибутку (+20%)
            elif position_notional > 0 and (unrealized_pnl / position_notional) * 100.0 >= take_profit_pct:
                should_close = True
                close_reason = f"прибуток {unrealized_pnl:.2f} USDT >= {take_profit_pct}% від об'єму ({position_notional:.2f} USDT)"
                
            # 3. Перевіряємо таймаут (4 години)
            else:
                age_seconds = None
                # Спочатку шукаємо відкриту угоду в нашій БД
                try:
                    from db_logger import get_db_conn
                    with get_db_conn() as conn:
                        row = conn.execute(
                            "SELECT timestamp FROM trades WHERE symbol = ? AND status = 'OPEN' ORDER BY id DESC LIMIT 1",
                            (symbol,)
                        ).fetchone()
                        if row:
                            trade_time = datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S")
                            age_seconds = (datetime.now() - trade_time).total_seconds()
                except Exception as e_db:
                    print(f"[{datetime.now()}] ⚠️ Не вдалося прочитати час з БД для {symbol}: {e_db}")
                
                # Якщо немає в БД (сирота) — запитуємо історію Bybit
                if age_seconds is None:
                    try:
                        my_trades = safe_api_call(exchange.fetch_my_trades, symbol, limit=1)
                        if my_trades:
                            trade_ts = my_trades[0].get("timestamp")
                            if trade_ts:
                                age_seconds = (time.time() - (trade_ts / 1000.0))
                    except Exception as e_trades:
                        print(f"[{datetime.now()}] ⚠️ Не вдалося завантажити історію з Bybit для {symbol}: {e_trades}")
                
                # V14.3: Не ріжемо плюсові угоди на 4-й годині за копійки (+18$), даємо їм дійти до TP1/TP2!
                # На 8-й годині закриваємо застарілі флетові угоди біля нуля (-15$..+40$), а жорсткий таймаут — 12 годин.
                if age_seconds is not None and age_seconds >= max_age_seconds * 2.0:
                    if -15.0 <= unrealized_pnl <= 45.0:
                        should_close = True
                        close_reason = f"флетовий таймаут {age_seconds/3600:.1f} год (PnL: {unrealized_pnl:+.2f} USDT)"
                    elif age_seconds >= max_age_seconds * 3.0:
                        # Жорсткий ліміт 12 годин для застарілих позицій
                        should_close = True
                        close_reason = f"макс. таймаут {age_seconds/3600:.1f} год (PnL: {unrealized_pnl:+.2f} USDT)"

                # V17.0 Confirmed Structural Reversal Protection (УСУВАЄ панічне різання пулбеків через 30 хв при -$55!):
                # Закриваємо достроково ТІЛЬКИ якщо позиції >= 75 хвилин (5 свічок 15m), просадка <= -$68,
                # І ДВІ поспіль закриті 15m свічки закрилися за межами 3-годинного (12 свічок) свінг-рівня проти нас!
                if not should_close and unrealized_pnl <= -68.0 and (age_seconds is not None and age_seconds >= 4500):
                    try:
                        from async_scanner import fetch_klines_rest
                        rev_raw = fetch_klines_rest(symbol, "15m", 16)
                        if rev_raw and len(rev_raw) >= 14:
                            c_last = float(rev_raw[-2][4])
                            c_prev = float(rev_raw[-3][4])
                            o_last = float(rev_raw[-2][1])
                            swing_low_3h = min(float(x[3]) for x in rev_raw[-14:-3])
                            swing_high_3h = max(float(x[2]) for x in rev_raw[-14:-3])
                            is_long_pos = side in {"buy", "long"}
                            if is_long_pos and c_last < o_last and c_last < swing_low_3h and c_prev < swing_low_3h:
                                should_close = True
                                close_reason = f"🔄 Підтверджений злам 3H структури (2 свічки під {swing_low_3h:.4f}) ({unrealized_pnl:+.2f} USDT)"
                            elif (not is_long_pos) and c_last > o_last and c_last > swing_high_3h and c_prev > swing_high_3h:
                                should_close = True
                                close_reason = f"🔄 Підтверджений злам 3H структури (2 свічки над {swing_high_3h:.4f}) ({unrealized_pnl:+.2f} USDT)"
                    except Exception:
                        pass
            
            if should_close:
                close_side = "sell" if side in {"buy", "long"} else "buy"
                print(f"[{datetime.now()}] 🚨 Smart Monitor: закриваємо позицію {symbol} ({side}) по ринку — {close_reason}")
                
                order = safe_api_call(
                    exchange.create_order,
                    symbol=symbol,
                    type="market",
                    side=close_side,
                    amount=contracts,
                    price=None
                )
                
                if order:
                    # V17.0 CRITICAL FIX: Не записуємо приблизний unrealized_pnl напряму в БД в обхід learn_from_trade!
                    # Залишаємо статус OPEN у БД на 1 цикл, щоб sync_open_trades забрав точний Bybit closedPnl (з комісією), навчив AI і оновив пул $30k!
                    closed_symbols.append(symbol)
        except Exception as e_pos:
            print(f"[{datetime.now()}] ⚠️ Помилка обробки активної позиції {pos.get('symbol')}: {e_pos}")
            
    return closed_symbols


import concurrent.futures

# V16.2: Кеш часу першого виявлення закритої позиції (чекаємо до 65с на індексацію Bybit closed-pnl, щоб не брати приблизний fallback як у WOO)
_PENDING_CLOSE_SYNC_TS = {}


def sync_open_trades(exchange, config: dict):
    """Синхронізує відкриті угоди в базі даних з їх реальним статусом на Bybit."""
    try:
        # Отримуємо відкриті позиції на біржі
        positions = get_open_positions(exchange)
        
        # V11.2: Активний менеджер позицій (стоп по сумі, тейк по %, таймаут, сироти)
        closed_symbols = manage_active_positions(exchange, positions, config)
        if closed_symbols:
            positions = get_open_positions(exchange)
            
        open_trades = get_open_trades()
        if not open_trades:
            return
        
        # Отримуємо актуальний стан виділеного пулу $30,000 один раз за цикл синхронізації
        pool_sync_state = get_trading_pool_state(config=config, open_positions=positions)
        free_usdt = float(pool_sync_state.get("pool_equity", 30000.0) or 30000.0)
            
        def process_trade(t):
            symbol = t.get("symbol")
            direction = t.get("direction")
            order_id = t.get("order_id")
            entry_price = t.get("entry_price")
            # V11: entry_price може бути bytes через numpy.float32 баг
            if entry_price is not None:
                try:
                    entry_price = float(entry_price)
                except (TypeError, ValueError):
                    if isinstance(entry_price, bytes):
                        import struct
                        try: entry_price = struct.unpack('f', entry_price)[0]
                        except: entry_price = 0.0
                    else:
                        entry_price = 0.0
            
            if not symbol:
                return
                
            status_current = t.get("status")
            is_virtual = bool(status_current == "VIRTUAL_OPEN")

            # 0.1. Перевіряємо таймаут для віртуальних угод (48 годин)
            if is_virtual:
                try:
                    trade_time_str = t.get("timestamp")
                    trade_time_dt = datetime.strptime(trade_time_str, "%Y-%m-%d %H:%M:%S")
                    age_seconds = (datetime.now() - trade_time_dt).total_seconds()
                    if age_seconds >= 28800:  # V10.1: 8 годин (замість 48)
                        print(f"[{datetime.now()}] 🧠 Віртуальна угода {symbol} застаріла ({age_seconds/3600:.1f} год). Закриваємо за таймаутом.")
                        update_trade_status(symbol=symbol, status="CANCELLED", pnl=0.0, order_id=order_id)
                        # Path A: не спамимо в Telegram при очистці старих віртуальних угод, щоб не ловити 429
                        return
                except Exception as e_timeout:
                    print(f"[{datetime.now()}] ⚠️ Помилка перевірки таймауту для {symbol}: {e_timeout}")

            # 0. V16 ФАЗА 1 (+1.35R Free-Ride Shield): БЕЗ зрізання об'єму (100% контракту їде до 1:3 та 1:5!)
            # Як тільки ціна пройшла +1.35R від входу — переводимо стоп у +0.22R безубиток, щоб угода вже фізично не могла дати мінус!
            sl_db = float(t.get("stop_loss") or 0.0)
            tp1_db = float(t.get("take_profit_1") or 0.0)
            tp2_db = float(t.get("take_profit_2") or 0.0)
            risk_1r = abs(entry_price - sl_db) if sl_db > 0 else (abs(tp1_db - entry_price) / 3.0 if tp1_db > 0 else entry_price * 0.01)

            be_stage = int(t.get("breakeven_activated", 0) or 0)
            if not is_virtual and be_stage == 0:
                symbol_positions = [p for p in positions if p.get("symbol") == symbol]
                side_target = "buy" if direction == "LONG" else "sell"
                matching_pos = None
                for pos in symbol_positions:
                    side = str(pos.get("side") or pos.get("info", {}).get("side", "")).lower()
                    if side in {"buy", "long"} and side_target == "buy":
                        matching_pos = pos
                    elif side in {"sell", "short"} and side_target == "sell":
                        matching_pos = pos

                if matching_pos:
                    current_price = float(matching_pos.get("markPrice") or matching_pos.get("info", {}).get("markPrice") or 0.0)
                    be_trigger_rr = float(config.get("be_trigger_rr", 1.65))
                    be_trigger_price = (entry_price + risk_1r * be_trigger_rr) if direction == "LONG" else (entry_price - risk_1r * be_trigger_rr)
                    if current_price > 0 and risk_1r > 0:
                        reached_be_trigger = (direction == "LONG" and current_price >= be_trigger_price) or (
                            direction == "SHORT" and current_price <= be_trigger_price
                        )
                        if reached_be_trigger:
                            # V17.0 ANTI-CHOKE CASH-FLOW: на +1.65R забираємо 30% об'єму живими грошима (~+$42 у кишені!),
                            # а для 70% Runner ставимо дихаючий стоп +0.15R (замість тісного +0.25R на +1.30R, де 10 із 15 угод вибивало за копійки!)
                            contracts_now = float(matching_pos.get("contracts") or matching_pos.get("info", {}).get("size") or 0.0)
                            if contracts_now > 0:
                                try:
                                    q_cut = float(exchange.amount_to_precision(symbol, contracts_now * 0.30))
                                    if q_cut > 0:
                                        c_side = "sell" if direction == "LONG" else "buy"
                                        print(f"[{datetime.now()}] 💰 +{be_trigger_rr:.2f}R взято для {symbol}! Фіксуємо 30% ({q_cut}) живими грошима, 70% їде до 1:3 та 1:5!")
                                        safe_api_call(exchange.create_order, symbol=symbol, type="market", side=c_side, amount=q_cut)
                                except Exception as e_c30:
                                    print(f"[{datetime.now()}] ⚠️ Помилка 30% фіксації на +1.65R {symbol}: {e_c30}")
                            be_offset = risk_1r * 0.15
                            be_price = (entry_price + be_offset) if direction == "LONG" else (entry_price - be_offset)
                            set_bybit_position_sl(exchange, symbol, direction, be_price)
                            update_breakeven_status(symbol=symbol, order_id=order_id, status=1)
                            be_stage = 1
                            send_tp1_notification(
                                TELEGRAM_BOT_TOKEN,
                                TELEGRAM_CHAT_ID,
                                {
                                    "symbol": symbol,
                                    "direction": direction,
                                    "current_price": current_price,
                                    "tp1": tp1_db or be_trigger_price,
                                    "entry_price": entry_price,
                                    "be_price": be_price,
                                    "stage": "BE_LOCK",
                                },
                            )

            # 0.25. V17.0 ФАЗА 1.5 (+2.30R Mid-Ruler Profit Trail): підтягуємо стоп на +1.25R (~+$115 у кишені!)
            if not is_virtual and be_stage == 1:
                symbol_positions = [p for p in positions if p.get("symbol") == symbol]
                side_target = "buy" if direction == "LONG" else "sell"
                matching_pos = None
                for pos in symbol_positions:
                    side = str(pos.get("side") or pos.get("info", {}).get("side", "")).lower()
                    if side in {"buy", "long"} and side_target == "buy":
                        matching_pos = pos
                    elif side in {"sell", "short"} and side_target == "sell":
                        matching_pos = pos
                if matching_pos and risk_1r > 0:
                    current_price = float(matching_pos.get("markPrice") or matching_pos.get("info", {}).get("markPrice") or 0.0)
                    mid_trail_price = (entry_price + risk_1r * 2.30) if direction == "LONG" else (entry_price - risk_1r * 2.30)
                    below_tp1 = (tp1_db <= 0) or ((direction == "LONG" and current_price < tp1_db) or (direction == "SHORT" and current_price > tp1_db))
                    reached_mid = current_price > 0 and ((direction == "LONG" and current_price >= mid_trail_price) or (direction == "SHORT" and current_price <= mid_trail_price))
                    if reached_mid:
                        lock_125r = (entry_price + risk_1r * 1.25) if direction == "LONG" else (entry_price - risk_1r * 1.25)
                        if below_tp1:
                            print(f"[{datetime.now()}] 🛡️ +2.30R досягнуто для {symbol} ({current_price}). Підтягуємо стоп на +1.25R ({lock_125r:.5f}) (~+$115 гарантовано)!")
                            set_bybit_position_sl(exchange, symbol, direction, lock_125r)
                            update_breakeven_status(symbol=symbol, order_id=order_id, status=15)
                            be_stage = 15
                            send_tp1_notification(
                                TELEGRAM_BOT_TOKEN,
                                TELEGRAM_CHAT_ID,
                                {
                                    "symbol": symbol,
                                    "direction": direction,
                                    "current_price": current_price,
                                    "tp1": tp1_db or mid_trail_price,
                                    "entry_price": entry_price,
                                    "be_price": lock_125r,
                                    "stage": "MID_TRAIL_2R",
                                },
                            )

            # 0.5. V17.0 ФАЗА 2 (TP1 = 1:3.0 Досягнуто!): Закриваємо 57% від залишку 70% (= ще 40% старту -> сумарно 70% у кишені!),
            # а стоп для фінальних 30% Macro Runner підтягуємо на +1.85R, відпускаючи його до TP2 (1:4.8)!
            if not is_virtual and be_stage in (1, 15):
                symbol_positions = [p for p in positions if p.get("symbol") == symbol]
                side_target = "buy" if direction == "LONG" else "sell"
                matching_pos = None
                for pos in symbol_positions:
                    side = str(pos.get("side") or pos.get("info", {}).get("side", "")).lower()
                    if side in {"buy", "long"} and side_target == "buy":
                        matching_pos = pos
                    elif side in {"sell", "short"} and side_target == "sell":
                        matching_pos = pos
                if matching_pos:
                    current_price = float(matching_pos.get("markPrice") or matching_pos.get("info", {}).get("markPrice") or 0.0)
                    if current_price > 0 and tp1_db > 0:
                        hit_tp1 = (direction == "LONG" and current_price >= tp1_db) or (direction == "SHORT" and current_price <= tp1_db)
                        if hit_tp1:
                            contracts = float(matching_pos.get("contracts") or matching_pos.get("info", {}).get("size") or 0.0)
                            if contracts > 0:
                                qty_str = exchange.amount_to_precision(symbol, contracts * 0.57)
                                qty_val = float(qty_str)
                                if qty_val > 0:
                                    close_side = "sell" if direction == "LONG" else "buy"
                                    try:
                                        print(f"[{datetime.now()}] 🎯 TP1 (1:3.0) взято для {symbol}! Фіксуємо ще 40% старту ({qty_val}), 30% Macro Runner іде до 1:5!")
                                        safe_api_call(exchange.create_order, symbol=symbol, type='market', side=close_side, amount=qty_val)
                                    except Exception as e_tp1_close:
                                        print(f"[{datetime.now()}] ⚠️ Помилка часткової фіксації 1:3 {symbol}: {e_tp1_close}")
                            lock_185r = (entry_price + risk_1r * 1.85) if direction == "LONG" else (entry_price - risk_1r * 1.85)
                            set_bybit_position_sl(exchange, symbol, direction, lock_185r)
                            update_breakeven_status(symbol=symbol, order_id=order_id, status=2)
                            send_tp1_notification(
                                TELEGRAM_BOT_TOKEN,
                                TELEGRAM_CHAT_ID,
                                {
                                    "symbol": symbol,
                                    "direction": direction,
                                    "current_price": current_price,
                                    "tp1": tp1_db,
                                    "tp2": tp2_db,
                                    "entry_price": entry_price,
                                    "be_price": lock_185r,
                                    "stage": "TP1_3R_HIT",
                                },
                            )

            # 1. Перевіряємо, чи є активна позиція по цьому символу
            symbol_positions = [p for p in positions if p.get("symbol") == symbol]
            side_target = "buy" if direction == "LONG" else "sell"
            has_active_position = False
            
            if not is_virtual:
                for p in symbol_positions:
                     side = str(p.get("side") or p.get("info", {}).get("side", "")).lower()
                     if side in {"buy", "long"} and side_target == "buy":
                         has_active_position = True
                     elif side in {"sell", "short"} and side_target == "sell":
                         has_active_position = True
                         
                if has_active_position:
                    # Позиція ще відкрита
                    return
                
            # 2. Якщо позиції немає, перевіряємо чи активний ще лімітний ордер на Bybit
            open_orders = get_open_orders(exchange, symbol)
            order_is_active = False
            if not is_virtual:
                if order_id:
                    order_is_active = any(o.get("id") == order_id for o in open_orders)
                else:
                    order_is_active = has_same_direction_open_order(open_orders, direction)
                    
                if order_is_active:
                    # Ордер ще чекає у стакані
                    return
                
            # 3. Угоду закрили або скасували
            was_filled = False
            actual_pnl = 0.0
            exit_price = entry_price
            
            if is_virtual:
                was_filled = True
            elif order_id:
                try:
                    order_info = exchange.fetch_order(order_id, symbol, params={"acknowledged": True})
                    status = order_info.get("status")
                    if status == "canceled" or status == "rejected":
                        print(f"[{datetime.now()}] ℹ️ Ордер {order_id} ({symbol}) скасовано.")
                        update_trade_status(symbol=symbol, status="CANCELLED", pnl=0.0, order_id=order_id)
                        return
                    elif status == "closed":
                        was_filled = True
                except Exception:
                    # Для Market-ордерів старше 500 записів вважаємо виконаним і беремо PnL із closed_pnl
                    was_filled = True
            else:
                was_filled = True
                
            if was_filled:
                trade_sync_key = str(order_id or f"{symbol}_{t.get('timestamp', '')}")
                if not is_virtual:
                    now_close_ts = time.time()
                    if len(_PENDING_CLOSE_SYNC_TS) > 300:
                        _PENDING_CLOSE_SYNC_TS.clear()
                    first_close_seen = _PENDING_CLOSE_SYNC_TS.setdefault(trade_sync_key, now_close_ts)
                    wait_elapsed = now_close_ts - first_close_seen

                    try:
                        closed_pnl_records = fetch_closed_pnl_bybit(exchange, symbol)
                        trade_open_ms = 0
                        try:
                            trade_dt = datetime.strptime(t.get("timestamp", ""), "%Y-%m-%d %H:%M:%S")
                            age_s = (datetime.now() - trade_dt).total_seconds()
                            trade_open_ms = int((time.time() - age_s - 60) * 1000)
                        except Exception:
                            trade_open_ms = 0
                        matching_records = [
                            r for r in (closed_pnl_records or [])
                            if int(r.get("updatedTime") or r.get("createdTime") or 0) >= trade_open_ms
                        ] if trade_open_ms > 0 else []

                        if not matching_records:
                            if wait_elapsed < 65.0:
                                # V16.2 CRITICAL FIX (WOO bug): чекаємо до 65с ПІСЛЯ закриття позиції, поки Bybit V5 проіндексує closed-pnl!
                                print(f"[{datetime.now()}] ⏳ Чекаємо індексацію Bybit closed-pnl для {symbol} ({wait_elapsed:.0f}s/65s)...")
                                return
                            _PENDING_CLOSE_SYNC_TS.pop(trade_sync_key, None)
                            raise ValueError("no matching Bybit closed_pnl after 65s post-close wait")

                        _PENDING_CLOSE_SYNC_TS.pop(trade_sync_key, None)
                        actual_pnl = sum(float(r.get("closedPnl") or 0.0) for r in matching_records)
                        latest_pnl = matching_records[-1]
                        exit_price = float(latest_pnl.get("avgExitPrice") or entry_price)
                        status_outcome = "WIN" if actual_pnl >= 0 else "LOSS"
                        
                        # Самонавчання для Квантового Ядра (V17.0 R-Multiple Learning)
                        factors_str = t.get("factors_snapshot")
                        if factors_str:
                            try:
                                factors_snap = json.loads(factors_str)
                                if factors_snap and status_outcome in ("WIN", "LOSS"):
                                    learn_from_trade(factors_snap, status_outcome, actual_pnl, is_virtual=False)
                            except Exception as e_learn:
                                print(f"[{datetime.now()}] ⚠️ Не вдалося запустити learn_from_trade: {e_learn}")

                        update_trade_status(symbol=symbol, status=status_outcome, pnl=actual_pnl, order_id=order_id)
                        record_trade(symbol, direction, entry_price, exit_price, actual_pnl)
                        updated_pool = get_trading_pool_state(config=config, open_positions=positions)
                        print(f"[{datetime.now()}] 🎯 Угода {symbol} закрита (Bybit API точний PnL): {status_outcome} PnL={actual_pnl:+.2f}$ | Пул $30k: {updated_pool['pool_equity']:,.2f}$ ({updated_pool['pool_roi_pct']:+.2f}%)")
                        try:
                            send_position_closed(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, {
                                "symbol": symbol,
                                "side": "Buy" if direction == "LONG" else "Sell",
                                "entry_price": entry_price,
                                "exit_price": exit_price,
                                "pnl": actual_pnl,
                                "balance": updated_pool["pool_equity"],
                                "allocated_capital": updated_pool["allocated_capital"],
                                "reason": "Bybit TP / SL виконано на біржі",
                            })
                        except Exception as e_tg_close:
                            print(f"[{datetime.now()}] ⚠️ Помилка відправки закриття в ТГ: {e_tg_close}")
                        # V16.1: Швидкий 12-годинний бан вже після 2 збитків за 24г (замість 3), щоб не годувати пилку (AVAX, AKE, FHE, HYPE)
                        if actual_pnl < 0:
                            _daily_loss_counter["count"] += 1
                            _loss_count = get_symbol_loss_count(symbol, hours=24)
                            if _loss_count >= 2:
                                ban_hrs = 12 if _loss_count == 2 else None
                                ban_info = blacklist_symbol(symbol, f"{_loss_count} збитків за 24г", hours=ban_hrs)
                                send_telegram_message(
                                    f"🚫 <b>{symbol}</b> заблоковано на {ban_info['hours']}г "
                                    f"(рівень {ban_info['level']}): {_loss_count} збитків за 24г"
                                )
                        return
                    except Exception as e:
                        print(f"[{datetime.now()}] ⚠️ Помилка fetch_closed_pnl_bybit для {symbol}: {e}")
                    
                # Fallback за логікою цінових рівнів (V17.0: 120 свічок 1m або 5m до 10 годин — БЕЗ сліпих зон 85 хвилин!)
                try:
                    from async_scanner import fetch_klines_rest
                    age_est = 3600.0
                    try:
                        age_est = (datetime.now() - datetime.strptime(t.get("timestamp", ""), "%Y-%m-%d %H:%M:%S")).total_seconds()
                    except Exception:
                        pass
                    fb_tf = "5m" if age_est > 5400 else "1m"
                    fb_limit = 130 if fb_tf == "5m" else 120
                    raw_ohlcv = fetch_klines_rest(symbol, fb_tf, fb_limit)
                    if raw_ohlcv:
                        ohlcv = pd.DataFrame(raw_ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"])
                        
                        try:
                            trade_time_str = t.get("timestamp")
                            trade_time_dt = datetime.strptime(trade_time_str, "%Y-%m-%d %H:%M:%S")
                            age_seconds = (datetime.now() - trade_time_dt).total_seconds()
                            trade_time_ms = int(datetime.now(timezone.utc).timestamp() * 1000) - int(age_seconds * 1000)
                            ohlcv = ohlcv[ohlcv["timestamp"] >= (trade_time_ms - 60000)]
                        except Exception as e_time:
                            print(f"[{datetime.now()}] ⚠️ Не вдалося відфільтрувати свічки по часу для {symbol}: {e_time}")
                            
                        if ohlcv.empty:
                            return
                            
                        def _safe_float(val, default):
                            if val is None: return float(default)
                            try: return float(val)
                            except (TypeError, ValueError):
                                if isinstance(val, bytes):
                                    import struct
                                    try: return struct.unpack('f', val)[0]
                                    except: return float(default)
                                return float(default)
                        
                        tp1 = _safe_float(t.get("take_profit_1"), entry_price * 1.02 if direction == "LONG" else entry_price * 0.98)
                        tp2 = _safe_float(t.get("take_profit_2"), entry_price * 1.05 if direction == "LONG" else entry_price * 0.95)
                        
                        # V17.0 Точна 4-ступенева модель (Stage1 +1.65R [30% cash + SL +0.15R] -> Stage1.5 +2.30R [SL +1.25R] -> TP1 1:3.0 [+40% cash + SL +1.85R] -> TP2 1:4.8 [30%]):
                        db_be_stage = int(t.get("breakeven_activated", 0) or 0)
                        sl_initial = _safe_float(t.get("stop_loss"), entry_price * 0.98 if direction == "LONG" else entry_price * 1.02)
                        initial_diff = abs(entry_price - sl_initial)
                        if initial_diff <= 1e-8:
                            initial_diff = max(entry_price * 0.015, 1e-8)

                        be_trig_lvl = (entry_price + initial_diff * 1.65) if direction == "LONG" else (entry_price - initial_diff * 1.65)
                        be_sl_lvl = (entry_price + initial_diff * 0.15) if direction == "LONG" else (entry_price - initial_diff * 0.15)
                        mid_trig_lvl = (entry_price + initial_diff * 2.30) if direction == "LONG" else (entry_price - initial_diff * 2.30)
                        mid_sl_lvl = (entry_price + initial_diff * 1.25) if direction == "LONG" else (entry_price - initial_diff * 1.25)
                        tp1_lock_lvl = (entry_price + initial_diff * 1.85) if direction == "LONG" else (entry_price - initial_diff * 1.85)

                        sim_stage = db_be_stage
                        if sim_stage == 2:
                            sl_current = tp1_lock_lvl
                        elif sim_stage == 15:
                            sl_current = mid_sl_lvl
                        elif sim_stage == 1:
                            sl_current = be_sl_lvl
                        else:
                            sl_current = sl_initial

                        reached_tp1 = bool(sim_stage == 2)
                        reached_tp2 = False
                        reached_sl = False

                        for _, row in ohlcv.iterrows():
                            h_val = float(row["high"])
                            l_val = float(row["low"])
                            if direction == "LONG":
                                if l_val <= sl_current:
                                    reached_sl = True
                                    break
                                if sim_stage == 0 and h_val >= be_trig_lvl:
                                    sim_stage = 1
                                    sl_current = be_sl_lvl
                                if sim_stage in (0, 1) and h_val >= mid_trig_lvl:
                                    sim_stage = 15
                                    sl_current = mid_sl_lvl
                                if sim_stage in (0, 1, 15) and not reached_tp1 and h_val >= tp1:
                                    sim_stage = 2
                                    reached_tp1 = True
                                    sl_current = tp1_lock_lvl
                                if h_val >= tp2:
                                    reached_tp2 = True
                                    break
                            else:
                                if h_val >= sl_current:
                                    reached_sl = True
                                    break
                                if sim_stage == 0 and l_val <= be_trig_lvl:
                                    sim_stage = 1
                                    sl_current = be_sl_lvl
                                if sim_stage in (0, 1) and l_val <= mid_trig_lvl:
                                    sim_stage = 15
                                    sl_current = mid_sl_lvl
                                if sim_stage in (0, 1, 15) and not reached_tp1 and l_val <= tp1:
                                    sim_stage = 2
                                    reached_tp1 = True
                                    sl_current = tp1_lock_lvl
                                if l_val <= tp2:
                                    reached_tp2 = True
                                    break

                        if sim_stage != db_be_stage and is_virtual:
                            update_breakeven_status(symbol=symbol, order_id=order_id, status=sim_stage)

                        risk_pct = float(config.get("risk_pct", 0.30))
                        risk_pct = min(max(risk_pct, 0.15), 0.50)
                        risk_amount = min(free_usdt * (risk_pct / 100.0), float(config.get("max_trade_risk_usd", 98.0)))
                        fee_unit = entry_price * 0.0011
                        virtual_qty = risk_amount / (initial_diff + fee_unit)
                        est_fee = virtual_qty * fee_unit

                        if reached_tp2 and not reached_sl:
                            status_outcome = "VIRTUAL_WIN" if is_virtual else "WIN"
                            exit_price = tp2
                            actual_pnl = (
                                0.30 * virtual_qty * abs(be_trig_lvl - entry_price)
                                + 0.40 * virtual_qty * abs(tp1 - entry_price)
                                + 0.30 * virtual_qty * abs(tp2 - entry_price)
                                - est_fee
                            )
                        elif reached_sl and sim_stage == 2:
                            status_outcome = "VIRTUAL_WIN" if is_virtual else "WIN"
                            exit_price = sl_current
                            actual_pnl = (
                                0.30 * virtual_qty * abs(be_trig_lvl - entry_price)
                                + 0.40 * virtual_qty * abs(tp1 - entry_price)
                                + 0.30 * virtual_qty * abs(tp1_lock_lvl - entry_price)
                                - est_fee
                            )
                        elif reached_sl and sim_stage == 15:
                            status_outcome = "VIRTUAL_WIN" if is_virtual else "WIN"
                            exit_price = sl_current
                            actual_pnl = (
                                0.30 * virtual_qty * abs(be_trig_lvl - entry_price)
                                + 0.70 * virtual_qty * abs(mid_sl_lvl - entry_price)
                                - est_fee
                            )
                        elif reached_sl and sim_stage == 1:
                            status_outcome = "VIRTUAL_WIN" if is_virtual else "WIN"
                            exit_price = sl_current
                            actual_pnl = (
                                0.30 * virtual_qty * abs(be_trig_lvl - entry_price)
                                + 0.70 * virtual_qty * abs(be_sl_lvl - entry_price)
                                - est_fee
                            )
                        elif reached_sl:
                            status_outcome = "VIRTUAL_LOSS" if is_virtual else "LOSS"
                            exit_price = sl_initial
                            actual_pnl = -risk_amount
                        else:
                            if is_virtual:
                                return
                            status_outcome = "WIN"
                            exit_price = entry_price
                            actual_pnl = 0.0
                            
                        # Самонавчання для Квантового Ядра (V17.0: Virtual 0.40x + Real 1.0x)
                        factors_str = t.get("factors_snapshot")
                        if factors_str:
                            try:
                                factors_snap = json.loads(factors_str)
                                learned_outcome = "WIN" if "WIN" in status_outcome else "LOSS"
                                if factors_snap and learned_outcome in ("WIN", "LOSS"):
                                    learn_from_trade(factors_snap, learned_outcome, actual_pnl, is_virtual=is_virtual)
                            except Exception as e_learn:
                                print(f"[{datetime.now()}] ⚠️ Не вдалося запустити learn_from_trade (fallback): {e_learn}")

                        update_trade_status(symbol=symbol, status=status_outcome, pnl=actual_pnl, order_id=order_id)
                        if not is_virtual:
                            record_trade(symbol, direction, entry_price, exit_price, actual_pnl)
                        trade_prefix = "🧠 Віртуальна" if is_virtual else "🎯"
                        print(f"[{datetime.now()}] {trade_prefix} угода {symbol} закрита: {status_outcome} PnL={actual_pnl:+.2f} USDT")
                        if actual_pnl < 0 and not is_virtual:
                            _daily_loss_counter["count"] += 1
                            _loss_count = get_symbol_loss_count(symbol, hours=24)
                            if _loss_count >= 2:
                                ban_hrs = 12 if _loss_count == 2 else None
                                ban_info = blacklist_symbol(symbol, f"{_loss_count} збитків за 24г", hours=ban_hrs)
                                send_telegram_message(
                                    f"🚫 <b>{symbol}</b> заблоковано на {ban_info['hours']}г "
                                    f"(рівень {ban_info['level']}): {_loss_count} збитків"
                                )
                except Exception as e_fallback:
                    print(f"[{datetime.now()}] ⚠️ Не вдалося синхронізувати угоду {symbol} через fallback: {e_fallback}")
        
        # V17.0 CRITICAL QUEUE FIX: Завжди обробляємо 100% РЕАЛЬНИХ відкритих позицій ПЕРШИМИ (жодного голодування за VIRTUAL_OPEN!)
        real_open = [x for x in open_trades if x.get("status") == "OPEN"]
        virt_open = [x for x in open_trades if x.get("status") == "VIRTUAL_OPEN"]
        for _t in (real_open + virt_open[:20]):
            process_trade(_t)
    except Exception as e_sync:
        print(f"[{datetime.now()}] ⚠️ Помилка у sync_open_trades: {e_sync}")



def run_bot():
    # Запускаємо Health-сервер для Render
    start_health_server()
    
    # Ініціалізуємо БД
    init_db()
    import feature_manager
    
    startup_config = load_dynamic_config()
    max_daily_loss_pct = float(startup_config.get("max_daily_loss_pct", MAX_DAILY_LOSS_PCT))
    max_session_drawdown_pct = float(startup_config.get("max_session_drawdown_pct", MAX_SESSION_DRAWDOWN_PCT))
    require_confirmation = bool(startup_config.get("require_confirmation", False))
    confirmation_timeout_sec = int(startup_config.get("confirmation_timeout_sec", 120))
    pending_signals = {}
    pending_keys = set()
    pending_lock = threading.Lock()
    exchange = init_bybit(startup_config)
    try:
        start_bal_info = safe_api_call(exchange.fetch_balance) or {}
    except Exception as e_bal:
        print(f"[{datetime.now()}] ⚠️ Не вдалося отримати стартовий баланс при запуску: {e_bal}")
        start_bal_info = {}
    raw_demo_equity = extract_usdt_equity(start_bal_info, fallback=30000.0)
    init_pool = get_trading_pool_state(config=startup_config, actual_bybit_total=raw_demo_equity)
    session_start_equity = float(init_pool["pool_equity"])
    day_start_equity = session_start_equity
    print(f"[{datetime.now()}] 🏦 Стартовий Виділений Пул Бота: {session_start_equity:,.2f} USDT (із Bybit Demo {raw_demo_equity:,.2f} USDT)")
    
    # Завантажуємо повний список доступних символів один раз
    all_symbols = get_all_usdt_symbols(exchange)
    cycle_index = 0
    filter_manager = AdaptiveFilterManager()
    day_marker = None
    last_daily_report_day = None

    leverage = startup_config.get('leverage', 3.0)
    risk_pct = startup_config.get('risk_pct', 0.30)
    send_telegram_message(
        f"🚀 <b>SKALPEL V17.0 ($30,000 Pool & True SMC Patterns)</b> активовано!\n"
        f"🏦 Виділений Пул: <b>${session_start_equity:,.2f} USDT</b> (ROI: <b>{init_pool['pool_roi_pct']:+.2f}%</b>)\n"
        f"⚙️ Плече: <b>{leverage}x</b> · Ризик 1R: <b>{risk_pct}% (~$90)</b> · Захист дня: <b>-{max_daily_loss_pct}%</b>\n"
        f"📡 Ліквідних пар у Радарі: <b>{len(all_symbols)}</b>. Починаю полювання за закритими свічками..."
    )
    print(f"[{datetime.now()}] Бот запущений. Доступно {len(all_symbols)} пар на демо рахунку.")

    if TELEGRAM_BOT_TOKEN:
        def _tg_callback_loop():
            consecutive_failures = 0
            while True:
                with pending_lock:
                    success = poll_telegram_callbacks(TELEGRAM_BOT_TOKEN, pending_signals)
                if success:
                    consecutive_failures = 0
                    time.sleep(0.8)
                else:
                    consecutive_failures += 1
                    sleep_time = min(30.0, 0.8 * (2 ** min(consecutive_failures, 10)))
                    time.sleep(sleep_time)
        threading.Thread(target=_tg_callback_loop, name="tg-callback-poller", daemon=True).start()
        print(f"[{datetime.now()}] ✅ Telegram callback poller запущено в окремому потоці (з адаптивним бекоффом)")

    # Запускаємо перший цикл консенсусу ШІ-агентів через 10 секунд після старту
    last_agents_run = time.time() - 86000 # Запустить через 40 секунд після запуску бота
    dry_cycles_without_setups = 0
    last_health_ping = time.time()
    last_ai_signal_ping = time.time()
    
    # V9.0: Daily loss tracking & reflection pause
    daily_loss_count = 0
    daily_loss_limit = 3
    daily_loss_halt = False
    reflection_pause_until = 0
    
    # V10: Vision AI Cache {symbol: {"decision": str, "timestamp": float}}
    _vision_cache = {}
    
    # V17.0: Дієве охолодження напрямку від Reflection Agent + чесний контроль РЕАЛЬНИХ угод (без VIRTUAL_*)
    _dir_cooldown_until = {"LONG": 0.0, "SHORT": 0.0}
    _refl_thresh_bump = {"val": 0.0, "until": 0.0}
    _chop_throttle_until = 0.0
    def _check_recent_wr():
        """V17.0: Перевіряє лише РЕАЛЬНІ угоди за 2 години — тротлить тільки якщо >=5 реальних угод І сумарний PnL <= -$180."""
        try:
            from db_logger import get_db_conn
            cutoff_str = datetime.fromtimestamp(time.time() - 7200).strftime("%Y-%m-%d %H:%M:%S")
            with get_db_conn() as conn:
                row = conn.execute(
                    "SELECT SUM(CASE WHEN pnl>0 THEN 1 ELSE 0 END) as w, COUNT(*) as t, COALESCE(SUM(pnl), 0.0) as net "
                    "FROM trades WHERE status IN ('WIN','LOSS') "
                    "AND timestamp >= ?",
                    (cutoff_str,),
                ).fetchone()
                if row and row[1] and int(row[1]) >= 5:
                    wr = (row[0] or 0) / int(row[1])
                    net_2h = float(row[2] or 0.0)
                    if wr < 0.35 and net_2h <= -180.0:
                        print(f"[{datetime.now()}] ⚠️ Просадка за 2г: WR={wr*100:.0f}% ({row[0] or 0}W/{row[1]}T, {net_2h:+.1f}$) — тротлінг 15хв")
                        return True
        except Exception:
            pass
        return False

    while True:
        # Динамічно завантажуємо конфігурацію на початку кожного сканування
        base_config = load_dynamic_config()
        CONFIG = build_runtime_config(base_config, dry_cycles_without_setups)
        active_filters = filter_manager.get_filters()
        CONFIG["adx_min"] = active_filters["adx"]
        CONFIG["vol_multiplier_min"] = active_filters["vol"]
        CONFIG["vol_mult"] = min(float(CONFIG.get("vol_mult", 1.0)), float(active_filters["vol"]))
        CONFIG["fvg_min_size"] = active_filters["fvg"]
        # FIXED: max drawdown + daily loss guard перед скануванням/ордерами.
        try:
            bal = safe_api_call(exchange.fetch_balance) or {}
        except Exception as e_loop_bal:
            print(f"[{datetime.now()}] ⚠️ Не вдалося оновити баланс у циклі: {e_loop_bal}")
            bal = {}
        raw_demo_now = extract_usdt_equity(bal, fallback=30000.0)
        raw_free_now = float((bal.get("USDT") or {}).get("free", 0.0) or 0.0)
        try:
            live_pos_for_pool = get_open_positions(exchange) or []
        except Exception:
            live_pos_for_pool = []
        pool_now = get_trading_pool_state(
            config=CONFIG,
            open_positions=live_pos_for_pool,
            actual_bybit_free=raw_free_now if raw_free_now > 0 else None,
            actual_bybit_total=raw_demo_now,
        )
        equity_now = float(pool_now["pool_equity"])
        max_daily_loss_pct = float(CONFIG.get("max_daily_loss_pct", 4.0))
        max_session_drawdown_pct = float(CONFIG.get("max_session_drawdown_pct", 12.0))
        today = datetime.now(timezone.utc).date()
        if day_marker != today:
            day_marker = today
            day_start_equity = equity_now
            session_start_equity = equity_now
            last_daily_report_day = day_marker
            # V9.0: Reset daily loss tracking
            daily_loss_count = 0
            daily_loss_halt = False
            _daily_loss_counter["count"] = 0
            _daily_loss_counter["day"] = today
            print(f"[{datetime.now()}] 🔄 Новий день — лічильники збитків скинуто")
        session_dd = ((session_start_equity - equity_now) / max(session_start_equity, 1.0)) * 100.0
        daily_dd = ((day_start_equity - equity_now) / max(day_start_equity, 1.0)) * 100.0
        if session_dd >= max_session_drawdown_pct or daily_dd >= max_daily_loss_pct:
            print(f"[{datetime.now()}] 🛑 Risk guard stop: session_dd={session_dd:.2f}% daily_dd={daily_dd:.2f}%")
            time.sleep(60)
            continue
        
        # V9.1: Per-symbol progressive blacklist replaces global halt
        # (Global halt removed — blocking is per-symbol, not per-portfolio)
        
        # V9.0: Non-blocking reflection pause (Вимкнено в Path A, щоб не блокувати торгівлю)
        # if time.time() < reflection_pause_until: ...
        
        # V11.1: WR-based CHOP throttle — пауза при поганому WR
        if time.time() < _chop_throttle_until:
            remaining = int(_chop_throttle_until - time.time())
            print(f"[{datetime.now()}] ⏸️ CHOP throttle: ще {remaining}с до відновлення")
            sync_open_trades(exchange, CONFIG)
            time.sleep(60)
            continue
        if _check_recent_wr():
            _chop_throttle_until = time.time() + 600  # 10 хвилин паузи
            send_telegram_message(
                f"⚠️ <b>CHOP Throttle активовано</b>\n"
                f"WR за 2 години < 50% — пауза 10 хвилин.\n"
                f"Синхронізація існуючих угод продовжується."
            )
            sync_open_trades(exchange, CONFIG)
            time.sleep(60)
            continue
        
        # V16.1: Активований захист від MANIPULATION / VOLATILE та Снайпер-фільтр для CHOP!
        regime_name = "UNKNOWN"
        try:
            regime_result = check_market_regime(exchange)
            regime_name = regime_result.get('regime', 'UNKNOWN')
            if regime_name in ("MANIPULATION", "VOLATILE"):
                print(f"[{datetime.now()}] 🛡️ BTC Regime Shield ({regime_name}): блокуємо нові входи під час вертольотів/маніпуляцій! Супроводжуємо відкриті угоди.")
                try:
                    sync_open_trades(exchange, CONFIG)
                except Exception:
                    pass
                time.sleep(30)
                continue
            elif not regime_result.get("allow_trading", True):
                print(f"[{datetime.now()}] 🎯 BTC Regime: {regime_name} — активовано CHOP Sniper Mode (тільки сильні лідери ADX≥20, VOL≥0.90, Score≥0.80)")
                try:
                    sync_open_trades(exchange, CONFIG)
                except Exception:
                    pass
        except Exception as e_regime:
            print(f"[{datetime.now()}] ⚠️ Помилка Regime Filter: {e_regime}")
        
        # V10: Direction Bias — зберігаємо для аналізу
        try:
            _direction_bias = regime_result.get("direction_bias", "NEUTRAL")
        except Exception:
            _direction_bias = "NEUTRAL"
        
        # V9.0: Cleanup expired blacklist entries once per cycle
        try:
            cleanup_expired_blacklist()
        except Exception:
            pass
            
        # V8.0: Autonomous Reflection Agent — аналіз без примусової зупинки торгівлі (Path A)
        try:
            import pnl_tracker
            import reflection_agent
            consec_losses = pnl_tracker.get_consecutive_losses()
            if consec_losses >= 3:
                total_trades = len(pnl_tracker.load_stats().get("trades", []))
                last_reflected_count = getattr(reflection_agent, "_last_reflected_count", 0)
                
                # Check if we have new closed trades since the last reflection
                if total_trades > last_reflected_count:
                    ctx = pnl_tracker.get_recent_trades_context(limit=consec_losses)
                    reflection_agent._last_reflected_count = total_trades
                    analysis = reflection_agent.ask_kimi_reflection(ctx)
                    regime = analysis.get("regime", "UNKNOWN")
                    rec = analysis.get("recommendation", "")
                    b_dir = analysis.get("block_direction")
                    c_sec = int(analysis.get("cooldown_sec", 0) or 0)
                    t_bump = float(analysis.get("threshold_bump", 0.0) or 0.0)
                    if b_dir in ("LONG", "SHORT") and c_sec > 0:
                        _dir_cooldown_until[b_dir] = time.time() + c_sec
                    if t_bump > 0 and c_sec > 0:
                        _refl_thresh_bump["val"] = t_bump
                        _refl_thresh_bump["until"] = time.time() + c_sec
                    msg = f"🧠 <b>AI Рефлексія V17.0 (Серія збитків: {consec_losses})</b>\nРинок: <b>{regime}</b>\nДія: {rec}"
                    print(msg)
                    send_telegram_message(msg)
        except Exception as e_refl:
            print(f"[{datetime.now()}] ⚠️ Помилка виклику Reflection Agent: {e_refl}")

        # Щоденний звіт о 23:59 UTC
        now_utc = datetime.now(timezone.utc)
        if now_utc.hour == 23 and now_utc.minute >= 59:
            if last_daily_report_day != now_utc.date():
                summary = get_summary()
                requests.post(
                    f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
                    json={
                        "chat_id": TELEGRAM_CHAT_ID,
                        "text": f"🌙 *Підсумок дня*\n{summary}",
                        "parse_mode": "Markdown",
                    },
                    timeout=10,
                )
                last_daily_report_day = now_utc.date()
        def process_pending_confirmations():
            """Швидка обробка pending сигналів без очікування завершення всього циклу сканування."""
            if not (require_confirmation and TELEGRAM_BOT_TOKEN):
                return
            with pending_lock:
                snapshot_pending = list(pending_signals.items())
            for sid, pending in snapshot_pending:
                if pending.get("approved") is True:
                    sig = pending["signal"]
                    direction = sig["direction"]
                    symbol = sig["symbol"]
                    symbol_open_orders = get_open_orders(exchange, symbol)
                    if has_same_direction_open_order(symbol_open_orders, direction):
                        send_telegram_message(
                            f"ℹ️ <b>{symbol}</b>: вже є відкритий <b>{direction}</b> ордер на біржі — новий не створюю."
                        )
                        with pending_lock:
                            pending_signals.pop(sid, None)
                            pending_keys.discard((symbol, direction))
                        continue
                    positions = get_open_positions(exchange)
                    open_orders = get_open_orders(exchange)
                    
                    # Перевіряємо дублікат
                    has_duplicate = any(p.get("symbol") == symbol for p in positions)
                            
                    if has_duplicate:
                        with pending_lock:
                            pending_signals.pop(sid, None)
                            pending_keys.discard((symbol, direction))
                        continue
                        
                    # Перевіряємо ліміт активних позицій та ордерів окремо
                    max_positions = int(CONFIG.get("max_concurrent_positions", 15))
                    max_orders = int(CONFIG.get("max_active_orders", 15))
                    
                    # V10: Smart Retry (Probation)
                    import db_logger
                    loss_count_24h = db_logger.get_symbol_loss_count(symbol, 24)
                    is_probation = (loss_count_24h >= 2)
                    
                    if len(positions) >= max_positions or len(open_orders) >= max_orders or is_probation:
                        reason_msg = "Портфель заповнений" if not is_probation else "Smart Retry (Probation)"
                        print(f"[{datetime.now()}] 🧠 {reason_msg}. Відкриваємо ВІРТУАЛЬНУ позицію для підтвердженого {symbol}")
                        log_trade(
                            symbol=symbol,
                            direction=direction,
                            entry=sig["entry"],
                            sl=sig["sl"],
                            tp1=sig["tp1"],
                            tp2=sig["tp2"],
                            fib=CONFIG.get("fib_level", 0.5),
                            sl_mult=CONFIG.get("sl_atr_mult", 1.5),
                            order_id=f"VIRTUAL_{symbol}_{int(time.time())}",
                            quant_score=sig.get("quant_score"),
                            factors_snapshot=sig.get("factors_snapshot"),
                        )
                        send_telegram_message(
                            f"🧠 <b>Virtual Position Opened (Confirmed)</b>\n"
                            f"Монета: <b>{symbol}</b> (<i>{direction}</i>)\n"
                            f"Вхід: {sig['entry']:.4f} | SL: {sig['sl']:.4f} | TP2: {sig['tp2']:.4f}"
                        )
                        with pending_lock:
                            pending_signals.pop(sid, None)
                            pending_keys.discard((symbol, direction))
                        continue
                        
                    if can_open_position(symbol, direction, positions, open_orders, CONFIG, notify_tg=True):
                        print(f"[{datetime.now()}] 📤 Підтверджений сигнал, відправляємо ордер на DEMO: {symbol} {direction}")
                        order = execute_demo_order(
                            exchange=exchange,
                            symbol=symbol,
                            direction=direction,
                            entry=sig["entry"],
                            sl=sig["sl"],
                            tp1=sig["tp1"],
                            tp2=sig["tp2"],
                            risk_pct=calculate_kelly_risk(float(CONFIG["risk_pct"]), sig.get("quant_score", 0.65)),
                            leverage=CONFIG.get("leverage", 3.0),
                            max_position_notional_pct=CONFIG.get("max_position_notional_pct", 25.0),
                            max_trade_risk_usd=CONFIG.get("max_trade_risk_usd", 96.0),
                            tp3=sig.get("tp2"),
                        )
                        if order:
                            log_trade(
                                symbol=symbol,
                                direction=direction,
                                entry=sig["entry"],
                                sl=sig["sl"],
                                tp1=sig["tp1"],
                                tp2=sig["tp2"],
                                fib=CONFIG.get("fib_level", 0.5),
                                sl_mult=CONFIG.get("sl_atr_mult", 1.5),
                                order_id=order.get("id"),
                                quant_score=sig.get("quant_score"),
                                factors_snapshot=sig.get("factors_snapshot"),
                            )
                        if order and TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
                            qty_for_tg = order.get("amount") or order.get("qty") or order.get("_bot_amount") or sig.get("qty") or "N/A"
                            send_position_opened(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, {
                                "symbol": symbol,
                                "side": "Buy" if direction == "LONG" else "Sell",
                                "entry_price": sig["entry"],
                                "qty": qty_for_tg,
                                "sl": sig["sl"],
                                "tp": sig["tp2"],
                            })
                            record_event("order_opened", {"symbol": symbol, "direction": direction, "source": "confirmed"})
                        elif order is None:
                            record_event("order_rejected", {"symbol": symbol, "direction": direction, "source": "confirmed"})
                    with pending_lock:
                        pending_signals.pop(sid, None)
                        pending_keys.discard((symbol, direction))
                    continue
                if pending.get("approved") is False:
                    sig = pending.get("signal", {})
                    record_event("skip", {"symbol": sig.get("symbol"), "direction": sig.get("direction")})
                    with pending_lock:
                        pending_signals.pop(sid, None)
                        pending_keys.discard((sig.get("symbol"), sig.get("direction")))
                    continue
                if (time.time() - pending.get("created_at", time.time())) > confirmation_timeout_sec:
                    sig = pending.get("signal", {})
                    with pending_lock:
                        pending_signals.pop(sid, None)
                        pending_keys.discard((sig.get("symbol"), sig.get("direction")))
                    send_telegram_message(f"⌛ Сигнал скасовано по таймауту: {pending['signal']['symbol']}")
                    continue

        process_pending_confirmations()
        # Синхронізація угод та скасування застарілих ордерів
        sync_open_trades(exchange, CONFIG)
        cancel_stale_orders(exchange, CONFIG)

        cycle_scanned = 0
        cycle_setups = 0
        cycle_invalid_symbols = 0
        cycle_rate_limits = 0
        pairs_with_enough_data = 0
        pairs_with_valid_adx = 0
        pairs_filtered_by_adx = 0
        adx_fail = 0
        vol_fail = 0
        fvg_fail = 0
        passed_all = 0
        debug_logged = False
        
        diag_pair = None
        diag_margin = 1e9
        diag_block = {}

        max_symbols = max(1, int(CONFIG.get("max_symbols", 52)))
        symbols_count = len(all_symbols)
        if symbols_count == 0:
            print(f"[{datetime.now()}] ⚠️ Немає символів для сканування")
            time.sleep(30)
            continue

        # V15 CRITICAL UPGRADE: Двоступеневий Радар по ВСІХ 380+ крипто-парах Bybit (замість старого зрізу [:35])!
        try:
            from async_scanner import scan_all_market_radar, get_market_data_parallel
            cycle_symbols = scan_all_market_radar(all_symbols, cycle_index=cycle_index, target_count=max_symbols)
        except Exception:
            cycle_symbols = select_symbols_for_scan(exchange, all_symbols, CONFIG, cycle_index)

        global last_setup_bars
        for sym in cycle_symbols:
            if sym not in last_setup_bars:
                last_setup_bars[sym] = None

        print(f"[{datetime.now()}] 📡 Радар просканував усі {symbols_count} пар → завантажуємо OHLCV для {len(cycle_symbols)} найгарячіших...")
        try:
            parallel_data = get_market_data_parallel(cycle_symbols, [(TIMEFRAME, 85), ("4h", 50)], exchange=exchange)
            data_15m = parallel_data.get(TIMEFRAME, {})
            data_4h = parallel_data.get("4h", {})
        except Exception as e:
            print(f"[{datetime.now()}] ⚠️ Помилка асинхронного завантаження: {e}. Пропускаємо цикл.")
            time.sleep(10)
            continue

        # V15: Плаваючі перцентильні рамки (Dynamic Floating Boundaries) + База відносної сили BTC (Relative Strength)
        btc_4bar_ret = 0.0
        btc_raw = data_15m.get("BTC/USDT:USDT")
        if btc_raw and len(btc_raw) >= 7:
            try:
                btc_c_now = float(btc_raw[-2][4])
                btc_c_prev = float(btc_raw[-6][4])
                if btc_c_prev > 0:
                    btc_4bar_ret = (btc_c_now - btc_c_prev) / btc_c_prev
            except Exception:
                btc_4bar_ret = 0.0

        # V17.0 CRITICAL FIX: НЕ мутуємо CONFIG["vol_multiplier_min"] вниз до 0.42! Тримаємо здорову інституційну планку об'єму >= 0.72!
        base_vol_floor = max(0.68, float(active_filters.get("vol", 0.72)))
        CONFIG["vol_multiplier_min"] = base_vol_floor
        CONFIG["vol_mult"] = base_vol_floor

        for symbol in cycle_symbols:
            # Критично для швидкості: не чекаємо кінця циклу, обробляємо підтвердження одразу між парами.
            process_pending_confirmations()
            try:
                # 1. Формуємо DataFrame з асинхронно завантажених даних
                raw_15m = data_15m.get(symbol)
                raw_4h = data_4h.get(symbol)
                
                if not raw_15m or not raw_4h:
                    continue
                    
                df = pd.DataFrame(raw_15m, columns=["timestamp", "open", "high", "low", "close", "volume"])
                df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
                
                htf_df = pd.DataFrame(raw_4h, columns=["timestamp", "open", "high", "low", "close", "volume"])
                htf_df["timestamp"] = pd.to_datetime(htf_df["timestamp"], unit="ms", utc=True)
                
                # V12: Зберігаємо повну точність float64 для цін та індикаторів (усунення похибок округлення)
                if len(df) < MIN_CANDLES_REQUIRED or len(htf_df) < MIN_CANDLES_REQUIRED:
                    print(f"[{datetime.now()}] ⚠️ Пропускаємо {symbol}: мало свічок")
                    continue
                pairs_with_enough_data += 1
                cycle_scanned += 1

                # 2. Проганяємо логіку Racer ТІЛЬКИ ПО ЗАКРИТІЙ 15-хвилинній свічці states[-2] (100% захист від перемальовки незакритої свічки states[-1]!)
                states = analyze_racer(df, htf_df, CONFIG)
                closed_state = states[-2] if len(states) >= 2 else states[-1]
                last_state = closed_state

                if not pd.isna(getattr(closed_state, "adx", np.nan)):
                    pairs_with_valid_adx += 1
                    adx_v = float(closed_state.adx)
                    adx_t = float(getattr(closed_state, "adx_threshold", CONFIG.get("adx_min", 12)))
                    vol_v = float(getattr(closed_state, "rel_vol", 0.0))
                    vol_t = float(CONFIG.get("vol_multiplier_min", CONFIG.get("vol_mult", 1.0)))
                    # Беремо максимальний FVG за останні 3 закриті свічки для чесної статистики
                    recent_fvgs = [float(getattr(s, "fvg_size_atr", 0.0) or 0.0) for s in states[-4:-1]] if len(states) >= 4 else [float(getattr(closed_state, "fvg_size_atr", 0.0) or 0.0)]
                    fvg_v = max(recent_fvgs) if recent_fvgs else 0.0
                    fvg_t = float(CONFIG.get("fvg_min_size", 0.08))
                    
                    margin = abs(adx_t - adx_v)
                    if margin < diag_margin:
                        diag_margin = margin
                        diag_pair = symbol
                        diag_block = {"adx": adx_v, "adx_t": adx_t, "vol": vol_v, "vol_t": vol_t, "fvg": fvg_v, "fvg_t": fvg_t}
                        
                    if adx_v < adx_t:
                        pairs_filtered_by_adx += 1
                        adx_fail += 1
                        if not debug_logged:
                            print(f"[{datetime.now()}] DEBUG {symbol}: ADX={adx_v:.2f} < {adx_t:.2f} ❌")
                            debug_logged = True
                    elif vol_v < vol_t:
                        vol_fail += 1
                        if not debug_logged:
                            print(f"[{datetime.now()}] DEBUG {symbol}: VOL={vol_v:.2f} < {vol_t:.2f} ❌")
                            debug_logged = True
                    elif fvg_v < fvg_t:
                        fvg_fail += 1
                        if not debug_logged:
                            print(f"[{datetime.now()}] DEBUG {symbol}: FVG={fvg_v:.4f} < {fvg_t:.4f} ❌")
                            debug_logged = True
                    else:
                        passed_all += 1
                        if not debug_logged:
                            print(f"[{datetime.now()}] DEBUG {symbol}: всі фільтри ✅ (очікуємо SMC імпульс/структуру)")
                            debug_logged = True

                # 3. Перевіряємо сетап
                if symbol in DEBUG_PAIRS:
                    setup_found = bool(last_state.setup and last_state.setup.valid)
                    print(f"[{datetime.now()}] --- DEBUG {symbol} ---")
                    print(f"[{datetime.now()}]   BOS bull: {getattr(last_state, 'bos_bull', False)} | BOS bear: {getattr(last_state, 'bos_bear', False)}")
                    print(f"[{datetime.now()}]   CHoCH bull/bear: {getattr(last_state, 'choch_bull', False)}/{getattr(last_state, 'choch_bear', False)}")
                    print(f"[{datetime.now()}]   OB active: {getattr(last_state, 'ob_active', False)}")
                    print(f"[{datetime.now()}]   FVG bull naked: {getattr(last_state, 'bull_fvg', False)} | FVG bear naked: {getattr(last_state, 'bear_fvg', False)}")
                    print(f"[{datetime.now()}]   HTF trend: {'bull' if last_state.is_htf_bullish else 'bear' if last_state.is_htf_bearish else 'flat'}")
                    print(f"[{datetime.now()}]   Session: {getattr(last_state, 'session', 'Off')}")
                    print(f"[{datetime.now()}]   Impulse bull/bear: {getattr(last_state, 'is_impulse_bull', False)}/{getattr(last_state, 'is_impulse_bear', False)}")
                    print(f"[{datetime.now()}]   ATR: {getattr(last_state, 'atr', float('nan')):.4f}")
                    print(f"[{datetime.now()}]   Final decision (setup_found): {setup_found}")

                if last_state.setup and last_state.setup.valid:
                    base_coin_check = symbol.split("/")[0].split(":")[0]
                    perm_bans = set(CONFIG.get("permanent_coin_blacklist", []))
                    if is_blacklisted(symbol) or base_coin_check in perm_bans:
                        print(f"[{datetime.now()}] 🚫 {symbol} у чорному списку — пропускаємо сетап")
                        continue

                    born_idx = last_state.setup.born_bar
                    birth_bar = states[born_idx] if 0 <= born_idx < len(states) else last_state

                    # Сетап має бути свіжим (не старішим за 3 закриті свічки)
                    if (len(states) - 1 - born_idx) > 3:
                        continue

                    setup_dir = "LONG" if last_state.setup.dir == 1 else "SHORT"
                    _counter_trend = False
                    if _direction_bias == "BULLISH" and setup_dir == "SHORT":
                        _counter_trend = True
                    elif _direction_bias == "BEARISH" and setup_dir == "LONG":
                        _counter_trend = True

                    # Дедуплікація по часу свічки народження сетапу (1 сетап = 1 сигнал)
                    if last_setup_bars.get(symbol) != birth_bar.timestamp:
                        # Всі метрики сетапу беремо зі свічки його народження (birth_bar), а не з незакритої свічки!
                        adx_v = float(getattr(birth_bar, "adx", 0.0) or 0.0)
                        adx_t = float(getattr(birth_bar, "adx_threshold", CONFIG.get("adx_min", 12)))
                        vol_v = float(getattr(birth_bar, "rel_vol", 0.0) or 0.0)
                        vol_t = float(CONFIG.get("vol_multiplier_min", CONFIG.get("vol_mult", 1.0)))
                        fvg_v = float(getattr(birth_bar, "fvg_size_atr", 0.0) or 0.0)
                        fvg_t = float(CONFIG.get("fvg_min_size", 0.08))
                        atr_v = float(getattr(birth_bar, "atr", 0.0) or getattr(closed_state, "atr", 0.0) or 0.0)

                        if adx_v < adx_t or vol_v < vol_t or fvg_v < fvg_t or atr_v <= 0:
                            reason = f"ADX {adx_v:.2f}/{adx_t:.2f}, VOL {vol_v:.2f}/{vol_t:.2f}, FVG {fvg_v:.4f}/{fvg_t:.4f}"
                            record_event("setup_blocked_by_runtime_filters", {"symbol": symbol, "reason": reason})
                            print(f"[{datetime.now()}] 🧱 Сетап {symbol} заблоковано runtime-фільтрами: {reason}")
                            continue

                        setup = last_state.setup
                        direction = "LONG" if setup.dir == 1 else "SHORT"
                        s_type_now = str(getattr(setup, "setup_type", "IMPULSE") or "IMPULSE")

                        # Перевірка активного охолодження напрямку від Reflection Agent (після 3 поспіль стопів у LONG або SHORT)
                        if time.time() < _dir_cooldown_until.get(direction, 0.0):
                            rem_m = int((_dir_cooldown_until[direction] - time.time()) / 60)
                            print(f"[{datetime.now()}] 🧊 Охолодження напрямку {direction} ще {rem_m} хв після серії стопів — пропускаємо {symbol}")
                            continue

                        # V17.0: Суворий контроль відриву ціни від закритої сигнальної свічки (<= 0.65 ATR замість 1.5 ATR — не доганяємо поїзд!)
                        live_price = float(df["close"].iloc[-1])
                        if direction == "LONG" and (live_price - float(birth_bar.c)) > atr_v * 0.65:
                            print(f"[{datetime.now()}] ⏭️ Пропускаємо {symbol} LONG: ціна вже втекла на +{(live_price - float(birth_bar.c))/atr_v:.2f} ATR (>0.65 ATR)")
                            last_setup_bars[symbol] = birth_bar.timestamp
                            continue
                        if direction == "SHORT" and (float(birth_bar.c) - live_price) > atr_v * 0.65:
                            print(f"[{datetime.now()}] ⏭️ Пропускаємо {symbol} SHORT: ціна вже втекла на -{(float(birth_bar.c) - live_price)/atr_v:.2f} ATR (>0.65 ATR)")
                            last_setup_bars[symbol] = birth_bar.timestamp
                            continue

                        # V15 Exhaustion Cap + Relative Strength Alpha Filter відносно BTC:
                        rs_alpha_bonus = 0.0
                        if len(df) >= 20:
                            c_start = float(df["close"].iloc[0])
                            day_move_pct = abs(live_price - c_start) / max(c_start, 1e-10) * 100.0
                            if day_move_pct > 30.0:
                                print(f"[{datetime.now()}] 🥵 Exhaustion Cap: {symbol} вже пролетів {day_move_pct:.1f}% за 20г — не ловимо перегрітий екстремум")
                                last_setup_bars[symbol] = birth_bar.timestamp
                                continue
                        if len(df) >= 7 and symbol != "BTC/USDT:USDT":
                            c_prev4 = float(df["close"].iloc[-6])
                            coin_4bar_ret = (float(df["close"].iloc[-2]) - c_prev4) / max(c_prev4, 1e-10)
                            rel_strength = coin_4bar_ret - btc_4bar_ret
                            if direction == "LONG" and rel_strength < -0.015:
                                print(f"[{datetime.now()}] 📉 Слабша за BTC ({rel_strength*100:+.2f}%): пропускаємо слабкий LONG {symbol}")
                                last_setup_bars[symbol] = birth_bar.timestamp
                                continue
                            if direction == "SHORT" and rel_strength > 0.015:
                                print(f"[{datetime.now()}] 📈 Сильніша за BTC ({rel_strength*100:+.2f}%): не шортимо лідера ринку {symbol}")
                                last_setup_bars[symbol] = birth_bar.timestamp
                                continue
                            if (direction == "LONG" and rel_strength > 0.004) or (direction == "SHORT" and rel_strength < -0.004):
                                rs_alpha_bonus = 0.03

                        # V13/V14: Розрахунок ключових зон 4H/15m + Матриця TimeToTrade AI (MTF, Premium/Discount, Retest)
                        key_zones = calc_key_zones(df, htf_df, live_price, atr_v)
                        rsi_now = float(key_zones.get("rsi", 50.0))
                        dist_res = float(key_zones.get("dist_to_res_atr", 5.0))
                        dist_sup = float(key_zones.get("dist_to_sup_atr", 5.0))
                        pd_zone = str(key_zones.get("pd_zone", "EQUILIBRIUM"))
                        range_pct = float(key_zones.get("range_pct", 50.0))
                        mtf_bull = int(key_zones.get("mtf_bull_count", 3))
                        mtf_bear = int(key_zones.get("mtf_bear_count", 3))
                        rev_sig = str(key_zones.get("reversal_signal", "NONE"))

                        # 1. Захист від входу "в стіну" 4H рівня або на перекупленості/перепроданості
                        if direction == "LONG" and (rsi_now > 67.0 or dist_res < 0.65):
                            print(f"[{datetime.now()}] 🧱 Пропускаємо {symbol} LONG: впирається в 4H Опір ({dist_res:.2f} ATR) або перекуплений RSI={rsi_now:.1f}")
                            last_setup_bars[symbol] = birth_bar.timestamp
                            continue
                        if direction == "SHORT" and (rsi_now < 33.0 or dist_sup < 0.65):
                            print(f"[{datetime.now()}] 🧱 Пропускаємо {symbol} SHORT: впирається в 4H Підтримку ({dist_sup:.2f} ATR) або перепроданий RSI={rsi_now:.1f}")
                            last_setup_bars[symbol] = birth_bar.timestamp
                            continue

                        # 2. V17.0 TimeToTrade AI: Справжні зони Discount/Equilibrium для LONG (<=64%) і Premium/Equilibrium для SHORT (>=36%)
                        max_long_rng = 72.0 if (adx_v >= 25.0 and vol_v >= 1.25) else 64.0
                        min_short_rng = 28.0 if (adx_v >= 25.0 and vol_v >= 1.25) else 36.0
                        if direction == "LONG" and (range_pct > max_long_rng or mtf_bull < 3 or rev_sig == "BEARISH_CHOCH"):
                            print(f"[{datetime.now()}] 🧭 Пропускаємо {symbol} LONG (Зона Premium/MTF): Зона={pd_zone} ({range_pct:.0f}%>{max_long_rng:.0f}%), MTF Bull={mtf_bull}/5, Rev={rev_sig}")
                            last_setup_bars[symbol] = birth_bar.timestamp
                            continue
                        if direction == "SHORT" and (range_pct < min_short_rng or mtf_bear < 3 or rev_sig == "BULLISH_CHOCH"):
                            print(f"[{datetime.now()}] 🧭 Пропускаємо {symbol} SHORT (Зона Discount/MTF): Зона={pd_zone} ({range_pct:.0f}%<{min_short_rng:.0f}%), MTF Bear={mtf_bear}/5, Rev={rev_sig}")
                            last_setup_bars[symbol] = birth_bar.timestamp
                            continue

                        # 3. V17.0 TradingView Structural Stop-Loss за справжнім Order Block / Rejection Wick (0.85..1.65 ATR, мін. 0.62% від ціни — БЕЗ різання стопа посеред FVG!):
                        sl_mult_cfg = float(CONFIG.get("sl_atr_mult", 1.08))
                        min_sl_floor = max(atr_v * 0.85, live_price * 0.0062)
                        max_sl_ceil = max(min_sl_floor, atr_v * 1.65)
                        if direction == "LONG":
                            raw_struct = (live_price - float(setup.sl)) if float(setup.sl) < live_price else (atr_v * sl_mult_cfg)
                            if raw_struct > atr_v * 1.72:
                                print(f"[{datetime.now()}] ⏳ {symbol} LONG перерозтягнутий ({raw_struct/atr_v:.2f} ATR до стопа) — чекаємо RETEST замість входу на хаях!")
                                last_setup_bars[symbol] = birth_bar.timestamp
                                continue
                            sl_dist = float(np.clip(raw_struct, min_sl_floor, max_sl_ceil))
                            setup.entry = live_price
                            setup.sl = live_price - sl_dist
                            wall_room_r = (dist_res * atr_v) / max(sl_dist, 1e-10)
                            if wall_room_r < 2.2 and int(key_zones.get("res_touches", 1)) >= 2 and adx_v < 26.0:
                                print(f"[{datetime.now()}] 📐 Мало простору до 4H Опору ({wall_room_r:.1f}R < 2.2R для моделі 1:3): пропускаємо {symbol} LONG")
                                last_setup_bars[symbol] = birth_bar.timestamp
                                continue
                        else:
                            raw_struct = (float(setup.sl) - live_price) if float(setup.sl) > live_price else (atr_v * sl_mult_cfg)
                            if raw_struct > atr_v * 1.72:
                                print(f"[{datetime.now()}] ⏳ {symbol} SHORT перерозтягнутий ({raw_struct/atr_v:.2f} ATR до стопа) — чекаємо RETEST замість шорту на дні!")
                                last_setup_bars[symbol] = birth_bar.timestamp
                                continue
                            sl_dist = float(np.clip(raw_struct, min_sl_floor, max_sl_ceil))
                            setup.entry = live_price
                            setup.sl = live_price + sl_dist
                            wall_room_r = (dist_sup * atr_v) / max(sl_dist, 1e-10)
                            if wall_room_r < 2.2 and int(key_zones.get("sup_touches", 1)) >= 2 and adx_v < 26.0:
                                print(f"[{datetime.now()}] 📐 Мало простору до 4H Підтримки ({wall_room_r:.1f}R < 2.2R для моделі 1:3): пропускаємо {symbol} SHORT")
                                last_setup_bars[symbol] = birth_bar.timestamp
                                continue

                        # 4. V16.2 Institutional Session Schedule (Option A):
                        # 18:00 - 02:59 UTC (0 WIN / 12 LOSS у живих тестах!) -> ТІЛЬКИ VIRTUAL_OPEN (навчання AI без ризику на Bybit!)
                        # 03:00 - 06:59 UTC (Рання Азія) -> A+ Снайпер (ADX>=18, VOL>=0.85, MTF>=4/5, Score>=0.78)
                        # 07:00 - 17:59 UTC (Лондон + Нью-Йорк) -> Основна інституційна сесія
                        utc_hr = datetime.now(timezone.utc).hour
                        is_virtual_only_session = (utc_hr >= 18 or utc_hr < 3)
                        is_early_asia_hours = (3 <= utc_hr < 7)
                        is_dead_hours = is_early_asia_hours
                        aligned_mtf_now = mtf_bull if direction == "LONG" else mtf_bear

                        if regime_name == "CHOP" and (adx_v < 20.0 or vol_v < 0.90 or aligned_mtf_now < 4):
                            print(f"[{datetime.now()}] 🛑 CHOP Sniper Gate: Пропускаємо слабкий сетап {symbol} {direction} під час флету BTC (ADX={adx_v:.1f}, VOL={vol_v:.2f}, MTF={aligned_mtf_now}/5)")
                            last_setup_bars[symbol] = birth_bar.timestamp
                            continue

                        if is_early_asia_hours and (adx_v < 18.0 or vol_v < 0.85 or aligned_mtf_now < 4):
                            print(f"[{datetime.now()}] 🌙 Early Asia Shield ({utc_hr:02d}:00 UTC): Пропускаємо слабкий азійський шум {symbol} {direction} (ADX={adx_v:.1f}, VOL={vol_v:.2f}, MTF={aligned_mtf_now}/5)")
                            last_setup_bars[symbol] = birth_bar.timestamp
                            continue

                        if direction == "SHORT" and (adx_v < 18.0 or vol_v < 0.80 or (mtf_bear < 4 and _direction_bias != "BEARISH")):
                            print(f"[{datetime.now()}] 🩸 Anti-Short-Squeeze Gate: Слабкий тиск продавців для SHORT {symbol} (ADX={adx_v:.1f}, VOL={vol_v:.2f}, MTF Bear={mtf_bear}/5, BTC={_direction_bias})")
                            last_setup_bars[symbol] = birth_bar.timestamp
                            continue

                        is_htf_bullish = bool(getattr(birth_bar, "is_htf_bullish", False))
                        is_htf_bearish = bool(getattr(birth_bar, "is_htf_bearish", False))
                        session_v = str(getattr(birth_bar, "session", "Off"))
                        bos_bull_v = bool(getattr(birth_bar, "bos_bull", False))
                        bos_bear_v = bool(getattr(birth_bar, "bos_bear", False))
                        choch_bull_v = bool(getattr(birth_bar, "choch_bull", False))
                        choch_bear_v = bool(getattr(birth_bar, "choch_bear", False))
                        ob_active_v = bool(getattr(birth_bar, "ob_active", False))
                        bull_fvg_v = bool(getattr(birth_bar, "bull_fvg", False))
                        bear_fvg_v = bool(getattr(birth_bar, "bear_fvg", False))
                        is_impulse_bull_v = bool(getattr(birth_bar, "is_impulse_bull", False))
                        is_impulse_bear_v = bool(getattr(birth_bar, "is_impulse_bear", False))

                        # --- Динамічний розрахунок TP (Dynamic Adaptive Take-Profit) від реальної ціни ---
                        is_imp = is_impulse_bull_v if direction == "LONG" else is_impulse_bear_v
                        tp1_p, tp2_p, tp1_rr, tp2_rr, tp_regime, tp_reason = calc_dynamic_tp(
                            direction=direction,
                            entry=setup.entry,
                            sl=setup.sl,
                            adx=adx_v,
                            rel_vol=vol_v,
                            is_impulse=is_imp,
                            default_tp1_rr=float(CONFIG.get("tp1_rr", 1.0)),
                            default_tp2_rr=float(CONFIG.get("tp2_rr", 1.8)),
                        )
                        setup.tp1 = tp1_p
                        setup.tp2 = tp2_p

                        levels_ok, levels_reason = validate_trade_levels(direction, setup.entry, setup.sl, setup.tp1, setup.tp2)
                        if not levels_ok:
                            record_event("invalid_levels", {"symbol": symbol, "direction": direction, "reason": levels_reason})
                            print(f"[{datetime.now()}] ⛔ Некоректний сетап {symbol}: {levels_reason}")
                            continue

                        last_setup_bars[symbol] = birth_bar.timestamp
                        cycle_setups += 1
                        direction_str = "LONG 🟢" if setup.dir == 1 else "SHORT 🔴"

                        risk_abs = abs(setup.entry - setup.sl)
                        be_trig_rr = float(CONFIG.get("be_trigger_rr", 1.35))
                        be_trig_p = (setup.entry + risk_abs * be_trig_rr) if direction == "LONG" else (setup.entry - risk_abs * be_trig_rr)
                        tp3_rr = max(float(tp2_rr), 5.00 if adx_v >= 25.0 else 4.80)
                        tp3_p = (setup.entry + risk_abs * tp3_rr) if direction == "LONG" else (setup.entry - risk_abs * tp3_rr)
                        from async_scanner import fetch_derivatives_snapshot
                        deriv_snap = fetch_derivatives_snapshot(symbol)

                        signal_payload = {
                            "direction": direction,
                            "symbol": symbol,
                            "entry": setup.entry,
                            "sl": setup.sl,
                            "be_trigger": be_trig_p,
                            "be_trigger_rr": be_trig_rr,
                            "tp1": setup.tp1,
                            "tp2": setup.tp2,
                            "tp3": tp3_p,
                            "atr": atr_v,
                            "tp1_rr": tp1_rr,
                            "tp2_rr": tp2_rr,
                            "tp3_rr": tp3_rr,
                            "risk_usd": 100,
                            "tp_regime": tp_regime,
                            "tp_reasoning": tp_reason,
                            "key_zones": key_zones,
                            "derivatives": deriv_snap,
                        }

                        msg = format_signal(signal_payload)
                        print(f"[{datetime.now()}] {msg.replace('<b>', '').replace('</b>', '')}")
                        print(f"[{datetime.now()}] 🤖 Квантове оцінювання для {symbol}...")

                        pin_aligned_v = bool(getattr(birth_bar, "pinbar_bull", False) if direction == "LONG" else getattr(birth_bar, "pinbar_bear", False))
                        sweep_aligned_v = bool(getattr(birth_bar, "sweep_bull", False) if direction == "LONG" else getattr(birth_bar, "sweep_bear", False))
                        # Передаємо 3-4 свічкове вікно BOS/FVG, щоб свічки RETEST отримували чесну структурну оцінку!
                        recent_idx_start = max(0, born_idx - 3)
                        win_bos_bull = bos_bull_v or any(getattr(states[k], "bos_bull", False) for k in range(recent_idx_start, born_idx))
                        win_bos_bear = bos_bear_v or any(getattr(states[k], "bos_bear", False) for k in range(recent_idx_start, born_idx))
                        win_fvg_bull = bull_fvg_v or any(getattr(states[k], "bull_fvg", False) for k in range(recent_idx_start, born_idx))
                        win_fvg_bear = bear_fvg_v or any(getattr(states[k], "bear_fvg", False) for k in range(recent_idx_start, born_idx))

                        quant_res = score_setup(
                            entry=setup.entry,
                            sl=setup.sl,
                            tp1=setup.tp1,
                            tp2=setup.tp2,
                            direction=direction,
                            adx=adx_v,
                            adx_threshold=adx_t,
                            rel_vol=vol_v,
                            vol_threshold=vol_t,
                            fvg_size_atr=fvg_v,
                            fvg_min=fvg_t,
                            atr=atr_v,
                            is_htf_bullish=is_htf_bullish,
                            is_htf_bearish=is_htf_bearish,
                            session=session_v,
                            bos_bull=win_bos_bull,
                            bos_bear=win_bos_bear,
                            choch_bull=choch_bull_v,
                            choch_bear=choch_bear_v,
                            ob_active=ob_active_v,
                            bull_fvg=win_fvg_bull,
                            bear_fvg=win_fvg_bear,
                            is_impulse_bull=is_impulse_bull_v,
                            is_impulse_bear=is_impulse_bear_v,
                            symbol=symbol,
                            key_zones=key_zones,
                            setup_type=s_type_now,
                            btc_regime=regime_name,
                            pinbar_aligned=pin_aligned_v,
                            sweep_aligned=sweep_aligned_v,
                        )
                        
                        conf = min(0.96, float(quant_res["score"]) + rs_alpha_bonus)
                        rationale = quant_res["rationale"]
                        if rs_alpha_bonus > 0:
                            rationale += " | ⚡ Лідирує над BTC (RS Alpha)"
                        factors_snapshot = quant_res["factors"]
                        auto_thresh = float(CONFIG.get("auto_execute_confidence_threshold", 0.75))
                        if time.time() < _refl_thresh_bump.get("until", 0.0):
                            auto_thresh += float(_refl_thresh_bump.get("val", 0.0))
                        if regime_name == "CHOP":
                            auto_thresh = max(auto_thresh, 0.80)
                        if is_dead_hours:
                            auto_thresh = max(auto_thresh, 0.78)
                        if direction == "SHORT":
                            auto_thresh = max(auto_thresh, 0.77)

                        # V14.3 ЗАХИСТ ВІД КОНТР-ТРЕНДУ ПРОТИ BTC (усуває серії LONG-стопів на падаючому BTC, як TRUMP/FIGHT/NEAR):
                        if _counter_trend:
                            aligned_mtf = mtf_bull if direction == "LONG" else mtf_bear
                            if regime_name == "TREND" and (aligned_mtf < 5 or conf < 0.88):
                                print(f"[{datetime.now()}] 🛡️ BTC Macro Gate: Блокуємо контр-тренд {symbol} {direction} проти сильного BTC {regime_name} ({_direction_bias})")
                                last_setup_bars[symbol] = birth_bar.timestamp
                                continue
                            auto_thresh = max(auto_thresh, 0.82)
                            print(f"[{datetime.now()}] ⚠️ Контр-тренд сетап для {symbol} — підвищено поріг до {auto_thresh:.2f}")

                        # V14.3 ЗАХИСТ ПІД ЧАС ПУБЛІКАЦІЇ МАКРОНОВИН США (CPI / FOMC / NFP ±20 хв)
                        try:
                            from news_oracle import check_macro_volatility_window
                            m_win = check_macro_volatility_window()
                            if m_win.get("in_danger_zone"):
                                ev_info = m_win.get("next_event") or {}
                                print(f"[{datetime.now()}] 🇺🇸 US Macro Shield: Пропускаємо {symbol} під час виходу новин США {ev_info.get('k', 'USD')}")
                                continue
                        except Exception:
                            pass
                        
                        # V16.2 Інституційний Розклад (Варіант А): у мертвій вечірній/нічній зоні 18:00 - 02:59 UTC (20:00 - 05:00 Київ)
                        # не ризикуємо грошима на Bybit і не витрачаємо Vision AI квоту — відправляємо сигнал тихо у VIRTUAL_OPEN для самонавчання!
                        if is_virtual_only_session:
                            if conf >= 0.58:
                                print(f"[{datetime.now()}] 🌙 Інституційна нічна пауза ({utc_hr:02d}:00 UTC, Варіант А): {symbol} {direction} (Score={conf:.2f}) -> VIRTUAL_OPEN для навчання AI")
                                try:
                                    already_virtual = any(
                                        t.get("symbol") == symbol and t.get("status") == "VIRTUAL_OPEN"
                                        for t in (get_open_trades() or [])
                                    )
                                    if not already_virtual:
                                        log_trade(
                                            symbol=symbol,
                                            direction=direction,
                                            entry=setup.entry,
                                            sl=setup.sl,
                                            tp1=setup.tp1,
                                            tp2=setup.tp2,
                                            fib=CONFIG.get("fib_level", 0.5),
                                            sl_mult=CONFIG.get("sl_atr_mult", 1.05),
                                            order_id=f"VIRTUAL_{symbol}_{int(time.time())}",
                                            quant_score=conf,
                                            factors_snapshot=factors_snapshot,
                                        )
                                except Exception as e_vn:
                                    print(f"[{datetime.now()}] ⚠️ Помилка відкриття нічної VIRTUAL позиції: {e_vn}")
                            continue

                        # Нижчі бали (conf < auto_thresh) йдуть тихо у VIRTUAL для навчання БД
                        if conf < auto_thresh:
                            if conf >= 0.55:
                                print(f"[{datetime.now()}] 🧠 Score {conf:.2f} < {auto_thresh:.2f}. Відкриваємо ВІРТУАЛЬНУ позицію для {symbol}")
                                try:
                                    already_virtual = any(
                                        t.get("symbol") == symbol and t.get("status") == "VIRTUAL_OPEN"
                                        for t in (get_open_trades() or [])
                                    )
                                    if not already_virtual:
                                        log_trade(
                                            symbol=symbol,
                                            direction=direction,
                                            entry=setup.entry,
                                            sl=setup.sl,
                                            tp1=setup.tp1,
                                            tp2=setup.tp2,
                                            fib=CONFIG.get("fib_level", 0.5),
                                            sl_mult=CONFIG.get("sl_atr_mult", 1.5),
                                            order_id=f"VIRTUAL_{symbol}_{int(time.time())}",
                                            quant_score=conf,
                                            factors_snapshot=factors_snapshot,
                                        )
                                except Exception as e_v:
                                    print(f"[{datetime.now()}] ⚠️ Помилка відкриття VIRTUAL при hard gate: {e_v}")
                            else:
                                print(f"[{datetime.now()}] 🚫 Score {conf:.2f} < {auto_thresh:.2f} — {symbol} ЗАБЛОКОВАНО (hard gate)")
                                record_event("setup_blocked_by_hard_gate", {"symbol": symbol, "score": conf, "threshold": auto_thresh})
                            continue
                        
                        # --- V15: Генерація легкого графіка-прогнозу (Pillow, 0.02s, <2MB RAM) + Мультимодальний AI ---
                        chart_png_bytes = b""
                        forecast_ua = ""
                        try:
                            from chart_renderer import render_signal_chart_png
                            chart_png_bytes = render_signal_chart_png(
                                df=df,
                                symbol=symbol,
                                direction=direction,
                                entry=setup.entry,
                                sl=setup.sl,
                                tp1=setup.tp1,
                                tp2=setup.tp2,
                                tp3=tp3_p,
                                key_zones=key_zones,
                                quant_score=conf,
                            )
                        except Exception as e_chart:
                            print(f"[{datetime.now()}] ⚠️ Помилка рендеру графіка для {symbol}: {e_chart}")

                        try:
                            import vision_agent
                            now_ts = time.time()
                            cached = _vision_cache.get(symbol)
                            
                            if len(_vision_cache) > 50:
                                oldest = sorted(_vision_cache, key=lambda k: _vision_cache[k]["timestamp"])[:25]
                                for k in oldest:
                                    del _vision_cache[k]
                            
                            if cached and (now_ts - cached["timestamp"] < 900):
                                vision_decision = cached["decision"]
                                forecast_ua = cached.get("forecast", "")
                                print(f"[{datetime.now()}] 👁️ Vision AI (CACHED) для {symbol}: {vision_decision}")
                            else:
                                print(f"[{datetime.now()}] 👁️ Перевірка {symbol} через Vision AI + Генерація прогнозу...")
                                vision_decision, forecast_ua = vision_agent.ask_vision_oracle(
                                    df=df,
                                    symbol=symbol,
                                    png_bytes=chart_png_bytes,
                                    direction=direction,
                                    entry=setup.entry,
                                    sl=setup.sl,
                                    tp1=setup.tp1,
                                    tp2=setup.tp2,
                                    key_zones=key_zones,
                                )
                                _vision_cache[symbol] = {"decision": vision_decision, "forecast": forecast_ua, "timestamp": now_ts}

                            if (direction == "LONG" and vision_decision == "BEARISH") or (direction == "SHORT" and vision_decision == "BULLISH"):
                                print(f"[{datetime.now()}] 👁️ Vision AI розбіжність для {symbol}: {vision_decision} (дорадчий режим)")
                                rationale += f" | 👁️ Vision AI розбіжність ({vision_decision})"
                                factors_snapshot["vision_score"] = -0.04
                            elif (direction == "LONG" and vision_decision == "BULLISH") or (direction == "SHORT" and vision_decision == "BEARISH"):
                                conf = min(0.96, conf * 1.04)
                                rationale += f" | 👁️ Vision AI підтверджує {vision_decision}."
                                factors_snapshot["vision_score"] = round(conf - quant_res["score"], 3)
                            else:
                                rationale += f" | 👁️ Vision AI: NEUTRAL."
                                factors_snapshot["vision_score"] = 0.0
                        except Exception as e_vision:
                            print(f"[{datetime.now()}] ⚠️ Помилка Vision AI: {e_vision}")

                        if not forecast_ua:
                            try:
                                from vision_agent import build_local_forecast_ua
                                forecast_ua = build_local_forecast_ua(direction, setup.entry, setup.sl, setup.tp1, setup.tp2, key_zones)
                            except Exception:
                                forecast_ua = ""

                        signal_payload["quant_score"] = conf
                        signal_payload["factors_snapshot"] = factors_snapshot
                        signal_payload["ai_confidence"] = conf
                        signal_payload["ai_rationale"] = rationale
                        signal_payload["chart_png"] = chart_png_bytes
                        signal_payload["forecast_ua"] = forecast_ua
                        
                        is_auto_execute = conf >= auto_thresh
                        
                        # Перевіряємо відкриті позиції на Демо рахунку Bybit ПЕРЕД відправкою повідомлень
                        positions = get_open_positions(exchange)
                        open_orders = get_open_orders(exchange)
                        
                        # Перевіряємо дублікат
                        has_duplicate = any(p.get("symbol") == symbol for p in positions)
                        if has_duplicate:
                            print(f"[{datetime.now()}] ℹ️ {symbol} вже має відкриту позицію на Bybit — пропускаємо")
                            continue

                        # V13 Анти-кореляційний захист: не більше 2 одночасних позицій в один бік (LONG або SHORT)
                        target_side_set = {"buy", "long"} if direction == "LONG" else {"sell", "short"}
                        same_dir_count = sum(
                            1 for p in positions
                            if str(p.get("side") or p.get("info", {}).get("side", "")).lower() in target_side_set
                        )
                        max_same_dir = int(CONFIG.get("max_same_direction_positions", 2))
                        if same_dir_count >= max_same_dir:
                            print(f"[{datetime.now()}] 🛡️ Анти-кореляція: вже відкрито {same_dir_count}/{max_same_dir} позицій у напрямку {direction} — пропускаємо {symbol}")
                            continue
                            
                        max_positions = int(CONFIG.get("max_concurrent_positions", 4))
                        max_orders = int(CONFIG.get("max_active_orders", 15))
                        
                        import db_logger
                        loss_count_24h = db_logger.get_symbol_loss_count(symbol, 24)
                        is_probation = (loss_count_24h >= 2)
                        
                        if len(positions) >= max_positions or len(open_orders) >= max_orders or is_probation:
                            # ВІРТУАЛЬНИЙ вхід (тихо в БД для самонавчання без спаму в Telegram)
                            reason_msg = "Портфель заповнений" if not is_probation else "Smart Retry (Probation)"
                            print(f"[{datetime.now()}] 🧠 {reason_msg}. Відкриваємо ВІРТУАЛЬНУ позицію в БД для {symbol}")
                            try:
                                already_virtual = any(
                                    t.get("symbol") == symbol and t.get("status") == "VIRTUAL_OPEN"
                                    for t in (get_open_trades() or [])
                                )
                                if already_virtual:
                                    continue
                            except Exception:
                                pass
                            log_trade(
                                symbol=symbol,
                                direction=direction,
                                entry=setup.entry,
                                sl=setup.sl,
                                tp1=setup.tp1,
                                tp2=setup.tp2,
                                fib=CONFIG.get("fib_level", 0.5),
                                sl_mult=CONFIG.get("sl_atr_mult", 1.5),
                                order_id=f"VIRTUAL_{symbol}_{int(time.time())}",
                                quant_score=conf,
                                factors_snapshot=factors_snapshot,
                            )
                            continue

                        if require_confirmation and TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID and not is_auto_execute:
                            signal_id = f"{symbol}-{int(time.time())}"
                            signal_key = (signal_payload["symbol"], signal_payload["direction"])
                            symbol_open_orders = get_open_orders(exchange, symbol)
                            if has_same_direction_open_order(symbol_open_orders, signal_payload["direction"]):
                                record_event("order_already_exists", {"symbol": symbol, "direction": signal_payload["direction"], "phase": "enqueue"})
                                continue
                            with pending_lock:
                                if signal_key in pending_keys:
                                    continue
                                pending_signals[signal_id] = {"signal": signal_payload, "created_at": time.time(), "approved": None}
                                pending_keys.add(signal_key)
                            record_event("confirm", {"symbol": symbol, "direction": signal_payload["direction"], "phase": "request"})
                            send_signal_with_buttons(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, {**signal_payload, "id": signal_id})
                            continue

                        if CONFIG.get("dry_run", True):
                            print(f"[{datetime.now()}] 🧪 dry_run=true, ордер НЕ відправлено для {symbol}")
                            send_signal(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, signal_payload)
                        else:
                            order = execute_demo_order(
                                exchange=exchange,
                                symbol=symbol,
                                direction=direction,
                                entry=setup.entry,
                                sl=setup.sl,
                                tp1=setup.tp1,
                                tp2=setup.tp2,
                                risk_pct=calculate_kelly_risk(float(CONFIG["risk_pct"]), conf),
                                leverage=CONFIG.get("leverage", 3.0),
                                max_position_notional_pct=CONFIG.get("max_position_notional_pct", 25.0),
                                max_trade_risk_usd=CONFIG.get("max_trade_risk_usd", 96.0),
                                tp3=setup.tp2,
                            )
                            if order:
                                log_trade(
                                    symbol=symbol,
                                    direction=direction,
                                    entry=setup.entry,
                                    sl=setup.sl,
                                    tp1=setup.tp1,
                                    tp2=setup.tp2,
                                    fib=CONFIG.get("fib_level", 0.5),
                                    sl_mult=CONFIG.get("sl_atr_mult", 0.95),
                                    order_id=order.get("id"),
                                    quant_score=conf,
                                    factors_snapshot=factors_snapshot,
                                )
                            if order and TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
                                send_position_opened(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, {
                                    "symbol": symbol,
                                    "side": "Buy" if direction == "LONG" else "Sell",
                                    "entry_price": setup.entry,
                                    "qty": order.get("amount") or order.get("qty") or order.get("_bot_amount") or "N/A",
                                    "sl": setup.sl,
                                    "be_trigger": be_trig_p,
                                    "be_trigger_rr": be_trig_rr,
                                    "tp": setup.tp2,
                                    "tp1": setup.tp1,
                                    "tp2": setup.tp2,
                                    "tp3": tp3_p,
                                    "tp1_rr": tp1_rr,
                                    "tp2_rr": tp2_rr,
                                    "risk_usd": 100,
                                    "key_zones": key_zones,
                                    "derivatives": deriv_snap,
                                    "quant_score": conf,
                                    "ai_rationale": rationale,
                                    "forecast_ua": forecast_ua,
                                    "chart_png": chart_png_bytes,
                                    "order_id": order.get("id"),
                                    "tp_regime": tp_regime if 'tp_regime' in locals() else "🎯 СТАНДАРТ",
                                    "tp_reasoning": tp_reason if 'tp_reason' in locals() else "",
                                    "active_count": len(positions) + 1,
                                    "max_positions": max_positions,
                                })
                                record_event("order_opened", {"symbol": symbol, "direction": direction, "source": "auto"})
                            elif order is None:
                                record_event("order_rejected", {"symbol": symbol, "direction": direction, "source": "auto"})
                            time.sleep(0.25)

            except BadSymbol as e:
                cycle_invalid_symbols += 1
                print(f"[{datetime.now()}] ⚠️ Пропускаємо невалідний символ {symbol}: {e}")
                continue
            except RateLimitExceeded as e:
                cycle_rate_limits += 1
                print(f"[{datetime.now()}] ⚠️ Rate limit на {symbol}. Чекаємо 8с: {e}")
                time.sleep(8)
                continue
            except Exception as e:
                import traceback
                if "Symbol Is Invalid" in str(e):
                    cycle_invalid_symbols += 1
                    print(f"[{datetime.now()}] ⚠️ Пропускаємо невалідний символ {symbol}: {e}")
                    continue
                if "Too many visits" in str(e):
                    cycle_rate_limits += 1
                    print(f"[{datetime.now()}] ⚠️ Rate limit на {symbol}. Чекаємо 8с: {e}")
                    time.sleep(8)
                    continue
                print(f"[{datetime.now()}] ⚠️ Помилка на {symbol}: {e}")
                print(traceback.format_exc())
                time.sleep(1)
                continue


        if cycle_setups == 0:
            dry_cycles_without_setups += 1
        else:
            dry_cycles_without_setups = 0

        ladder_result = filter_manager.report_cycle(setups_found=cycle_setups, btc_regime=regime_name if 'regime_name' in locals() else "UNKNOWN")
        if ladder_result["changed"]:
            old = AdaptiveFilterManager.LADDER[ladder_result["old_level"]]["label"]
            new = AdaptiveFilterManager.LADDER[ladder_result["new_level"]]["label"]
            if ladder_result["new_level"] > ladder_result["old_level"]:
                print(f"[{datetime.now()}] 📉 ФІЛЬТРИ АДАПТОВАНО: {old} → {new} (пошук якісних сетапів)")
            else:
                print(f"[{datetime.now()}] 📈 ФІЛЬТРИ ПІДВИЩЕНО: {old} → {new} (висока активність ринку)")

        try:
            live_pos_raw = get_open_positions(exchange) or []
            pool_end = get_trading_pool_state(
                config=CONFIG,
                open_positions=live_pos_raw,
                actual_bybit_free=raw_free_now if 'raw_free_now' in locals() and raw_free_now > 0 else None,
                actual_bybit_total=raw_demo_now if 'raw_demo_now' in locals() else None,
            )
            GLOBAL_LIVE_STATE["balance"] = pool_end["pool_equity"]
            GLOBAL_LIVE_STATE["allocated_capital"] = pool_end["allocated_capital"]
            GLOBAL_LIVE_STATE["pool_net_pnl"] = pool_end["pool_net_pnl"]
            GLOBAL_LIVE_STATE["pool_roi_pct"] = pool_end["pool_roi_pct"]
            GLOBAL_LIVE_STATE["pool_realized_pnl"] = pool_end["pool_realized_pnl"]
            GLOBAL_LIVE_STATE["pool_unrealized_pnl"] = pool_end["pool_unrealized_pnl"]
            GLOBAL_LIVE_STATE["bybit_demo_balance"] = pool_end["bybit_demo_balance"]
            GLOBAL_LIVE_STATE["free_margin"] = pool_end["pool_free_usdt"]
            GLOBAL_LIVE_STATE["regime"] = regime_name if 'regime_name' in locals() else "TREND"
            GLOBAL_LIVE_STATE["bias"] = _direction_bias if '_direction_bias' in locals() else "NEUTRAL"
            GLOBAL_LIVE_STATE["filter_status"] = filter_manager.get_status()
            GLOBAL_LIVE_STATE["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            GLOBAL_LIVE_STATE["open_positions"] = [
                {
                    "symbol": p.get("symbol"),
                    "side": str(p.get("side") or p.get("info", {}).get("side", "")).upper(),
                    "contracts": float(p.get("contracts") or p.get("info", {}).get("size") or 0.0),
                    "entryPrice": float(p.get("entryPrice") or p.get("info", {}).get("entryPrice") or 0.0),
                    "markPrice": float(p.get("markPrice") or p.get("info", {}).get("markPrice") or 0.0),
                    "unrealizedPnl": round(float(p.get("unrealizedPnl") or p.get("info", {}).get("unrealisedPnl") or 0.0), 2),
                }
                for p in live_pos_raw
            ]
        except Exception:
            pass

        print(
            f"[{datetime.now()}] 📊 Цикл завершено | scanned={cycle_scanned} setups={cycle_setups} "
            f"invalid={cycle_invalid_symbols} ratelimit={cycle_rate_limits} dry_cycles={dry_cycles_without_setups} "
            f"{filter_manager.get_status()}"
        )
        print(
            f"[{datetime.now()}] Статистика фільтрів: "
            f"ADX fail={adx_fail}/{len(cycle_symbols)} | "
            f"VOL fail={vol_fail}/{len(cycle_symbols)} | "
            f"FVG fail={fvg_fail}/{len(cycle_symbols)} | "
            f"Пройшли всі={passed_all}/{len(cycle_symbols)}"
        )
        record_cycle({
            "scanned": cycle_scanned,
            "setups": cycle_setups,
            "invalid": cycle_invalid_symbols,
            "ratelimit": cycle_rate_limits,
            "dry_cycles": dry_cycles_without_setups,
            "adx_fail": adx_fail,
            "vol_fail": vol_fail,
            "fvg_fail": fvg_fail,
            "passed_all": passed_all,
            "filter_level": filter_manager.get_status(),
        })
        if time.time() - last_health_ping > 7200:
            if diag_pair:
                adx_line = f"ADX: {diag_block['adx']:.2f} {'❌ менше' if diag_block['adx'] < diag_block['adx_t'] else '✅ ок'} поріг {diag_block['adx_t']:.2f}"
                vol_line = f"VOL: {diag_block['vol']:.2f} {'❌ менше' if diag_block['vol'] < diag_block['vol_t'] else '✅ ок'} поріг {diag_block['vol_t']:.2f}"
                fvg_line = f"FVG: {diag_block['fvg']:.2f} {'❌ менше' if diag_block['fvg'] < diag_block['fvg_t'] else '✅ ок'} поріг {diag_block['fvg_t']:.2f}"
            else:
                adx_line = vol_line = fvg_line = "n/a"
                
            send_telegram_message(
                f"🩺 <b>Heartbeat SKALPEL V17.0</b>\n"
                f"🏦 Пул Бота ($30k): <b>${GLOBAL_LIVE_STATE.get('balance', 30000.0):,.2f}</b> (<b>{GLOBAL_LIVE_STATE.get('pool_net_pnl', 0.0):+,.2f}$ | {GLOBAL_LIVE_STATE.get('pool_roi_pct', 0.0):+.2f}%</b>)\n"
                f"Скановано пар: <b>{cycle_scanned}</b> · Сетапів: <b>{cycle_setups}</b>\n"
                f"RateLimit помилок: <b>{cycle_rate_limits}</b>\n"
                f"Invalid symbols: <b>{cycle_invalid_symbols}</b>\n"
                f"Dry циклів поспіль: <b>{dry_cycles_without_setups}</b>\n"
                f"Пар з достатньо даних: <b>{pairs_with_enough_data}</b> / <b>{len(cycle_symbols)}</b>\n"
                f"Пар з валідним ADX: <b>{pairs_with_valid_adx}</b> / <b>{len(cycle_symbols)}</b>\n"
                f"Пар відфільтровано (ADX < поріг): <b>{pairs_filtered_by_adx}</b>\n"
                f"Фільтри зараз → ADX: <b>{CONFIG.get('adx_thresh')}</b>, VOL: <b>{CONFIG.get('vol_multiplier_min', CONFIG.get('vol_mult'))}</b>, FVG: <b>{CONFIG.get('fvg_min_size')}</b>\n"
                f"Остання пара з найближчим сетапом: <b>{diag_pair or 'n/a'}</b>\n"
                f"├── {adx_line}\n├── {vol_line}\n└── {fvg_line}"
            )
            print(f"[{datetime.now()}] {build_24h_report().replace('<b>', '').replace('</b>', '')}")
            last_health_ping = time.time()

        if cycle_setups == 0 and dry_cycles_without_setups >= 4 and (time.time() - last_ai_signal_ping > 1800):
            ai_signal = generate_ai_signal(exchange, cycle_symbols, TIMEFRAME)
            if ai_signal and ai_signal.get("direction") != "NONE":
                send_telegram_message(
                    f"🤖 <b>AI Advisory Signal</b>\n"
                    f"Символ: <b>{ai_signal.get('symbol','N/A')}</b>\n"
                    f"Напрямок: <b>{ai_signal.get('direction')}</b>\n"
                    f"Впевненість: <b>{ai_signal.get('confidence')}</b>\n"
                    f"Entry hint: <b>{ai_signal.get('entry_hint','-')}</b> | Stop hint: <b>{ai_signal.get('stop_hint','-')}</b>\n"
                    f"Причина: {ai_signal.get('rationale','-')}"
                )
                print(f"[{datetime.now()}] 🤖 AI advisory signal sent: {ai_signal}")
            last_ai_signal_ping = time.time()

        cycle_index += 1
        
        # V12.2: Фонова генетична еволюція на 300-му циклі вимкнена (онлайн-навчання веде QuantEngine без фонових потоків і OOM)

        # V13: Офлайн-оптимізатор cooperative_agents вимкнено у живому воркері (захист 512MB RAM)

        # V11 Phase 8: Adaptive Feature System - Evaluate features
        try:
            import feature_manager
            feature_manager.manager.evaluate_features()
        except Exception as ef:
            print(f"[{datetime.now()}] ⚠️ Помилка оцінки фіч: {ef}")

        # V15: Очищення пам'яті БЕЗ примусового імпорту важкого matplotlib (-45MB RAM!)
        if 'parallel_data' in locals():
            del parallel_data
        if 'data_15m' in locals():
            del data_15m
        if 'data_4h' in locals():
            del data_4h
        try:
            if hasattr(exchange, "ohlcvs") and isinstance(exchange.ohlcvs, dict):
                exchange.ohlcvs.clear()
            if hasattr(exchange, "trades") and isinstance(exchange.trades, dict):
                exchange.trades.clear()
            if hasattr(exchange, "tickers") and isinstance(exchange.tickers, dict):
                exchange.tickers.clear()
            exchange.last_json_response = None
            exchange.last_http_response = None
        except Exception:
            pass
        import gc
        gc.collect()
        try:
            import ctypes
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass

        # V15 Швидка реакція на ринок: пауза 25 сек замість 60 сек між колами радару
        scan_sleep = max(15, int(CONFIG.get("scan_interval_sec", 25)))
        time.sleep(scan_sleep)

if __name__ == "__main__":
    run_bot()
