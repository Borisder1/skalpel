import copy
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import demo32 as audit
import direction32 as model
import forecast32 as f
import fx_signals
import news_oracle
import telegram25
import view32

DAY = model.DAY
STEP = model.STEP
T = 20800*DAY
ENTRY, CLOSE = audit.ROUTES


def fixture(short=False):
    side, other, sign = ('Sell','Buy',-1) if short else ('Buy','Sell',1)
    sym = 'ABCUSDT'
    trade = dict(direction='SHORT' if short else 'LONG', symbol='ABC/USDT:USDT',
                 entry_price=100, initial_qty=3, pnl=2.91, order_id='entry-id',
                 close_ids='["one-id","two-id"]', opened_ms=T,
                 factors_snapshot=json.dumps({'_entry_quote':100-sign,'_planned_entry':100+sign}))
    def fill(k,i,qty,px,order_side,t):
        return dict(orderId=k,execId='fill-private-'+str(i),execQty=str(qty),execPrice=str(px),
                    execTime=str(T+t),execType='Trade',symbol=sym,side=order_side,
                    execFee=str(qty*.015),feeCurrency='USDT')
    def closing(oid,qty,price,net):
        return dict(orderId=oid,avgExitPrice=str(price),avgEntryPrice='100',
                    side=other,symbol=sym,closedSize=str(qty),updatedTime=str(T+10),closedPnl=str(net))
    records = [(ENTRY,fill('entry-id',1,1,98,side,1)),(ENTRY,fill('entry-id',2,2,101,side,1)),
               (ENTRY,fill('one-id',3,1,100+sign*5,other,5)),
               (ENTRY,fill('two-id',4,2,100-sign,other,9)),
               (CLOSE,closing('one-id',1,100+sign*5,4.97)),(CLOSE,closing('two-id',2,100-sign,-2.06))]
    return trade, records


