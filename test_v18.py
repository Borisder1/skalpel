import unittest
from unittest.mock import patch, Mock
import numpy as np
import pandas as pd
from adaptive_filters import AdaptiveFilterManager
from async_scanner import get_market_data_parallel
from strategy_diagnostics import CandleClock, Funnel, matrix, quality, required_volume, M15, H4
from racer_core import analyze_racer, calc_dmi
from racer_engine import RacerEngine
from ablation import compare
from data_fetcher import resample_to_htf
from run_backtest import racer_config
from optimizer import run_single


def sample(n=2500):
    rng = np.random.default_rng(42)
    c = 100*np.exp(np.cumsum(rng.normal(0,.004,n)))
    o = np.r_[100,c[:-1]]
    return pd.DataFrame(dict(timestamp=pd.date_range('2024-01-01',periods=n,freq='15min',tz='UTC'),
        open=o, high=np.maximum(o,c)*(1+rng.random(n)*.003),
        low=np.minimum(o,c)*(1-rng.random(n)*.003), close=c,volume=rng.uniform(30,170,n)))


class Checks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.df = sample()
        cls.ht = resample_to_htf(cls.df)
        cls.cfg = racer_config(10000)

    def test_preview(self):
        from strategy_diagnostics import Preview
        from types import SimpleNamespace as Item
        tracker = Preview()
        b = Item(i=1, setup=Item(valid=True, born_bar=1, dir=1))
        empty = Item(i=2, setup=Item(valid=False))
        tracker.observe("A",0,[empty,b],"STRICT")
        for _ in range(3):
            tracker.observe("A",M15,[b,empty],"STRICT")
        self.assertEqual((tracker.total,tracker.confirmed),(1,1))

    def test_quality(self):
        for step in (M15,H4):
            rows = [[i*step,1,2,1,2,0] for i in range(51)]
            self.assertIsNone(quality(rows,step,50*step))
            self.assertEqual(quality(rows,step,51*step),'STALE')
            self.assertEqual(quality(rows[1:12]+rows[12:13]+rows[14:],step,50*step),'SHORT_HISTORY')
            self.assertEqual(quality(rows[:12]+rows[13:],step,50*step),'GAP')
            rows[-1][-1] = np.nan
            self.assertEqual(quality(rows,step,50*step),'INVALID')

    def test_clock(self):
        manager = AdaptiveFilterManager()
        clock = CandleClock()
        for _ in range(80):
            clock.observe(0,True,0,'TREND',manager)
        clock.observe(1,False,0,'TREND',manager)
        self.assertEqual(manager.current_level,0)
        clock.observe(2,True,0,'TREND',manager)
        self.assertEqual(manager.current_level,1)

    def test_funnel(self):
        f = Funnel(['A','B'])
        self.assertFalse(f.check('A','LONG',{'VOL':(.8,.85,.085)}))
        self.assertFalse(f.check('B','SHORT',{'VOL':(.8,.85,.085),'ADX':(17,18,2)}))
        self.assertEqual(len(f.near),1)
        self.assertEqual(f.failures['VOL'],2)
        self.assertAlmostEqual(required_volume('PINBAR_RETEST',.85),.663)

    def test_closed(self):
        x = self.df.iloc[:50].copy()
        adx = calc_dmi(x)[2][-2]
        x.loc[49,'high'] *= 10
        self.assertEqual(calc_dmi(x)[2][-2],adx)
        x = self.df.copy()
        h = self.ht.copy()
        before = matrix(x,h)
        x.loc[len(x)-1,'close'] *= 100
        h.loc[len(h)-1,'close'] *= 100
        self.assertEqual(before,matrix(x,h))

    def test_replay(self):
        f = Funnel(['A'])
        f.symbol = 'A'
        bars = analyze_racer(self.df,self.ht,self.cfg,trace=f)
        born = [b for b in bars if b.setup.valid and b.i == b.setup.born_bar]
        self.assertEqual({b.setup.dir for b in born},{1,-1})
        for b in born:
            self.assertGreaterEqual(b.bull_size if b.setup.dir==1 else b.bear_size,.08)
        engine = RacerEngine(self.cfg)
        result = engine.run(bars)
        self.assertGreater(result['total_trades'],0)
        self.assertEqual(result,engine.run(bars))
        for t in engine.trades:
            self.assertEqual(t.entry_price,bars[t.entry_bar].o)
            self.assertEqual(bars[t.entry_bar-1].setup.born_bar,t.entry_bar-1)
        self.assertTrue(all(b.setup.valid for b in born))

    def test_grid(self):
        self.assertEqual(run_single((self.df,self.ht),'A',{'adx_min':200},self.cfg)['total_trades'],0)
        self.assertGreater(run_single((self.df,self.ht),'A',{},self.cfg)['total_trades'],0)

    def test_ablation(self):
        result = compare(self.df.iloc[:750],self.cfg)
        self.assertEqual(len(result),18)

    @patch('async_scanner._SESSION.get',return_value=Mock(status_code=429))
    def test_http(self, request):
        errors = {}
        self.assertEqual(get_market_data_parallel(['A'],[('15m',50)],errors=errors),{'15m':{}})
        self.assertEqual(list(errors.values()),['HTTP_429']*2)
