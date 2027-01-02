import os
import public31
from market_transport import Alert, Reference, eligible, next_scan_delay, boundary_delay, PACER
from strategy_diagnostics import Preview, CandleClock, Funnel, policy, quality, required_volume, M15, H4
import time
import threading
import json
import ccxt
import numpy as np
import requests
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
import execution
import demo_monitor
from functools import wraps

_order_lock = threading.RLock()
_supervisor = None


def serialized_entry(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        with _order_lock:
            if _supervisor and (not _supervisor.ready or time.monotonic() - _supervisor.last_sync > 45):
                return None
            try:
                return fn(*args, **kwargs)
            finally:
                if _supervisor:
                    _supervisor.wake.set()
    return wrapped


import db_logger as db
import strategy_lab
import minute_lab
import shadow193
import forex_lab
import fx_demo
import math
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
        except Exception as exc:
            raise RuntimeError("Cannot read trading pool") from exc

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
        raise RuntimeError("Cannot persist trading pool") from e_pf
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
            partial = conn.execute("""SELECT COALESCE(SUM(partial_pnl),0) FROM trades
                WHERE status IN ('OPEN','PENDING_RECONCILIATION') AND timestamp>=?""", (epoch_ts,)).fetchone()
            realized_pnl += float(partial[0])
    except Exception as exc:
        raise RuntimeError("Pool ledger unavailable") from exc

    unrealized_pnl = 0.0
    locked_margin = 0.0
    for pos in (open_positions or []):
        try:
            contracts = float(pos.get("contracts") or pos.get("info", {}).get("size") or 0.0)
            ep = float(pos.get("entryPrice") or pos.get("info", {}).get("entryPrice") or 0.0)
            upnl = float(pos.get("unrealizedPnl") or pos.get("info", {}).get("unrealisedPnl") or 0.0)
            unrealized_pnl += upnl
            if contracts > 0 and ep > 0:
                locked_margin += float(pos.get("initialMargin") or (contracts * ep) / float(pos.get("leverage") or lev))
            else:
                raise ValueError("Missing position size or entry")
        except Exception as exc:
            raise RuntimeError("Invalid position data") from exc

    pool_equity = alloc + realized_pnl + unrealized_pnl
    pool_free = max(0.0, pool_equity - locked_margin)
    if actual_bybit_free is not None:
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
    payload["version"] = demo_monitor.VERSION
    return payload


load_dotenv()

API_KEY = os.getenv("BYBIT_API_KEY")
API_SECRET = os.getenv("BYBIT_API_SECRET")

# V11.2: Persistent Disk для конфігу
_data_dir = "/data" if os.path.isdir("/data") else os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(_data_dir, 'active_config.json')

# V11.3 fix: Завжди оновлюємо /data/active_config.json з git-версії при старті
_script_config = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'active_config.json')
if __name__ == "__main__" and not os.path.exists(CONFIG_PATH) and os.path.exists(_script_config):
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
    
    tp1_rr, tp2_rr = float(default_tp1_rr), float(default_tp2_rr)
    if not 2.30 < tp1_rr < tp2_rr:
        raise ValueError("Invalid take profit ladder")
    regime_label = f"TP1 {tp1_rr:g}R / TP2 {tp2_rr:g}R"
    reasoning = f"30% at 1.65R, 40% at {tp1_rr:g}R, 30% at {tp2_rr:g}R"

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
                cfg = json.load(f)
            if "fx_demo" not in cfg and CONFIG_PATH != _script_config:
                with open(_script_config, encoding="utf-8") as defaults:
                    cfg["fx_demo"] = json.load(defaults).get("fx_demo") is True
            return cfg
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
                if forex_lab.is_fx(symbol, m_info):
                    continue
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
        keep_set = set(symbols) | {k for k,m in exchange.markets.items() if forex_lab.is_fx(k,m.get("info") or {})}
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
    if config.get("use_demo") is not True or base_url.rstrip("/") != "https://api-demo.bybit.com":
        raise RuntimeError("This release requires Bybit Demo")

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
    exchange.enableDemoTrading(True)
    try:
        import pressure38
        pressure38.attach(exchange)
    except Exception as exc:
        print("API38_SKIP",type(exc).__name__)
    private = exchange.urls["api"]["private"].replace("{hostname}", exchange.hostname)
    if private.rstrip("/") != "https://api-demo.bybit.com":
        raise RuntimeError("Demo endpoint not confirmed")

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


@serialized_entry
def execute_demo_order(exchange, symbol, direction, entry, sl, tp1, tp2, risk_pct,
                       leverage=3.0, max_position_notional_pct=30.0, max_trade_risk_usd=96.0,
                       tp3=None, *, config, factors, score):
    if forex_lab.is_fx(symbol, {}):
        return None
    if (config.get("dry_run") is not False or config.get("use_demo") is not True
            or not 3 <= datetime.now(timezone.utc).hour < 18):
        return None
    try:
        from news_oracle import check_macro_volatility_window
        if check_macro_volatility_window()["in_danger_zone"]:
            print("CRYPTO_MACRO_HALT",symbol)
            return None
        levels_ok, levels_reason = validate_trade_levels(direction, entry, sl, tp1, tp2)
        if not levels_ok:
            print(f"[{datetime.now()}] ⛔ Пропускаємо {symbol}: {levels_reason}")
            send_telegram_message(f"⛔ <b>{symbol}</b>: некоректні SL/TP — ордер не створено.<br><code>{levels_reason}</code>")
            return None

        # 0. Перевірка Order Book Imbalance (HFT Level 2 Filter)
        try:
            ob = safe_api_call(exchange.fetch_order_book, symbol, limit=50)
            if not ob or not ob.get('asks') or not ob.get('bids'):
                return None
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
        except Exception:
            return None
        entry = float(current_price)
        sl = float(exchange.price_to_precision(symbol, sl))
        if not validate_trade_levels(direction, entry, sl, tp1, tp2)[0]:
            return None
        balance_info = safe_api_call(exchange.fetch_balance) or {}
        actual_free_usdt = float((balance_info.get('USDT') or {}).get('free', 0.0) or 0.0)
        actual_total_usdt = extract_usdt_equity(balance_info, fallback=30000.0)
        if not math.isfinite(actual_free_usdt) or actual_free_usdt <= 0:
            return None
        positions = get_open_positions(exchange)
        orders = safe_api_call(exchange.fetch_open_orders)
        if not isinstance(orders, list) or any(o.get("symbol") == symbol for o in orders):
            return None
        same = sum(str(p.get("side")).upper() == direction for p in positions)
        if same >= int(config.get("max_same_direction_positions", 2)):
            return None
        if not can_open_position(symbol, direction, positions, orders, config):
            return None
        if any(p["symbol"] == symbol for p in positions):
            return None
        if any(t["symbol"] == symbol and t["status"] != "VIRTUAL_OPEN" for t in get_open_trades()):
            return None
        pool_state = get_trading_pool_state(config, positions, actual_free_usdt, actual_total_usdt)
        pool_equity = pool_state["pool_equity"]
        free_usdt = pool_state["pool_free_usdt"]
        if free_usdt <= 0 or not execution.allowed(config, pool_equity):
            return None

        # 2. V17.0 Пропорційний Ризик 1R від пулу $30,000 (0.30% бази = $90, Kelly масштабує від ~$70 до макс $98 разом із комісією 0.11%):
        price_diff = abs(entry - sl)
        if price_diff <= 0:
            return None

        fee_per_unit = float(entry) * 0.0011
        effective_loss_per_unit = price_diff + fee_per_unit

        if not 0 < float(risk_pct) <= .45 or not float(max_trade_risk_usd) > 0:
            return None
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
            return None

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
            return None
        if not 0 < float(qty_str) <= qty * (1 + 1e-10):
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
        except Exception as exc:
            if "110043" not in str(exc):
                return None
            
        print(f"[{datetime.now()}] 📤 Відправляємо ордер на DEMO: {symbol} {direction}")
        print(f"[{datetime.now()}] 🛒 ДЕМО-ОРДЕР: {side.upper()} {qty_str} {symbol} по {price_str} (SL: {sl:.4f}, TP: {tp2:.4f})")
        
        now_ts = time.time()
        # FIXED: анти-дубль ордера по одному символу.
        if (now_ts - last_order_times.get(symbol, 0.0)) < MIN_ORDER_INTERVAL_SEC:
            return None
        # Path A Reboot: Market Order для гарантованого виконання на DEMO
        if isinstance(factors, dict):
            factors = dict(factors, _entry_quote=entry)
        try:
            import lab28
            lab28.book(ob,direction,float(qty_str))
        except Exception as exc:
            print("BOOK28_SKIP",type(exc).__name__)
        order = execution.submit(exchange, symbol, side, float(qty_str), {
            "kind": "entry", "direction": direction, "sl": float(sl), "tp1": float(tp1),
            "tp2": float(tp2), "fib": config.get("fib_level", .5),
            "sl_mult": config.get("sl_atr_mult", 1.08), "quant_score": score,
            "factors_snapshot": factors,
        }, params)
        if not order:
            return None
        if isinstance(order, dict):
            order["_risk"] = float(order["filled"]) * (abs(float(order["average"]) - sl) + float(order["average"]) * .0011)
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
    positions = safe_api_call(exchange.fetch_positions)
    if not isinstance(positions, list):
        raise RuntimeError("Position snapshot unavailable")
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
            'limit': 100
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
                
                order = execution.submit(exchange, symbol, close_side, contracts, {"kind": "exit"})
                
                if order:
                    # V17.0 CRITICAL FIX: Не записуємо приблизний unrealized_pnl напряму в БД в обхід learn_from_trade!
                    # Залишаємо статус OPEN у БД на 1 цикл, щоб sync_open_trades забрав точний Bybit closedPnl (з комісією), навчив AI і оновив пул $30k!
                    closed_symbols.append(symbol)
        except Exception as e_pos:
            print(f"[{datetime.now()}] ⚠️ Помилка обробки активної позиції {pos.get('symbol')}: {e_pos}")
            
    return closed_symbols


