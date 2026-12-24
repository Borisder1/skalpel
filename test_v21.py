from datetime import datetime,timezone
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock,patch
from types import SimpleNamespace
import json
import sqlite3
import tempfile
import entry21 as e
import history21 as h
import fx_demo
import racer20
from strategy_diagnostics import M15
from test_replay194 import bars


def sample():
    return [[i*M15,100.,101.,99.,100.,1.] for i in range(65)]


class Features(TestCase):
    def test_sweep_requires_confirmation(self):
        rows=sample()
        rows[-2][1:5]=[99.5,100.2,98,100]
        self.assertFalse(e.features(rows,'LONG')['confirmed'])
        rows[-1][1:]=[100,101,99.9,100.9,2.]
        f=e.features(rows,'LONG')
        self.assertEqual((f['swept'],f['confirmed'],f['passed']),(True,True,True))
        self.assertEqual(f['asof'],65*M15)
        mirror=[[t,200-o,200-l,200-hi,200-c,v] for t,o,hi,l,c,v in rows]
        self.assertEqual(e.features(mirror,'SHORT'),f)

    def test_failure_vs_wick(self):
        rows=sample()
        rows[-1][2]=102
        self.assertTrue(e.features(rows,'LONG')['wick_reject'])
        self.assertFalse(e.features(rows,'LONG')['failed_break'])
        rows[-2][2]=103
        rows[-2][4]=102
        f=e.features(rows,'LONG')
        self.assertTrue(f['failed_break'])
        self.assertFalse(f['passed'])

    def test_shock(self):
        rows=sample()
        rows[-1][2]=110
        rows[-1][4]=109
        f=e.features(rows,'LONG')
        self.assertEqual(f['regime'],'SHOCK')
        self.assertFalse(f['passed'])

    def test_trend(self):
        rows=[[i*M15,100+i,101+i,99+i,100.8+i,1] for i in range(65)]
        self.assertEqual(e.features(rows,'LONG')['regime'],'UP')
        self.assertFalse(e.features(rows,'SHORT')['passed'])

    def test_invalid(self):
        for i,v in [(0,0),(2,float('inf')),(4,110),(5,-1)]:
            rows=sample()
            rows[-1][i]=v
            with self.assertRaises(ValueError):
                e.features(rows,'LONG')

    def test_dst(self):
        def stamp(month,day,hour):
            return int(datetime(2026,month,day,hour,tzinfo=timezone.utc).timestamp()*1000)
        self.assertEqual(e.session(stamp(3,10,12)),'OVERLAP')
        self.assertEqual(e.session(stamp(2,10,12)),'LONDON')
        self.assertEqual(e.session(stamp(7,7,17)),'NY')
        self.assertEqual(e.session(stamp(7,11,12)),'OFF')

    def test_fx_retest(self):
        for hour,name in [(8,'FX21_LONDON'),(13,'FX21_NY')]:
            rows=sample()
            start=int(datetime(2026,12,10,hour,tzinfo=timezone.utc).timestamp()*1000)
            for i,r in enumerate(rows):
                r[0]=start+(i-59)*M15
            rows[-2][1:5]=[100,103,99.9,102]
            rows[-1][1:5]=[101,103,100.5,102]
            self.assertEqual(e.opening_retest(rows)[name],1)
            rows[-1][3]=101.5
            self.assertNotIn(name,e.opening_retest(rows))
            x=Mock()
            self.assertEqual(fx_demo.enter(x,{},None,None,dict(pattern=name),10,3000),'RESEARCH_ONLY')
            self.assertFalse(x.mock_calls)

    def test_forward(self):
        with tempfile.TemporaryDirectory() as tmp:
            file=Path(tmp)/'lab.db'
            db=sqlite3.connect(file)
            db.executescript("""CREATE TABLE samples(symbol,birth,side,gate,start,context);
              CREATE TABLE trials19(symbol,birth,side,result);""")
            ctx=dict(entry21=e.features(sample(),'SHORT'))
            for i in range(4):
                db.execute("INSERT INTO samples VALUES('ABC',?,'SHORT','ZONE',?,?)",
                           (i,66*M15,json.dumps(ctx if i else {})))
                if i<3:
                    db.execute("INSERT INTO trials19 VALUES('ABC',?,'SHORT',?)",
                               (i,json.dumps(dict(trials=dict(market={'1.65':dict(ambiguous=i==2,budget_r=-.7)})))))
            db.commit()
            db.close()
            result=e.forward(file)
            self.assertEqual(result['counts'],dict(ambiguous=1,scored=3,unresolved=1))
            self.assertEqual(result['groups']['baseline/SHORT']['n'],2)
            self.assertEqual(result['groups']['grade/SHORT/skip']['n'],1)
            self.assertTrue(any(k.startswith('session/') for k in e.forward(file,True)['groups']))


class History(TestCase):
    def test_resume_and_increment(self):
        end=200*h.DAY
        starts=[]
        def fetch(route,p):
            starts.append(p['start'])
            return [[t,1,2,1,2,3] for t in reversed(range(p['start'],p['end']+1,M15))]
        with tempfile.TemporaryDirectory() as tmp:
            file=Path(tmp)/'test.db'
            def advance(call=fetch,day=end):
                return h.advance(file,'BTCUSDT',day,call)
            self.assertIsNone(advance())
            with self.assertRaises(ValueError):
                advance(lambda *_:[])
            for i in range(10):
                out=advance()
            self.assertEqual((len(out),len(starts)),(11000,11))
            self.assertEqual(advance(),out)
            self.assertEqual(advance(day=end+h.DAY)[-1][0],end+h.DAY-M15)
            self.assertEqual(starts[-1],end)
            self.assertEqual(len(starts),12)
            with self.assertRaises(ValueError):
                advance(day=end+1)

    def test_purge_and_opportunity(self):
        rows=[[i*M15,100,101,99,100,1] for i in range(h.SIZE)]
        states=[SimpleNamespace(setup=SimpleNamespace(valid=False))]*len(rows)
        for i in (1760,1761,4830,4840):
            states[i-1]=SimpleNamespace(setup=SimpleNamespace(valid=True,born_bar=i-1,dir=-1),atr=2)
        out=h.compare(rows,states)
        self.assertEqual(out['counts']['purged'],1)
        self.assertEqual(out['counts']['overlap'],1)
        self.assertEqual(out['groups']['SHORT/filtered']['n'],2)
        self.assertEqual(out['groups']['SHORT/filtered']['mean'],0)
        self.assertLess(out['groups']['SHORT/baseline']['mean'],0)
        self.assertEqual(len(out['periods']),3)

    def test_full_replay(self):
        rows=bars(h.SIZE)
        out={}
        r=racer20.run(rows,rows,{},paired=out)
        self.assertEqual(r['bars'],11000)
        self.assertEqual(len(out['periods']),3)
        json.dumps(out,allow_nan=False)
