import logging
import os
import sqlite3
import json
import numpy as np
from datetime import datetime

# V11: Persistent Disk — якщо /data існує, зберігаємо БД там (переживає рестарти Render)
_data_dir = "/data" if os.path.isdir("/data") else os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(_data_dir, "skalpel_demo_v172.db")


def prepare_demo():
    """Called under the process lock, before any connection to the new database."""
    from pathlib import Path
    dest = Path(DB_PATH)
    source = dest.with_name("trades_history.db")
    if dest.exists() or not source.exists():
        return
    tmp = dest.with_suffix(".snapshot")
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(tmp)) as out:
            src.backup(out)
            if out.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("Legacy SQLite integrity failure")
            out.execute("PRAGMA journal_mode=DELETE")
    os.replace(tmp, dest)
    print("V17.2 copied legacy SQLite into independent Demo ledger")

logger = logging.getLogger(__name__)

# V10: Blacklist deduplication cache
_blacklist_dedup = {}  # {symbol: last_blacklist_timestamp}


def _sanitize_for_json(obj):
    """V11: Конвертує numpy типи в Python native для JSON серіалізації."""
    if isinstance(obj, dict):
        return {k: _sanitize_for_json(v) for k, v in obj.items()}
    elif isinstance(obj, (list, tuple)):
        return [_sanitize_for_json(v) for v in obj]
    elif isinstance(obj, (np.floating, np.float32, np.float64)):
        return float(obj)
    elif isinstance(obj, (np.integer, np.int32, np.int64)):
        return int(obj)
    elif isinstance(obj, np.ndarray):
        return obj.tolist()
    return obj

from contextlib import contextmanager, closing


@contextmanager
def get_db_conn():
    with closing(sqlite3.connect(DB_PATH, timeout=15.0)) as conn, conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        yield conn

def init_db():
    """Створює таблицю, якщо її не існує."""
    with get_db_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT,
                symbol TEXT,
                direction TEXT,
                entry_price REAL,
                stop_loss REAL,
                take_profit_1 REAL,
                take_profit_2 REAL,
                fib_level REAL,
                sl_atr_mult REAL,
                status TEXT,
                pnl REAL,
                order_id TEXT,
                quant_score REAL,
                factors_snapshot TEXT,
                breakeven_activated INTEGER DEFAULT 0
            )
            """
        )
        # Додаємо нові колонки, якщо БД вже створена
        try:
            conn.execute("ALTER TABLE trades ADD COLUMN order_id TEXT")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE trades ADD COLUMN quant_score REAL")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE trades ADD COLUMN factors_snapshot TEXT")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE trades ADD COLUMN breakeven_activated INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass
            
        # V8.5: AI Memory
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ai_memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT,
                event_type TEXT,
                best_weights_json TEXT,
                market_regime TEXT,
                simulated_pnl REAL,
                report TEXT
            )
            """
        )
        # V9.0: Symbol Blacklist
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS symbol_blacklist (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT UNIQUE,
                reason TEXT,
                blacklisted_at TEXT,
                expires_at TEXT,
                loss_count INTEGER DEFAULT 0
            )
            """
        )
        from execution import migrate
        migrate(conn)
        import demo_monitor
        demo_monitor.migrate(conn)
    logger.info("База даних ініціалізована: %s", DB_PATH)


def log_trade(symbol: str, direction: str, entry: float, sl: float, tp1: float, tp2: float, fib: float, sl_mult: float, order_id: str = None, quant_score: float = None, factors_snapshot: dict = None,
              initial_qty=None, initial_risk=None, opened_ms=None, conn=None):
    """Записує нову угоду в БД."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    factors_json = json.dumps(_sanitize_for_json(factors_snapshot)) if factors_snapshot else None
    initial_status = "VIRTUAL_OPEN" if order_id and order_id.startswith("VIRTUAL_") else "OPEN"
    # V11: Конвертуємо numpy.float32 в Python float (інакше SQLite зберігає як BLOB)
    entry = float(entry) if entry is not None else 0.0
    sl = float(sl) if sl is not None else 0.0
    tp1 = float(tp1) if tp1 is not None else 0.0
    tp2 = float(tp2) if tp2 is not None else 0.0
    fib = float(fib) if fib is not None else 0.0
    sl_mult = float(sl_mult) if sl_mult is not None else 0.0
    quant_score = float(quant_score) if quant_score is not None else None
    from contextlib import nullcontext
    if initial_status == "VIRTUAL_OPEN":
        opened_ms = int(datetime.now().timestamp() * 1000)
        if not initial_risk or not entry or not sl or entry == sl:
            raise ValueError("Missing virtual risk or levels")
        initial_qty = initial_risk / (abs(entry - sl) + entry * .0011)
    with (nullcontext(conn) if conn is not None else get_db_conn()) as conn:
        conn.execute(
            """
            INSERT INTO trades (
                timestamp, symbol, direction, entry_price, stop_loss,
                take_profit_1, take_profit_2, fib_level, sl_atr_mult, status, pnl, order_id, quant_score, factors_snapshot, initial_qty, initial_risk, opened_ms
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?, ?, ?, ?, ?)
            """,
            (timestamp, symbol, direction, entry, sl, tp1, tp2, fib, sl_mult, initial_status, order_id, quant_score, factors_json, initial_qty, initial_risk, opened_ms),
        )


