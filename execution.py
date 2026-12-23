"""Durable order intents and deterministic, isolated virtual fills (linear USDT)."""
import json
import math
import uuid
from datetime import datetime, timezone

import db_logger as db
from fill_metrics import fill_metrics


def migrate(conn):
    columns = {r[1] for r in conn.execute("PRAGMA table_info(trades)")}
    for name, kind in (("initial_qty", "REAL"), ("initial_risk", "REAL"),
                       ("opened_ms", "INTEGER"), ("partial_pnl", "REAL DEFAULT 0"),
                       ("expected_max_qty", "REAL"), ("confirmed", "INTEGER DEFAULT 0"), ("close_ids", "TEXT")):
        if name not in columns:
            conn.execute(f"ALTER TABLE trades ADD COLUMN {name} {kind}")
    conn.execute("""CREATE TABLE IF NOT EXISTS risk_days(
        pool TEXT, day TEXT, equity REAL, halted INTEGER DEFAULT 0, PRIMARY KEY(pool,day))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS intents(
        link TEXT PRIMARY KEY, symbol TEXT UNIQUE, payload TEXT NOT NULL, oid TEXT)""")


def allowed(cfg, equity, day=None):
    if not math.isfinite(equity):
        return False
    key = (cfg.get("pool_reset_id", "V17_0_30K_POOL"),
           day or datetime.now(timezone.utc).date().isoformat())
    with db.get_db_conn() as c:
        c.execute("INSERT OR IGNORE INTO risk_days(pool,day,equity) VALUES (?,?,?)", (*key, equity))
        start, halted = c.execute("SELECT equity,halted FROM risk_days WHERE pool=? AND day=?", key).fetchone()
        limit = float(cfg.get("max_daily_loss_pct", 4))
        capital = float(cfg.get("allocated_capital_usd", 30000))
        if (halted or equity <= 0 or equity <= start * (1 - limit / 100)
                or equity <= capital * (1 - float(cfg.get("max_session_drawdown_pct", 12)) / 100)):
            c.execute("UPDATE risk_days SET halted=1 WHERE pool=? AND day=?", key)
            return False
        return not c.execute("""SELECT 1 FROM intents UNION ALL SELECT 1 FROM trades
            WHERE status='PENDING_RECONCILIATION' LIMIT 1""").fetchone()


def submit(ex, symbol, side, qty, payload, params=None, *, limit_price=None):
    """Persist before sending. A timeout is not permission to send again."""
    link = "sk" + uuid.uuid4().hex
    with db.get_db_conn() as c:
        c.execute("INSERT INTO intents(link,symbol,payload) VALUES(?,?,?)",
                  (link, symbol, json.dumps(db._sanitize_for_json(payload), allow_nan=False)))
    args = dict(params or {}, orderLinkId=link)
    if payload["kind"] != "entry":
        args["reduceOnly"] = True
    try:
        if limit_price is None:
            order = ex.create_order(symbol=symbol, type="market", side=side, amount=qty, params=args)
        else:
            order = ex.create_order(symbol=symbol, type="limit", price=limit_price,
                                    side=side, amount=qty, params=args)
    except Exception as exc:
        # Only a definitive exchange refusal can release this intent. Never retry a timeout.
        if limit_price is not None and '"retCode":110126,' in str(exc).replace(" ", ""):
            with db.get_db_conn() as c:
                c.execute("DELETE FROM intents WHERE link=? AND oid IS NULL",(link,))
            raise PermissionError("TradFi agreement required (110126)") from exc
        raise
    if order and order.get("id"):
        with db.get_db_conn() as c:
            c.execute("UPDATE intents SET oid=? WHERE link=?", (order["id"], link))
    return resolve(ex, symbol)


def pending(symbol):
    with db.get_db_conn() as c:
        return c.execute("SELECT link,payload,oid FROM intents WHERE symbol=?", (symbol,)).fetchone()


