import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import engine24
import forward29
import study281
import study29
import tape29
import telegram25
from test_replay194 import bars
from test_v28 import flat
from study29 import STEP, DAY


def features(stamp):
    return dict(asof=stamp-STEP,regime='UP',score=80,rv=1.,efficiency=.5,
                breakout=True,wick_reject=False,failed_break=False,confirmed=False)


def case(i):
    start=(i+1)*STEP
    x=study29.features(features(start),'LONG',start)
    return dict(x=x,y=i%2,start=start,symbol=str(i%57),side='LONG',regime='UP',
                base=dict(amb=False,r=.5 if i%2 else -1),delay=None,retest=None)


class Model(unittest.TestCase):
    def test_feature_clock(self):
        f=features(5*STEP)
        for t in (4*STEP,6*STEP):
            self.assertIsNone(study29.features(f,'LONG',t))
        self.assertIsNone(study29.features(dict(f,rv=float('inf')),'LONG',5*STEP))
        self.assertIsNotNone(study29.features(f,'LONG',5*STEP))

    def test_label(self):
        start=5*STEP
        ctx=dict(entry21=features(start),atr=1)
        rows=flat(480)
        rows[9][1:]=[100,100.6,100,100.5]
        a=study29.observation(ctx,start,'LONG','S',99,rows,dict(market={}))
        rows[8][3]=98
        b=study29.observation(ctx,start,'LONG','S',99,rows,dict(market={}))
        self.assertEqual((a['y'],b['y']),(1,0))
        self.assertEqual(a['x'],b['x'])

    def test_spacing(self):
        rows=[dict(case(i),symbol='A') for i in [31,0,1,32]]
        self.assertEqual([x['start'] for x in study29.spaced(rows)],[STEP,33*STEP])

    def test_fold_embargo(self):
        rows=[case(i) for i in range(300)]
        first=list(study29.predictions(rows))
        self.assertEqual(len(first),180)
        for r in rows[88:]:
            r['y']=1
            r['base']['r']=2.
        second=list(study29.predictions(rows))
        self.assertEqual([x[1:3] for x in first[:60]],[x[1:3] for x in second[:60]])
        self.assertNotEqual(first[-1][1:3],second[-1][1:3])

    def test_brier_and_regime(self):
        items=[(case(1),.75,.5,1),(case(0),.25,.5,1)]
        r=study29.evaluate(items)
        self.assertEqual((r['brier_gain'],r['taken'],r['delta']),(.1875,1,.5))
        items[0][0]['base']['amb']=True
        self.assertEqual(study29.evaluate(items)['eligible'],1)

    def test_persistence(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            now=500*STEP
            start=now+STEP
            rows=[case(i) for i in range(200)]
            db=sqlite3.connect(root/'strategy_lab_v1.db')
            db.execute('create table samples(symbol,start,side,birth,context)')
            for sym,t in [('A',start),('B',now)]:
                db.execute('insert into samples values (?,?,?,?,?)',(sym,t,'LONG',t,json.dumps({'entry21':features(t)})))
            db.commit()
            db.close()
            with patch('study29.time.time',return_value=(now+1)/1000):
                self.assertEqual(study29.predict_pending(root,rows,now),1)
                self.assertEqual(study29.predict_pending(root,rows,now),1)
            rows.append(dict(case(1),symbol='A',start=start))
            report=study29.run(root,[dict(observation=r) for r in rows],start+DAY)
            self.assertEqual((report['saved'],report['forward']['n']),(1,1))
            self.assertEqual(study29.run(root,[dict(observation=r) for r in rows[:-1]],start+DAY)['forward']['n'],1)

    def test_late_write(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            now=500*STEP
            db=sqlite3.connect(root/'strategy_lab_v1.db')
            db.execute('create table samples(symbol,start,side,birth,context)')
            db.execute('insert into samples values (?,?,?,?,?)',('A',now+STEP,'LONG',now,json.dumps({'entry21':features(now+STEP)})))
            db.commit()
            db.close()
            with patch('study29.time.time',return_value=(now+STEP)/1000):
                self.assertEqual(study29.predict_pending(root,[case(i) for i in range(200)],now),0)


class Research(unittest.TestCase):
    def test_prospective_parity(self):
        for fx in (False,True):
            rows=bars(2000)
            start=600*STEP
            state=forward29.blank(start)
            for n in (604,616,690,899,899,1225,1700,2000):
                first=state['next']//STEP-32
                forward29.advance(state,rows[first:n],fx,start)
                ref=study281.evaluate(rows[:n],fx,start,engine24.trade,engine24.summary,engine24.active)
                self.assertEqual(forward29.snapshot(state)['parts']['forward'],ref['parts']['forward'])

    def test_gap(self):
        start=100*STEP
        rows=bars(200)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/'start281').write_text(str(start))
            with patch('history21.UNIVERSE',['BTCUSDT']):
                a=forward29.update(root,{'BTC/USDT:USDT':rows[:135]+rows[136:]},180*STEP,[])
                self.assertEqual(a['groups']['crypto']['fresh'],35)
                self.assertEqual(a['groups']['crypto']['lag'],['BTCUSDT'])
                b=forward29.update(root,{'BTC/USDT:USDT':rows},180*STEP,[])
                self.assertEqual(b['groups']['crypto']['fresh'],80)
                self.assertEqual(b['groups']['crypto']['lag'],[])
                c=forward29.update(root,{'BTC/USDT:USDT':rows},180*STEP,[])
                self.assertEqual(b,c)
                self.assertIn('newton',forward29.render(b))

    def test_review(self):
        r=dict(n=100,markets=4,positive=3,double=.01)
        self.assertEqual(forward29.decision(r,29*DAY,True),'COLLECT')
        self.assertEqual(forward29.decision(r,30*DAY,False),'COLLECT')
        self.assertEqual(forward29.decision(r,30*DAY,True),'REVIEW')
        for change in (dict(positive=2),dict(double=0)):
            self.assertEqual(forward29.decision(dict(r,**change),30*DAY,True),'REJECT')

    def test_overlap_risk(self):
        rows=[dict(opened_ms=o,closed=c,pnl=p) for o,c,p in [(1,3,-10),(2,5,-10),(5,9,10),(6,7,-10)]]
        a=study29.risk(rows)
        self.assertEqual((a['net'],a['dd'],a['reduced']),([-20.,-15.],[30.,25.],1))
        self.assertEqual(a,study29.risk(rows[::-1]))
        self.assertEqual(study29.risk([dict(opened_ms=2,closed=None,pnl=10)])['status'],'INCOMPLETE')

    def test_private_commands(self):
        with tempfile.TemporaryDirectory() as d:
            for cmd in ('flow','m5','fxcost','risk29','v29'):
                self.assertIn(cmd,telegram25.COMMANDS)
                self.assertTrue(telegram25.report(Path(d),cmd))
            self.assertFalse(telegram25.authorized({'message':{'chat':{'type':'group','id':1},'from':{'id':1}}},'1'))


class Public(unittest.TestCase):
    def test_snapshot_delta(self):
        tape=tape29.Tape(100)
        event=dict(topic='tickers.BTCUSDT',type='delta',data={'bid1Price':'100'},ts=105)
        tape.event(event,106)
        self.assertFalse(tape.quotes)
        tape.event(dict(event,type='snapshot',data=dict(ask1Price=101,bid1Price=99,openInterest=5,
                         fundingRate=.001,nextFundingTime=500)),110)
        tape.event(dict(event,ts=120),120)
        m=tape29.metrics(tape.quotes['BTCUSDT'],125)
        self.assertAlmostEqual(m['spread'],20000/201,places=4)
        self.assertEqual((m['funding'],m['oi']),(10,5))
        self.assertFalse(tape29.metrics(tape.quotes['BTCUSDT'],40000))

    def test_dedup(self):
        t=tape29.Tape(100)
        trade=dict(T=900,v='3',i='a',s='BTCUSDT',S='Buy')
        t.event(dict(topic='publicTrade.BTCUSDT',data=[trade,trade,dict(trade,S='Sell',v=1,i='b')]),1000)
        r=t.snap(1000,0,True)['BTCUSDT']
        self.assertEqual((r['n'],r['cvd'],r['delta']),(2,2,.5))
        self.assertIsNone(t.snap(1000,0,True)['ETHUSDT']['cvd'])

    def test_bad_event(self):
        t=tape29.Tape(100)
        t.event(dict(topic='publicTrade.BTCUSDT',data=[dict(T=501,v='nan',i='q',s='BTCUSDT',S='Buy')]),1000)
        self.assertEqual(t.rejected,1)

    def test_partial_and_restart(self):
        with tempfile.TemporaryDirectory() as d,patch('builtins.print'):
            t=tape29.Tape(105)
            t.flush(Path(d),320000,True)
            t.flush(Path(d),321000,True)
            t.flush(Path(d),620000,True)
            db=sqlite3.connect(Path(d)/'flow29.db')
            self.assertEqual(db.execute('select continuous from snapshots order by bucket').fetchall(),[(0,),(1,)])
            db.close()

    def test_fx_cost(self):
        with tempfile.TemporaryDirectory() as d,patch('builtins.print'):
            root=Path(d)
            t=tape29.Tape(0)
            stamp=10*3600000
            data=t.snap(stamp,stamp,True)
            data['EURUSDUSDT']['spread']=2
            tape29.save(root,stamp,stamp,data,True)
            tape29.report(root,t,stamp,True,0)
            r=json.loads((root/'tape29.json').read_text())
            self.assertEqual(r['fx']['EURUSDUSDT']['scenario'],15.)
            self.assertIsNone(r['fx']['USDJPYUSDT']['scenario'])


class Collect(unittest.TestCase):
    def test_only_aggregates(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            state={'PNL27':{'utc':'now','data':{'n':2}},'DEMO20':{'data':{'trades':['private']}}}
            for t,n in [(DAY,1),(DAY+60,1),(DAY+STEP,2),(100*DAY,1)]:
                self.assertEqual(study29.collect(root,state,t),n)
            db=sqlite3.connect(root/'study29.db')
            value=db.execute('SELECT summary FROM metrics').fetchone()[0]
            self.assertNotIn('private',value)
            self.assertIn('PNL27',value)
            db.close()

    def test_cvd_gap(self):
        blocks=[(i*tape29.STEP,True,{'BTCUSDT':{'cvd':i}}) for i in range(12)]
        now=12*tape29.STEP+16000
        self.assertEqual(tape29.cvd_hour(blocks,'BTCUSDT',now),66)
        self.assertIsNone(tape29.cvd_hour(blocks[1:],'BTCUSDT',now))
        blocks[5]=(blocks[5][0],False,blocks[5][2])
        self.assertIsNone(tape29.cvd_hour(blocks,'BTCUSDT',now))