def get_open_trades():
    """Повертає всі відкриті (реальні та віртуальні) угоди з бази даних."""
    with get_db_conn() as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM trades WHERE status IN ('OPEN', 'VIRTUAL_OPEN','PENDING_RECONCILIATION')")
        return [dict(row) for row in cursor.fetchall()]


def update_trade_status(symbol: str, status: str, pnl: float, order_id: str = None):
    """Оновлює статус угоди по order_id або символу."""
    with get_db_conn() as conn:
        if order_id:
            conn.execute(
                """
                UPDATE trades
                SET status = ?, pnl = ?
                WHERE order_id = ? AND status IN ('OPEN', 'VIRTUAL_OPEN')
                """,
                (status, pnl, order_id),
            )
        else:
            conn.execute(
                """
                UPDATE trades
                SET status = ?, pnl = ?
                WHERE id = (
                    SELECT id FROM trades
                    WHERE symbol = ? AND status IN ('OPEN', 'VIRTUAL_OPEN')
                    ORDER BY id DESC
                    LIMIT 1
                )
                """,
                (status, pnl, symbol),
            )
def update_breakeven_status(symbol: str, order_id: str = None, status: int = 1):
    """Оновлює прапорець активації безубитку для угоди."""
    with get_db_conn() as conn:
        if order_id:
            conn.execute(
                "UPDATE trades SET breakeven_activated = ? WHERE order_id = ?",
                (status, order_id)
            )
        else:
            conn.execute(
                """
                UPDATE trades SET breakeven_activated = ? 
                WHERE id = (
                    SELECT id FROM trades 
                    WHERE symbol = ? AND status IN ('OPEN', 'VIRTUAL_OPEN')
                    ORDER BY id DESC LIMIT 1
                )
                """,
                (status, symbol)
            )


def get_trade_by_order_id(order_id: str):
    """Повертає інформацію про угоду за її order_id."""
    with get_db_conn() as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM trades WHERE order_id = ?", (order_id,))
        row = cursor.fetchone()
        return dict(row) if row else None

