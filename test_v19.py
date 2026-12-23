from datetime import datetime, timezone
import json
import sqlite3
from unittest import TestCase
from unittest.mock import patch, Mock

import forex_lab as fx
import minute_lab as lab

NOW=int(datetime(2026,12,22,12,tzinfo=timezone.utc).timestamp()*1000)


def series():
    return [[i*lab.MIN,100,100.1,99.9,100] for i in range(480)]


def instrument(s='EURUSDUSDT'):
    return dict(symbol=s,symbolType='forex',contractType='LinearPerpetual',status='Trading',
                settleCoin='USDT',quoteCoin='USDT',priceFilter={'tickSize':'0.00001'},
                lotSizeFilter=dict(minOrderQty='.1',maxMktOrderQty='89000',minNotionalValue='5',qtyStep='.1'))


def fixture():
    rows=[[NOW-(99-i)*fx.M15,1.1,1.1005,1.0995,1.1,100] for i in range(100)]
    rows[-2][1:5]=[1.0996,1.1005,1.0992,1.1]
    return rows,dict(symbol='EURUSDUSDT',bid1Price='1.1',ask1Price='1.10005',indexPrice='1.1')


class Forex(TestCase):
    def test_instrument(self):
        for s in fx.FX:
            fx.validate(instrument(s),s)
            self.assertTrue(fx.is_fx(s[:-4]+'/USDT:USDT',{}))
        self.assertTrue(fx.is_fx('NEW/USDT:USDT',dict(symbolType='forex')))
        self.assertFalse(fx.is_fx('BTC/USDT:USDT',{}))
        with self.assertRaises(ValueError):
            fx.validate(instrument('BTCUSDT'),'BTCUSDT')

    def test_session(self):
        self.assertTrue(fx.session(NOW))
        self.assertFalse(fx.session(NOW+4*lab.DAY))

    def test_longs_shorts(self):
        rows,t=fixture()
        for side in ['LONG','SHORT']:
            reason,data=fx.plan(instrument(),rows,t,NOW)
            self.assertEqual(reason,'PAPER')
            self.assertEqual(data['side'],side)
            self.assertLessEqual(data['qty']*data['entry'],3000.)
            self.assertLessEqual(data['qty']*(abs(data['entry']-data['stop'])+.0015*data['entry']),10)
            rows[-2][1:5]=[1.1004,1.1008,1.0995,1.1]

    def test_filter(self):
        rows,t=fixture()
        t['ask1Price']='1.1010'
        self.assertEqual(fx.plan(instrument(),rows,t,NOW)[0],'SPREAD')
        with self.assertRaises(ValueError):
            fx.plan(instrument(),rows,t,NOW+fx.M15)

    def test_rounding(self):
        self.assertEqual(fx.snap(1.047836,.00001),1.04783)
        self.assertEqual(fx.snap(160.1221,.001,True),160.123)

    def test_fx_cache(self):
        rows,t=fixture()
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        with patch('forex_lab.FX',('EURUSDUSDT',)), patch('forex_lab.time.time',return_value=NOW/1000), patch(
                'forex_lab.public',side_effect=[[instrument()],rows,[t]]) as api:
            fx.cycle(db,NOW)
            fx.cycle(db,NOW)
            self.assertEqual(api.call_count,3)
            self.assertEqual(set(db.execute('select gate from samples')), {('FX_SWEEP',),('ASIA_SWEEP',)})
            self.assertEqual(db.execute('select count(*) from samples').fetchone()[0],2)


class Minute(TestCase):
    def test_funding(self):
        for sign in (1,-1):
            a=lab.path(series(),sign,100,100-sign,1.65,{60000:.001},3,4.8)
            self.assertAlmostEqual(a['funding'],sign*.1)
            self.assertAlmostEqual(a['r'],-.15-sign*.1)

    def test_collision(self):
        rows=series()
        rows[0][2:4]=[103,98]
        x=lab.path(rows,1,100,99,1.,{},3.,4.8)
        self.assertTrue(x['ambiguous'])
        self.assertLess(x['r'],-1)

    def test_m5_next(self):
        rows=series()
        rows[9][2]=rows[9][4]=100.3
        self.assertIn(('m5',10,100),list(lab.entries(rows,1,1)))

    def test_pullback(self):
        rows=series()
        rows[3][3]=99.6
        self.assertEqual(list(lab.entries(rows,1,1)),[('market',0,100),('0.25',3,99.75)])

    def test_bad_minutes(self):
        with self.assertRaises(ValueError):
            lab.experiment(series()[:-1],0,'LONG',99,{},{})

    def test_profile(self):
        f=dict(adx=15,volume=.72,rs=0,zone=40,rsi=50,votes=3)
        self.assertTrue(lab.profile('LONG',f))
        self.assertFalse(lab.profile('SHORT',f))
        self.assertIsNone(lab.profile('SHORT',None))

    def test_holdout(self):
        seq=[(i*lab.DAY,.3,.1,False) for i in range(130)]
        self.assertTrue(lab.evaluate(seq,1)['ready'])
        self.assertFalse(lab.evaluate(seq[:-1],1)['ready'])
        self.assertFalse(lab.evaluate(seq,.98)['ready'])
        self.assertFalse(lab.evaluate([(0,.3,.1,False)]*130,1)['ready'])

    def test_api_shapes(self):
        with patch('minute_lab.PACER.acquire',return_value=True),patch('minute_lab.requests.get') as get:
            get.return_value.json.return_value=dict(retCode=0,result={'list':[{'symbol':'FX'}]})
            self.assertEqual(lab.public('tickers',{'symbol':'FX'}),[{'symbol':'FX'}])
            with self.assertRaises(ValueError):
                lab.public('tickers',{'symbol':'wrong'})

    def test_worker(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        lab.schema(db)
        db.execute('create table samples(symbol,birth,side,start,stop,context,gate)')
        for k in ('a','b'):
            db.execute('insert into samples values(?,?,?,?,?,?,?)',('X/USDT:USDT',k,'LONG',0,99,
                       json.dumps(dict(atr=1,tp1=3,tp2=4.8,pattern='sweep')),'GATE'))
        with patch('minute_lab.public',side_effect=[series(),[]]) as api:
            lab.work(db,lab.DAY)
            lab.work(db,lab.DAY)
            self.assertEqual(api.call_count,2)
        self.assertIn('завершено 2',lab.daily(db,None,lab.DAY))
        self.assertEqual(lab.compare(db)['comparisons']['LONG/market/1.65']['n'],2)