def resolve(ex, symbol):
    row = pending(symbol)
    if not row:
        return None
    link, raw, oid = row
    data = json.loads(raw)
    if oid:
        order = ex.fetch_order(oid, symbol, params={"acknowledged": True})
        if str(order.get("id")) != oid:
            return None
    else:
        market = ex.market(symbol)
        response = ex.private_get_v5_order_history({
            "category": "linear", "symbol": market["id"], "orderLinkId": link})
        matches = response["result"]["list"]
        order = next((ex.parse_order(o, market) for o in matches if o.get("orderLinkId") == link), None)
    if not order or order.get("status") not in ("closed", "canceled", "rejected", "expired"):
        return None
    if order.get("filled") is None:
        return None
    qty = float(order["filled"])
    if not math.isfinite(qty) or qty < 0 or (not qty and order["status"] == "closed"):
        return None
    with db.get_db_conn() as c:
        if not c.execute("DELETE FROM intents WHERE link=?", (link,)).rowcount:
            return None
        if not qty:
            return None
        kind = data.pop("kind")
        if kind == "reduce":
            c.execute("UPDATE trades SET expected_max_qty=? WHERE order_id=?",
                      (max(0., data["before"] - qty), data["entry_id"]))
        if kind == "entry":
            price = float(order["average"])
            if not order.get("id") or not math.isfinite(price) or price <= 0:
                raise ValueError("Invalid execution")
            risk = qty * (abs(price - data["sl"]) + price * .0011)
            fee = order.get('fee')
            if isinstance(fee,dict) and fee.get('currency')=='USDT' and isinstance(data.get('factors_snapshot'),dict):
                try:
                    value = float(fee['cost'])
                    if math.isfinite(value):
                        data['factors_snapshot']['_entry_fee_usdt'] = value
                except (KeyError,ValueError,TypeError,OverflowError):
                    pass
            db.log_trade(symbol=symbol, entry=price, order_id=order["id"], initial_qty=qty,
                         initial_risk=risk, opened_ms=int(order["timestamp"]), conn=c, **data)
    if kind == "entry":
        log_event("entry", symbol, data["direction"], int(order["timestamp"]), filled=qty, average=price,
                  **fill_metrics(data, price))
    return order


def size(pos):
    return float(pos.get("contracts") or pos.get("info", {}).get("size") or 0)


def verified_stop(pos, direction, target):
    stop = float(pos.get("stopLossPrice") or pos.get("stopLoss") or pos.get("info", {}).get("stopLoss") or 0)
    return stop > 0 and (stop >= target if direction == "LONG" else stop <= target)


def advance(ex, t, pos, refresh, set_stop, trigger=1.65):
    """Use cumulative targets, so skipped levels and partial fills are safe."""
    symbol, direction = t["symbol"], t["direction"]
    sign = 1 if direction == "LONG" else -1
    entry, sl = t["entry_price"], t["stop_loss"]
    unit = abs(entry - sl)
    initial = t["initial_qty"]
    if not initial or not unit or size(pos) > initial or pending(symbol):
        return
    if t.get("expected_max_qty") is not None and size(pos) > t["expected_max_qty"] + initial * 1e-10:
        raise RuntimeError("Position has not caught up with confirmed fill")
    stage = t["breakeven_activated"] or 0
    mark = float(pos.get("markPrice") or pos.get("info", {}).get("markPrice") or 0)
    if mark <= 0:
        return
    rr = sign * (mark - entry) / unit
    if sign * (mark - t["take_profit_1"]) >= 0 or stage == 2:
        goal, fraction, lock = 2, .30, 1.85
    elif rr >= 2.30 or stage == 15:
        goal, fraction, lock = 15, .70, 1.25
    elif rr >= trigger or stage == 1:
        goal, fraction, lock = 1, .70, .15
    else:
        goal, fraction, lock = 0, 1., -1
    target = float(ex.price_to_precision(symbol, entry + sign * lock * unit))
    if not verified_stop(pos, direction, target):
        set_stop(ex, symbol, direction, target)
        pos = refresh()
        if not pos or not verified_stop(pos, direction, target):
            raise RuntimeError(f"{symbol} stop not confirmed")
    if goal == stage:
        return
    # Round the cumulative cut down to a tradable lot. Never round up.
    cumulative = float(ex.amount_to_precision(symbol, round(initial * (1 - fraction), 12)))
    if cumulative <= 0 or cumulative > initial * (1 - fraction) + initial * 1e-10:
        raise RuntimeError("Invalid reduction quantity")
    remain = initial - cumulative
    excess = size(pos) - remain
    if excess > initial * 1e-10:
        cut = float(ex.amount_to_precision(symbol, round(excess, 12)))
        if cut <= 0 or cut > excess + initial * 1e-10:
            return
        if not submit(ex, symbol, "sell" if sign == 1 else "buy", cut, {
                "kind": "reduce", "before": size(pos), "entry_id": t["order_id"]}):
            return
        pos = refresh()
        if not pos or not verified_stop(pos, direction, target):
            return
        if size(pos) - remain > initial * 1e-10:
            return
    db.update_breakeven_status(symbol=symbol, order_id=t["order_id"], status=goal)
    return goal


