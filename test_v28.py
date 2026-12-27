import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import zlib

import engine24
import lab28 as lab
import replay28 as sim
import telegram25 as tg


def flat(n,price=100):
    return [[i*60000,price,price+.1,price-.1,price] for i in range(n)]


class Replay(unittest.TestCase):
    def setUp(self):
        self.cfg=lab.config({'max_position_age_seconds':21600,'max_position_loss_usd':112})
        self.ctx=dict(atr=1,tp1=3,tp2=4.8)

    def simulate(self,rows,side='LONG',stop=99,fx=False):
        return sim.run(rows,{},self.ctx,side,stop,self.cfg,fx)

    def test_age(self):
        self.assertTrue(self.simulate(flat(480))['market']['open'])
        self.assertEqual(self.simulate(flat(720))['market']['reason'],'flat')
        rows=flat(1080)
        for i in range(1,len(rows)):
            rows[i][1:]=[100.8,100.9,100.7,100.8]
        self.assertEqual(self.simulate(rows)['market']['reason'],'timeout')

    def test_gap(self):
        rows=flat(480)
        rows[1][1:]=[98,98,97,97]
        self.assertLess(self.simulate(rows)['market']['r'],-1)
        rows[3][0]+=1
        with self.assertRaises(ValueError):
            self.simulate(rows)

    def test_symmetry(self):
        for side,stop,extreme in [('LONG',99,98),('SHORT',101,102)]:
            rows=flat(480)
            rows[1][3 if side=='LONG' else 2]=extreme
            self.assertEqual(self.simulate(rows,side,stop)['market']['r'],-1)

    def test_same_minute(self):
        rows=flat(480)
        rows[4][2]=102
        self.assertTrue(self.simulate(rows)['market']['amb'])

    def test_fixed_target(self):
        self.ctx['plan28']=[103,104.8]
        rows=flat(480)
        rows[2][1:]=[105,106,105,106]
        self.assertEqual(self.simulate(rows)['market']['reason'],'tp2')

    def test_fx_cost(self):
        with self.assertRaises(ValueError):
            self.simulate(flat(480),fx=True)
        self.ctx['spread_pips']=5
        a=self.simulate(flat(480),fx=True)
        self.assertLess(a['stress']['r'],a['market']['r'])

    def test_confirm_retest(self):
        rows=flat(480)
        rows[9][1:]=[100,100.6,100,100.5]
        rows[10][1:]=[100.2,100.4,100.1,100.3]
        self.assertEqual(list(sim.entries(rows,1,99,1)),[('market',0),('confirm',10),('retest',11)])
        rows[8][3]=98
        self.assertEqual(list(sim.entries(rows,1,99,1)),[('market',0)])

    def test_paired(self):
        arms=self.simulate(flat(480))
        row=dict(arms=arms,causes=['RSI'],side='LONG')
        self.assertEqual(sim.summarize([row],True)['n'],0)
        r=sim.summarize([row],False)
        self.assertEqual(r['arms']['confirm']['per'],0)
        self.assertEqual(r['arms']['1.65']['delta'],0)
        arms['0.5']['amb']=True
        self.assertEqual(sim.summarize([row],False)['n'],0)

    def test_checks(self):
        ctx=dict(checks=dict(structure=dict(RSI=False,WALL=False,MTF=True)))
        self.assertEqual(sim.causes(ctx,'RSI_OR_WALL'),['RSI','WALL'])
        self.assertEqual(sim.causes({},'CHOP'),['recorded:CHOP'])

    def test_cache(self):
        with tempfile.TemporaryDirectory() as d:
            file=Path(d)/'db'
            db=sqlite3.connect(file)
            db.executescript('CREATE TABLE samples(symbol,birth,start,side,stop,gate,context); CREATE TABLE minute_cache(symbol,start,pack);')
            db.execute("INSERT INTO samples VALUES('X/USDT:USDT','a',0,'LONG',99,'VOL',?)",(json.dumps(self.ctx),))
            db.execute("INSERT INTO minute_cache VALUES('X/USDT:USDT',0,?)",(zlib.compress(json.dumps([flat(480),[]]).encode()),))
            db.commit()
            db.close()
            cache={}
            r,used=lab.load(file,False,self.cfg,cache,100000000,False)
            self.assertFalse(used)
            self.assertEqual((r['pending'],r['early']['n'],r['full']['n']),(1,1,0))
            with patch('lab28.extension',return_value=(flat(1110)[480:],[])),patch('market_transport.PACER.interval',.2),patch('market_transport.PACER.last_limit',-1000),patch('market_transport.PACER.pause',0):
                r,used=lab.load(file,False,self.cfg,cache,100000000,True)
            self.assertTrue(used)
            self.assertEqual((r['pending'],r['full']['n']),(0,1))
            again,used=lab.load(file,False,self.cfg,{},100000000,False)
            self.assertFalse(used)
            self.assertEqual(again['full'],r['full'])

    def test_watch(self):
        rows=[dict(closed=i+1,pnl=1 if i<8 else -1,initial_risk=1) for i in range(16)]
        self.assertEqual(lab.drift(rows)['status'],'WATCH')
        self.assertEqual(lab.drift(rows[:15])['status'],'COLLECT')

    def test_quotes(self):
        lab.BOOK.clear()
        lab.book(dict(bids=[[100,2]],asks=[[101,1],[102,1]]),'LONG',2)
        self.assertAlmostEqual(lab.BOOK[-1][1],5000/101)
        lab.book(dict(bids=[[100,2]],asks=[[101,1]]),'SHORT',3)
        self.assertIsNone(lab.BOOK[-1][1])

    def test_walk(self):
        events=[(i,[1,1,1,1],1) for i in range(1000)]
        a=engine24.walk28(events,1000)
        self.assertEqual(len(a),3)
        self.assertEqual(a[0],engine24.walk28(events[:700],1000)[0])
        self.assertGreater(a[0]['n'],0)

    def test_commands(self):
        with tempfile.TemporaryDirectory() as d:
            for cmd in ('losses','replay','reasons','walk','health28','v28'):
                self.assertIn(cmd,tg.COMMANDS)
                self.assertTrue(tg.report(Path(d),cmd))

    def test_completed_cohort(self):
        rows=flat(480)
        rows[10][3]=98
        arms=self.simulate(rows)
        report=sim.summarize([dict(arms=arms,causes=['WALL','RSI'],side='LONG')],True)
        self.assertEqual(report['n'],1)
        self.assertEqual(len(report['reasons']),2)
        self.assertEqual(report['arms']['market']['mean'],-1)

    def test_deterioration_missing_time(self):
        self.assertEqual(lab.drift([dict(closed=None)])['status'],'INCOMPLETE')

    def test_horizon_guard(self):
        with patch('minute_lab.public') as public:
            with self.assertRaises(ValueError):
                lab.extension('X/USDT:USDT',0,1001*60000)
            public.assert_not_called()

    def test_loss_paging(self):
        rows=[dict(pnl=-1,closed=i+1,symbol='A',direction='LONG') for i in range(12)]
        self.assertIn('/losses 2',lab.losses(rows))
        self.assertEqual(lab.losses(rows,2).count('LONG'),2)