def _finish(t, pnl, price, ids, config, positions):
    virtual = t["status"] == "VIRTUAL_OPEN"
    status = ("VIRTUAL_" if virtual else "") + ("WIN" if pnl > 0 else "LOSS" if pnl < 0 else "FLAT")
    with db.get_db_conn() as conn:
        changed = conn.execute("""UPDATE trades SET status=?,pnl=?,confirmed=?,close_ids=?,partial_pnl=0
            WHERE id=? AND status=?""", (status, pnl, int(not virtual), json.dumps(ids), t["id"], t["status"]))
        if not changed.rowcount:
            return
    if config.get("learning_enabled") is True and not virtual and t["factors_snapshot"] and t["initial_risk"]:
        try:
            learn_from_trade(json.loads(t["factors_snapshot"]), status, pnl,
                             is_virtual=virtual, initial_risk=t["initial_risk"])
        except Exception as exc:
            print("Learning skipped", exc)
    if virtual:
        return
    symbol, direction = t["symbol"], t["direction"]
    execution.log_event("closed", symbol, direction, t["opened_ms"], pnl_usdt=pnl)
    record_trade(symbol, direction, t["entry_price"], price, pnl)
    if pnl < 0:
        _daily_loss_counter["count"] += 1
        losses = get_symbol_loss_count(symbol, hours=24)
        if losses >= 2:
            blacklist_symbol(symbol, f"{losses} losses in 24h", hours=12 if losses == 2 else None)
    pool = get_trading_pool_state(config, positions)
    send_position_closed(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, {
        "symbol": symbol, "side": "Buy" if direction == "LONG" else "Sell",
        "entry_price": t["entry_price"], "exit_price": price, "pnl": pnl,
        "balance": pool["pool_equity"], "allocated_capital": pool["allocated_capital"],
        "reason": "Bybit closed PnL confirmed",
    })


def _sync_virtual(t, config):
    from async_scanner import fetch_klines_rest
    now = int(time.time() * 1000)
    if not t["opened_ms"] or not t["initial_qty"] or now - t["opened_ms"] > 499 * 60000:
        update_trade_status(t["symbol"], "CANCELLED", 0., t["order_id"])
        return
    stage, pnl = execution.replay(t, fetch_klines_rest(t["symbol"], "1m", 500) or [], now)
    if pnl is not None:
        _finish(t, pnl, None, [], config, [])
    elif now - t["opened_ms"] >= 481 * 60000:
        update_trade_status(t["symbol"], "CANCELLED", 0., t["order_id"])
    elif stage != t["breakeven_activated"]:
        update_breakeven_status(t["symbol"], t["order_id"], stage)


def _sync_real(exchange, t, positions, config):
    symbol = t["symbol"]
    def find(items):
        sides = ("long", "buy") if t["direction"] == "LONG" else ("short", "sell")
        return next((p for p in items if p["symbol"] == symbol and
                     str(p.get("side") or p["info"]["side"]).lower() in sides), None)

    pos = find(positions)
    if not t["initial_qty"]:
        # Recover an existing V17 order only from its exchange fill.
        o = exchange.fetch_order(t["order_id"], symbol, params={"acknowledged": True})
        if o.get("filled") == 0 and o.get("status") in ("canceled", "rejected") and not pos:
            update_trade_status(symbol, "CANCELLED", 0., t["order_id"])
            return True
        if o.get("status") not in ("closed","canceled") or not o.get("filled") or not o.get("average") or not o.get("timestamp"):
            return False
        qty, avg = float(o["filled"]), float(o["average"])
        risk = qty * (abs(avg - t["stop_loss"]) + avg * .0011)
        with db.get_db_conn() as conn:
            conn.execute("UPDATE trades SET initial_qty=?,entry_price=?,initial_risk=?,opened_ms=? WHERE id=?",
                         (qty, avg, risk, o["timestamp"], t["id"]))
        t.update(initial_qty=qty, entry_price=avg, initial_risk=risk, opened_ms=o["timestamp"])
    prices = _supervisor.drain(t) if _supervisor else []
    if pos:
        prices.append(float(pos.get("markPrice") or pos.get("info", {}).get("markPrice") or 0))
    demo_monitor.observe(t, prices)
    if pos:
        if execution.size(pos) > t["initial_qty"] or execution.pending(symbol):
            return False
        if t["status"] != "OPEN":
            with db.get_db_conn() as conn:
                conn.execute("UPDATE trades SET status='OPEN' WHERE id=?", (t["id"],))
        stage = execution.advance(exchange, t, pos, lambda: find(get_open_positions(exchange)),
                                  set_bybit_position_sl, config.get("be_trigger_rr", 1.65))
        if execution.pending(symbol):
            return False
        if stage:
            send_tp1_notification(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, {
                "symbol": symbol, "direction": t["direction"], "entry_price": t["entry_price"],
                "current_price": pos.get("markPrice"), "tp1": t["take_profit_1"], "tp2": t["take_profit_2"],
                "be_price": t["entry_price"] + (1 if t["direction"] == "LONG" else -1)
                * abs(t["entry_price"] - t["stop_loss"]) * {1: .15, 15: 1.25, 2: 1.85}[stage],
                "stage": {1: "BE_LOCK", 15: "MID_TRAIL_2R", 2: "TP1_3R_HIT"}[stage]})
            return False  # refresh partial PnL before permitting new entries
        closed = t["initial_qty"] - execution.size(pos)
        if closed <= 0:
            return True
        result = execution.match_closed(t, fetch_closed_pnl_bybit(exchange, symbol) or [], closed)
        if not result:
            return False
        with db.get_db_conn() as conn:
            conn.execute("UPDATE trades SET partial_pnl=? WHERE id=?", (result[0], t["id"]))
        return True
    with db.get_db_conn() as conn:
        conn.execute("UPDATE trades SET status='PENDING_RECONCILIATION' WHERE id=?", (t["id"],))
    t["status"] = "PENDING_RECONCILIATION"
    records = fetch_closed_pnl_bybit(exchange, symbol) or []
    result = execution.match_closed(t, records, t["initial_qty"])
    if not result:
        return False
    _finish(t, *result, config, positions)
    strategy_lab.queue_demo(_data_dir, t, records, result[2])
    return True


def sync_open_trades(exchange, config, *, include_virtual=True):
    ok = True
    with db.get_db_conn() as conn:
        symbols = conn.execute("SELECT symbol FROM intents").fetchall()
    for (symbol,) in symbols:
        try:
            execution.resolve(exchange, symbol)
        except Exception as exc:
            print("Unresolved order", symbol, exc)
            ok = False
    positions = get_open_positions(exchange)
    trades = get_open_trades()
    real = [t for t in trades if t["status"] != "VIRTUAL_OPEN"]
    if _supervisor:
        _supervisor.track(real)
    owned = {(t["symbol"], t["direction"].lower()) for t in real}
    managed = [p for p in positions if (p["symbol"], str(p.get("side")).lower()) in owned
               and not execution.pending(p["symbol"])]
    if _supervisor:
        demo_monitor.report("positions", {"exchange":len(positions), "managed":len(managed),
                            "unmatched":[p.get("symbol") for p in positions if p not in managed]})
    if _supervisor and not include_virtual:
        try:
            import manual37
            manual37.watch(_data_dir,exchange,config,positions,
                           {t["symbol"] for t in real},{s for s, in symbols})
        except Exception as exc:
            print("MANUAL37_SKIP",type(exc).__name__,flush=True)
    if len(positions) != len(managed):
        ok = False
    if manage_active_positions(exchange, managed, config):
        positions = get_open_positions(exchange)
    for t in real:
        try:
            if not _sync_real(exchange, t, positions, config):
                ok = False
        except Exception as exc:
            ok = False
            print("Reconciliation required", t["symbol"], exc)
            if "stop not confirmed" in str(exc):
                send_telegram_message(f"ALERT {t['symbol']} SL not confirmed. Check Bybit Demo.")
    if include_virtual:
        sync_virtual_trades(config)
    return ok and not any(execution.pending(symbol) for (symbol,) in symbols)


