"""Isolated demo runtime tests, no network or production data."""
import io
import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import bybit_bot as bot
import db_logger as db
import demo_monitor as dm
import render_check


class MonitorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"demo.db"
        setting = patch.object(db, "DB_PATH", str(self.path))
        setting.start()
        self.addCleanup(setting.stop)
        self.m = dm.Monitor()

    def trade(self, direction="LONG"):
        db.init_db()
        db.log_trade("BTC/USDT:USDT",direction,100,98 if direction=="LONG" else 102,
                     106,110,.5,1,order_id="oid",initial_qty=2,initial_risk=4.22,opened_ms=1000)
        return db.get_open_trades()[0]

    def test_snapshot_once(self):
        source = self.path.with_name("trades_history.db")
        with closing(sqlite3.connect(source)) as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("CREATE TABLE trades(id INTEGER PRIMARY KEY, symbol TEXT, status TEXT)")
            c.execute("INSERT INTO trades VALUES (1,'BTC','OPEN')")
            c.commit()
            db.prepare_demo()
            db.init_db()
            self.assertEqual(db.get_open_trades()[0]["symbol"],"BTC")
            with db.get_db_conn() as out:
                out.execute("UPDATE trades SET status='PENDING_RECONCILIATION'")
            db.prepare_demo()
            self.assertEqual(db.get_open_trades()[0]["status"],"PENDING_RECONCILIATION")
            self.assertEqual(c.execute("SELECT status FROM trades").fetchone()[0],"OPEN")

    def test_public_long(self):
        t = self.trade()
        self.m.track([t])
        for mark in ("97","106","NaN",""):
            self.m.event("public",{"topic":"tickers.BTCUSDT","data":{"markPrice":mark}})
        dm.observe(t,self.m.drain(t))
        dm.observe(t,[99,101])
        saved = db.get_open_trades()[0]
        self.assertEqual((saved["mae_r"],saved["mfe_r"],saved["observations"]),(-1.5,3.,4))
        self.assertEqual(self.m.drain(t),[])

    def test_short(self):
        t = self.trade("SHORT")
        dm.observe(t,[101,95])
        row = db.get_open_trades()[0]
        self.assertEqual((row["mae_r"], row["mfe_r"]),(-.5,2.5))

    def test_subscription(self):
        sock = Mock()
        sock.recv.side_effect = ['{"op":"auth","success":true}', '{"op":"subscribe","success":true}',
                                 '{"topic":"execution","data":[]}', ConnectionError()]
        with patch.object(dm.websocket,"create_connection",return_value=sock) as connect:
            with self.assertRaises(ConnectionError):
                self.m.connect("private","k","test-secret")
        self.assertEqual(connect.call_args.args[0],dm.PRIVATE)
        self.assertNotIn("test-secret",str(sock.send.call_args_list))
        self.assertEqual(json.loads(sock.send.call_args.args[0])["args"],["order","execution","position"])
        self.assertTrue(self.m.wake.is_set())
        sock.close.assert_called_once()

    def test_rejected_auth(self):
        sock = Mock()
        sock.recv.return_value = '{"op":"auth","success":false}'
        with patch.object(dm.websocket,"create_connection",return_value=sock), self.assertRaises(RuntimeError):
            self.m.connect("private","k","s")
        self.assertEqual(sock.send.call_count,1)
        self.assertNotEqual(self.m.state["private"],"online")

    def test_stale_guard(self):
        with patch.object(bot,"_supervisor",self.m):
            fn = Mock()
            self.m.ready = True
            self.m.last_sync = time.monotonic()-60
            bot.serialized_entry(fn)()
            fn.assert_not_called()
            self.m.last_sync = time.monotonic()
            bot.serialized_entry(fn)()
            fn.assert_called_once()

    def test_report(self):
        self.trade()
        with patch.dict("os.environ",{"RENDER_GIT_COMMIT":"abcd"}), redirect_stdout(io.StringIO()):
            self.assertEqual(render_check.check(self.path),1)
            dm.report("scanner",{"phase":"completed"})
            dm.report("risk",{"permitted":True,"dry_run":False})
            dm.report("supervisor",{"private":"online","public":"online","tracked":1,"synced":True,"commit":"abcd"})
            self.assertEqual(render_check.check(self.path),0)
            with db.get_db_conn() as c:
                c.execute("UPDATE runtime SET updated=0 WHERE name='supervisor'")
            self.assertEqual(render_check.check(self.path),1)

    def test_ccxt_demo(self):
        with patch.object(bot.ccxt.bybit,"load_time_difference",return_value=0):
            ex = bot.init_bybit({"use_demo":True})
        self.assertIn("api-demo.", ex.urls["api"]["private"])

    def test_no_live(self):
        with self.assertRaises(RuntimeError):
            bot.init_bybit({"use_demo":False,"base_url":"https://api.bybit.com"})

    def test_rest_observations(self):
        self.trade()
        ex = Mock()
        ex.price_to_precision.side_effect = lambda symbol,price: str(price)
        ex.fetch_positions.return_value=[dict(symbol="BTC/USDT:USDT", side="long",contracts=2,
                                              markPrice=101.,entryPrice=100,stopLossPrice=98)]
        with patch.object(bot,"_supervisor",self.m):
            self.assertTrue(bot.sync_open_trades(ex,{},include_virtual=False))
        self.assertEqual(db.get_open_trades()[0]["mfe_r"],.5)
        ex.create_order.assert_not_called()


if __name__ == "__main__":
    unittest.main()
