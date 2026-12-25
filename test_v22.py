import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch, Mock

from market_transport import Pacer
from research194 import _cutoff22
from strategy_diagnostics import M15
import study22 as st


class Study(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name)/'lab.db'
        self.db = sqlite3.connect(self.file)
        self.addCleanup(self.db.close)

    @patch('market_transport.time.monotonic')
    def test_pacer(self,clock):
        p = Pacer()
        r = Mock(status_code=200,headers={})
        for when in (1,1.1,10,20,30,40):
            clock.return_value=when
            p.backoff(r,0)
        self.assertEqual(p.snapshot(),dict(interval_ms=500,limits=6,pressure=4,pause_s=8))
        self.assertFalse(p.acquire(45))
        clock.return_value=341
        p.recover()
        self.assertEqual(p.snapshot()['interval_ms'],475)

    def test_cutoff(self):
        stamp = _cutoff22(self.file.with_suffix('.start'))
        with patch('research194.time.time',return_value=stamp/1000+120):
            self.assertEqual(_cutoff22(self.file.with_suffix('.start')),stamp)

    def test_gate(self):
        f=dict(regime='UP',score=50,confirmed=False,breakout=True,
               failed_break=False,wick_reject=False,passed=False)
        self.assertEqual({k for k,v in st.masks(f,'LONG').items() if v},{'score','all'})
        self.assertFalse(st.masks(f,'SHORT')['score'])
        f.update(score=80,regime='SHOCK')
        self.assertFalse(st.masks(f,'LONG')['shock'])

    def test_paired(self):
        a=dict(v21=False,score=True)
        b=dict(v21=True,score=True)
        result=st.summarize([(0,2,a),(0,-1,b)],'score')
        self.assertEqual((result['delta'],result['per_r']),(1,.5))
        self.assertIsNone(st.summarize([], 'score')['mean'])

    def test_walk(self):
        def event(period,r):
            return period,r,{k:k in ('score','all') for k in st.ARMS}
        def pick(r,n):
            return st.evaluate([event(0,1)]*n+[event(1,r)]*11)['folds'][0]
        self.assertEqual(pick(100,9)['selected'],'skip')
        self.assertEqual(pick(-50,10)['selected'],pick(50,10)['selected'])
        self.assertEqual(pick(-50,10)['test']['mean'],-50)

    def test_short(self):
        self.db.executescript('''CREATE TABLE samples(symbol,birth,side,gate,start);
          CREATE TABLE trials19(symbol,birth,side,result,attempts);''')
        for i,(start,amb) in enumerate([(2,False),(3,False),(4,True),(5,False),(35,False)]):
            self.db.execute("INSERT INTO samples VALUES('X',?,'SHORT','RANGE_MTF_REV',?)",(i,start*M15))
            raw=json.dumps({'trials':{'market':{'1.65':dict(budget_r=1,ambiguous=amb)}}})
            self.db.execute("INSERT INTO trials19 VALUES('X',?,'SHORT',?,1)",(i,raw))
        self.db.commit()
        d=st.recovery(self.file,2*M15)
        self.assertEqual([d[k]['n'] for k in ('previous','prospective','spaced')],[1,3,2])
        self.assertEqual(d['counts'],{'new_ambiguous':1})
        self.assertEqual(d['status'],'COLLECT')

    def test_fx(self):
        self.db.executescript('''CREATE TABLE scans(symbol,bucket,reason);
            CREATE TABLE details191(symbol,bucket,data);''')
        for i in (0,1,2):
            self.db.execute("INSERT INTO scans VALUES('FX',?,'SPREAD')",(i*M15,))
        self.db.execute("INSERT INTO details191 VALUES('FX',0,?)",
                        (json.dumps(dict(spread_pips=4,limit_pips=2,news='NEWS')),))
        self.db.commit()
        d=st.forex(self.file,2*M15)['FX/OFF']
        self.assertEqual([d[k] for k in ('n','measured','news','over','median_ratio')],[2,1,1,1,2])
