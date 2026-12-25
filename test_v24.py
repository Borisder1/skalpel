from unittest import TestCase
from unittest.mock import patch,Mock
from pathlib import Path
import tempfile
import json
import os
import sqlite3

import dispatch24
import engine24 as e
import lab24
import markets24 as m
from test_replay194 import bars


class Factory(TestCase):
    def test_isolation(self):
        with patch.dict(os.environ,{'EXCHANGE_TEST_SECRET':'private'}),patch('lab24.subprocess.run') as child:
            child.return_value.stdout='{}'
            lab24.compute([],True)
            self.assertNotIn('EXCHANGE_TEST_SECRET',child.call_args.kwargs['env'])

    def test_child(self):
        result=lab24.compute(bars(420),False)
        self.assertEqual(result['grid'],324)
        self.assertEqual(result['status'],'SKIP')

    def test_holdout(self):
        rows=bars(1600)
        a=e.run(rows)
        for r in rows[1200:]:
            r[1:5]=[100,110,90,100]
        b=e.run(rows)
        self.assertEqual({k:v for k,v in a.items() if k not in ('status','test','mc')},
                         {k:v for k,v in b.items() if k not in ('status','test','mc')})

    def test_causal(self):
        rows=bars(130)
        self.assertEqual(e.frame(rows,90),e.frame(rows[:91],90))

    def test_ambiguous_gap(self):
        rows=[[0,1,1,1,1,1],[1,100,103,97,101,1]]
        r,c,b=e.trade(rows,0,1,1,2,1,.00075)
        self.assertTrue(b)
        self.assertAlmostEqual(r,-1)
        self.assertGreater(c,0)

    def test_archives(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=sqlite3.connect(root/'fx23.db')
            db.execute('create table bars(sym,t,o,h,l,c,v)')
            db.executemany('insert into bars values(?,?,?,?,?,?,?)',[('X',i*e.STEP,1,1,1,1,1) for i in [1,3,4]])
            db.commit()
            db.close()
            self.assertEqual(len(lab24.history(root,'X',True)),2)

    def test_fee(self):
        self.assertEqual(lab24.estimate([dict(symbol='BTC',fee=1,entry_price=100,initial_qty=10)]),
                         dict(n=1,bps=5.))

    def test_ml(self):
        self.assertGreater(e.probability(e.fit([([1,0,0,0],1)]*15),[1,0,0,0]),.5)


class Sources(TestCase):
    def test_closed(self):
        raw=bars(90)
        self.assertEqual(len(m.normalize(raw[::-1],e.STEP,raw[-1][0])),89)
        with self.assertRaises(ValueError):
            m.normalize(raw[::-1],e.STEP,raw[-1][0]+2*e.STEP)

    def test_aggressors(self):
        rows=[dict(size=3,side='Buy',time=1),dict(size=1,side='Sell',time=2)]
        self.assertEqual(m.orderflow(rows,3),dict(n=2,delta=.5))
        self.assertIsNone(m.orderflow(rows,900000))

    def test_ecb(self):
        data='<root>'+''.join(f'<day time="2026-01-0{i}"><r currency="USD" rate="2"/><r currency="JPY" rate="300"/></day>' for i in (1,2))+'</root>'
        self.assertEqual(m.crosses(data)['USDJPY'][0][1],150)

    @patch.dict(os.environ,{'TELEGRAM_CHAT_ID':'1'})
    @patch('dispatch24.start')
    def test_dispatch(self,start):
        with patch('dispatch24.time.time',return_value=1000):
            for user,chat,ts in [(2,'private',999),(1,'group',999),(1,'private',1),(1,'private',999)]:
                dispatch24.command({'from':{'id':user},'chat':{'id':1,'type':chat},'date':ts})
        start.assert_called_once()

    @patch.dict(os.environ,{'SKALPEL24_URL':'https://example.onrender.com','SKALPEL24_SECRET':'x'*48})
    @patch('dispatch24.send')
    def test_single_message(self,send):
        with tempfile.TemporaryDirectory() as d:
            for _ in range(2):
                dispatch24.deliver(Path(d),True)
        send.assert_called_once()
        self.assertNotIn('x'*48,send.call_args.args[0])


class Web(TestCase):
    def setUp(self):
        config=patch.dict(os.environ,{'SKALPEL24_SECRET':'a'*48})
        config.start()
        self.addCleanup(config.stop)
        import web24
        self.web=web24
        self.client=web24.app.test_client()

    def test_login(self):
        c=self.client
        self.assertEqual(c.get('/api/report').status_code,401)
        self.assertEqual(c.post('/login',json={'code':'bad'}).status_code,401)
        result=c.post('/login',json={'code':self.web.key('viewer')})
        self.assertIn('Secure',result.headers['Set-Cookie'])
        self.assertEqual(c.get('/api/report').status_code,200)
        c.post('/logout',json={})
        self.assertEqual(c.get('/api/report').status_code,401)

    def test_relay(self):
        c=self.client
        body={'utc':1,'fx':[],'research':{},'fee':{},'status':{}}
        def post(role):
            return c.post('/publish',json=body,headers={'Authorization':'Bearer '+self.web.key(role)})
        self.assertEqual(post('viewer').status_code,403)
        self.assertEqual(post('upload').status_code,204)
        body['account']='fake'
        self.assertEqual(post('upload').status_code,400)


class Radar(TestCase):
    def test_current_closed_only(self):
        candles=bars(80)
        end=candles[-1][0]
        report=lab24.screen({'BTC/USDT:USDT':candles,'STALEUSDT':candles[:-2]},end)
        self.assertEqual(list(report['items']),['BTCUSDT'])
        self.assertEqual(report,lab24.screen({'BTC/USDT:USDT':candles[:-1]},end))

    def test_publication_allowlist(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'SKALPEL24_SECRET':'x'*48,
             'SKALPEL24_URL':'https://example.onrender.com'}),patch('dispatch24.send'),patch('dispatch24.requests.post') as post:
            body=dict(utc=10,fx=[],research={},status={},fee={},account='private')
            (Path(d)/'research24.json').write_text(json.dumps(body))
            post.return_value.status_code=204
            dispatch24.deliver(Path(d))
            self.assertNotIn('account',post.call_args.kwargs['json'])
