import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import engine24
import lab24
import lab28
import replay28 as sim
import study281 as study
import telegram25
from replay194 import STEP
from test_replay194 import bars
from test_v28 import flat


class Execution(unittest.TestCase):
    def setUp(self):
        self.cfg=lab28.config({})
        self.ctx=dict(atr=1,tp1=3,tp2=4.8)

    def test_denominator(self):
        for side,stop,extreme,col in [('LONG',99,98,3),('SHORT',101,102,2)]:
            rows=flat(480)
            rows[1][col]=extreme
            result=sim.run(rows,{},self.ctx,side,stop,self.cfg)
            self.assertEqual(result['market']['r'],-1)
            fees=(100+stop)*.00075
            self.assertAlmostEqual(result['stress']['r'],(-1-2*fees)/(1+fees),places=6)

    def test_delayed(self):
        rows=flat(480)
        rows[9][1:]=[100,100.6,100,100.5]
        rows[10][1:]=[100.5,100.6,100.4,100.5]
        a=sim.run(rows,{},self.ctx,'LONG',99,self.cfg)
        self.assertIn('confirm125',a)
        a=sim.run(rows,{},dict(self.ctx,plan28=[103,104.8]),'LONG',99,self.cfg)
        self.assertIn('market',a)
        self.assertNotIn('confirm',a)
        self.assertNotIn('confirm125',a)

    def test_pairs_independent(self):
        def event(r,amb=False):
            return dict(r=r,amb=amb)
        a={'market':event(-1),'confirm':event(.5),'0.5':event(0,True)}
        b={'market':event(.2)}
        c={'market':event(1),'confirm':event(-1,True)}
        d={'market':event(1,True)}
        result=sim.paired([dict(short=x) for x in (a,b,c,d)])
        self.assertEqual(result['confirm'],dict(eligible=2,n=1,ambiguous=2,base=-1,arm=.5,delta=.65))
        self.assertEqual(result['retest']['eligible'],3)
        self.assertIsNone(result['retest']['arm'])
        self.assertAlmostEqual(result['retest']['delta'],-.06667)
        self.assertEqual(result['0.5']['ambiguous'],2)

    def test_veto_and_missing(self):
        records=[dict(side='SHORT',rs=x,short={'market':dict(r=-1,amb=False)}) for x in (None,-.015,-.017,.02)]
        a=sim.relative_strength(records)['SHORT']
        self.assertEqual(a['n'],3)
        self.assertEqual(a['0.015'],[1,.33333])
        self.assertEqual(a['0.02'],[0,0])

    def test_mark_to_market(self):
        a=sim.run(flat(480),{},self.ctx,'LONG',99,self.cfg)
        self.assertTrue(a['market']['open'])
        r=sim.paired([dict(short=a)])
        self.assertEqual(r['1.65']['delta'],0)
        self.assertLess(r['stress']['delta'],0)