def replay(t, rows, now_ms):
    """Full replay from original state. Only complete minutes strictly after entry.
    Stop first on ambiguous candles. New stops apply from the next candle."""
    start = ((t["opened_ms"] + 59999) // 60000) * 60000
    end = min(now_ms // 60000 * 60000, start + 480 * 60000)
    candles = {int(r[0]): r for r in rows}
    sign = 1 if t["direction"] == "LONG" else -1
    entry = t["entry_price"]
    unit = abs(entry - t["stop_loss"])
    qty = t["initial_qty"]
    tp1, tp2 = [sign * (t[k] - entry) / unit for k in ("take_profit_1", "take_profit_2")]
    stop, stage, realized, remaining = -1., 0, 0., 1.
    for ts in range(start, end, 60000):
        if ts not in candles:
            raise ValueError("incomplete virtual history")
        high, low = map(float, candles[ts][2:4])
        if not 0 < low <= high or not math.isfinite(high):
            raise ValueError("bad candle")
        worst, best = sorted(sign * (p - entry) / unit for p in (low, high))
        if worst <= stop:
            realized += remaining * stop
            break
        if best >= 1.65 and stage == 0:
            realized, remaining, stop, stage = .30 * 1.65, .70, .15, 1
        if best >= 2.30 and stage == 1:
            stop, stage = 1.25, 15
        if best >= tp1 and stage != 2:
            realized, remaining, stop, stage = realized + .40 * tp1, .30, 1.85, 2
        if best >= tp2:
            realized += remaining * tp2
            break
    else:
        return stage, None
    return stage, qty * (realized * unit - entry * .0011)


def match_closed(t, records, closed_qty):
    """Require the exact closed quantity, side, entry basis and unique execution order IDs."""
    side = "Sell" if t["direction"] == "LONG" else "Buy"
    matches = {}
    for r in records:
        if int(r["createdTime"]) < t["opened_ms"] or r["side"] != side:
            continue
        if not math.isclose(float(r["avgEntryPrice"]), t["entry_price"], rel_tol=1e-6):
            continue
        if not r.get("orderId"):
            return None
        matches[r["orderId"]] = r
    total = sum(float(r["closedSize"]) for r in matches.values())
    if not matches or not math.isclose(total, closed_qty, rel_tol=1e-8):
        return None
    pnl = sum(float(r["closedPnl"]) for r in matches.values())
    price = sum(float(r["avgExitPrice"]) * float(r["closedSize"]) for r in matches.values()) / total
    if not math.isfinite(pnl) or not math.isfinite(price):
        return None
    return pnl, price, sorted(matches)


def log_event(event, symbol, direction, opened_ms, **metrics):
    """Post-commit telemetry only. Never log the full exchange response."""
    try:
        fields = {k: float(v) for k, v in metrics.items() if k in {"filled", "average", "pnl_usdt",
                  "fill_tp1_r", "fill_tp2_r", "plan_tp1_r", "plan_tp2_r", "adverse_bps", "quote_to_fill_bps"}}
        print("BYBIT_DEMO_EVENT", json.dumps(dict(event=event, symbol=symbol, direction=direction,
              opened_ms=opened_ms, **fields), allow_nan=False))
    except Exception:
        # A logging failure must never trigger order resubmission.
        pass
