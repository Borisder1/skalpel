from pathlib import Path
import tempfile
import json
from unittest import TestCase
from unittest.mock import patch
import discovery23 as d
import universe23 as u
from replay194 import STEP
from test_replay194 import bars


def instrument(s='EURUSDUSDT',kind='forex'):
    return dict(symbol=s,symbolType=kind,status='Trading',contractType='LinearPerpetual')


def fake(route,p):
    if route=='tickers':
        return [dict(symbol=p['symbol'],ask1Price=101,bid1Price=100)]
    return [[p['end']+1-i*STEP,100,101,99,100,1] for i in range(1,p['limit']+1)]


class Discovery(TestCase):
    def test_paginated(self):
        def fetch(cursor):
            return dict(category='linear',list=[instrument('AUDJPYUSDT')] if cursor else
                        [instrument(),instrument('XAUTUSDT','commodity')],nextPageCursor='' if cursor else '2')
        self.assertEqual(list(u.catalog(fetch)),['AUDJPYUSDT','EURUSDUSDT'])

    def test_incomplete(self):
        with self.assertRaises(ValueError):
            u.catalog(lambda _:dict(category='linear',list=[instrument()],nextPageCursor='same'))
        with self.assertRaises(ValueError):
            u.catalog(lambda _:dict(category='linear',list=[]))

    def test_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/'fx.db'
            end=20000*STEP
            for i in range(11):
                rows,complete=u.update(f,'X',0,end,fake)
                self.assertEqual(len(rows),1000*(i+1))
                self.assertEqual(complete,i==10)
            rows,complete=u.update(f,'X',0,end+STEP,fake)
            self.assertTrue(complete)
            self.assertEqual((len(rows),rows[-1][0]),(11000,end))

    def test_bad_tail(self):
        with self.assertRaises(ValueError):
            u.candles(lambda r,p:fake(r,p)[1:],'X',100*STEP,10)

    def test_short_listing(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows,complete=u.update(Path(tmp)/'fx.db','X',94*STEP+1,100*STEP,fake)
            self.assertTrue(complete)
            self.assertEqual(len(rows),5)

    def test_causal(self):
        rows=[[i*STEP,100,101,99,100,1] for i in range(70)]
        rows[64][1:5]=[99,101,98,100.8]
        self.assertEqual(d.signals(rows,64)[0]['reversal'],1)
        self.assertEqual(d.signals(rows[:65],64),d.signals(rows,64))
        rows[64][1:5]=[101,102,99,99.2]
        self.assertEqual(d.signals(rows,64)[0]['reversal'],-1)
        rows[64][1:5]=[101,103,100,102]
        self.assertEqual(d.signals(rows,64)[0]['channel'],1)

    def test_session(self):
        rows=[[i*STEP,100,101,99,100,1] for i in range(261)]
        rows[260][1:5]=[101,103,100,102]
        self.assertEqual(d.signals(rows,260,True),({},0.))

    def test_outcome(self):
        for side in (-1,1):
            r,cost,amb=d.outcome([[0,100,110,90,100,1]],side,1,False)
            self.assertTrue(amb)
            self.assertAlmostEqual(r,-1)
            self.assertGreater(cost,0)
        gap=d.outcome([[0,100,101,99,100,1],[STEP,90,91,89,90,1]],1,1,False)
        self.assertLess(gap[0],-1)

    def test_holdout(self):
        win=[(1,.1,False)]
        groups={'A':[win*10,win*5,[]],'B':[win*9,win*5,win*500]}
        self.assertEqual(d.rank(groups),['A'])
        groups['A'][2]=[(-100,.1,False)]
        self.assertEqual(d.rank(groups),['A'])
        groups['A'][1]=[(.01,.2,False)]*5
        self.assertFalse(d.rank(groups))

    def test_bootstrap(self):
        rows=bars(11000)
        result=d.replay(rows)
        self.assertEqual(result,d.replay(rows))
        self.assertEqual(len(result['models']),6)
        json.dumps(result,allow_nan=False)
        self.assertEqual(d._bootstrap([1,-1]*10)['draws'],500)
        self.assertIsNone(d._bootstrap([1]*19)['dd95_r'])

    def test_live_catalog_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            lab=u.Universe(Path(tmp))
            now=20000*STEP
            events={}
            with patch('universe23.catalog',return_value={'AUDJPYUSDT':0}):
                lab.tick(now,fake,events.__setitem__)
            with patch('universe23.time.time',return_value=(now+5000)/1000):
                lab.tick(now+5000,fake,events.__setitem__)
            self.assertIn('LAB23_AUDJPYUSDT',events)
            with patch('universe23.catalog',side_effect=TimeoutError):
                lab.tick(now+3600000,fake,events.__setitem__)
            self.assertEqual(events['CATALOG23']['status'],'STALE')
            self.assertEqual(events['CATALOG23']['symbols'],['AUDJPYUSDT'])

    def test_partial_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/'fx.db'
            end=20000*STEP
            u.update(f,'X',0,end,fake)
            issues=[]
            rows,complete=u.update(f,'X',0,end,lambda *_:[],issues=issues)
            self.assertEqual((len(rows),complete,issues),(1000,False,['OLDER_PAGE_UNAVAILABLE']))
            with self.assertRaises(ValueError):
                u.update(f,'X',0,end+STEP,lambda *_:[],issues=[],defer_old=True)
            rows,complete=u.update(f,'X',0,end+STEP,fake,defer_old=True)
            self.assertEqual((len(rows),complete),(1001,False))

    def test_two_panels(self):
        import research194
        import panel20
        state={'LAB23_X':dict(utc='x',data=d.replay(bars(1000)))}
        self.assertIn('LAB23_X',research194.dashboard(state))
        self.assertIn('LAB23_X',panel20.render(state))