def sync_virtual_trades(config):
    for t in get_open_trades():
        if t["status"] == "VIRTUAL_OPEN":
            try:
                _sync_virtual(t, config)
            except Exception as exc:
                print("Virtual history unavailable", t["symbol"], exc)


def run_bot():
    global _supervisor
    if os.getenv("RENDER") and not os.path.isdir("/data"):
        raise RuntimeError("Missing /data. Refusing to start with an empty ledger")
    if os.name == "posix":
        import fcntl
        instance = open(db.DB_PATH + ".lock", "a")
        fcntl.flock(instance, fcntl.LOCK_EX | fcntl.LOCK_NB)
    db.prepare_demo()
    init_db()
    import feature_manager
    
    startup_config = load_dynamic_config()
    max_daily_loss_pct = float(startup_config.get("max_daily_loss_pct", 4.0))
    max_session_drawdown_pct = float(startup_config.get("max_session_drawdown_pct", MAX_SESSION_DRAWDOWN_PCT))
    require_confirmation = bool(startup_config.get("require_confirmation", False))
    confirmation_timeout_sec = int(startup_config.get("confirmation_timeout_sec", 120))
    pending_signals = {}
    pending_keys = set()
    pending_lock = threading.Lock()
    exchange = init_bybit(startup_config)
    protection = init_bybit(startup_config)
    _supervisor = demo_monitor.Monitor()

    def reconcile():
        with _order_lock:
            cfg = load_dynamic_config()
            _supervisor.ready = False
            ok = sync_open_trades(protection, cfg, include_virtual=False)
            pool = get_trading_pool_state(cfg, get_open_positions(protection))
            permitted = execution.allowed(cfg, pool["pool_equity"])
            demo_monitor.report("risk", {"equity":pool["pool_equity"], "permitted":permitted,
                                        "demo":True, "dry_run":cfg.get("dry_run", True)})
            _supervisor.ready = ok
            return ok

    try:
        import manual37
        manual37.start(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID)
    except Exception as exc:
        print("MANUAL37_NOTIFY_SKIP",type(exc).__name__)
    _supervisor.start(protection, reconcile)
    try:
        start_bal_info = safe_api_call(exchange.fetch_balance) or {}
    except Exception as e_bal:
        print(f"[{datetime.now()}] ⚠️ Не вдалося отримати стартовий баланс при запуску: {e_bal}")
        start_bal_info = {}
    raw_demo_equity = extract_usdt_equity(start_bal_info, fallback=30000.0)
    try:
        init_pool = get_trading_pool_state(config=startup_config, actual_bybit_total=raw_demo_equity)
    except Exception as exc:
        print("Pool unavailable, entries suspended", exc)
        init_pool = {"pool_equity": 0., "pool_roi_pct": 0.}
    session_start_equity = float(init_pool["pool_equity"])
    print(f"[{datetime.now()}] 🏦 Стартовий Виділений Пул Бота: {session_start_equity:,.2f} USDT (із Bybit Demo {raw_demo_equity:,.2f} USDT)")
    
    # Завантажуємо повний список доступних символів один раз
    all_symbols = get_all_usdt_symbols(exchange)
    lab = strategy_lab.Lab(_data_dir, db.DB_PATH)
    @serialized_entry
    def submit_fx(info, rows, signal):
        cfg = load_dynamic_config()
        if not fx_demo.enabled(protection, cfg):
            return "DISABLED"
        positions = get_open_positions(protection)
        orders = protection.fetch_open_orders()
        state = fx_demo.check_account(protection, cfg, positions, orders, get_open_trades())
        if state != "CLEAR":
            return state
        symbol = info["symbol"][:-4]+"/USDT:USDT"
        direction = signal["side"]
        if not can_open_position(symbol, direction, positions, orders, cfg):
            return "PORTFOLIO"
        if sum(str(p["side"]).upper()==direction for p in positions) >= int(cfg.get("max_same_direction_positions",2)):
            return "DIRECTION"
        balance = protection.fetch_balance()
        free = float(balance["USDT"]["free"])
        total = extract_usdt_equity(balance, fallback=0.)
        if not (math.isfinite(free) and free>0 and math.isfinite(total) and total>0):
            return "BALANCE"
        pool = get_trading_pool_state(cfg, positions, free, total)
        equity = pool["pool_equity"]
        if not execution.allowed(cfg, equity):
            return "RISK_HALT"
        budget = min(10., float(cfg["max_trade_risk_usd"]), equity*float(cfg["risk_pct"])/100)
        cap = min(3000., min(free,pool["pool_free_usdt"])*float(cfg["max_position_notional_pct"])/100)
        if time.monotonic()-_supervisor.last_sync > 30:
            return "STALE_SYNC"
        try:
            return fx_demo.enter(protection,cfg,info,rows,signal,budget,cap)
        except PermissionError:
            return "AGREEMENT_REQUIRED"

    print("FX_MODE", "DEMO_GUARDED" if fx_demo.enabled(protection,startup_config) else "PAPER",
          "max_positions=1 risk_cap=10")
    try:
        import demo32
        demo32.start(_data_dir, lab.ledger, protection, startup_config)
    except Exception as exc:
        print("DEMO32_DISABLED", type(exc).__name__)
    try:
        import forecast32
        forecast32.start(_data_dir)
    except Exception as exc:
        print("FORECAST32_DISABLED", type(exc).__name__)
    try:
        import edge34
        edge34.start(_data_dir)
    except Exception as exc:
        print("EDGE34_DISABLED", type(exc).__name__)
    try:
        import lab38
        lab38.start(_data_dir)
    except Exception as exc:
        print("CONTEXT38_DISABLED",type(exc).__name__)
    try:
        import study39
        study39.start(_data_dir)
    except Exception as exc:
        print("STUDY39_DISABLED",type(exc).__name__)
    try:
        import depth39
        depth39.start(_data_dir)
    except Exception as exc:
        print("DEPTH39_DISABLED",type(exc).__name__)
    try:
        import lab36
        lab36.start(_data_dir)
    except Exception as exc:
        print("SWEEP36_DISABLED",type(exc).__name__)
    try:
        import capture35
        capture35.start(_data_dir)
    except Exception as exc:
        capture35 = None
        print("CAPTURE35_DISABLED", type(exc).__name__)
    minute_lab.start_worker(lab, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, lambda: forex_lab.run(_data_dir,submit_fx))
    try:
        import research194
        research194.start(_data_dir, lab.ledger, startup_config)
    except Exception as exc:
        research194 = None
        print("RESEARCH194_DISABLED", type(exc).__name__)
    try:
        import lab24
        lab24.start(_data_dir)
    except Exception as exc:
        print('RESEARCH24_DISABLED',type(exc).__name__)
    try:
        import lab28
        lab28.start(_data_dir,startup_config,lab.ledger)
    except Exception as exc:
        print('REPLAY28_DISABLED',type(exc).__name__)
    cycle_index = 0
    filter_manager = AdaptiveFilterManager()
    clock = CandleClock()
    preview = Preview()
    api_alert = Alert()
    recovery = public31.Recovery()
    reference = Reference()
    day_marker = None

    leverage = startup_config.get('leverage', 3.0)
    risk_pct = startup_config.get('risk_pct', 0.30)
    send_telegram_message(
        f"🚀 <b>SKALPEL V39.0 (Demo)</b> активовано!\n"
        f"🏦 Виділений Пул: <b>${session_start_equity:,.2f} USDT</b> (ROI: <b>{init_pool['pool_roi_pct']:+.2f}%</b>)\n"
        f"⚙️ Плече: <b>{leverage}x</b> · Ризик 1R: <b>{risk_pct}% (~$90)</b> · Захист дня: <b>-{max_daily_loss_pct}%</b>\n"
        f"📡 Ліквідних пар у Радарі: <b>{len(all_symbols)}</b>. Починаю полювання за закритими свічками..."
    )
    print(f"[{datetime.now()}] Бот запущений. Доступно {len(all_symbols)} пар на демо рахунку.")

    if TELEGRAM_BOT_TOKEN:
        try:
            import telegram25
            telegram25.start(_data_dir,TELEGRAM_BOT_TOKEN,TELEGRAM_CHAT_ID)
        except Exception as exc:
            print("TG25_DISABLED",type(exc).__name__)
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
    _reflection_logged = False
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
        active_filters = filter_manager.get_filters()
        CONFIG = policy(base_config, active_filters)
        filter_status = filter_manager.get_status()
        try:
            demo_monitor.report("scanner", {"cycle":cycle_index, "phase":"checking"})
            sync_virtual_trades(CONFIG)
            with _order_lock:
                ready = _supervisor.ready
                sync_age = time.monotonic() - _supervisor.last_sync
                synced = ready and sync_age <= 45
            bal = safe_api_call(exchange.fetch_balance) or {}
            raw_demo_now = extract_usdt_equity(bal, fallback=0.)
            raw_free_now = float((bal.get("USDT") or {}).get("free") or 0)
            live_pos_for_pool = get_open_positions(exchange)
            pool_now = get_trading_pool_state(CONFIG, live_pos_for_pool, raw_free_now, raw_demo_now)
            equity_now = float(pool_now["pool_equity"])
            today = datetime.now(timezone.utc).date()
            if day_marker != today:
                day_marker = today
                _daily_loss_counter.update(count=0, day=today)
            permitted_now = execution.allowed(CONFIG, equity_now)
            if not permitted_now or not synced or not raw_free_now > 0:
                try:
                    import guard361
                    guard361.emit(db.DB_PATH, CONFIG, permitted_now, synced, raw_free_now > 0,
                                  bool(bal), sync_age > 45)
                except Exception as diagnostic_error:
                    print("GUARD361_SKIP", type(diagnostic_error).__name__)
                demo_monitor.report("scanner", {"cycle":cycle_index, "phase":"blocked",
                                                "synced":synced,"margin":raw_free_now > 0})
                print("New entries suspended, position management continues")
                time.sleep(25)
                continue
        except Exception as exc:
            try:
                demo_monitor.report("scanner", {"phase":"blocked","reason":type(exc).__name__})
            except Exception:
                pass
            print("Risk check failed, entries suspended", type(exc).__name__)
            time.sleep(25)
            continue
        # V9.1: Per-symbol progressive blacklist replaces global halt
        # (Global halt removed — blocking is per-symbol, not per-portfolio)
        
        # V9.0: Non-blocking reflection pause (Вимкнено в Path A, щоб не блокувати торгівлю)
        # if time.time() < reflection_pause_until: ...
        
        # V11.1: WR-based CHOP throttle — пауза при поганому WR
        if time.time() < _chop_throttle_until:
            demo_monitor.report("scanner", {"phase":"blocked","reason":"chop cooldown"})
            remaining = int(_chop_throttle_until - time.time())
            print(f"[{datetime.now()}] ⏸️ CHOP throttle: ще {remaining}с до відновлення")
            time.sleep(60)
            continue
        if _check_recent_wr():
            demo_monitor.report("scanner", {"phase":"blocked","reason":"recent losses"})
            _chop_throttle_until = time.time() + 600  # 10 хвилин паузи
            send_telegram_message(
                f"⚠️ <b>CHOP Throttle активовано</b>\n"
                f"WR за 2 години < 50% — пауза 10 хвилин.\n"
                f"Синхронізація існуючих угод продовжується."
            )
            time.sleep(60)
            continue
        
        # V16.1: Активований захист від MANIPULATION / VOLATILE та Снайпер-фільтр для CHOP!
        regime_name = "UNKNOWN"
        regime_result = {}
        try:
            regime_result = check_market_regime(exchange)
            regime_name = regime_result.get('regime', 'UNKNOWN')
            if regime_name in ("MANIPULATION", "VOLATILE"):
                demo_monitor.report("scanner", {"phase":"blocked","reason":regime_name})
                print(f"[{datetime.now()}] 🛡️ BTC Regime Shield ({regime_name}): блокуємо нові входи під час вертольотів/маніпуляцій! Супроводжуємо відкриті угоди.")
                time.sleep(30)
                continue
            elif not regime_result.get("allow_trading", True):
                print(f"[{datetime.now()}] 🎯 BTC Regime: {regime_name} — активовано CHOP Sniper Mode (тільки сильні лідери ADX≥20, VOL≥0.90, Score≥0.80)")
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
            stats = pnl_tracker.load_stats()
            with db.get_db_conn() as conn:
                guard, signal = reflection_agent.persistent_guard(conn, stats, time.time())
            _dir_cooldown_until = guard["until"]
            _refl_thresh_bump = guard["bump"]
            if signal or not _reflection_logged:
                print("REFLECTION193", "NEW" if signal else "RESTORED",
                      json.dumps(dict(until=_dir_cooldown_until, bump=_refl_thresh_bump)))
                _reflection_logged = True
        except Exception as exc:
            print("REFLECTION193_UNAVAILABLE", type(exc).__name__)
            # Do not scan for entries without verified state. The independent
            # position monitor keeps managing stops and closes.
            time.sleep(10)
            continue
        if signal:
            try:
                send_telegram_message(
                    f"🛡️ <b>SKALPEL Demo · серія збитків {signal['losses']}</b>\n"
                    f"Пауза {signal['block_direction'] or 'лише для низьких оцінок'} · "
                    f"{signal['cooldown_sec']//60} хв · поріг +{signal['threshold_bump']:.2f}")
            except Exception as exc:
                print("REFLECTION193_NOTIFY",type(exc).__name__)

        def process_pending_confirmations():
            """Швидка обробка pending сигналів без очікування завершення всього циклу сканування."""
            if not (require_confirmation and TELEGRAM_BOT_TOKEN):
                return
            with pending_lock:
                snapshot_pending = list(pending_signals.items())
            for sid, pending in snapshot_pending:
                if pending.get("approved") is True and time.time() - pending["created_at"] <= confirmation_timeout_sec:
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
                    try:
                        positions = get_open_positions(exchange)
                    except Exception as exc:
                        print("Cannot confirm entry", exc)
                        return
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
                            initial_risk=min(equity_now * float(CONFIG["risk_pct"]) / 100, float(CONFIG["max_trade_risk_usd"])),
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
                            risk_pct=float(CONFIG["risk_pct"]), config=CONFIG,
                            factors=sig.get("factors_snapshot"), score=sig.get("quant_score"),
                            leverage=CONFIG.get("leverage", 3.0),
                            max_position_notional_pct=CONFIG.get("max_position_notional_pct", 25.0),
                            max_trade_risk_usd=CONFIG.get("max_trade_risk_usd", 96.0),
                            tp3=sig.get("tp2"),
                        )
                        if order and TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
                            qty_for_tg = order.get("filled") or order.get("qty") or order.get("_bot_amount") or sig.get("qty") or "N/A"
                            send_position_opened(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, {
                                "symbol": symbol,
                                "side": "Buy" if direction == "LONG" else "Sell",
                                "entry_price": order["average"],
                                "qty": qty_for_tg,
                                "sl": sig["sl"],
                                "tp": sig["tp2"],
                                "tp1": sig["tp1"], "tp2": sig["tp2"],
                                "risk_usd": order.get("_risk"), "quant_score": sig.get("quant_score"),
                                "be_trigger_rr": CONFIG.get("be_trigger_rr", 1.65),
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
        # Market intents are resolved by the supervisor. Do not cancel unrelated orders.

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
        

        max_symbols = max(1, int(CONFIG.get("max_symbols", 52)))
        symbols_count = len(all_symbols)
        if symbols_count == 0:
            print(f"[{datetime.now()}] ⚠️ Немає символів для сканування")
            time.sleep(30)
            continue

        # V15 CRITICAL UPGRADE: Двоступеневий Радар по ВСІХ 380+ крипто-парах Bybit (замість старого зрізу [:35])!
        try:
            from async_scanner import scan_all_market_radar, get_market_data_parallel, _RADAR_CACHE
            cycle_symbols = scan_all_market_radar(all_symbols, cycle_index=cycle_index, target_count=max_symbols)
        except Exception:
            cycle_symbols = select_symbols_for_scan(exchange, all_symbols, CONFIG, cycle_index)

        ref = reference.sample(_RADAR_CACHE["tickers"].get("BTCUSDT", {}).get("lastPrice"),
                               _RADAR_CACHE["ts"])
        global last_setup_bars
        for sym in cycle_symbols:
            if sym not in last_setup_bars:
                last_setup_bars[sym] = None

        print(f"[{datetime.now()}] 📡 Радар просканував усі {symbols_count} пар → завантажуємо OHLCV для {len(cycle_symbols)} найгарячіших...")
        try:
            api_errors = {}
            transport = {}
            batch_start_ms = int(time.time()*1000)
            align = boundary_delay(batch_start_ms, len(cycle_symbols), PACER.interval)
            align = public31.scan_wait(batch_start_ms, align)
            if align:
                print("M15_ALIGN", round(align,3))
                # Leave time to recheck pending confirmations during a long alignment.
                time.sleep(min(align, 45.) if pending_signals else align)
                # Restart at the top so all account, calendar and risk checks run again.
                continue
            dispatch = recovery.order(cycle_symbols, batch_start_ms)
            parallel_data = get_market_data_parallel(dispatch, [(TIMEFRAME, 500), ("4h", 110)],
                                                     exchange=exchange, errors=api_errors, stats=transport)
            fresh_pairs = set()
            now_ms = int(time.time()*1000)
            bucket = now_ms // M15 * M15
            seeds = {}
            shadow_batch = []
            funnel = Funnel(cycle_symbols)
            cycle_rate_limits += sum(v in ("HTTP_429", "BYBIT_10006_EMPTY") for v in api_errors.values())
            data_15m = parallel_data.get(TIMEFRAME, {})
            data_4h = parallel_data.get("4h", {})
        except Exception as e:
            print(f"[{datetime.now()}] ⚠️ Помилка асинхронного завантаження: {e}. Пропускаємо цикл.")
            time.sleep(10)
            continue

        # V15: Плаваючі перцентильні рамки (Dynamic Floating Boundaries) + База відносної сили BTC (Relative Strength)
        btc_4bar_ret = 0.0
        btc_measured = False
        btc_raw = data_15m.get("BTC/USDT:USDT")
        btc_ok = quality(btc_raw, M15, now_ms) is None
        if btc_ok:
            try:
                btc_c_now = float(btc_raw[-2][4])
                btc_c_prev = float(btc_raw[-6][4])
                if btc_c_prev > 0:
                    btc_4bar_ret = (btc_c_now - btc_c_prev) / btc_c_prev
                    btc_measured = math.isfinite(btc_4bar_ret)
            except Exception:
                btc_4bar_ret = 0.0


        for symbol in cycle_symbols:
            # Критично для швидкості: не чекаємо кінця циклу, обробляємо підтвердження одразу між парами.
            process_pending_confirmations()
            try:
                # 1. Формуємо DataFrame з асинхронно завантажених даних
                raw_15m = data_15m.get(symbol)
                raw_4h = data_4h.get(symbol)
                
                for tf, rows, step in (("15m", raw_15m, M15), ("4h", raw_4h, H4)):
                    issue = quality(rows, step, now_ms)
                    if issue:
                        funnel.outcome[symbol] = f"{tf}_{issue}"
                        break
                if issue:
                    continue
                funnel.stages["fresh"] += 1
                fresh_pairs.add(symbol)
                if not btc_ok:
                    funnel.outcome[symbol] = "BTC_DATA"
                    continue
                    
                df = pd.DataFrame(raw_15m, columns=["timestamp", "open", "high", "low", "close", "volume"])
                df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
                
                htf_df = pd.DataFrame(raw_4h, columns=["timestamp", "open", "high", "low", "close", "volume"])
                htf_df["timestamp"] = pd.to_datetime(htf_df["timestamp"], unit="ms", utc=True)
                
                pairs_with_enough_data += 1
                funnel.symbol = symbol
                states = analyze_racer(df, htf_df, CONFIG, trace=funnel)
                if len(states) < 2 or int(time.time()*1000)//M15*M15 != bucket:
                    funnel.outcome[symbol] = "ROLLOVER"
                    continue
                closed_state = last_state = states[-2]
                if not all(math.isfinite(x) for x in (closed_state.adx, closed_state.atr,
                                                       closed_state.rel_vol)) or closed_state.atr <= 0:
                    funnel.outcome[symbol] = "INVALID_INDICATOR"
                    continue
                try:
                    for case in shadow193.candidates(raw_15m,closed_state,regime_name):
                        shadow_batch.append((symbol,case))
                except Exception as exc:
                    print("SHADOW193_SIGNAL_ERROR",symbol,type(exc).__name__)
                preview.observe(symbol, bucket, states, active_filters["label"])
                cycle_scanned += 1
                funnel.stages["evaluated"] += 1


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
                    funnel.stages["core_long" if last_state.setup.dir == 1 else "core_short"] += 1
                    base_coin_check = symbol.split("/")[0].split(":")[0]
                    perm_bans = set(CONFIG.get("permanent_coin_blacklist", []))
                    if is_blacklisted(symbol) or base_coin_check in perm_bans:
                        print(f"[{datetime.now()}] 🚫 {symbol} у чорному списку — пропускаємо сетап")
                        funnel.outcome[symbol] = "BLACKLIST"
                        continue

                    born_idx = last_state.setup.born_bar
                    birth_bar = states[born_idx] if 0 <= born_idx < len(states) else last_state

                    # Сетап має бути свіжим (не старішим за 3 закриті свічки)
                    if (len(states) - 2 - born_idx) > 3:
                        funnel.outcome[symbol] = "EXPIRED"
                        continue

                    setup_dir = "LONG" if last_state.setup.dir == 1 else "SHORT"
                    _counter_trend = False
                    if _direction_bias == "BULLISH" and setup_dir == "SHORT":
                        _counter_trend = True
                    elif _direction_bias == "BEARISH" and setup_dir == "LONG":
                        _counter_trend = True

                    # Дедуплікація по часу свічки народження сетапу (1 сетап = 1 сигнал)
                    funnel.outcome[symbol] = "DUPLICATE"
                    if last_setup_bars.get(symbol) != birth_bar.timestamp:
                        # Всі метрики сетапу беремо зі свічки його народження (birth_bar), а не з незакритої свічки!
                        adx_v = float(getattr(birth_bar, "adx", 0.0) or 0.0)
                        adx_t = float(getattr(birth_bar, "adx_threshold", CONFIG.get("adx_min", 12)))
                        vol_v = float(getattr(birth_bar, "rel_vol", 0.0) or 0.0)
                        vol_t = required_volume(last_state.setup.setup_type, CONFIG["vol_multiplier_min"])
                        fvg_v = float(birth_bar.bull_size if setup_dir == "LONG" else birth_bar.bear_size)
                        fvg_t = float(CONFIG.get("fvg_min_size", 0.08))
                        atr_v = float(getattr(birth_bar, "atr", 0.0) or getattr(closed_state, "atr", 0.0) or 0.0)

                        funnel.stages["unique"] += 1
                        if atr_v <= 0 or not math.isfinite(atr_v):
                            funnel.outcome[symbol] = "INVALID_ATR"
                            continue
                        seeds[symbol] = dict(side=setup_dir, birth=str(birth_bar.timestamp),
                                             stop=last_state.setup.sl, atr=atr_v,
                                             pattern=str(last_state.setup.setup_type), regime=regime_name)
                        seeds[symbol]["birth_metrics"] = dict(adx=float(adx_v),volume=float(vol_v))
                        seeds[symbol]["checks"] = dict(runtime=dict(ADX=bool(adx_v>=adx_t),
                            VOL=bool(vol_v>=vol_t),FVG=bool(fvg_v>=fvg_t)))
                        if not funnel.check(symbol, setup_dir, {
                                "ADX": (adx_v, adx_t, 2.), "VOL": (vol_v, vol_t, vol_t*.1),
                                "FVG": (fvg_v, fvg_t, .02)}):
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
                            funnel.outcome[symbol] = "COOLDOWN"
                            continue

                        # V17.0: Суворий контроль відриву ціни від закритої сигнальної свічки (<= 0.65 ATR замість 1.5 ATR — не доганяємо поїзд!)
                        live_price = float(df["close"].iloc[-1])
                        if ((direction == "LONG" and not setup.sl < live_price < setup.tp1)
                                or (direction == "SHORT" and not setup.tp1 < live_price < setup.sl)):
                            funnel.outcome[symbol] = "INVALIDATED"
                            last_setup_bars[symbol] = birth_bar.timestamp
                            continue
                        if direction == "LONG" and (live_price - float(birth_bar.c)) > atr_v * 0.65:
                            print(f"[{datetime.now()}] ⏭️ Пропускаємо {symbol} LONG: ціна вже втекла на +{(live_price - float(birth_bar.c))/atr_v:.2f} ATR (>0.65 ATR)")
                            funnel.outcome[symbol] = "WAIT_PRICE"
                            continue
                        if direction == "SHORT" and (float(birth_bar.c) - live_price) > atr_v * 0.65:
                            print(f"[{datetime.now()}] ⏭️ Пропускаємо {symbol} SHORT: ціна вже втекла на -{(float(birth_bar.c) - live_price)/atr_v:.2f} ATR (>0.65 ATR)")
                            funnel.outcome[symbol] = "WAIT_PRICE"
                            continue

                        # V15 Exhaustion Cap + Relative Strength Alpha Filter відносно BTC:
                        rel_strength = 0.0
                        rs_alpha_bonus = 0.0
                        if len(df) < 82:
                            funnel.outcome[symbol] = "SHORT_20H_HISTORY"
                            continue
                        if len(df) >= 82:
                            c_start = float(df["close"].iloc[-82])
                            day_move_pct = abs(float(df["close"].iloc[-2]) - c_start) / c_start * 100.
                            if day_move_pct > 30.0:
                                print(f"[{datetime.now()}] 🥵 Exhaustion Cap: {symbol} вже пролетів {day_move_pct:.1f}% за 20г — не ловимо перегрітий екстремум")
                                last_setup_bars[symbol] = birth_bar.timestamp
                                funnel.outcome[symbol] = "EXHAUSTION"
                                continue
                        if len(df) >= 7 and symbol != "BTC/USDT:USDT":
                            c_prev4 = float(df["close"].iloc[-6])
                            coin_4bar_ret = (float(df["close"].iloc[-2]) - c_prev4) / max(c_prev4, 1e-10)
                            rel_strength = coin_4bar_ret - btc_4bar_ret
                            # Capture the observed value even when BTC_RS vetoes the setup.
                            if btc_measured and math.isfinite(rel_strength):
                                seeds[symbol]["rs281"] = float(rel_strength if direction=="LONG" else -rel_strength)
                            if direction == "LONG" and rel_strength < -0.015:
                                print(f"[{datetime.now()}] 📉 Слабша за BTC ({rel_strength*100:+.2f}%): пропускаємо слабкий LONG {symbol}")
                                last_setup_bars[symbol] = birth_bar.timestamp
                                funnel.outcome[symbol] = "BTC_RS"
                                continue
                            if direction == "SHORT" and rel_strength > 0.015:
                                print(f"[{datetime.now()}] 📈 Сильніша за BTC ({rel_strength*100:+.2f}%): не шортимо лідера ринку {symbol}")
                                last_setup_bars[symbol] = birth_bar.timestamp
                                funnel.outcome[symbol] = "BTC_RS"
                                continue
                            if (direction == "LONG" and rel_strength > 0.004) or (direction == "SHORT" and rel_strength < -0.004):
                                rs_alpha_bonus = 0.03

                        # V13/V14: Розрахунок ключових зон 4H/15m + Матриця TimeToTrade AI (MTF, Premium/Discount, Retest)
                        key_zones = calc_key_zones(df, htf_df, live_price, atr_v)
                        rsi_now = float(key_zones.get("rsi", 50.0))
                        dist_res = float(key_zones.get("dist_to_res_atr", 5.0))
                        dist_sup = float(key_zones.get("dist_to_sup_atr", 5.0))
                        seeds[symbol].update(wall=(dist_res if direction == "LONG" else dist_sup)*max(atr_v,live_price*.005,1e-8),
                                             touches=key_zones.get("res_touches" if direction == "LONG" else "sup_touches", 0))
                        pd_zone = str(key_zones.get("pd_zone", "EQUILIBRIUM"))
                        range_pct = float(key_zones.get("range_pct", 50.0))
                        mtf_bull = int(key_zones.get("mtf_bull_count", 3))
                        mtf_bear = int(key_zones.get("mtf_bear_count", 3))
                        rev_sig = str(key_zones.get("reversal_signal", "NONE"))

                        seeds[symbol]["features"] = dict(adx=adx_v,volume=vol_v,rsi=rsi_now,
                            rs=rel_strength if direction=="LONG" else -rel_strength,
                            votes=mtf_bull if direction=="LONG" else mtf_bear,zone=range_pct)
                        # 1. Захист від входу "в стіну" 4H рівня або на перекупленості/перепроданості
                        if not all(math.isfinite(x) for x in (rsi_now, dist_res, dist_sup, range_pct)):
                            funnel.outcome[symbol] = "INVALID_METRIC"
                            continue
                        long_side = direction=="LONG"
                        strong = adx_v>=25 and vol_v>=1.25
                        seeds[symbol]["checks"]["structure"] = dict(
                            RSI=bool(rsi_now<=67 if long_side else rsi_now>=33),
                            WALL=bool((dist_res if long_side else dist_sup)>=.65),
                            RANGE=bool(range_pct<=(72 if strong else 64) if long_side else range_pct>=(28 if strong else 36)),
                            MTF=bool((mtf_bull if long_side else mtf_bear)>=3),
                            REV=rev_sig!=("BEARISH_CHOCH" if long_side else "BULLISH_CHOCH"))
                        if direction == "LONG" and (rsi_now > 67.0 or dist_res < 0.65):
                            print(f"[{datetime.now()}] 🧱 Пропускаємо {symbol} LONG: впирається в 4H Опір ({dist_res:.2f} ATR) або перекуплений RSI={rsi_now:.1f}")
                            funnel.outcome[symbol] = "RSI_OR_WALL"
                            continue
                        if direction == "SHORT" and (rsi_now < 33.0 or dist_sup < 0.65):
                            print(f"[{datetime.now()}] 🧱 Пропускаємо {symbol} SHORT: впирається в 4H Підтримку ({dist_sup:.2f} ATR) або перепроданий RSI={rsi_now:.1f}")
                            funnel.outcome[symbol] = "RSI_OR_WALL"
                            continue

                        # 2. V17.0 TimeToTrade AI: Справжні зони Discount/Equilibrium для LONG (<=64%) і Premium/Equilibrium для SHORT (>=36%)
                        max_long_rng = 72.0 if (adx_v >= 25.0 and vol_v >= 1.25) else 64.0
                        min_short_rng = 28.0 if (adx_v >= 25.0 and vol_v >= 1.25) else 36.0
                        if direction == "LONG" and (range_pct > max_long_rng or mtf_bull < 3 or rev_sig == "BEARISH_CHOCH"):
                            print(f"[{datetime.now()}] 🧭 Пропускаємо {symbol} LONG (Зона Premium/MTF): Зона={pd_zone} ({range_pct:.1f}%, max={max_long_rng:.0f}%), votes={key_zones.get('mtf_matrix')}, MTF Bull={mtf_bull}/5, Rev={rev_sig}")
                            funnel.outcome[symbol] = "RANGE_MTF_REV"
                            continue
                        if direction == "SHORT" and (range_pct < min_short_rng or mtf_bear < 3 or rev_sig == "BULLISH_CHOCH"):
                            print(f"[{datetime.now()}] 🧭 Пропускаємо {symbol} SHORT (Зона Discount/MTF): Зона={pd_zone} ({range_pct:.1f}%, min={min_short_rng:.0f}%), votes={key_zones.get('mtf_matrix')}, MTF Bear={mtf_bear}/5, Rev={rev_sig}")
                            funnel.outcome[symbol] = "RANGE_MTF_REV"
                            continue

                        # 3. V17.0 TradingView Structural Stop-Loss за справжнім Order Block / Rejection Wick (0.85..1.65 ATR, мін. 0.62% від ціни — БЕЗ різання стопа посеред FVG!):
                        sl_mult_cfg = float(CONFIG.get("sl_atr_mult", 1.08))
                        min_sl_floor = max(atr_v * 0.85, live_price * 0.0062)
                        max_sl_ceil = max(min_sl_floor, atr_v * 1.65)
                        if direction == "LONG":
                            raw_struct = (live_price - float(setup.sl)) if float(setup.sl) < live_price else (atr_v * sl_mult_cfg)
                            if raw_struct > atr_v * 1.72:
                                print(f"[{datetime.now()}] ⏳ {symbol} LONG перерозтягнутий ({raw_struct/atr_v:.2f} ATR до стопа) — чекаємо RETEST замість входу на хаях!")
                                funnel.outcome[symbol] = "WAIT_RETEST"
                                continue
                            sl_dist = float(np.clip(raw_struct, min_sl_floor, max_sl_ceil))
                            setup.entry = live_price
                            setup.sl = live_price - sl_dist
                            seeds[symbol]["stop"] = setup.sl
                            wall_room_r = (dist_res * atr_v) / max(sl_dist, 1e-10)
                            if wall_room_r < 2.2 and int(key_zones.get("res_touches", 1)) >= 2 and adx_v < 26.0:
                                print(f"[{datetime.now()}] 📐 Мало простору до 4H Опору ({wall_room_r:.1f}R < 2.2R для моделі 1:3): пропускаємо {symbol} LONG")
                                funnel.outcome[symbol] = "WALL_ROOM"
                                continue
                        else:
                            raw_struct = (float(setup.sl) - live_price) if float(setup.sl) > live_price else (atr_v * sl_mult_cfg)
                            if raw_struct > atr_v * 1.72:
                                print(f"[{datetime.now()}] ⏳ {symbol} SHORT перерозтягнутий ({raw_struct/atr_v:.2f} ATR до стопа) — чекаємо RETEST замість шорту на дні!")
                                funnel.outcome[symbol] = "WAIT_RETEST"
                                continue
                            sl_dist = float(np.clip(raw_struct, min_sl_floor, max_sl_ceil))
                            setup.entry = live_price
                            setup.sl = live_price + sl_dist
                            seeds[symbol]["stop"] = setup.sl
                            wall_room_r = (dist_sup * atr_v) / max(sl_dist, 1e-10)
                            if wall_room_r < 2.2 and int(key_zones.get("sup_touches", 1)) >= 2 and adx_v < 26.0:
                                print(f"[{datetime.now()}] 📐 Мало простору до 4H Підтримки ({wall_room_r:.1f}R < 2.2R для моделі 1:3): пропускаємо {symbol} SHORT")
                                funnel.outcome[symbol] = "WALL_ROOM"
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
                            funnel.outcome[symbol] = "CHOP"
                            continue

                        if is_early_asia_hours and (adx_v < 18.0 or vol_v < 0.85 or aligned_mtf_now < 4):
                            print(f"[{datetime.now()}] 🌙 Early Asia Shield ({utc_hr:02d}:00 UTC): Пропускаємо слабкий азійський шум {symbol} {direction} (ADX={adx_v:.1f}, VOL={vol_v:.2f}, MTF={aligned_mtf_now}/5)")
                            last_setup_bars[symbol] = birth_bar.timestamp
                            funnel.outcome[symbol] = "ASIA"
                            continue

                        if direction == "SHORT" and (adx_v < 18.0 or vol_v < 0.80 or (mtf_bear < 4 and _direction_bias != "BEARISH")):
                            print(f"[{datetime.now()}] 🩸 Anti-Short-Squeeze Gate: Слабкий тиск продавців для SHORT {symbol} (ADX={adx_v:.1f}, VOL={vol_v:.2f}, MTF Bear={mtf_bear}/5, BTC={_direction_bias})")
                            last_setup_bars[symbol] = birth_bar.timestamp
                            funnel.outcome[symbol] = "SHORT_GUARD"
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
                            default_tp1_rr=float(CONFIG.get("tp1_rr", 3.0)),
                            default_tp2_rr=float(CONFIG.get("tp2_rr", 4.8)),
                        )
                        if symbol in seeds:
                            seeds[symbol]['plan28'] = [float(tp1_p),float(tp2_p)]
                        setup.tp1 = tp1_p
                        setup.tp2 = tp2_p

                        levels_ok, levels_reason = validate_trade_levels(direction, setup.entry, setup.sl, setup.tp1, setup.tp2)
                        if not levels_ok:
                            record_event("invalid_levels", {"symbol": symbol, "direction": direction, "reason": levels_reason})
                            print(f"[{datetime.now()}] ⛔ Некоректний сетап {symbol}: {levels_reason}")
                            funnel.outcome[symbol] = "LEVELS"
                            continue

                        last_setup_bars[symbol] = birth_bar.timestamp
                        cycle_setups += 1
                        funnel.stages["setups"] += 1
                        direction_str = "LONG 🟢" if setup.dir == 1 else "SHORT 🔴"

                        risk_abs = abs(setup.entry - setup.sl)
                        be_trig_rr = float(CONFIG.get("be_trigger_rr", 1.65))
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
                            "risk_usd": min(equity_now * float(CONFIG["risk_pct"]) / 100, float(CONFIG["max_trade_risk_usd"])),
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
                        seeds[symbol]["score"] = conf
                        rationale = quant_res["rationale"]
                        if rs_alpha_bonus > 0:
                            rationale += " | ⚡ Лідирує над BTC (RS Alpha)"
                        factors_snapshot = quant_res["factors"]
                        factors_snapshot.update(_planned_entry=float(setup.entry), _planned_sl=float(setup.sl),
                                                _rs_bonus=rs_alpha_bonus,
                                                _atr=float(atr_v), _adx=float(adx_v), _rel_vol=float(vol_v),
                                                _btc_return=float(btc_4bar_ret), _pre_vision_score=conf)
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
                                funnel.outcome[symbol] = "COUNTERTREND"
                                continue
                            auto_thresh = max(auto_thresh, 0.82)
                            print(f"[{datetime.now()}] ⚠️ Контр-тренд сетап для {symbol} — підвищено поріг до {auto_thresh:.2f}")

                        # V14.3 ЗАХИСТ ПІД ЧАС ПУБЛІКАЦІЇ МАКРОНОВИН США (CPI / FOMC / NFP ±20 хв)
                        try:
                            from news_oracle import check_macro_volatility_window
                            m_win = check_macro_volatility_window()
                            if m_win.get("unknown"):
                                funnel.outcome[symbol] = "CALENDAR_UNKNOWN"
                                continue
                            if m_win.get("in_danger_zone"):
                                ev_info = m_win.get("next_event") or {}
                                print(f"[{datetime.now()}] 🇺🇸 US Macro Shield: Пропускаємо {symbol} під час виходу новин США {ev_info.get('k', 'USD')}")
                                funnel.outcome[symbol] = "NEWS"
                                continue
                        except Exception:
                            funnel.outcome[symbol] = "CALENDAR_ERROR"
                            continue
                        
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
                                            initial_risk=min(equity_now * float(CONFIG["risk_pct"]) / 100, float(CONFIG["max_trade_risk_usd"])),
                                            order_id=f"VIRTUAL_{symbol}_{int(time.time())}",
                                            quant_score=conf,
                                            factors_snapshot=factors_snapshot,
                                        )
                                except Exception as e_vn:
                                    print(f"[{datetime.now()}] ⚠️ Помилка відкриття нічної VIRTUAL позиції: {e_vn}")
                            funnel.outcome[symbol] = "NIGHT_POLICY"
                            continue

                        # Нижчі бали (conf < auto_thresh) йдуть тихо у VIRTUAL для навчання БД
                        if not math.isfinite(conf):
                            funnel.outcome[symbol] = "INVALID_METRIC"
                            continue
                        funnel.check(symbol, direction, {"SCORE": (conf, auto_thresh, .05)})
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
                                            initial_risk=min(equity_now * float(CONFIG["risk_pct"]) / 100, float(CONFIG["max_trade_risk_usd"])),
                                            order_id=f"VIRTUAL_{symbol}_{int(time.time())}",
                                            quant_score=conf,
                                            factors_snapshot=factors_snapshot,
                                        )
                                except Exception as e_v:
                                    print(f"[{datetime.now()}] ⚠️ Помилка відкриття VIRTUAL при hard gate: {e_v}")
                            else:
                                print(f"[{datetime.now()}] 🚫 Score {conf:.2f} < {auto_thresh:.2f} — {symbol} ЗАБЛОКОВАНО (hard gate)")
                                record_event("setup_blocked_by_hard_gate", {"symbol": symbol, "score": conf, "threshold": auto_thresh})
                            funnel.outcome[symbol] = "SCORE"
                            continue
                        
                        funnel.stages["score_pass"] += 1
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

                        seeds[symbol]["score"] = conf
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
                            funnel.outcome[symbol] = "POSITION"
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
                            funnel.outcome[symbol] = "SIDE_LIMIT"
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
                                    funnel.outcome[symbol] = "VIRTUAL_EXISTS"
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
                                initial_risk=min(equity_now * float(CONFIG["risk_pct"]) / 100, float(CONFIG["max_trade_risk_usd"])),
                                order_id=f"VIRTUAL_{symbol}_{int(time.time())}",
                                quant_score=conf,
                                factors_snapshot=factors_snapshot,
                            )
                            funnel.outcome[symbol] = "VIRTUAL_POLICY"
                            continue

                        if require_confirmation and TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID and not is_auto_execute:
                            signal_id = f"{symbol}-{int(time.time())}"
                            signal_key = (signal_payload["symbol"], signal_payload["direction"])
                            symbol_open_orders = get_open_orders(exchange, symbol)
                            if has_same_direction_open_order(symbol_open_orders, signal_payload["direction"]):
                                record_event("order_already_exists", {"symbol": symbol, "direction": signal_payload["direction"], "phase": "enqueue"})
                                funnel.outcome[symbol] = "OPEN_ORDER"
                                continue
                            with pending_lock:
                                if signal_key in pending_keys:
                                    funnel.outcome[symbol] = "PENDING"
                                    continue
                                pending_signals[signal_id] = {"signal": signal_payload, "created_at": time.time(), "approved": None}
                                pending_keys.add(signal_key)
                            record_event("confirm", {"symbol": symbol, "direction": signal_payload["direction"], "phase": "request"})
                            send_signal_with_buttons(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, {**signal_payload, "id": signal_id})
                            funnel.outcome[symbol] = "CONFIRMATION"
                            continue

                        if int(time.time()*1000)//M15*M15 != bucket:
                            funnel.outcome[symbol] = "ROLLOVER"
                            continue
                        if CONFIG.get("dry_run", True):
                            funnel.outcome[symbol] = "DRY_RUN"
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
                                risk_pct=float(CONFIG["risk_pct"]), config=CONFIG, factors=factors_snapshot, score=conf,
                                leverage=CONFIG.get("leverage", 3.0),
                                max_position_notional_pct=CONFIG.get("max_position_notional_pct", 25.0),
                                max_trade_risk_usd=CONFIG.get("max_trade_risk_usd", 96.0),
                                tp3=setup.tp2,
                            )
                            funnel.outcome[symbol] = "ORDER_RETURNED" if order else "ORDER_SKIPPED"
                            if order and TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
                                send_position_opened(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, {
                                    "symbol": symbol,
                                    "side": "Buy" if direction == "LONG" else "Sell",
                                    "entry_price": order["average"],
                                    "qty": order.get("filled") or order.get("qty") or order.get("_bot_amount") or "N/A",
                                    "sl": setup.sl,
                                    "be_trigger": be_trig_p,
                                    "be_trigger_rr": be_trig_rr,
                                    "tp": setup.tp2,
                                    "tp1": setup.tp1,
                                    "tp2": setup.tp2,
                                    "tp3": tp3_p,
                                    "tp1_rr": tp1_rr,
                                    "tp2_rr": tp2_rr,
                                    "risk_usd": order["_risk"],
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
                funnel.outcome[symbol] = "ERROR"
                continue
            except RateLimitExceeded as e:
                cycle_rate_limits += 1
                print(f"[{datetime.now()}] ⚠️ Rate limit на {symbol}. Чекаємо 8с: {e}")
                time.sleep(8)
                funnel.outcome[symbol] = "ERROR"
                continue
            except Exception as e:
                import traceback
                if "Symbol Is Invalid" in str(e):
                    cycle_invalid_symbols += 1
                    print(f"[{datetime.now()}] ⚠️ Пропускаємо невалідний символ {symbol}: {e}")
                    funnel.outcome[symbol] = "ERROR"
                    continue
                if "Too many visits" in str(e):
                    cycle_rate_limits += 1
                    print(f"[{datetime.now()}] ⚠️ Rate limit на {symbol}. Чекаємо 8с: {e}")
                    time.sleep(8)
                    funnel.outcome[symbol] = "ERROR"
                    continue
                print(f"[{datetime.now()}] ⚠️ Помилка на {symbol}: {e}")
                print(traceback.format_exc())
                time.sleep(1)
                funnel.outcome[symbol] = "ERROR"
                continue



        minute_lab.record_health(lab.path,len(cycle_symbols),cycle_scanned,cycle_rate_limits,
                                 transport.get("requests",0))
        lab.observe(data_15m, seeds, funnel.outcome, int(time.time()*1000),
                    CONFIG.get("tp1_rr", 3.), CONFIG.get("tp2_rr", 4.8))
        healthy = eligible(len(cycle_symbols), cycle_scanned, btc_ok and "BTC/USDT:USDT" in data_4h
                           and quality(data_4h.get("BTC/USDT:USDT"), H4, now_ms) is None,
                           regime_name, funnel.outcome.values())
        if healthy:
            try:
                for sym,seed in seeds.items():
                    case = shadow193.recovery(seed,funnel.outcome.get(sym))
                    if case:
                        shadow_batch.append((sym,case))
                shadow193.enqueue(bucket,shadow_batch)
            except Exception as exc:
                print("SHADOW193_QUEUE_ERROR",type(exc).__name__)
        if research194 is not None:
            try:
                research194.observe(bucket, data_15m, live_pos_for_pool, len(cycle_symbols),
                                    cycle_scanned, funnel.outcome, api_errors, cycle_rate_limits)
            except Exception as exc:
                print("RESEARCH194_ERROR", type(exc).__name__)
        if api_alert.due(not healthy or cycle_rate_limits > 0):
            send_telegram_message(f"⚠️ SKALPEL V39.0 · 3 проблемні цикли поспіль. "
                                  f"Перевірено {cycle_scanned}/{len(cycle_symbols)}, "
                                  f"ліміти {cycle_rate_limits}, режим {regime_name}")
        transport.update(recovery.observe(now_ms, funnel.outcome, fresh_pairs))
        if capture35:
            try:
                capture35.scanner.observe(now_ms,funnel.outcome,fresh_pairs)
            except Exception as exc:
                print("GAPS35_SKIP", type(exc).__name__)
        print("MARKET_IO", json.dumps(dict(transport, reference=ref, rate_limits=cycle_rate_limits,
                                          evaluated=cycle_scanned, healthy=healthy)))
        if healthy:
            dry_cycles_without_setups = 0 if cycle_setups else dry_cycles_without_setups + 1
        ladder_result = clock.observe(bucket, healthy, cycle_setups, regime_name, filter_manager)
        summary = funnel.summary()
        summary.update(transport=transport, reference=ref, preview_checked=preview.total, preview_confirmed=preview.confirmed,
                       bucket=bucket, healthy=healthy, api_errors=len(api_errors),
                       level=active_filters["label"], regime=regime_name)
        GLOBAL_LIVE_STATE["diagnostics"] = summary
        print("SCAN_DIAG", json.dumps(dict(summary, symbols=funnel.outcome, candidates=funnel.details,
              requests=[[*k,v] for k,v in api_errors.items()]), default=str))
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
            GLOBAL_LIVE_STATE["filter_status"] = filter_status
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
            f"{filter_status}"
        )
        print(
            f"[{datetime.now()}] Довідково ADX/VOL/FVG (не рішення про вхід): "
            f"ADX fail={adx_fail}/{len(cycle_symbols)} | "
            f"VOL fail={vol_fail}/{len(cycle_symbols)} | "
            f"FVG fail={fvg_fail}/{len(cycle_symbols)} | "
            f"Пройшли 3 метрики={passed_all}/{len(cycle_symbols)}"
        )
        record_cycle({
            "diagnostics": summary,
            "scanned": cycle_scanned,
            "setups": cycle_setups,
            "invalid": cycle_invalid_symbols,
            "ratelimit": cycle_rate_limits,
            "dry_cycles": dry_cycles_without_setups,
            "adx_fail": adx_fail,
            "vol_fail": vol_fail,
            "fvg_fail": fvg_fail,
            "passed_all": passed_all,
            "filter_level": filter_status,
        })
        if time.time() - last_health_ping > 7200:
            reasons = ", ".join(f"{k}={v}" for k,v in summary["outcomes"].items())
            near = ", ".join(f"{x['symbol']} {x['gate']} {x['actual']:.3f}/{x['threshold']:.3f}"
                             for x in summary["near"]) or "—"
                
            send_telegram_message(
                f"🩺 <b>Heartbeat SKALPEL V18</b>\n"
                f"🏦 Пул Бота ($30k): <b>${GLOBAL_LIVE_STATE.get('balance', 30000.0):,.2f}</b> (<b>{GLOBAL_LIVE_STATE.get('pool_net_pnl', 0.0):+,.2f}$ | {GLOBAL_LIVE_STATE.get('pool_roi_pct', 0.0):+.2f}%</b>)\n"
                f"Скановано пар: <b>{cycle_scanned}</b> · Сетапів: <b>{cycle_setups}</b>\n"
                f"RateLimit помилок: <b>{cycle_rate_limits}</b>\n"
                f"Invalid symbols: <b>{cycle_invalid_symbols}</b>\n"
                f"Dry циклів поспіль: <b>{dry_cycles_without_setups}</b>\n"
                f"Пар з достатньо даних: <b>{pairs_with_enough_data}</b> / <b>{len(cycle_symbols)}</b>\n"
                f"Пар з валідним ADX: <b>{pairs_with_valid_adx}</b> / <b>{len(cycle_symbols)}</b>\n"
                f"Пар відфільтровано (ADX < поріг): <b>{pairs_filtered_by_adx}</b>\n"
                f"{filter_status}\n"
                f"Intrabar → close: {preview.confirmed}/{preview.total}\n"
                f"Результати: {reasons}\n"
                f"Близькі до порога етапу: {near}"
            )
            print(f"[{datetime.now()}] {build_24h_report().replace('<b>', '').replace('</b>', '')}")
            last_health_ping = time.time()

        if healthy and cycle_setups == 0 and dry_cycles_without_setups >= 4 and (time.time() - last_ai_signal_ping > 1800):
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
        demo_monitor.report("scanner", {"cycle":cycle_index, "phase":"completed",
                                        "pairs":cycle_scanned, "setups":cycle_setups})
        scan_sleep = max(15, int(CONFIG.get("scan_interval_sec", 25)))
        delay = next_scan_delay(scan_sleep, batch_start_ms, int(time.time()*1000), api_errors)
        if delay < scan_sleep and not cycle_rate_limits:
            print("M15_RESCAN", delay)
            time.sleep(delay)
        else:
            time.sleep(scan_sleep)

if __name__ == "__main__":
    run_bot()
