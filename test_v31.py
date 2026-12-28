import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

import async_scanner as scanner
import audit31
import lab28
import market_transport
import public31
import range31
import stops30
import telegram25
import trial31
from study29 import STEP, DAY, HORIZON
from test_v28 import flat


class Public(unittest.TestCase):
    def test_edges(self):
        for t,band,delay in [(-5001,'other',0),(-5000,'M15',40),(0,'M15',35),
                             (34999,'M15',.001),(35000,'other',0),
                             (295000,'M5',25),(300000,'M5',20),(620000,'other',0)]:
            self.assertEqual(public31.phase(STEP+t),band)
            self.assertAlmostEqual(public31.defer(STEP+t),delay)

    @patch('market_transport.time.monotonic',return_value=10)
    @patch('market_transport.time.time',return_value=900)
    def test_priority(self,utc,clock):
        for scan,rate,gap in [(True,.2,.38),(False,.2,.2),(True,.5,.5)]:
            p=market_transport.Pacer()
            p.interval=rate
            self.assertTrue(p.acquire(30,scanner=scan))
            self.assertAlmostEqual(p.next,10+gap)
            self.assertFalse(p.acquire(10.1,scanner=scan))

    @patch('async_scanner.PACER')
    @patch('async_scanner._SESSION.get')
    def test_attempts(self,get,pacer):
        rows=[]
        for code,status in [(10006,200),('10006',200),(0,429),(0,403),(0,200)]:
            get.return_value=Mock(status_code=status)
            get.return_value.json.return_value=dict(retCode=code,result=dict(
                symbol='XUSDT',list=[[10,1,1,1,1,1]]))
            scanner._fetch_kline_direct('XUSDT','15m',deadline=100,attempt=1,errors={},timings=rows)
        get.side_effect=TimeoutError('sensitive')
        scanner._fetch_kline_direct('XUSDT','4h',deadline=100,errors={},timings=rows)
        self.assertEqual([x[-1] for x in rows],[10006,10006,429,403,0,-1])
        self.assertEqual(pacer.backoff.call_count,4)
        self.assertNotIn('sensitive',str(rows))

    @patch('async_scanner.PACER.acquire',return_value=False)
    @patch('async_scanner._SESSION.get')
    def test_deferred_is_not_request(self,get,acquire):
        rows=[]
        errors={}
        scanner._fetch_kline_direct('X','15m',errors=errors,deadline=1,timings=rows)
        get.assert_not_called()
        self.assertEqual(rows,[])
        self.assertEqual(list(errors.values()),['DEFERRED'])

    @patch('public31._RECENT',public31.deque(maxlen=2))
    @patch('builtins.print')
    def test_attempt_phases(self,printer):
        public31.record([],{},100)
        public31.record([(STEP,'15',0,200,10006),(STEP+300000,'15',1,220,0)],{},3)
        public31.record([(STEP+355000,'240',0,150,429)],{'x':'DEFERRED'},0)
        s=public31.snapshot()
        self.assertEqual((s['cycles'],s['ws15'],s['M15_limited'],s['M5'],s['other_limited'],
                          s['retries'],s['deferred']),(2,3,1,1,1,1,1))
        self.assertEqual(json.loads(printer.call_args.args[1])['attempts'][0],[0,'240',0,150,429])


def channel(short=False):
    a=[]
    for i in range(64):
        p=100.7 if i%2==0 else 99.3
        a.append([i*STEP,p,p+.5,p-.5,p,10])
    a[42][2:4]=[104,96]
    a.append([64*STEP,96.7,97.6,95.9,97.3,10])
    if short:
        return [[t,200-o,200-l,200-h,200-c,v] for t,o,h,l,c,v in a]
    return a


def route(short=False):
    result=[[i*STEP,97.4,97.6,97,97.4,10] for i in range(66,98)]
    result[5][2]=100.2
    if short:
        return [[t,200-o,200-l,200-h,200-c,v] for t,o,h,l,c,v in result]
    return result


