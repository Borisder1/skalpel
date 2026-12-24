"""Bybit demo event stream. No order placement or credentials in diagnostics."""
import hashlib
import hmac
import json
import math
import os
import threading
import time

import websocket

import db_logger as db

VERSION = "20.0"
PRIVATE = "wss://stream-demo.bybit.com/v5/private"
PUBLIC = "wss://stream.bybit.com/v5/public/linear"


def migrate(c):
    fields = {r[1] for r in c.execute("PRAGMA table_info(trades)")}
    for name, kind in (("mae_r", "REAL"), ("mfe_r", "REAL"), ("observations", "INTEGER DEFAULT 0")):
        if name not in fields:
            c.execute(f"ALTER TABLE trades ADD COLUMN {name} {kind}")
    c.execute("CREATE TABLE IF NOT EXISTS runtime (name TEXT PRIMARY KEY, value TEXT, updated REAL)")


def report(name, value):
    with db.get_db_conn() as c:
        c.execute("INSERT OR REPLACE INTO runtime VALUES(?,?,?)",
                  (name, json.dumps(value, allow_nan=False), time.time()))


def observe(trade, prices):
    """Signed mark-price excursion in units of original entry-to-stop distance."""
    entry = trade["entry_price"]
    unit = abs(entry - trade["stop_loss"])
    sign = 1 if trade["direction"] == "LONG" else -1
    if not unit:
        return
    values = [sign * (p - entry) / unit for p in prices if p > 0 and math.isfinite(p)]
    if not values:
        return
    with db.get_db_conn() as c:
        c.execute("""UPDATE trades SET mae_r=min(coalesce(mae_r,0),?),
            mfe_r=max(coalesce(mfe_r,0),?), observations=observations+?
            WHERE id=? AND status IN ('OPEN','PENDING_RECONCILIATION')""",
                  (min(values), max(values), len(values), trade["id"]))


def auth(key, secret):
    expires = int(time.time() * 1000) + 10000
    signature = hmac.new(secret.encode(), f"GET/realtime{expires}".encode(), hashlib.sha256).hexdigest()
    return {"op":"auth", "args":[key, expires, signature]}


class Monitor:
    def __init__(self):
        self.wake = threading.Event()
        self.lock = threading.Lock()
        self.targets = {}
        self.samples = {}
        self.state = {"private":"starting", "public":"idle"}
        self.last_sync = 0
        self.ready = False

    def track(self, trades):
        with self.lock:
            self.targets = {t["symbol"].split(":")[0].replace("/", ""):t["id"]
                            for t in trades if t["status"] == "OPEN"}
            active = set(self.targets.values())
            self.samples = {k:v for k,v in self.samples.items() if k in active}

    def drain(self, trade):
        with self.lock:
            return self.samples.pop(trade["id"], [])

    def event(self, channel, msg):
        topic = msg.get("topic", "")
        if channel == "private" and topic in ("execution", "order", "position"):
            self.wake.set()
        if channel == "public" and topic.startswith("tickers."):
            price = float(msg.get("data", {}).get("markPrice") or 0)
            if not price > 0 or not math.isfinite(price):
                return
            with self.lock:
                ident = self.targets.get(topic.split(".", 1)[1])
                if ident is not None:
                    samples = self.samples.setdefault(ident, [])
                    if len(samples) >= 500:
                        samples[:] = [min(samples), max(samples)]
                    samples.append(price)

    def connect(self, channel, key, secret):
        private = channel == "private"
        sock = websocket.create_connection(PRIVATE if private else PUBLIC, timeout=8, redirect_limit=0)
        try:
            sock.settimeout(1)
            if private:
                sock.send(json.dumps(auth(key, secret)))
            subscribed = set()
            last = ping = started = time.monotonic()
            self.state[channel] = "connecting"
            while True:
                now = time.monotonic()
                if now - last > 40 or (self.state[channel] == "connecting" and now-started > 15):
                    raise TimeoutError
                if now - ping > 15:
                    sock.send('{"op":"ping"}')
                    ping = now
                if not private:
                    with self.lock:
                        desired = {"tickers."+sym for sym in self.targets}
                    if not desired:
                        self.state[channel] = "idle"
                        return
                    for op, args in (("unsubscribe", subscribed-desired), ("subscribe", desired-subscribed)):
                        if args:
                            sock.send(json.dumps({"op":op, "args":sorted(args)}))
                    subscribed = desired
                try:
                    msg = json.loads(sock.recv())
                except websocket.WebSocketTimeoutException:
                    continue
                last = time.monotonic()
                if msg.get("success") is False:
                    raise RuntimeError("WS request failed")
                if msg.get("op") == "auth" and private and msg.get("success"):
                    sock.send(json.dumps({"op":"subscribe","args":["order","execution","position"]}))
                elif msg.get("op") == "subscribe" and msg.get("success"):
                    self.state[channel] = "online"
                    self.wake.set()
                else:
                    self.event(channel, msg)
        finally:
            sock.close()

    def stream(self, channel, key="", secret=""):
        delay = 1
        while True:
            if channel == "public" and not self.targets:
                self.state[channel] = "idle"
                time.sleep(1)
                continue
            start = time.monotonic()
            try:
                self.connect(channel, key, secret)
            except Exception as exc:
                self.state[channel] = "retry:"+type(exc).__name__
                self.wake.set()
                delay = 1 if time.monotonic()-start > 60 else min(30, delay*2)
                time.sleep(delay)

    def run(self, reconcile):
        while True:
            self.wake.clear()
            try:
                ok = bool(reconcile())
                self.last_sync = time.monotonic()
                self.ready = ok
                report("supervisor", dict(self.state, synced=ok, tracked=len(self.targets),
                                          version=VERSION, commit=os.getenv("RENDER_GIT_COMMIT","local")[:12]))
            except Exception as exc:
                self.ready = False
                print("Demo supervisor blocked", type(exc).__name__)
                try:
                    report("supervisor", dict(self.state, synced=False, error=type(exc).__name__))
                except Exception:
                    pass
            time.sleep(1)
            self.wake.wait(4 if self.targets else 14)

    def start(self, exchange, reconcile):
        for fn, args in ((self.run,(reconcile,)), (self.stream,("public",)),
                         (self.stream,("private",exchange.apiKey,exchange.secret))):
            threading.Thread(target=fn, args=args, daemon=True).start()
