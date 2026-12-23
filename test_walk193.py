import json
import sqlite3
from unittest import TestCase
from walk193 import CUTOFF, PURGE, report


class Walk(TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("""
        CREATE TABLE samples(symbol,birth,side,gate,start);
        CREATE TABLE trials19(symbol,birth,side,result,attempts);""")
        self.seq = 0

    def add(self, t, r, sym='A', side='SHORT', gate='RANGE_MTF_REV', other=None,
            attempts=1, version=192, ambiguous=False):
        self.seq += 1
        key = (sym,self.seq,side)
        self.db.execute('INSERT INTO samples VALUES(?,?,?,?,?)', (*key,gate,t))
        modes = {'market':{'1.65':dict(budget_r=r,cost_to_stop=.25,ambiguous=ambiguous)}}
        if other is not None:
            modes['0.25'] = {'1.65':dict(budget_r=other)}
        raw = json.dumps(dict(trials=modes,version=version)) if r is not None else None
        self.db.execute('INSERT INTO trials19 VALUES(?,?,?,?,?)', (*key,raw,attempts))

    def test_stats(self):
        self.add(CUTOFF-1,2)
        self.add(CUTOFF,-1,'B',ambiguous=True)
        self.add(CUTOFF+PURGE,1)
        self.add(CUTOFF,None)
        self.add(CUTOFF,None,attempts=5)
        self.add(CUTOFF,12,side='LONG')
        self.add(CUTOFF,12,gate='OTHER')
        self.add(CUTOFF,float('nan'))
        self.db.execute('PRAGMA query_only=ON')
        data=report(self.db)
        json.dumps(data,allow_nan=False)
        self.assertEqual((data['invalid'],data['pending'],data['unresolved']),(1,1,1))
        self.assertEqual((data['pre']['n'],data['post']['n']),(1,2))
        s=data['short']
        self.assertEqual((s['wins'],s['losses'],s['pf']),(2,1,3))
        self.assertEqual((s['ex_top_symbol'],s['clean_n'],s['nonoverlap_n']),(-1,2,2))
        self.assertAlmostEqual(s['stress_mean'],.56667)

    def test_purge_and_group(self):
        for i in range(99):
            self.add(CUTOFF-PURGE,1)
        self.add(CUTOFF-PURGE+1,1)
        for i in range(31):
            self.add(CUTOFF,-1,other=2)
        self.assertEqual(report(self.db)['all_wf']['folds'],0)
        self.add(CUTOFF-PURGE,1)
        w=report(self.db)['short_wf']
        self.assertEqual((w['n'],w['selected'],w['mean']),(31,{'market':1},-1))

    def test_no_fill_and_abstention(self):
        for i in range(100):
            self.add(CUTOFF-PURGE,-1,other=1)
        for i in range(30):
            self.add(CUTOFF,-1)
        for i in range(100):
            self.add(CUTOFF+PURGE,-1,other=-2)
        for i in range(30):
            self.add(CUTOFF+2*PURGE,1)
        w=report(self.db)['all_wf']
        self.assertEqual(w['selected'],{'0.25':2,'skip':1})
        self.assertEqual(w['n'],160)
        self.assertEqual(w['mean'],-1.25)

    def test_no_legacy_fill_inference(self):
        for i in range(100):
            self.add(CUTOFF-PURGE,1,version=191)
        for i in range(30):
            self.add(CUTOFF,-1)
        self.assertEqual(report(self.db)['short_wf']['folds'],0)