class Box(unittest.TestCase):
    def setUp(self):
        work=TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root=Path(work.name)

    def test_symmetric(self):
        for short in (True,False):
            p=range31.plan(channel(short))
            self.assertEqual(p['side'],'SHORT' if short else 'LONG')
            self.assertEqual((p['start'],p['target']),(66*STEP,100))
            result=range31.resolve(p,route(short))
            self.assertGreater(result['r'],0)
            self.assertGreater(result['r'],result['stress'])

    def test_incomplete(self):
        self.assertIsNone(range31.plan(channel()[1:]))
        with self.assertRaises(ValueError):
            range31.resolve(range31.plan(channel()),route()[1:])
        bars=route()
        bars[12][0]+=STEP
        with self.assertRaises(ValueError):
            range31.resolve(range31.plan(channel()),bars)

    def test_cost_gate_and_gap(self):
        p=range31.plan(channel())
        self.assertEqual(range31.resolve(dict(p,stop=97.3),route())['status'],'cost')
        self.assertEqual(range31.resolve(dict(p,target=98),route())['status'],'geometry')
        bars=route()
        bars[1][1:5]=[90,91,89,90]
        self.assertLess(range31.resolve(p,bars)['r'],-1)

    def test_tie(self):
        bars=route()
        bars[5][3]=92
        self.assertEqual(range31.resolve(range31.plan(channel()),bars)['status'],'ambiguous')

    def test_history(self):
        x=channel()+[[65*STEP,95,101,90,100,1]]+route()
        x+=[[i*STEP,100,101,99,100,1] for i in range(98,198)]
        r=range31.archive(x)
        self.assertEqual(r['LONG']['n'],1)
        self.assertEqual(r['periods'][0]['wins'],1)
        self.assertEqual(sum(f['n'] for f in r['periods']),r['all']['n'])

    def tick(self,rows,bucket):
        with patch('range31.time.time',return_value=bucket/1000+3):
            return range31.tick(self.root,{'X/USDT:USDT':rows},bucket,bucket)

    def test_registration(self):
        rows=channel()+[[65*STEP,100,120,90,110,1]]
        self.assertEqual(self.tick(rows,65*STEP)['status'],{'pending':1})
        rows[-1]=[65*STEP,98,98,98,98,1]
        self.assertEqual(self.tick(rows,65*STEP)['plans'],1)
        bars=rows+route()+[[98*STEP,101,102,100,101,1]]
        self.assertEqual(self.tick(bars[:-1],97*STEP)['status'],{'pending':1})
        self.assertEqual(self.tick(bars[-98:],98*STEP)['all']['wins'],1)
        self.assertEqual(self.tick(bars[-98:],98*STEP)['all']['n'],1)

    def test_expiry(self):
        self.tick(channel()+[[65*STEP,100,120,90,110,1]],65*STEP)
        self.assertEqual(self.tick([],163*STEP)['status'],{'missing':1})

    def test_no_registration_after_fill(self):
        with patch('range31.time.time',return_value=66*STEP/1000):
            r=range31.tick(self.root,{'X/USDT:USDT':channel()+[[65*STEP]*6]},65*STEP,65*STEP)
            self.assertEqual(r['plans'],0)


def sample(start=DAY,symbol='A',side='LONG'):
    return stops30.sample(symbol,start,side,99 if side=='LONG' else 101,
                          {'atr':1},'RANGE',[[t+start,*r] for t,*r in flat(480)],{start+60000:.001})


