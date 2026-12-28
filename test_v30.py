from pathlib import Path
from unittest.mock import patch,Mock
import json
import sqlite3
import tempfile
import unittest

import evidence30
import kline30
import market_transport as transport
import stops30
import tape29
import telegram25
from test_v28 import flat
from study29 import STEP,DAY


class Quotes(unittest.TestCase):
    def setUp(self):
        self.feed=kline30.Feed()
        self.sym='BTC/USDT:USDT'
        self.feed.wanted['BTCUSDT']=None
        self.t=STEP*200+100000
        self.open=self.t//STEP*STEP
        self.old=[self.open,100,101,99,100,5]
        self.event=dict(start=self.open,end=self.open+STEP-1,interval='15',confirm=False,
                        open='100',high='102',low='98',close='101',volume='6',timestamp=self.t-100)
        self.feed.refreshed(self.sym,self.t-10000)

    def send(self,**kw):
        self.feed.ingest(dict(topic='kline.15.BTCUSDT',ts=self.t,data=[dict(self.event,**kw)]),self.t)

    def test_tail(self):
        self.send()
        x=self.feed.tail(self.sym,self.old,self.t)
        self.assertEqual(x,[self.open,100,102,98,101,6])
        x[4]=99
        self.assertEqual(self.feed.tail(self.sym,self.old,self.t)[4],101)

    def test_reject(self):
        for d in [dict(confirm=True),dict(close='NaN'),dict(high='98'),dict(interval='5'),
                  dict(start=self.open-STEP),dict(volume='4'),dict(open='99'),dict(timestamp=self.t-4000)]:
            self.feed.live.clear()
            self.send(**d)
            self.assertIsNone(self.feed.tail(self.sym,self.old,self.t))

    def test_stale(self):
        self.send()
        self.assertIsNone(self.feed.tail(self.sym,self.old,self.t+3001))
        self.assertIsNone(self.feed.tail('ETH/USDT:USDT',self.old,self.t))
        self.feed.anchor['BTCUSDT']=self.t-180001
        self.assertIsNone(self.feed.tail(self.sym,self.old,self.t))

    def test_monotonic(self):
        self.send()
        self.send(timestamp=self.t-400,close='99')
        self.assertEqual(self.feed.tail(self.sym,self.old,self.t)[4],101)

    def test_rest_rollover(self):
        self.send()
        old=[[self.open-i*STEP,100,101,99,100,5] for i in reversed(range(100))]
        cache=transport.History()
        key=self.sym,'15m',100
        cache.put(key,old)
        fetch=Mock(return_value=(self.sym,'15m',old[-4:]+[[self.open+STEP,101,102,99,101,4]]))
        with patch.object(transport,'CACHE',cache),patch.object(transport,'feed',self.feed), \
             patch('market_transport.time.time',return_value=self.t/1000) as clock:
            result,mode,_=transport.load(*key,fetch,{},1)
            self.assertEqual(mode,'ws15')
            self.assertEqual(result[:-1],old[:-1])
            self.assertEqual(cache.get(key),old)
            fetch.assert_not_called()
            clock.return_value=(self.t+STEP)/1000
            result,mode,_=transport.load(*key,fetch,{},1)
            self.assertEqual(mode,'delta')
            self.assertEqual(result[-2],old[-1])
            fetch.assert_called_once()


