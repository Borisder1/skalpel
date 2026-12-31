from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import zlib

import close33
import edge34 as lab
import paths34 as p
import public31
import telegram25
from market_transport import boundary_delay

T = 100*p.DAY
M = lab.STEP


def flat():
    return [[T+i*p.MIN,100,100,100,100] for i in range(480)]


def replay(rows,side='LONG',events=()):
    return p.evaluate(T,side,99 if side=='LONG' else 101,1,rows,events)


class Paths(TestCase):
    def test_long_short_and_price_targets(self):
        for side in ('LONG','SHORT'):
            rows = flat()
            rows[1][2 if side=='LONG' else 3] = 103 if side=='LONG' else 97
            a = replay(rows,side)
            self.assertEqual([a[k]['reason'] for k in ('2R','3R','5R')],['tp','tp','time'])
            self.assertLess(a['5R']['net'],0)
            self.assertLess(a['2R']['stress'],a['2R']['net'])
            self.assertLess(a['2R']['net'],2)
            self.assertEqual(a['cheap'],a['2R'])

    def test_tie_stop_and_adverse_gap(self):
        r = flat()
        r[0][2:4] = [106,98]
        a = replay(r)
        self.assertTrue(a['5R']['tie'])
        self.assertAlmostEqual(a['2R']['net'],-1)
        r[0][1:] = [100]*4
        r[1][1:] = [98]*4
        self.assertLess(replay(r)['2R']['net'],-1.5)
        r[1][1:] = [103,104,97,100]
        self.assertEqual(replay(r)['2R']['reason'],'tp')

    def test_lock_is_next_minute_and_costs_real(self):
        r = flat()
        r[0][2:4] = [101,99.5]
        r[1][1:] = [101,102,101,102]
        self.assertEqual(replay(r)['protect']['reason'],'tp')
        r[1][1:] = [100]*4
        r[2][2] = 102
        a = replay(r)
        self.assertLess(a['protect']['net'],0)
        self.assertGreater(a['2R']['net'],0)

    def test_confirm_on_next_open_only(self):
        r = flat()
        self.assertNotIn('confirm',replay(r))
        r[9][2] = r[9][4] = 102
        r[10][1:] = [101,102,100,101]
        self.assertEqual(replay(r)['confirm']['reason'],'time')
        r[10][1:] = [98]*4
        self.assertNotIn('confirm',replay(r))

    def test_funding_validation_and_symmetry(self):
        e = dict(fundingRateTimestamp=str(T+p.MIN),fundingRate='0.001')
        r = flat()
        for side,sign in [('LONG',1),('SHORT',-1)]:
            a = replay(r,side,[e])['2R']
            self.assertGreater(sign*a['carry'],0)
            self.assertAlmostEqual(a['net'],a['price']-a['fee']-a['carry'])
        for events in ([e,e],[dict(e,fundingRate='nan')],[dict(e,fundingRateTimestamp=T-1)]):
            with self.assertRaises(ValueError):
                replay(r,events=events)
        for rows in (r[1:],r[:-1],r[:5]+r[6:]):
            with self.assertRaises(ValueError):
                replay(rows)

    def test_rs_threshold_and_abstention_denominator(self):
        a = replay(flat())
        rows = [(T,'X','LONG',-.015,a),(T,'Y','LONG',-.016,a),(T,'Z','SHORT',None,a)]
        out = p.summarize(rows)
        self.assertEqual(out['unknown_rs'],1)
        self.assertNotIn('SHORT',out['rs'])
        rs = out['rs']['LONG']
        self.assertEqual(rs['rejected'],1)
        self.assertAlmostEqual(rs['filtered'],rs['base']/2,places=5)
        confirm = out['arms']['confirm']
        self.assertEqual((confirm['per'],confirm['trade'],confirm['n']),(0,None,0))

    def test_review_needs_two_complete_windows_and_broad_result(self):
        def window():
            a = dict(n=100,days=25,symbols=5,stress=.2,ex_best=1,positive=3)
            return dict(counts=dict(done=100),arms={'2R':a})
        c = dict(A=window(),B=window())
        now = T+61*p.DAY
        self.assertEqual(p.review(c,T,now-1),'COLLECT')
        c['B']['counts']['missing'] = 6
        self.assertEqual(p.review(c,T,now),'INCOMPLETE')
        self.assertNotIn('status',c['A']['arms']['2R'])
        c['B']['counts'].clear()
        c['B']['counts']['done'] = 100
        c['B']['arms']['2R']['ex_best'] = -.1
        self.assertEqual(p.review(c,T,now),'COMPLETE')
        self.assertEqual(c['A']['arms']['2R']['status'],'REVIEW')
        self.assertEqual(c['B']['arms']['2R']['status'],'REJECT')

    def test_stress_and_concentration(self):
        a = dict(net=2,stress=1,tie=False,reason='tp')
        b = dict(a,net=-1,stress=-2)
        r = p.stats([(T,'x',a),(T+p.DAY,'x',b),(T+2*p.DAY,'y',None)])
        self.assertEqual((r['wins'],r['dd'],r['ex_best']),(1,1,-2))
        self.assertAlmostEqual(r['per'],1/3,places=5)