class Trial(unittest.TestCase):
    def setUp(self):
        work=TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root=Path(work.name)
        self.file=self.root/'strategy_lab_v1.db'
        self.db=sqlite3.connect(self.file)
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE samples(symbol,birth,side,start)')
        self.insert(DAY,'B','SHORT')
        self.insert(DAY,'A','LONG')

    def insert(self,t,sym,side):
        with self.db:
            self.db.execute("INSERT INTO samples VALUES(?,'a',?,?)",(sym,side,t))

    def update(self,now,rows=None):
        with patch('trial31.time.time',return_value=now/1000):
            return trial31.update(self.root,rows or {},now)

    def test_no_backfill(self):
        self.assertEqual(self.update(DAY)['slots'],0)
        self.assertEqual(self.update(DAY+STEP)['slots'],0)

    def test_one_slot_and_spacing(self):
        self.insert(DAY+STEP,'D','SHORT')
        self.insert(DAY+HORIZON,'D','SHORT')
        self.assertEqual(self.update(DAY-12000)['slots'],1)
        self.assertEqual(self.update(DAY-5000)['slots'],1)
        self.assertEqual(self.update(DAY+1)['slots'],1)
        self.assertEqual(self.update(DAY+HORIZON-1)['slots'],2)

    def test_only_complete_and_immutable(self):
        self.update(DAY-1)
        a=sample()
        cache={('A','a','LONG',DAY):{'stop30':a}}
        self.assertEqual(self.update(DAY+HORIZON-1,cache)['n'],0)
        r=self.update(DAY+HORIZON,cache)
        self.assertEqual(r['n'],1)
        self.assertEqual(r['base'],round(a['base']['r'],6))
        a['base']['r']=400
        self.assertEqual(self.update(DAY+HORIZON+1,cache),r)

    def test_reserve_even_ambiguous(self):
        self.update(DAY-1)
        a=sample()
        a['adaptive']['amb']=True
        data=self.update(DAY+HORIZON,{('A','a','LONG',DAY):{'stop30':a}})
        self.assertEqual(data['states'],{'ambiguous':1})
        self.assertEqual(data['n'],0)

    def test_missing(self):
        self.update(DAY-1)
        r=self.update(DAY+HORIZON+DAY,{('A','a','LONG',DAY):{'stop30':sample()}})
        self.assertEqual(r['states'],{'missing':1})
        self.assertEqual(r['n'],0)

    def test_skip_counts_as_zero(self):
        a=sample()
        a['adaptive']['keep']=False
        state,row=trial31.observe(a)
        self.assertEqual((state,row['r'],row['stress']),('done',0,0))
        a['base']['r']=float('NaN')
        self.assertEqual(trial31.observe(a)[0],'invalid')

    def test_first_100_and_blocking(self):
        self.update(DAY-1)
        db=sqlite3.connect(self.root/'trial31.db')
        self.addCleanup(db.close)
        raw=json.dumps(dict(base=-.1,r=.2,stress=.1,keep=True))
        with db:
            db.executemany("INSERT INTO slots VALUES(?,'B','a','LONG',?,'done',?)",
                [(DAY+i*HORIZON,DAY+i*HORIZON-1,raw) for i in range(1,101)])
        self.assertEqual(trial31.report(db,DAY)['n'],0)
        with db:
            db.execute("UPDATE slots SET state='missing' WHERE start=?",(DAY,))
        r=trial31.report(db,DAY)
        self.assertEqual((r['n'],r['status'],r['delta']),(100,'REVIEW',.3))
        with db:
            db.execute("UPDATE slots SET result=? WHERE state='done'",(raw.replace('0.1','0.0'),))
        self.assertEqual(trial31.report(db,DAY)['status'],'REJECT')


def trade(i,pnl,side='LONG',symbol='BTC/USDT:USDT'):
    return dict(opened_ms=i*10+1,closed=i*10+5,direction=side,symbol=symbol,pnl=pnl)