class Stops(unittest.TestCase):
    def sample(self,side='LONG',stop=99,regime='RANGE',rows=None,atr=1,rates=None):
        return stops30.sample('BTC',0,side,stop,{'atr':atr},regime,rows or flat(480),rates or {})

    def test_stop_symmetry(self):
        for side,stop,k,v in [('SHORT',101,2,101.1),('LONG',99,3,98.9)]:
            rows=flat(480)
            rows[1][k]=v
            a=self.sample(side,stop,rows=rows)
            self.assertAlmostEqual(a['base']['r'],-1)
            self.assertLess(a['base']['double'],-1)
            self.assertGreater(a['adaptive']['r'],-1)

    def test_gap(self):
        rows=flat(480)
        rows[1][1:]=[97,98,96,98]
        a=self.sample(rows=rows)
        self.assertLess(a['adaptive']['r'],-1)

    def test_controlled_cost(self):
        a=self.sample(stop=99.5)
        self.assertFalse(a['base']['keep'])
        self.assertTrue(a['adaptive']['keep'])
        r=stops30.compare([a])
        self.assertEqual(r['arms']['cost']['per'],0)
        self.assertEqual(r['arms']['cost']['mean'],None)
        self.assertLess(r['arms']['fixed']['per'],0)

    def test_same_bar(self):
        rows=flat(480)
        rows[1][2:4]=[103,98.8]
        s=self.sample(rows=rows)
        self.assertTrue(s['base']['amb'])
        self.assertFalse(s['adaptive']['amb'])
        self.assertEqual(stops30.compare([s])['n'],0)

    def test_same_target_atr_cap(self):
        rows=flat(480)
        rows[1][2]=102
        a=self.sample(atr=10,rows=rows)
        self.assertGreater(a['adaptive']['r'],1)
        self.assertAlmostEqual(a['adaptive']['friction'],.1)
        b=self.sample(atr=.1,rows=rows)
        self.assertAlmostEqual(b['adaptive']['friction'],.2)

    def test_spaced(self):
        s=self.sample()
        rows=[dict(s,start=t) for t in (0,STEP,32*STEP)]
        self.assertEqual(stops30.compare(rows)['spaced'],2)

    def test_funding(self):
        a=self.sample(rates={60000:.001})
        b=self.sample(side='SHORT',stop=101,rates={60000:.001})
        self.assertLess(a['base']['r'],b['base']['r'])
        self.assertEqual(a['base']['keep'],b['base']['keep'])

    def test_segment(self):
        rows=[dict(start=i*DAY,base={'r':-1}) for i in range(30)]
        self.assertEqual(stops30.segment(rows)['status'],'ADVERSE')
        self.assertEqual(stops30.segment(rows[:-1])['status'],'COLLECT')

    def test_guard(self):
        rows=[dict(closed=i+1,initial_risk=10,pnl=-5 if i>=10 else 5) for i in range(20)]
        report=stops30.monitor(rows)
        self.assertEqual(report['streak'],10)
        self.assertEqual(report['flags'],['STREAK','LOSS','DRIFT'])
        self.assertEqual(stops30.monitor(rows+[{}])['status'],'INCOMPLETE')

    def test_archive(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            cutoff,rows=evidence30.archive(root,[self.sample()],DAY)
            self.assertEqual(rows,[])
            r=dict(self.sample(),start=cutoff)
            for now,n in [(cutoff+STEP,0),(cutoff+32*STEP,1),(cutoff+DAY,1)]:
                t,rows=evidence30.archive(root,[r,r],now)
                self.assertEqual(t,cutoff)
                self.assertEqual(len(rows),n)


class Overlay(unittest.TestCase):
    def setUp(self):
        self.now=DAY+13*tape29.STEP+15000
        self.blocks=[(DAY+i*tape29.STEP,True,{'BTCUSDT':dict(oi=100+i,cvd=1)}) for i in range(13)]

    def test_both_sides(self):
        a=evidence30.overlay('BTC/USDT:USDT','LONG',.5,self.blocks,self.now)
        b=evidence30.overlay('ABC/USDT:USDT','SHORT',.5,self.blocks,self.now)
        self.assertEqual((a['scope'],b['scope']),('asset','btc_proxy'))
        self.assertGreater(a['p'],.5)
        self.assertAlmostEqual(a['p']+b['p'],1)
        self.assertEqual((a['cvd'],a['oi']),(12,12))
        self.assertIsNone(evidence30.overlay('ETH/USDT:USDT','LONG',.5,self.blocks,self.now))

    def test_no_future_or_gap(self):
        self.assertAlmostEqual(tape29.oi_hour(self.blocks,'BTCUSDT',self.now+245000),12)
        self.assertIsNone(tape29.oi_hour(self.blocks,'BTCUSDT',self.now-1))
        self.assertIsNone(evidence30.overlay('BTC/USDT:USDT','LONG',.5,self.blocks[:3]+self.blocks[4:],self.now))
        self.assertIsNone(evidence30.overlay('BTC/USDT:USDT','LONG',.5,self.blocks,self.now+300000))

    def test_store_before_only(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            db=sqlite3.connect(root/'flow29.db')
            db.execute('create table snapshots(bucket,sampled,continuous,payload)')
            db.executemany('insert into snapshots values(?,?,?,?)',
                           [(b,b+tape29.STEP+15000,ok,json.dumps(v)) for b,ok,v in self.blocks])
            db.commit()
            db.close()
            db=sqlite3.connect(root/'study29.db')
            db.execute('create table forecasts(symbol,start,side,created,p)')
            db.execute('create table resolved(symbol,start,side,record)')
            sym='BTC/USDT:USDT'
            key=(sym,(self.now//STEP+1)*STEP,'LONG')
            db.execute('insert into forecasts values(?,?,?,?,?)',(*key,self.now-300,.55))
            db.commit()
            with patch('evidence30.time.time',return_value=key[1]/1000):
                self.assertEqual(evidence30.flow(root,self.now)['saved'],0)
            with patch('evidence30.time.time',return_value=(self.now+100)/1000):
                self.assertEqual(evidence30.flow(root,self.now)['saved'],1)
                self.assertEqual(evidence30.flow(root,self.now)['saved'],1)
            db.execute('insert into resolved values(?,?,?,?)',(*key,json.dumps(dict(y=1,base=dict(r=.5,amb=False)))))
            db.commit()
            db.close()
            report=evidence30.flow(root,self.now+DAY)
            self.assertEqual(report['matched'],1)
            self.assertGreater(report['models']['asset']['brier_gain'],0)
            self.assertEqual(report['models']['asset']['delta'],.5)

    def test_quotes(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            db=sqlite3.connect(root/'fx_paper.db')
            db.execute('create table details191(symbol,bucket,data)')
            for age in (10,30):
                db.execute('insert into details191 values(?,?,?)',('EURUSDUSDT',DAY,json.dumps(dict(
                    spread_pips=6,kraken=dict(age_s=age,status='OK',spread_pips=2,bybit_delta_bps=-1)))))
            db.commit()
            db.close()
            with patch('fx27.latest',return_value={'EURUSD':dict(status='PAIRED',utc='1970-01-02T00:00:00+00:00',
                                                       pips=2,bybit_pips=5,delta_bps=1)}):
                for _ in range(2):
                    a=evidence30.compare_fx(root,self.now)
            self.assertEqual(a['Kraken/EURUSD/OFF']['n'],1)
            self.assertEqual(a['Kraken/EURUSD/OFF']['total'],2)
            self.assertEqual(a['biquote/EURUSD/OFF']['total'],1)
            self.assertEqual(a['biquote/EURUSD/OFF']['cheaper'],1)

    def test_commands(self):
        with tempfile.TemporaryDirectory() as d:
            for cmd in ('v30','stops','regimes','fxcompare','flowtest'):
                self.assertIn(cmd,telegram25.COMMANDS)
                self.assertIn('V30',telegram25.report(Path(d),cmd))
