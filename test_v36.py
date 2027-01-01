import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import lab36
import public31
import sweep36 as s
import telegram25 as tg

T = s.DAY
D = s.STEP


def sample():
    rows = [(T+(i-24)*D,100,101,99,100,40) for i in range(24+96)]
    rows[24] = (T,100,100.5,98,100,10)
    rows[25] = (T+D,100,102,99,101,10)
    rows[26] = (T+2*D,101,102,99,102,10)
    return rows


def replay(rows, flow=None):
    return list(s.observe('BTCUSDT',rows,T,T+s.DAY,flow or {}))


class Sweep(unittest.TestCase):
    def test_decision_clock_and_mirror(self):
        rows = sample()
        for side in (1,-1):
            t,sym,direction,moves,arms = replay(rows)[0]
            self.assertEqual((t,direction),(T+D,side))
            self.assertEqual(moves,[0,0])
            self.assertEqual(arms['early'][3]['price'],0)
            self.assertLess(arms['confirm'][3]['price'],0)
            self.assertEqual(arms['delay'][3]['price'],0)
            self.assertIs(arms['fib'],arms['confirm'])
            rows = [(t,200-o,200-l,200-h,200-c,v) for t,o,h,l,c,v in rows]

    def test_must_recover_and_one_wick_only(self):
        rows = sample()
        for h,c in [(102,100),(100.5,99)]:
            rows[24]=(T,100,h,98,c,10)
            self.assertIsNone(s.cue(rows,24))

    def test_no_future_confirmation_and_stop_precedence(self):
        rows = sample()
        rows[25]=(T+D,100,120,97,102,20)
        arms=replay(rows)[0][-1]
        self.assertEqual(list(arms),['early'])
        self.assertTrue(arms['early'][2]['tie'])
        self.assertAlmostEqual(arms['early'][2]['net'],-1)
        rows=sample()
        rows[26]=(T+2*D,101,102,95,100,10)
        self.assertNotIn('delay',replay(rows)[0][-1])

    def test_decision_not_affected_by_future_target(self):
        a,b=sample(),sample()
        b[29]=(b[29][0],100,120,99,100,20)
        first,second=replay(a)[0][-1],replay(b)[0][-1]
        self.assertEqual(first.keys(),second.keys())
        for mode in ('early','confirm'):
            result = second[mode][3]
            self.assertAlmostEqual(result['price_r'],3)
            self.assertLess(result['price'],result['price_r'])
            self.assertAlmostEqual(result['net']+result['fee'],result['price'])
        self.assertNotEqual(first['confirm'][3],second['confirm'][3])

    def test_reserved_before_filter_and_boundary(self):
        rows=sample()
        rows[25]=(T+D,100,101,99,100,10)
        for i in (27,56,89):
            rows[i]=(rows[i][0],100,101,90-i/10,100,10)
        events=replay(rows)
        self.assertEqual([x[0] for x in events],[T+D,T+33*D])
        self.assertNotIn('confirm',events[0][-1])

    def test_coverage(self):
        for i in (0,26,-1):
            rows=sample()
            rows.pop(i)
            with self.assertRaises(ValueError):
                replay(rows)

    def test_delta_matched_zero_vs_missing(self):
        for val,n,delta in [(None,0,0),(0,1,0),(-.1,1,0),(.1,1,1)]:
            report=s.summarize(replay(sample(),{('BTCUSDT',T+D):val}))
            self.assertEqual(report['arms']['matched3']['n'],n)
            self.assertEqual(report['arms']['delta3']['n'],delta)
            self.assertEqual(report['arms']['delta3']['per'] is None,not n)

    def test_skipped_early_trade_is_not_a_paired_fill(self):
        rows=sample()
        rows[26]=(T+2*D,101,103,97,100,20)
        result=s.summarize(replay(rows))['contrasts']
        self.assertEqual(result['delay-paired']['n'],0)
        self.assertIsNone(result['delay-paired']['mean'])
        self.assertAlmostEqual(result['delay-confirm']['mean'],1)
        self.assertEqual(result['confirm-paired']['n'],1)

    def test_thresholds(self):
        rows=sample()
        rows[24]=(T,100,100.5,98,99.54,10)
        arms=replay(rows)[0][-1]
        self.assertIn('p60',arms)
        self.assertNotIn('fib',arms)
        self.assertNotIn('p65',arms)

    def test_day_cluster_keeps_pairs_together(self):
        self.assertIsNone(s.clustered([(0,2)]*100)['ci'])
        self.assertEqual(s.clustered([(T*i,x) for i in range(10) for x in (2,-1)])['ci'],[.5,.5])

    def test_m5_only_after_ten_minutes(self):
        rows=[(T+i*60000,100,101,99,100) for i in range(480)]
        rows[9]=(rows[9][0],100,103,99,102)
        rows[10]=(rows[10][0],102,103,99,100)
        ctx={'atr':2,'entry21':dict(confirmed=True,asof=T-D)}
        a=s.m5_study(rows,'LONG',98,ctx,{})
        self.assertEqual(len(a),8)
        self.assertEqual(a['market3']['price'],0)
        self.assertLess(a['confirm3']['price'],0)
        ctx['entry21']['asof']=T
        self.assertFalse(s.m5_study(rows,'LONG',98,ctx,{}))
        x=s.selected({('X',0,'LONG',T):dict(v36=a),('X',1,'LONG',T+D):dict(v36=a)})
        self.assertEqual(x['n'],1)
        self.assertEqual(x['arms']['same3'],x['arms']['market3'])