# V8.5 AI Memory Functions
def save_ai_memory(event_type: str, best_weights: dict, market_regime: str, simulated_pnl: float, report: str):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    weights_json = json.dumps(best_weights)
    with get_db_conn() as conn:
        conn.execute(
            """
            INSERT INTO ai_memory (timestamp, event_type, best_weights_json, market_regime, simulated_pnl, report)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (timestamp, event_type, weights_json, market_regime, simulated_pnl, report)
        )

def get_latest_ai_memory():
    with get_db_conn() as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM ai_memory ORDER BY id DESC LIMIT 1")
        row = cursor.fetchone()
        if row:
            res = dict(row)
            try:
                res["best_weights"] = json.loads(res["best_weights_json"])
            except:
                res["best_weights"] = {}
            return res
        return None


# V9.1: Progressive Symbol Blacklist Functions
# Прогресивний бан: 4г → 12г → 24г → 48г залежно від кількості збитків

PROGRESSIVE_BAN_HOURS = [4, 12, 24, 48]  # Ескалація блокування


def blacklist_symbol(symbol: str, reason: str, hours: int = None):
    """Додає монету в чорний список з прогресивним збільшенням тривалості.
    
    Якщо hours=None — автоматично визначає тривалість за кількістю попередніх банів:
    1-й бан: 4 години, 2-й: 12 годин, 3-й: 24 години, 4+: 48 годин.
    """
    # V10: Дедуплікація — ігноруємо повторні бани протягом 60 секунд
    import time as _time
    now_ts = _time.time()
    if symbol in _blacklist_dedup and (now_ts - _blacklist_dedup[symbol]) < 60:
        logger.info("🔄 Blacklist dedup: %s вже додано < 60с тому — ігноруємо", symbol)
        return {"hours": 0, "level": 0, "expires_at": "", "deduplicated": True}
    _blacklist_dedup[symbol] = now_ts

    from datetime import timedelta
    now = datetime.now()
    
    # Визначаємо поточний рівень бану для цього символу
    current_loss_count = 0
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT loss_count FROM symbol_blacklist WHERE symbol = ?", (symbol,))
        row = cursor.fetchone()
        if row:
            current_loss_count = row[0]
    
    if hours is None:
        # Прогресивна ескалація
        ban_index = min(current_loss_count, len(PROGRESSIVE_BAN_HOURS) - 1)
        hours = PROGRESSIVE_BAN_HOURS[ban_index]
    
    expires = now + timedelta(hours=hours)
    blacklisted_at = now.strftime("%Y-%m-%d %H:%M:%S")
    expires_at = expires.strftime("%Y-%m-%d %H:%M:%S")
    
    with get_db_conn() as conn:
        conn.execute(
            """
            INSERT INTO symbol_blacklist (symbol, reason, blacklisted_at, expires_at, loss_count)
            VALUES (?, ?, ?, ?, 1)
            ON CONFLICT(symbol) DO UPDATE SET
                reason = excluded.reason,
                blacklisted_at = excluded.blacklisted_at,
                expires_at = excluded.expires_at,
                loss_count = loss_count + 1
            """,
            (symbol, reason, blacklisted_at, expires_at)
        )
    logger.info("🚫 Blacklisted %s for %dh (level %d) until %s: %s", 
                symbol, hours, current_loss_count + 1, expires_at, reason)
    return {"hours": hours, "level": current_loss_count + 1, "expires_at": expires_at}


def is_blacklisted(symbol: str) -> bool:
    """Перевіряє, чи монета в чорному списку (з урахуванням expires_at)."""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT COUNT(*) FROM symbol_blacklist WHERE symbol = ? AND expires_at > ?",
            (symbol, now_str)
        )
        count = cursor.fetchone()[0]
    return count > 0


def get_blacklist_info(symbol: str) -> dict:
    """Повертає інформацію про бан символу (або None якщо не забанений)."""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_db_conn() as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM symbol_blacklist WHERE symbol = ? AND expires_at > ?",
            (symbol, now_str)
        )
        row = cursor.fetchone()
        return dict(row) if row else None


def get_symbol_loss_count(symbol: str, hours: int = 24) -> int:
    """Повертає кількість збиткових угод за останні N годин для символу."""
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT COUNT(*) FROM trades
            WHERE symbol = ? AND status = 'LOSS' AND timestamp > ?
            """,
            (symbol, cutoff)
        )
        return cursor.fetchone()[0]


def cleanup_expired_blacklist():
    """Видаляє прострочені записи з чорного списку."""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM symbol_blacklist WHERE expires_at <= ?", (now_str,))
        deleted = cursor.rowcount
    if deleted > 0:
        logger.info("🧹 Cleaned up %d expired blacklist entries", deleted)
    return deleted


def get_active_blacklist() -> list:
    """Повертає список всіх активних банів."""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_db_conn() as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM symbol_blacklist WHERE expires_at > ? ORDER BY loss_count DESC",
            (now_str,)
        )
        return [dict(row) for row in cursor.fetchall()]


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    init_db()