class Journal(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = sqlite3.connect(self.root/'strategy_lab_v1.db')
        self.addCleanup(self.src.close)
        self.db = sqlite3.connect(self.root/'edge34.db')
        self.addCleanup(self.db.close)
        self.src.executescript('''CREATE TABLE samples(symbol,start,birth,side,stop,context);
            CREATE TABLE minute_cache(symbol,start,pack);''')

    def add(self,t,sym='X'):
        with self.src:
            self.src.execute('INSERT INTO samples VALUES(?,?,?,?,?,?)',
                (sym,t,'b','LONG',99,json.dumps(dict(atr=1,rs281=-.02))))

    def pack(self,rows):
        with self.src:
            self.src.execute('INSERT INTO minute_cache VALUES(?,?,?)',
                ('X',T,zlib.compress(json.dumps([rows,[]]).encode())))

    def test_reserved_before_window_missing_never_replaced(self):
        first = lab.schema(self.db,T-2*M)
        self.assertEqual(first,T)
        for t in (T,T+M,T+p.HOLD):
            self.add(t)
            with patch('edge34.time.time',return_value=(t-500)/1000):
                lab.register(self.db,self.src,first,t-1000)
        self.assertEqual(lab.schema(self.db,T+p.DAY),T)
        self.assertEqual(self.db.execute('SELECT t FROM slots ORDER BY t').fetchall(),[(T,),(T+p.HOLD,)])
        lab.settle(self.db,self.src,T+p.HOLD+p.DAY)
        self.assertEqual(lab.crypto(self.db)['A']['counts'],dict(missing=1,pending=1))
        self.pack(flat())
        lab.settle(self.db,self.src,T+p.HOLD+p.DAY)
        self.assertEqual(lab.crypto(self.db)['A']['counts']['missing'],1)

    def test_no_late_registration_no_leakage_across_blocks(self):
        first = lab.schema(self.db,T-2*M)
        self.add(T)
        with patch('edge34.time.time',return_value=T/1000):
            lab.register(self.db,self.src,first,T-100)
        self.assertEqual(self.db.execute('SELECT count(*) FROM slots').fetchone()[0],0)
        self.assertIsNone(lab.cohort(T+lab.WINDOW-M,T))
        self.assertEqual(lab.cohort(T+lab.WINDOW,T),'B')
        self.assertIsNone(lab.cohort(T+2*lab.WINDOW,T))

    def test_end_to_end_and_private_reports(self):
        self.add(T)
        self.pack(flat())
        with closing(sqlite3.connect(self.root/'forecast32.db')) as db,db:
            db.execute('CREATE TABLE forecasts(symbol,t,fx,seen,payload)')
            db.execute('INSERT INTO forecasts VALUES(?,?,?,?,?)',('EUR',T,1,T+5,forecast()))
        with closing(sqlite3.connect(self.root/'fx23.db')) as db,db:
            db.execute('CREATE TABLE bars(sym,t,o,h,l,c,v)')
            db.executemany("INSERT INTO bars VALUES('EUR',?,?,?,?,?,?)",bars().values())
        now = T+p.DAY
        state,n = lab.update(self.root,now)
        self.assertEqual(n,1)
        self.assertEqual(lab.update(self.root,now)[1],0)
        self.assertEqual(state['crypto']['history']['counts'],dict(done=1))
        self.assertEqual(state['fx']['history']['hours']['8']['n'],1)
        for cmd,tag in [('v34','5R'),('rs34','LONG'),('fx34','8 год')]:
            self.assertIn(cmd,telegram25.COMMANDS)
            msg = telegram25.report(self.root,cmd)
            self.assertIn(tag,msg)
            self.assertLess(len(msg),3800)
        self.assertEqual(self.src.total_changes,2)

    def test_invalid_cache_not_zero_or_abort(self):
        self.add(T)
        self.pack(flat()[1:])
        with patch('builtins.print'):
            state,_ = lab.update(self.root,T+p.DAY)
        self.assertEqual(state['crypto']['history'],dict(counts=dict(invalid=1)))
        self.assertNotIn('fx',state)


def forecast(**changes):
    return json.dumps(dict(dict(active=True,side=1,cost=15,through=T),**changes))


def bars():
    return {T+i*M:(T+i*M,100,103,99,100+i/20,1) for i in range(1,33)}


class FX(TestCase):
    def test_same_calls_all_horizons(self):
        records = [(T,T,forecast(**x)) for x in ({},{'active':False},{'side':0},{'through':T+1})]
        rows,c = lab.horizons(records,bars(),T+33*M)
        self.assertEqual(c,dict(invalid=1))
        a = lab.fx_stats(rows)
        self.assertEqual([a[str(h)]['net'] for h in (1,4,8)],[5,65,145])
        self.assertEqual(a['1']['stress'],-10)

    def test_missing_and_pending(self):
        data = bars()
        del data[T+30*M]
        for now,status in ((T+32*M,'pending'),(T+33*M,'missing')):
            rows,c = lab.horizons([(T,T,forecast())],data,now)
            self.assertFalse(rows)
            self.assertEqual(c,{status:1})


class Scanner(TestCase):
    def test_hourly_wait_and_defer(self):
        hour = public31.H1
        for offset in (-11000,0,35000,49999,50000,50001):
            t = hour+offset
            wait = public31.scan_wait(t,boundary_delay(t,52,.2))
            self.assertEqual(wait,max(0,50000-offset)/1000)
        self.assertEqual(public31.defer(hour-5000),125)
        self.assertEqual(public31.defer(hour+120000),0)
        self.assertEqual(public31.floor(hour+50000),.38)
        self.assertEqual(public31.dispatch_budget(hour+50000,30),60)

    def test_rejections_are_observation_only(self):
        for ts,reason in [(T-1,'early'),(T+5000,'ahead'),(T,'late')]:
            msg = dict(ts=ts,data=[dict(start=T-M)])
            self.assertEqual(close33.arrival(msg,T+4000,None),(T,reason))
            self.assertIsNone(close33.confirmed(msg,T+4000))
