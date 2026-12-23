"""Offline regression tests. Run python -X utf8 -m unittest -v verify_v17_1."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd
import bybit_bot as bot
import db_logger as db
import execution as engine
import racer_core
import quant_engine as quant


class Safety(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for obj, key, value in [(db, "DB_PATH", str(Path(tmp.name) / "test.db")),
                                (bot, "get_or_init_capital_pool", lambda cfg: {"pool_epoch_ts":"2000"}),
                                (bot, "send_telegram_message", Mock()),
                                (bot, "send_position_closed", Mock()), (bot, "record_trade", Mock()),
                                (bot, "send_tp1_notification", Mock())]:
            p = patch.object(obj, key, value)
            p.start()
            self.addCleanup(p.stop)
        db.init_db()
        self.ex = Mock()
        self.ex.price_to_precision.side_effect = lambda s, v: round(v, 4)
        self.ex.amount_to_precision.side_effect = lambda s, v: round(v, 5)
        self.ex.fetch_positions.return_value = []
        self.ex.create_order.return_value = {"id":"cut"}
        self.ex.fetch_order.return_value = dict(id="cut", status="closed", filled=70)
        self.args = dict(symbol="X", direction="LONG", sl=99., tp1=103., tp2=104.8, fib=.5, sl_mult=1.)
        self.pos = dict(symbol="X", contracts=100., side="long", markPrice=103.1, stopLossPrice=99., entryPrice=100.)
        self.record = dict(createdTime="60001", side="Sell", avgEntryPrice="100", orderId="exit",
                           closedSize="100", closedPnl="25", avgExitPrice="100.25")
        bot.last_order_times.clear()

    def trade(self, virtual=False):
        db.log_trade(**self.args, order_id="VIRTUAL_X" if virtual else "test", entry=100.,
                     initial_qty=100., initial_risk=111., opened_ms=60000)
        return db.get_open_trades()[0]

    def test_migration(self):
        self.trade()
        db.init_db()
        self.assertEqual(len(db.get_open_trades()), 1)

    def test_jump_long_short(self):
        t = self.trade()
        for sign in [1, -1]:
            t.update(direction="LONG" if sign == 1 else "SHORT", stop_loss=100-sign, take_profit_1=100+3*sign)
            self.pos.update(markPrice=100+sign*3.1, stopLossPrice=100-sign)
            def stop(*args):
                self.pos["stopLossPrice"] = args[-1]
            refresh = Mock(side_effect=[self.pos, dict(self.pos, contracts=30, stopLossPrice=100+sign*1.85)])
            self.assertEqual(engine.advance(self.ex, t, self.pos, refresh, stop), 2)
            kw = self.ex.create_order.call_args.kwargs
            self.assertEqual(kw["amount"], 70)
            self.assertTrue(kw["params"]["reduceOnly"])
            self.assertEqual(kw["side"], "sell" if sign == 1 else "buy")
        self.assertEqual(self.ex.create_order.call_count, 2)

    def test_stop_failure(self):
        with self.assertRaises(RuntimeError):
            engine.advance(self.ex, self.trade(), self.pos, lambda:self.pos, Mock(return_value=None))
        self.ex.create_order.assert_not_called()
        self.assertEqual(db.get_open_trades()[0]["breakeven_activated"], 0)

    def test_incremental_reduction(self):
        t = self.trade()
        self.pos.update(contracts=70, stopLossPrice=101.85)
        self.ex.fetch_order.return_value["filled"] = 40
        engine.advance(self.ex, t, self.pos, lambda:dict(self.pos, contracts=30), Mock())
        self.assertEqual(self.ex.create_order.call_args.kwargs["amount"], 40)

    def test_partial_fill(self):
        self.pos.update(stopLossPrice=101.85)
        self.ex.fetch_order.return_value.update(filled=10, status="canceled")
        engine.advance(self.ex, self.trade(), self.pos, lambda:dict(self.pos, contracts=90), Mock())
        self.assertEqual(db.get_open_trades()[0]["breakeven_activated"], 0)

    def test_timeout_restart(self):
        t = self.trade()
        self.pos["stopLossPrice"] = 101.85
        self.ex.create_order.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            engine.advance(self.ex, t, self.pos, lambda:self.pos, Mock())
        db.init_db()
        engine.advance(self.ex, t, self.pos, lambda:self.pos, Mock())
        self.ex.create_order.assert_called_once()
        self.assertFalse(engine.allowed({}, 30000))
        self.ex.market.return_value = {"id":"X"}
        self.ex.private_get_v5_order_history.return_value = {"result":{"list":[{"orderLinkId":engine.pending("X")[0]}]}}
        self.ex.parse_order.return_value = dict(id="a", status="closed", filled=70)
        engine.resolve(self.ex, "X")
        self.assertIsNone(engine.pending("X"))
        with self.assertRaises(RuntimeError):
            engine.advance(self.ex, db.get_open_trades()[0], self.pos, lambda:self.pos, Mock())
        self.ex.create_order.assert_called_once()

    def test_confirmed_entry(self):
        self.ex.fetch_order.return_value.update(average=100.25, timestamp=60000)
        args = dict(self.args, kind="entry")
        engine.submit(self.ex, args.pop("symbol"), "buy", 70, args)
        t = db.get_open_trades()[0]
        self.assertEqual(t["entry_price"], 100.25)
        self.assertAlmostEqual(t["initial_risk"], 70 * (1.25 + .0011*100.25))

    def test_unconfirmed_entry(self):
        self.ex.fetch_order.return_value["status"] = "open"
        engine.submit(self.ex, "X", "buy", 70, {"kind":"entry"})
        self.assertTrue(engine.pending("X"))
        self.assertFalse(db.get_open_trades())

    def test_daily_restart(self):
        self.assertTrue(engine.allowed({}, 30000, "a"))
        db.init_db()
        self.assertFalse(engine.allowed({}, 28800, "a"))
        self.assertFalse(engine.allowed({}, 29900, "a"))
        self.assertTrue(engine.allowed({}, 29900, "b"))
        self.assertFalse(engine.allowed({}, 26399, "c"))

    def test_balance(self):
        self.assertEqual(bot.get_trading_pool_state({}, [self.pos], 0)["pool_free_usdt"], 0)
        self.assertAlmostEqual(bot.get_trading_pool_state({}, [self.pos])["pool_free_usdt"], 26666.67)
        with patch.object(db,"get_db_conn",side_effect=RuntimeError), self.assertRaises(RuntimeError):
            bot.get_trading_pool_state({})

    def test_virtual_replay(self):
        t = self.trade(True)
        t["opened_ms"] = 60000
        rows = [[60000,100,100.5,99.8],[120000,100,101.8,100.4]]
        self.assertEqual(engine.replay(t, rows, 180000), (1,None))
        t["breakeven_activated"] = 1
        self.assertEqual(engine.replay(t, rows, 180000), (1,None))
        rows.append([180000,101,101.4,100.1])
        self.assertEqual(engine.replay(t, rows, 200000), (1,None))
        self.assertAlmostEqual(engine.replay(t, rows, 240000)[1], 49)
        with self.assertRaises(ValueError):
            engine.replay(t, rows[1:], 240000)

    def test_virtual_stop_first(self):
        self.assertAlmostEqual(engine.replay(self.trade(), [[60000,100,106,98]],120000)[1], -111)

    def test_exchange_only(self):
        t = self.trade()
        with patch.object(bot, "fetch_closed_pnl_bybit", return_value=[]) as api:
            self.assertFalse(bot.sync_open_trades(self.ex, {}))
            self.assertEqual(db.get_open_trades()[0]["status"],"PENDING_RECONCILIATION")
            self.assertFalse(engine.allowed({},30000))
            api.return_value=[self.record, self.record]
            self.assertTrue(bot.sync_open_trades(self.ex, {}))
            self.assertTrue(bot.sync_open_trades(self.ex, {}))
        bot.record_trade.assert_called_once()
        self.assertEqual(bot.get_trading_pool_state({})["pool_realized_pnl"],25)

    def test_unmatched(self):
        t = self.trade()
        for k,v in [("side","Buy"),("closedSize",30),("createdTime",50000),("avgEntryPrice",99)]:
            self.assertIsNone(engine.match_closed(t,[dict(self.record,**{k:v})],100))

    def enter(self, free=30000, hour=12, minimum=0):
        self.ex.fetch_balance.return_value = {"USDT":{"free":free, "total":30000}}
        self.ex.fetch_open_orders.return_value = []
        self.ex.fetch_order_book.return_value = dict(bids=[[99.99,100]], asks=[[100,100]])
        self.ex.market.return_value = {"limits":{"amount":{"min":minimum}}}
        self.ex.amount_to_precision.side_effect = lambda s,v: int(v)
        self.ex.fetch_order.return_value.update(average=100., filled=81, timestamp=60000)
        with patch.object(bot, "datetime") as clock, patch("news_oracle.check_macro_volatility_window",return_value={"in_danger_zone":False}):
            clock.now.return_value = datetime(2026,1,1,hour)
            return bot.execute_demo_order(self.ex,"X","LONG",100,99,103,104.8,.30,
                config={"dry_run":False,"use_demo":True},factors={"a":1},score=.88)

    def test_enter_to_exit(self):
        order = self.enter()
        self.assertIsNotNone(order)
        self.assertEqual(self.ex.create_order.call_args.kwargs["amount"],81)
        self.assertAlmostEqual(order["_risk"],89.91)
        self.ex.fetch_positions.return_value = [dict(self.pos, contracts=81, markPrice=100.1)]
        self.assertTrue(bot.sync_open_trades(self.ex, {}))
        self.ex.fetch_positions.return_value = []
        with patch.object(bot, "fetch_closed_pnl_bybit", return_value=[dict(self.record,closedSize="81")]):
            self.assertTrue(bot.sync_open_trades(self.ex, {}))
        self.assertEqual(db.get_open_trades(),[])
        bot.record_trade.assert_called_once()

    def test_no_margin_or_night(self):
        for kwargs in ({"free":0},{"hour":18},{"hour":2},{"minimum":100}):
            self.assertIsNone(self.enter(**kwargs))
        self.ex.create_order.assert_not_called()

    def test_partial_pnl(self):
        self.trade()
        self.ex.fetch_positions.return_value = [dict(self.pos, contracts=70, markPrice=100.5)]
        with patch.object(bot,"fetch_closed_pnl_bybit",return_value=[dict(self.record,closedSize="30")]):
            self.assertTrue(bot.sync_open_trades(self.ex, {}))
            self.assertEqual(bot.get_trading_pool_state({})["pool_realized_pnl"],25)
        self.ex.fetch_positions.return_value = []
        with patch.object(bot,"fetch_closed_pnl_bybit",return_value=[self.record]):
            self.assertTrue(bot.sync_open_trades(self.ex, {}))
            self.assertEqual(bot.get_trading_pool_state({})["pool_realized_pnl"],25)

    def test_no_snapshot(self):
        self.trade()
        self.ex.fetch_positions.return_value=None
        with self.assertRaises(RuntimeError):
            bot.sync_open_trades(self.ex,{})
        self.assertEqual(db.get_open_trades()[0]["status"],"OPEN")

    def test_gap_touch(self):
        high,low,close = [10,11,14,13,13],[9,10,12,11,11],[10,10,13,12,12]
        self.assertTrue(racer_core.gap_retest(high,low,close,3,1))
        self.assertFalse(racer_core.gap_retest(high,low,close,4,1))
        low[3]=12.1
        self.assertFalse(racer_core.gap_retest(high,low,close,3,1))

    def test_targets(self):
        for adx in [15,22,32]:
            self.assertEqual(bot.calc_dynamic_tp("LONG",100,99,adx,1,True)[:2],(103,104.8))
            self.assertEqual(bot.calc_dynamic_tp("SHORT",100,101,adx,1,True)[:2],(97,95.2))

    def test_invalid_training(self):
        with self.assertRaises(ValueError):
            quant.learn_from_trade({}, "LOSS", -90, initial_risk=0)


    def test_learning(self):
        for risk,virtual in [(72,True),(98,False)]:
            with patch.object(quant,"_load_model_state",return_value=(quant.DEFAULT_WEIGHTS.copy(),0,{})), patch.object(quant,"_save_weights") as save:
                quant.learn_from_trade({}, "LOSS", -risk, virtual, initial_risk=risk)
                self.assertAlmostEqual(save.call_args.args[1]["avg_r_ema"], -.032 if virtual else -.08)

    def test_fvg_expires(self):
        frame = pd.DataFrame({"timestamp":pd.date_range("2026-01-01", periods=160, freq="15min", tz="UTC"),
                              "open":100., "high":101., "low":99., "close":100.1, "volume":100.})
        frame.loc[100:,["open","high","low","close"]] += 5
        bars = racer_core.analyze_racer(frame, frame.iloc[::16], {})
        self.assertGreater(bars[101].fvg_size_atr,0)
        self.assertEqual(bars[-1].fvg_size_atr,0)


if __name__ == "__main__":
    unittest.main()
