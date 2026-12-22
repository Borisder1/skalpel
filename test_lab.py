import json
import sqlite3
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from strategy_lab import (Lab, M15, replay, excursions, realistic_rr, queue_demo, report, band)


def candles(n=32, start=0):
    return [[(start+i)*M15,100,100.5,99.5,100,5] for i in range(n)]


class Research(TestCase):
    def test_symmetric_collision(self):
        bars = candles()
        bars[0][2:4] = [105,95]
        for side, stop in [('LONG',99),('SHORT',101)]:
            for x in replay(bars,side,stop,cost=0).values():
                self.assertEqual(x['net_r'],-1)
                self.assertTrue(x['ambiguous'])

    def test_gap_and_cost(self):
        bars = candles()
        bars[1][1:5] = [98,98,97,98]
        self.assertEqual(replay(bars,'LONG',99,cost=0)['1.65']['net_r'],-2)
        self.assertLess(replay(bars,'LONG',99)['1.65']['net_r'],-2)
        bars[2][0] += 1
        with self.assertRaises(ValueError):
            replay(bars,'LONG',99)

    def test_exits(self):
        bars = candles()
        bars[0][2] = 100.9
        bars[1][1:5] = [100.8,100.8,99,100]
        tests = replay(bars,'LONG',99,cost=0)
        self.assertEqual(tests['0.75']['net_r'],.33)
        self.assertEqual(tests['1.65']['net_r'],-1)
        bars[0][2] = 105
        self.assertAlmostEqual(replay(bars,'LONG',99,cost=0)['1.65']['net_r'],3.135)

    def test_incomplete_edges(self):
        bars = candles(4)
        bars[0][2] = 150
        bars[-1][3] = 30
        result = excursions(bars,1,4*M15-1,'SHORT',100,101)
        self.assertEqual(result,dict(state='done',bars=2,mfe=.5,mae=-.5))
        self.assertEqual(excursions([],1,4*M15,'SHORT',100,101)['state'],'missing')
        self.assertEqual(excursions([],1,M15,'SHORT',100,101)['state'],'too_short')

    def test_room(self):
        bars = candles(192)
        for side,stop in [('LONG',99),('SHORT',101)]:
            r = realistic_rr(bars,side,100,stop,1,.3,3)
            self.assertEqual(r['binding'],'wall')
            self.assertLess(r['net_room_r'],.2)

    def test_restart_and_isolation(self):
        with tempfile.TemporaryDirectory() as root:
            ledger = Path(root)/'trades.db'
            db = sqlite3.connect(ledger)
            self.addCleanup(db.close)
            db.execute('CREATE TABLE trades(direction,quant_score,pnl,initial_risk,confirmed,status,opened_ms,id)')
            db.executemany('INSERT INTO trades VALUES(?,?,?,?,?,?,?,?)',
                           [('LONG',.9,-1,1,1,'LOSS',100,1),('LONG',.9,10,1,0,'VIRTUAL_WIN',1,2)])
            db.commit()
            seed = dict(side='LONG',birth='a',stop=99,atr=1,score=.9,pattern='X',regime='TREND')
            lab = Lab(root,ledger)
            for i in (0,0,32,33):
                Lab(root,ledger)._observe({'X':candles(200+i)}, {'X':seed}, {'X':'SCORE'},
                                          (199+i)*M15+1,3,4.8)
                with sqlite3.connect(lab.path) as con:
                    self.assertEqual(con.execute('SELECT state FROM samples').fetchall(),
                                     [('pending' if i<33 else 'done',)])
            groups = report(con,ledger)['groups']
            self.assertEqual(groups['demo/LONG/90+']['mean_r'],-1)
            self.assertEqual(groups['shadow/LONG/90+']['n'],1)
            self.assertEqual(groups['paired_room/with_volume/below_trigger']['n'],1)
            self.assertEqual(groups['paired_room/no_volume/below_trigger']['n'],1)
            self.assertEqual(db.execute('SELECT count(*) FROM trades').fetchone()[0],2)
            con.close()

    def test_queued_trade(self):
        with tempfile.TemporaryDirectory() as root:
            t = dict(symbol='X',opened_ms=1,direction='LONG',entry_price=100,stop_loss=99)
            queue_demo(root,t,[dict(orderId='a',updatedTime=5*M15)],['a'])
            lab = Lab(root,None)
            lab._observe({'X':candles(100)}, {}, {}, 99*M15,3,4.8)
            con = sqlite3.connect(lab.path)
            self.addCleanup(con.close)
            self.assertEqual(report(con)['demo_paths']['measured'],1)

    def test_score_edges(self):
        self.assertEqual([band(x) for x in [.69,.7,.8,.9,1]],['<70','70-79','80-89','90+','90+'])

    def test_lab_failure_isolated(self):
        with patch.object(Lab,'_observe',side_effect=sqlite3.OperationalError):
            Lab('.',None).observe({}, {}, {}, 0,3,4.8)

    def test_history_no_lookahead(self):
        from replay_lab import analyze
        bars = candles(226)
        args = (193*M15+2,200*M15,'LONG',100,99)
        before = analyze(bars,*args)
        bars[193][2] = 10000
        self.assertEqual(before,analyze(bars,*args))
        bars[-1][2] = 105
        after = analyze(bars,*args)
        self.assertEqual(before['room'],after['room'])
        self.assertNotEqual(before['shadow'],after['shadow'])

    def test_volume_level(self):
        bars = candles(192)
        bars[-1][2] = 100.25
        bars[-1][5] = 500
        self.assertEqual(realistic_rr(bars,'LONG',100,99,1)['binding'],'volume_level')

    def test_paired_room_both_sides(self):
        for side, stop in [('SHORT',101),('LONG',99)]:
            bars = candles(192)
            bars[-1][2:4] = [100.05,99.95]
            original = realistic_rr(bars,side,100,stop,1)
            bars[-1][5] = 100
            paired = realistic_rr(bars,side,100,stop,1)
            self.assertLess(paired['net_room_r'],0)
            self.assertGreater(paired['volume_drag_r'],0)
            self.assertEqual(paired['structural_room_r'],original['net_room_r'])