class Research(unittest.TestCase):
    def evaluate(self,rows,start,fx=False):
        return study.evaluate(rows,fx,start,engine24.trade,engine24.summary,engine24.active)

    def test_newton(self):
        self.assertEqual(study.newton(9,4,1),0)
        self.assertEqual(study.newton(1,4,9),16)
        self.assertEqual(study.newton(3,3,3),3)
        self.assertEqual(study.newton(10,8,6),4)

    def test_direction(self):
        for s in (-1,1):
            rows=[[i*STEP,100+s*i,100+s*i+.1,100+s*i-.1,100+s*i,1] for i in range(60)]
            rows[40][1:5]=[100+s*43,100+s*43+.1,100+s*43-.1,100+s*43]
            found,_=study.signals(rows,40)
            self.assertEqual(found['channel20'],s)
            self.assertEqual(found['newton'],s)
            self.assertEqual(found['bb_rsi'],-s)

    def test_fib_and_sweep(self):
        rows=[[i*STEP,100,100.1,99.9,100,1] for i in range(60)]
        rows[10][3]=97
        rows[17][2]=103
        rows[40][1:5]=[100,102,99.9,101]
        self.assertEqual(study.signals(rows,40)[0]['fib'],1)
        rows[40][1:5]=[99.95,100.05,99,99.99]
        self.assertEqual(study.signals(rows,40)[0]['sweep'],1)
        self.assertEqual(study.signals(rows,40)[0]['atr_band'],1)
        for r in rows:
            r[1:5]=[200-r[1],200-r[3],200-r[2],200-r[4]]
        self.assertEqual(study.signals(rows,40)[0]['sweep'],-1)

    def test_london_dst(self):
        for month,utc_hour in ((1,9),(7,8)):
            stamp=int(datetime(2026,month,5 if month==1 else 6,utc_hour,tzinfo=timezone.utc).timestamp()*1000)
            rows=[[stamp+(i-44)*STEP,100,101,99,100,1] for i in range(50)]
            for j in (44,45):
                rows[j][1:5]=[100,103,100,102]
            self.assertEqual(study.london(rows,44),1)
            self.assertEqual(study.london(rows,45),0)
            self.assertEqual(study.london(rows,43),0)

    def test_prefix(self):
        rows=bars(950)
        for i in range(32,len(rows),5):
            self.assertEqual(study.signals(rows,i),study.signals(rows[:i+1],i))
        a=self.evaluate(rows,600*STEP)
        for r in rows[600:]:
            r[1:5]=[100,105,95,100]
        b=self.evaluate(rows,600*STEP)
        for part in ('first','middle','recent'):
            self.assertEqual(a['parts'][part],b['parts'][part])
        self.assertNotEqual(a['parts']['forward'],b['parts']['forward'])

    def test_horizon_and_embargo(self):
        rows=bars(550)
        with patch('study281.signals',return_value=({'channel20':1,'newton':1},1)):
            for fresh,n in [(0,0),(16,0),(17,1),(32,1),(33,2)]:
                result=self.evaluate(rows[:500+fresh],500*STEP)
                r=result['parts']['forward']
                self.assertEqual(r['newton'],r['channel20'])
                self.assertEqual(r['channel20']['n'],n)
                self.assertEqual(result['fresh'],fresh)

    def test_boundary(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            self.assertEqual(lab24.launch_boundary(root,800*STEP+2),801*STEP)
            self.assertEqual(lab24.launch_boundary(root,950*STEP),801*STEP)
            (root/'start281').write_text('123')
            with self.assertRaises(ValueError):
                lab24.launch_boundary(root,980*STEP)
            self.assertEqual((root/'start281').read_text(),'123')

    def test_isolation(self):
        rows=bars(950)
        a=engine24.run(rows,diagnostics=True)
        b=engine24.run(rows,diagnostics=True,start281=800*STEP)
        report=b['local_ml'].pop('research281')
        self.assertEqual(a,b)
        self.assertEqual(report['fresh'],150)

    def test_child_pool_and_reports(self):
        rows=bars(900)
        start=750*STEP
        a=lab24.compute(rows,True,start)
        b=lab24.compute(rows,False,start)
        src=dict(fx=['FX'],research={'FX':a,'BTC':b})
        pooled=study.group(src,start)
        self.assertEqual(len(pooled['groups']),2)
        self.assertEqual(pooled['groups']['fx']['count'],1)
        self.assertEqual(pooled['groups']['crypto']['fresh'],150)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/'research24.json').write_text(json.dumps(dict(study281=pooled)))
            for cmd in ('ideas','forward','pairs'):
                self.assertIn(cmd,telegram25.COMMANDS)
                s=telegram25.report(root,cmd)
                self.assertIn('V28.1',s)
                self.assertLess(len(s),3800)
                if cmd!='pairs':
                    self.assertIn('newton',s)

    def test_group_weighting(self):
        a=self.evaluate(bars(900),600*STEP)
        b=self.evaluate(bars(1100),600*STEP)
        s=study.pool([a,b])
        for k,r in s['forward'].items():
            parts=[q['parts']['forward'][k] for q in (a,b)]
            self.assertEqual(r['n'],sum(t['n'] for t in parts))
            self.assertAlmostEqual((r['mean'] or 0)*r['n'],sum((t['mean'] or 0)*t['n'] for t in parts),places=3)


class Integration(unittest.TestCase):
    def test_isolated_exit(self):
        def event(r,amb=False):
            return dict(r=r,amb=amb)
        a={'market':event(-1,True),'confirm':event(.5),'confirm125':event(.8)}
        b={'market':event(-1),'confirm':event(-1),'confirm125':event(.2,True)}
        observed=sim.protection([dict(short=x) for x in (a,b,{'market':event(0)})])
        self.assertEqual(observed,dict(n=1,base=.5,arm=.8,delta=.3))

    def test_batch_end_to_end(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/'research194.json').write_text('{}')
            with patch('lab24.UNIVERSE',['TEST']),patch('lab24.history',return_value=bars(800)), \
                    patch('lab24.time.sleep'),patch('builtins.print'):
                result=lab24.batch(root,800*STEP,{})
                self.assertEqual(result['study281']['groups']['crypto']['fresh'],0)
                self.assertEqual(result['study281']['start'],801*STEP)
            with patch('lab24.UNIVERSE',['TEST']),patch('lab24.history',return_value=bars(900)), \
                    patch('lab24.time.sleep'),patch('builtins.print'):
                result=lab24.batch(root,900*STEP,{})
                self.assertEqual(result['study281']['groups']['crypto']['fresh'],99)
                self.assertIn('99',telegram25.report(root,'forward'))
                self.assertIn('newton',telegram25.report(root,'ideas'))