class Integration(unittest.TestCase):
    def test_known_at_confirmation_only(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            self.assertEqual(lab36.flow_data(root,0,T),{})
            with sqlite3.connect(root/'flow29.db') as db:
                db.execute('create table snapshots(bucket,sampled,continuous,payload)')
                for i,(lag,ok) in enumerate([(15000,1),(D,1),(16000,0),(-1,1)]):
                    db.execute('insert into snapshots values(?,?,?,?)',
                         ((i+1)*D-lab36.M5,(i+1)*D+lag,ok,json.dumps({'X':dict(n=5,delta=.1)})))
            self.assertEqual(lab36.flow_data(root,0,T),{('X',D):.1})

    def test_freeze_and_new_days(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(lab36,'UNIVERSE',['X']):
            root=Path(folder)
            with sqlite3.connect(root/'archive21.db') as db:
                db.execute('create table bars(symbol,t,o,h,l,c,v)')
                db.executemany("insert into bars values('X',?,100,101,99,100,20)",
                    ((i*D,) for i in range(105*96)))
            a=lab36.run(root,100*T,lambda _:None)
            self.assertEqual(set(a['periods']),{'base','recent'})
            b=lab36.run(root,102*T,lambda _:None)
            self.assertEqual(a['periods']['recent'],b['periods']['recent'])
            self.assertEqual(b['periods']['forward']['start'],101*T)
            for cmd in ('v36','grid36','m536'):
                self.assertIn(cmd,tg.COMMANDS)
                self.assertIn('V36',tg.report(root,cmd))
                self.assertLess(len(tg.report(root,cmd)),3500)

    def test_pine_is_closed_m15_no_external_requests(self):
        code=Path('SKALPEL_V36.pine').read_text()
        self.assertIn('barstate.isconfirmed',code)
        self.assertIn('timeframe.multiplier != 15',code)
        self.assertLess(code.index('if pending'),code.index('pending := confirmed'))
        for term in ('request.','calc_on_every_history_tick','strategy.entry','varip'):
            self.assertNotIn(term,code)

    def test_h4_only(self):
        frames=['4h','15m']
        self.assertEqual(public31.scanner_budget(96000,40,52,frames),85)
        for t,n,f in [(96000,10,frames),(96000,52,['4h']),(180000,52,frames),(T+D,52,frames)]:
            self.assertEqual(public31.scanner_budget(t,40,n,f),public31.dispatch_budget(t,40))