class Verified(TestCase):
    def setUp(self):
        self.row, self.items = fixture()

    def check(self, row=None, items=None):
        return audit.summarize([row or self.row],self.items if items is None else items,T+1000)

    def test_partial_and_multiple_exits_both_sides(self):
        for short in (True,False):
            r, data = fixture(short)
            x = self.check(r,data[::-1])
            self.assertEqual((x['matched'],x['fills'],x['net'],x['gross'],x['fees']),(1,4,2.91,3,.09))
            self.assertEqual((x['quote']['usdt'],x['plan']['usdt']),(3,-3))
            self.assertNotIn('private',json.dumps(x))
            self.assertNotIn('ABC',json.dumps(x))

    def test_empty_incomplete_and_duplicate(self):
        self.assertEqual(audit.summarize([],[],T)['status'],'EMPTY')
        for d in ([], self.items[1:], self.items[:-1], self.items+[self.items[2]], self.items+[self.items[-1]]):
            x = self.check(items=d)
            self.assertEqual(x['status'],'UNVERIFIED')
            self.assertIsNone(x['net'])
        self.assertEqual(audit.summarize([self.row]*2,self.items,T+20)['reasons'],{'duplicate':2})

    def test_reject_corrupt_or_unrelated(self):
        for i,k,v in [(0,'execTime',T-1),(0,'execTime',T+1001),(0,'side','Sell'),
                      (0,'symbol','OTHER'),(0,'execType','Funding'),(0,'execPrice','nan'),
                      (0,'execId',''),(3,'execQty',0),(3,'execTime',T),(4,'avgExitPrice',104),
                      (4,'avgEntryPrice',101),(5,'symbol','X'),(5,'closedSize',1),
                      (4,'updatedTime',T+2000),(4,'side','Buy'),(4,'closedPnl','inf')]:
            data = copy.deepcopy(self.items)
            data[i][1][k]=v
            self.assertEqual(self.check(items=data)['matched'],0,(i,k))
        for k,v in [('initial_qty',4),('entry_price',101),('pnl',0),('close_ids','[]'),
                    ('close_ids','["one-id","one-id"]'),('close_ids',None),('direction','NONE')]:
            self.assertEqual(self.check(dict(self.row,**{k:v}))['matched'],0)

    def test_missing_metadata_and_negative_fee(self):
        self.items[0][1].pop('execFee')
        r = self.check(dict(self.row,factors_snapshot='x'))
        self.assertEqual((r['matched'],r['fee_n'],r['fees'],r['quote']['n']),(1,0,None,0))
        self.items[0][1]['execFee'] = '-0.01'
        self.assertAlmostEqual(self.check()['fees'],.065)

    def test_outside_window(self):
        x=audit.summarize([self.row],self.items,T+36*DAY)
        self.assertEqual(x['reasons'],{'outside_window':1})

    def test_only_confirmed_persisted_trades(self):
        with TemporaryDirectory() as td:
            p = Path(td)/'trades.db'
            db = sqlite3.connect(p)
            db.execute("CREATE TABLE trades(id INTEGER PRIMARY KEY, confirmed, status, "+','.join(self.row)+")")
            for n,(confirmed,status,oid) in enumerate([(1,'WIN','ok'),(1,'WIN','VIRTUAL_2'),(0,'LOSS','c'),(1,'OPEN','d')]):
                values = [n,confirmed,status,*dict(self.row,order_id=oid).values()]
                db.execute('INSERT INTO trades VALUES('+','.join('?'*len(values))+')',values)
            db.commit()
            db.close()
            self.assertEqual([x['order_id'] for x in audit.ledger_rows(p)],['ok'])

    def test_readonly_and_demo_only(self):
        import requests
        with patch.object(requests,'get') as get, patch('demo32.time.sleep'):
            get.return_value.status_code = 200
            read = audit.reader('fake','fake')
            for path in audit.ROUTES:
                read(path,{'category':'linear'})
                self.assertEqual(get.call_args.args[0].split('?')[0],audit.HOST+'/'+path)
                self.assertIs(get.call_args.kwargs['allow_redirects'],False)
            with self.assertRaises(ValueError):
                read('v5/order/create',{})
            self.assertEqual(get.call_count,2)
            get.return_value.status_code = 302
            with self.assertRaises(ValueError):
                read(ENTRY,{})

    @patch('demo32.threading.Thread')
    @patch('builtins.print')
    def test_bad_host_or_config_never_starts(self,printer,thread):
        config = dict(base_url=audit.HOST, use_demo=True, dry_run=False)
        ex=Mock(apiKey='fake',secret='fake',urls={'api':{'private':audit.HOST}})
        ex.implode_hostname.return_value = audit.HOST
        for changes in [dict(base_url='https://api.bybit.com'),dict(dry_run=True),dict(use_demo=False)]:
            audit.start('.',None,ex,dict(config,**changes))
        ex.implode_hostname.return_value='https://api.bybit.com'
        audit.start('.',None,ex,config)
        thread.assert_not_called()
        ex.implode_hostname.return_value=audit.HOST
        audit.start('.',None,ex,config)
        thread.return_value.start.assert_called_once()

    def test_seven_day_pagination_no_gaps(self):
        calls = []
        def read(route,p):
            calls.append((route,p))
            return dict(retCode=0,result=dict(category='linear',list=[{}],
                        nextPageCursor='' if 'cursor' in p else 'next'))
        self.assertEqual(len(list(audit.pages(read,0,7*DAY))),8)
        self.assertEqual(calls[0][1]['endTime'],7*DAY-1)
        self.assertEqual(calls[4][1]['startTime'],7*DAY)
        self.assertNotIn('cursor', calls[4][1])

    def test_bad_api_or_pagination_fails_closed(self):
        for response in [dict(retCode=10006),dict(retCode=0,result=dict(category='linear',list=[],nextPageCursor='x')),
                         dict(retCode=0,result=dict(category='spot',list=[]))]:
            with self.assertRaises(ValueError):
                list(audit.pages(lambda *_:response,1,10))

    def test_publish_aggregates_only(self):
        with TemporaryDirectory() as td, patch('builtins.print') as printer:
            audit.publish(Path(td),self.check())
            raw=(Path(td)/'demo32.json').read_text()
            self.assertNotIn('id',raw)
            self.assertNotIn('private',str(printer.call_args))
            self.assertIn('2.91 USDT',telegram25.report(Path(td),'audit32'))