class Risk(unittest.TestCase):
    def test_scaling(self):
        import study29
        trades=[trade(i,x) for i,x in enumerate((-20,-20,-20,20,20,20))]
        r=audit31.risk(trades[::-1])
        old=study29.risk(trades)
        self.assertEqual(r['arms']['actual']['net'],old['net'][0])
        self.assertEqual(r['arms']['half29']['net'],old['net'][1])
        self.assertEqual(r['arms']['staged'],dict(net=-15,dd=50,half=2,quarter=1))

    def test_same_time(self):
        a,b,c,d,e=[trade(i,-20) for i in range(5)]
        c['opened_ms']=b['closed']
        self.assertEqual(audit31.risk([a,b,c])['arms']['staged']['half'],0)
        b['closed']=a['closed']+20
        c['closed']=b['closed']
        r=audit31.risk([c,a,b,d,e])['arms']['staged']
        self.assertEqual((r['half'],r['quarter']),(1,1))

    def test_unknown(self):
        t=trade(1,1)
        self.assertEqual(audit31.risk([])['status'],'COLLECT')
        self.assertEqual(audit31.risk([t]*100)['status'],'TRUNCATED')
        for row in (dict(t,closed=None),dict(t,closed=10),dict(t,pnl=float('nan'))):
            self.assertEqual(audit31.risk([row])['status'],'INCOMPLETE')

    def test_direction(self):
        rows=[dict(trade(i,-12),path={'state':'done','mfe':x}) for i,x in enumerate((0,.5,1))]
        rows+=[trade(4,-20),trade(5,2,'SHORT'),trade(6,1,'SHORT','EURUSD/USDT:USDT')]
        report=audit31.breakdown(rows)
        self.assertEqual(report['FX/SHORT']['net'],1)
        self.assertEqual(report['crypto/SHORT']['net'],2)
        r=report['crypto/LONG']
        self.assertEqual((r['losses'],r['measured'],r['below_half'],r['half_to_one'],r['above_one']),
                         (4,3,1,1,1))

    def test_cost_decomposition(self):
        for side in ('LONG','SHORT'):
            x=sample(side=side)
            p=x['base']
            self.assertAlmostEqual(p['price']-p['charges']-p['carry'],p['r'])
            self.assertEqual(p['carry']>0,side=='LONG')

    def test_joint_spacing(self):
        rows=[dict(gate31='WALL',stop30=sample(symbol=str(i))) for i in range(5)]
        a=sample(symbol='5',side='SHORT')
        a['adaptive']['amb']=True
        rows+=[None,{'gate31':'VOL','stop30':a},rows[0]]
        s=audit31.side_replay(rows)
        self.assertEqual((s['LONG']['n'],s['SHORT']['n']),(5,0))
        self.assertEqual(s['LONG']['weak']['WALL']['n'],5)

    def test_full_m1_cache(self):
        import zlib
        with TemporaryDirectory() as work:
            root=Path(work)
            file=root/'strategy_lab_v1.db'
            db=sqlite3.connect(file)
            try:
                db.executescript('CREATE TABLE samples(symbol,birth,start,side,stop,gate,context); CREATE TABLE minute_cache(symbol,start,pack);')
                ctx=json.dumps(dict(atr=1,tp1=3.,tp2=4.8,entry21=dict(asof=DAY-STEP,regime='RANGE')))
                db.execute("INSERT INTO samples VALUES('X/USDT:USDT','a',?,'LONG',99,'VOL',?)",(DAY,ctx))
                db.commit()
                with patch('trial31.time.time',return_value=(DAY-1000)/1000):
                    self.assertEqual(trial31.update(root,{},DAY-1000)['slots'],1)
                rows=[[t+DAY,*r] for t,*r in flat(480)]
                db.execute("INSERT INTO minute_cache VALUES('X/USDT:USDT',?,?)",
                           (DAY,zlib.compress(json.dumps([rows,[]]).encode())))
                db.commit()
            finally:
                db.close()
            cache={}
            v,_=lab28.load(file,False,lab28.config({}),cache,DAY+HORIZON,False)
            self.assertEqual((v['loaded'],v['invalid']),(1,0))
            report=trial31.update(root,cache,DAY+HORIZON)
            result=audit31.side_replay(cache.values())
            self.assertEqual(report['n'],1)
            self.assertEqual(report['per'],result['LONG']['atr_cost'])


class Terminal(unittest.TestCase):
    def test_reports(self):
        with TemporaryDirectory() as work:
            p=Path(work)
            r=[trade(1,-20)]
            state={'DEMO31':audit31.breakdown(r),'RISK31':audit31.risk(r),
                   'BOX31':range31.report([]),'BOXH31_BTCUSDT':range31.report([]),
                   'PACE31':{'cycles':1,'M15':5,'M15_limited':1}}
            (p/'research194.json').write_text(json.dumps({k:dict(data=v,utc='now') for k,v in state.items()}))
            data=dict(trial31=dict(first=DAY,n=0,goal=100,status='COLLECT',slots=1,states=dict(pending=1),
                      days=0,base=None,per=None,stress=None,delta=None,admitted=0),
                      sides31=audit31.side_replay([dict(gate31='VOL',stop30=sample())]))
            (p/'replay28.json').write_text(json.dumps(data))
            for cmd,word in [('v31','0/100'),('range31','BTCUSDT'),('sides31','crypto/LONG'),
                             ('risk31','SHADOW'),('api31','1/5')]:
                self.assertIn(cmd,telegram25.COMMANDS)
                s=telegram25.report(p,cmd)
                self.assertIn(word,s)
                self.assertLess(len(s),3800)

    def test_empty(self):
        with TemporaryDirectory() as d:
            for cmd in ('v31','range31','sides31','risk31','api31'):
                self.assertIn('V31',telegram25.report(Path(d),cmd))

    def test_modules_have_no_client(self):
        import ast
        for name in ('range31','audit31','trial31','public31','view31'):
            code=ast.parse(Path(__file__).with_name(name+'.py').read_text())
            for node in ast.walk(code):
                if isinstance(node,ast.Import):
                    mods=[x.name for x in node.names]
                elif isinstance(node,ast.ImportFrom):
                    mods=[node.module]
                else:
                    continue
                self.assertFalse({'execution','bybit_bot','ccxt','requests','fx_demo','urllib','socket'} & set(mods))