def bars(n=1300,end=T):
    out=[]
    prev=100
    for i in range(n):
        c=100+.3*math.sin(i/3)+math.cos(i/17)+.02*(i%7)
        out.append([end-(n-i)*STEP,prev,max(c,prev)+.05,min(c,prev)-.05,c,12])
        prev=c
    return out


class Model(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows=bars()
        cls.m=model.fit(cls.rows,False,T)

    def test_no_future_or_incomplete_candles(self):
        a=model.fit(self.rows+[[T,1,0,9,10,1]],False,T)
        self.assertEqual(a,self.m)
        with self.assertRaises(ValueError):
            model.fit(self.rows[:-1],False,T)
        with self.assertRaises(ValueError):
            model.fit(self.rows[:-4]+self.rows[-3:],False,T)
        self.assertIsNone(model.forecast(self.m,self.rows[:-1],T,False,None))
        self.assertIsNone(model.forecast(self.m,self.rows,T+DAY,False,None))
        self.assertIsNone(model.forecast(self.m,bars(33,T+STEP),T,False,None))

    def test_purge_unobserved_label_before_following_hour(self):
        a,b=[],[]
        model.fit(self.rows,False,T,lambda *r:a.append(r))
        self.assertEqual([n for _,_,n in a[:5]],[0,0,1,2,3])
        # Change only bars after the second forecast. Its score must not move.
        t=a[1][0]
        changed=copy.deepcopy(self.rows)
        for row in changed:
            if row[0]>=t:
                row[1:5]=[140.,150.,139.,148.]
        model.fit(changed,False,T,lambda *r:b.append(r))
        self.assertEqual(a[:2],b[:2])
        self.assertNotEqual(a[2:],b[2:])

    def test_fx_cost_quote_and_saturation(self):
        self.assertIsNone(model.forecast(self.m,self.rows,T,True,None))
        self.assertIsNone(model.forecast(self.m,self.rows,T,True,float('nan')))
        self.assertEqual(model.forecast(self.m,self.rows,T,True,6)['cost'],19)
        self.assertEqual(model.forecast(self.m,self.rows,T,False,None)['cost'],15)
        self.assertLessEqual(model.probability([1e99],[1]),1.)
        self.assertGreater(model.probability([-1e99],[1]),0.)

    def test_ablation_and_calendar_on_identical_rows(self):
        p=dict(p=.7,plain=.6,prior=.5,side=1,mom=-1,fib=0)
        a=model.sample(p,50,15,T,'CLEAR')
        b=model.sample(dict(p,side=-1),30,15,T+model.HOUR,'NEWS')
        c=model.sample(dict(p,side=0),-20,15,T+2*model.HOUR,'UNKNOWN')
        s=model.summarize([a,b,c])
        self.assertAlmostEqual(s['net'],-10/3,5)
        self.assertAlmostEqual(s['stress'],-40/3,5)
        self.assertAlmostEqual(s['clear_only'],35/3,5)
        self.assertAlmostEqual(s['fib_gain'],(.16*2+.36-.09*2-.49)/3,5)
        self.assertEqual(s['calls'],2)
        self.assertIsNone(model.summarize([])['gain'])

    def test_fibonacci_only_affects_full_model(self):
        x = (1.,)*(len(model.NAMES)-1)+(1.,)
        y = x[:-1]+(-1.,)
        m = dict(w=[0.]*(len(x)-1)+[.8],no_fib=[.1]*(len(x)-1),up=5,n=10)
        self.assertEqual(model.prediction(m,x)['plain'],model.prediction(m,y)['plain'])
        self.assertEqual((model.prediction(m,x)['side'],model.prediction(m,y)['side']),(1,-1))

    def test_calendar_known_missing_expired_and_busy(self):
        event=dict(title='CPI',country='USD',impact='High',
                   date=datetime.fromtimestamp((T+4*STEP)/1000,timezone.utc).isoformat())
        self.assertEqual(f.context('BTCUSDT',False,T,T+5*STEP,[event]),('NEWS', T+4*STEP))
        self.assertEqual(f.context('GBPUSDUSDT',True,T,T+5*STEP,[]),('UNKNOWN',None))
        self.assertEqual(f.context('EURUSDUSDT',True,T,T+5*STEP,[dict(event,impact='Low',title='x')])[0],'UNKNOWN')
        self.assertEqual(f.context('BTCUSDT',False,T,T+5*STEP,[dict(event,impact='Low',title='x')])[0],'CLEAR')
        with patch('fx_signals._cache',(0,[event])),patch('fx_signals.requests.get') as get:
            self.assertFalse(fx_signals.cached_events())
            get.assert_not_called()
        with patch('fx_signals._calendar_lock') as lock:
            lock.acquire.return_value=False
            self.assertFalse(fx_signals.cached_events())

    def test_calendar_unknown_with_no_event_keeps_block(self):
        with patch('news_oracle.CRYPTOPANIC_API_KEY',None),patch('fx_signals.snapshot',return_value=[]), \
             patch('market_sources.labor_events',return_value=[]):
            self.assertTrue(news_oracle.check_macro_volatility_window()['in_danger_zone'])
            self.assertEqual(news_oracle.get_news_sentiment('BTC/USDT:USDT')['status'],'CAUTIOUS')


class Journal(TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.db = sqlite3.connect(self.root/'forecast32.db')
        self.addCleanup(self.db.close)
        f.schema(self.db)
        self.pred = dict(p=.6, prior=.5, plain=.59, gate='CLEAR', side=1, through=T, cost=15.,
                         event=None, active=True, basis=[['hour',.1]], mom=1, fib=0)

    def put(self,t=T,**kw):
        with self.db:
            return f.store(self.db,'BTCUSDT',False,t,t+1,dict(self.pred,**kw))

    def test_immutable_forecast_and_restart(self):
        self.assertTrue(self.put())
        with sqlite3.connect(self.root/'forecast32.db') as second:
            self.assertFalse(f.store(second,'BTCUSDT',False,T,T+500,dict(self.pred,p=.1)))
            self.assertEqual(f.report(second,T+501)['latest']['BTCUSDT']['p'],.6)
        second.close()

    def test_no_late_insert(self):
        for seen in [T-1,T+STEP,T+STEP+1]:
            self.assertFalse(f.store(self.db,'BTCUSDT',False,T,seen,self.pred))
        self.assertFalse(f.store(self.db,'BTCUSDT',False,T,T,dict(self.pred,through=T+DAY)))

    def test_no_backfill_or_use_of_delay_bar(self):
        self.put()
        data = [[T,20,20,1,1,1]]+[[T+i*STEP,100,103,99,102,2] for i in range(1,5)]
        f.settle(self.db,'BTCUSDT',data,T+5*STEP-1)
        self.assertEqual(f.report(self.db,T+5*STEP-1)['counts'],{'pending':1})
        f.settle(self.db,'BTCUSDT',data,T+5*STEP)
        a=f.report(self.db,T+5*STEP)
        self.assertAlmostEqual(a['scores']['crypto']['net'],185.)
        self.assertEqual(a['counts'],{'done':1})
        data[-1][4]=99
        f.settle(self.db,'BTCUSDT',data,T+6*STEP)
        self.assertEqual(f.report(self.db,T+6*STEP)['scores'],a['scores'])

    def test_expiry_irreversible(self):
        self.put()
        data=bars(10,T+6*STEP)
        f.settle(self.db,'BTCUSDT',data[-3:],T+6*STEP)
        self.assertEqual(f.report(self.db,T+6*STEP)['counts'],{'pending':1})
        f.settle(self.db,'BTCUSDT',data,T+5*STEP+DAY)
        self.assertEqual(f.report(self.db,T+5*STEP+DAY)['counts'],{'missing':1})

    def test_overlap_and_off_session_excluded(self):
        self.put()
        for i in [1,2,3]:
            self.put(T+i*STEP)
        self.put(T+4*STEP,active=False)
        f.settle(self.db,'BTCUSDT',bars(12,T+10*STEP),T+10*STEP)
        out=f.report(self.db,T+10*STEP)
        self.assertEqual(out['counts'],{'done':1,'off':1})
        self.assertEqual(out['scores']['crypto']['n'],1)

    def test_public_archive_to_live_and_private_telegram(self):
        with sqlite3.connect(self.root/'archive21.db') as src:
            src.execute('CREATE TABLE bars(symbol,t,o,h,l,c,v)')
            src.executemany("INSERT INTO bars VALUES('BTCUSDT',?,?,?,?,?,?)",bars())
        src.close()
        models, retry={},{}
        packet = ('BTCUSDT',T,bars(98),False,None)
        with patch('forecast32.clock',return_value=T+1000),patch('fx_signals.cached_events',return_value=()), \
             patch('builtins.print'),patch('requests.get') as get:
            self.assertTrue(f.handle(self.db,self.root,packet,models,retry))
            self.assertFalse(f.handle(self.db,self.root,packet,models,retry))
            get.assert_not_called()
            state=f.report(self.db,T+1000)
            state['history']={'BTCUSDT':dict(models['BTCUSDT']['test'],through=T)}
            self.assertEqual(state['latest']['BTCUSDT']['gate'],'UNKNOWN')
            f.publish(self.root,state)
        with patch('view32.time.time',return_value=T/1000+2):
            for cmd in ['v32','forecast','edge32','history32','audit32']:
                self.assertIn(cmd,telegram25.COMMANDS)
                self.assertLess(len(telegram25.report(self.root,cmd)),3800)
            self.assertIn('P(↑)',telegram25.report(self.root,'forecast'))
            self.assertIn('календар неповний',view32.caption(state,'BTCUSDT',T+1000))
        self.assertEqual(view32.caption(state,'BTCUSDT',T+STEP),'')
        self.assertIn('застарів',view32.report('forecast',state,{},T+STEP))

    def test_fx_archive_suffix_and_gap(self):
        src=sqlite3.connect(self.root/'fx23.db')
        src.execute('CREATE TABLE bars(sym,t,o,h,l,c,v)')
        data=bars(3200)
        src.executemany("INSERT INTO bars VALUES('USDJPYUSDT',?,?,?,?,?,?)",data)
        src.commit()
        self.assertGreater(f.train(self.root,'USDJPYUSDT',True,T)['n'], model.WARM)
        src.execute('DELETE FROM bars WHERE t=?',(T-20*STEP,))
        src.commit()
        self.assertEqual(f.train(self.root,'USDJPYUSDT',True,T)['n'],0)
        src.close()

    def test_queue_never_waits_or_uses_other_crypto(self):
        with patch('forecast32.QUEUE',f.Queue(1)) as q,patch('builtins.print'):
            f.offer('NEWUSDT',T,bars(98))
            self.assertTrue(q.empty())
            f.offer('USDBRLUSDT',T,bars(98),True,1.)
            f.offer('BTCUSDT',T,bars(98))
            self.assertEqual(q.get()[0],'USDBRLUSDT')

    def test_bad_packet_or_boundary_during_fit(self):
        with patch('forecast32.clock',side_effect=[T+1,T+2,T+STEP]), \
             patch('forecast32.train',return_value=model.fit(bars(),False,T)),patch('builtins.print'):
            self.assertFalse(f.handle(self.db,self.root,('BTCUSDT',T,bars(50),False,None),{},{}))
            self.assertEqual(self.db.execute('SELECT count(*) FROM forecasts').fetchone()[0],0)


class Evidence(TestCase):
    def group(self, move=30, side=1, n=120):
        p = dict(p=.7, plain=.6, prior=.5, side=side, mom=1, fib=0)
        return [model.sample(p,move,5,T+i*6*model.HOUR,'CLEAR') for i in range(n)]

    def test_skip_all_is_not_profit(self):
        r=model.summarize(self.group(side=0))
        self.assertEqual((r['screen'],r['net'],r['calls']),('COLLECT',0.,0))

    def test_review_needs_time_stress_and_independence_from_best_day(self):
        self.assertEqual(model.summarize(self.group(n=112))['screen'],'COLLECT')
        self.assertEqual(model.summarize(self.group(move=8))['screen'],'REJECT')
        sample=self.group(move=4)
        sample[0]['move']=2000
        self.assertGreater(model.summarize(sample)['stress'],0)
        self.assertEqual(model.summarize(sample)['screen'],'REJECT')
        self.assertEqual(model.summarize(self.group())['screen'],'REVIEW')
