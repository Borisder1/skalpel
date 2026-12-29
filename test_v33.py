"""Offline checks for paired forecasts, frozen quotes and public data comparison."""
from collections import Counter, deque
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
from queue import Queue
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

import close33
import direction32
import forecast32
import kline30
import paired33
import tape29
import telegram25
import view33
import xrp33
from direction32 import STEP, HOUR, DAY
from test_v32 import bars

T = int(datetime(2026,12,29,tzinfo=timezone.utc).timestamp()*1000)
SYMBOL = 'XRPUSDT'
MARKET = 'XRP/USDT:USDT'


def sample(t, move, **updates):
    return dict(dict(t=t, p=.6, side=1, plain=.51, prior=.4, move=move, cost=15.), **updates)


class Paired(unittest.TestCase):
    def test_denominators_and_costs(self):
        rows = [sample(T,30),sample(T+HOUR,8),sample(T+2*HOUR,20,p=.5,side=0)]
        result = paired33.paired(rows)
        full = result['full']
        self.assertEqual((full['calls'],full['correct'],full['wins']),(2,2,1))
        self.assertAlmostEqual(full['net'],8/3,4)
        self.assertEqual(full['net_call'],4)
        self.assertAlmostEqual(full['stress'],-22/3,4)
        self.assertEqual(full['dd'],7)
        self.assertEqual(result['changed'],2)
        self.assertEqual(result['plain']['net'],0)
        self.assertEqual(result['prior']['calls'],3)
        self.assertEqual(result['cash'],0)

    def test_no_trades_is_distinct_from_no_evidence(self):
        self.assertEqual(paired33.paired([]),{'n':0})
        full = paired33.paired([sample(T,22,p=.5,side=0)])['full']
        self.assertEqual(full['net'],0)
        self.assertIsNone(full['net_call'])
        self.assertIsNone(full['ex_best'])

    def test_signed_lift_same_sample(self):
        r = paired33.paired([sample(T,50,plain=.4)])
        self.assertEqual(r['fib_net'],100)
        self.assertAlmostEqual(r['fib_gain'],.2)
        self.assertEqual(r['plain']['calls'],1)

    def test_deterministic_order_and_duplicates(self):
        items = [sample(T,35),sample(T+DAY,2),sample(T+2*DAY,-10)]
        r = paired33.paired(items)
        self.assertEqual(paired33.paired(items[::-1]),r)
        self.assertEqual((r['full']['ex_best'],r['full']['dd']),(-38,38))
        with self.assertRaises(ValueError):
            paired33.paired(items+items)

    def test_bad_values_and_thresholds(self):
        self.assertEqual([paired33.action(p) for p in (0,.44,.45,.55,.56,1)],[-1,-1,0,0,1,1])
        for change in (dict(plain=float('nan')),dict(cost=-1),dict(prior=1.1)):
            with self.assertRaises(ValueError):
                paired33.paired([sample(T,10,**change)])

    def test_forex_session_by_open_and_absolute_move(self):
        rows = [sample(T+i*HOUR,-16) for i in (0,8,14,18)]
        s = paired33.session_costs(rows)
        self.assertEqual(set(s),{'NY','LONDON','OVERLAP'})
        self.assertEqual(s['NY'],dict(n=1,cost=15,move=16,over=1))

    def test_hourly_active_only_and_no_new_calls(self):
        with closing(sqlite3.connect(':memory:')) as db,patch('requests.get') as get:
            forecast32.schema(db)
            for i in (0,1,2,3,4,8):
                t=T+i*STEP
                p = dict(p=.6,plain=.4,side=1,prior=.5,cost=15.,active=i!=4,
                         gate='CLEAR',through=T,mom=1,fib=-1)
                forecast32.store(db,SYMBOL,False,t,t+100,p)
            db.execute("UPDATE forecasts SET state='done',move=30 WHERE t<?",(T+8*STEP,))
            result = forecast32.report(db,T+8*STEP)
            get.assert_not_called()
            self.assertEqual(result['counts'],dict(done=1,pending=1,off=1))
            self.assertEqual(result['paired33'][SYMBOL]['n'],1)
            self.assertEqual(result['paired33'][SYMBOL]['full']['net'],result['scores']['crypto']['net'])


def quote(t, **fields):
    data = dict(symbol=SYMBOL,bid1Price='99',ask1Price='101',bid1Size='50',ask1Size='60')
    data.update(fields)
    return dict(topic='tickers.'+SYMBOL,type='snapshot',data=data,ts=t)


class Ticker(unittest.TestCase):
    def setUp(self):
        self.t = T+STEP
        self.ticker = xrp33.Ticker()
        queue = patch('xrp33.QUOTES',Queue(8))
        self.q = queue.start()
        self.addCleanup(queue.stop)

    def test_first_post_boundary_delta_keeps_unchanged_fields(self):
        self.ticker.event(quote(self.t-20),self.t-10)
        self.assertTrue(self.q.empty())
        m = dict(quote(self.t),type='delta',data={'bid1Price':'100'})
        self.ticker.event(m,self.t+120)
        self.ticker.event(quote(self.t+200),self.t+300)
        self.assertEqual(self.q.get_nowait(),(self.t,self.t,self.t+120,100,101,50,60))
        self.assertTrue(self.q.empty())

    def test_no_delta_without_snapshot_or_after_bad_data(self):
        m = dict(quote(self.t),type='delta')
        self.ticker.event(m,self.t)
        self.ticker.event(quote(self.t-5),self.t-2)
        self.ticker.event(quote(self.t,ask1Price='nan'),self.t)
        self.ticker.event(m,self.t+10)
        self.assertTrue(self.q.empty())

    def test_wrong_market_and_unusable_quotes(self):
        for bad in (dict(symbol='BTCUSDT'),dict(ask1Price=10),dict(bid1Size=0),
                    dict(bid1Price=0),dict(ask1Size='nan'),dict(bid1Size='')):
            self.ticker.event(quote(self.t,**bad),self.t)
        self.ticker.event(dict(quote(self.t),topic='tickers.BTCUSDT'),self.t)
        self.assertTrue(self.q.empty())

    def test_no_future_late_or_stale_quote(self):
        for a,b in [(-1,200),(2,1),(10,1511),(5000,5000)]:
            xrp33.Ticker().event(quote(self.t+a),self.t+b)
        self.assertTrue(self.q.empty())

    def test_stale_delta_applied_but_never_selected(self):
        self.ticker.event(quote(self.t-3000),self.t)
        msg = dict(quote(self.t), type='delta', data={'bid1Size':'3'})
        self.ticker.event(msg,self.t+1800)
        self.assertTrue(self.q.empty())
        self.ticker.event(dict(msg,ts=self.t+1900,data={'bid1Price':'98'}),self.t+2020)
        self.assertEqual(self.q.get_nowait()[3:],(98,101,3,60))

    def test_changed_hour_and_no_side_effect_on_flow(self):
        s = tape29.Tape(T)
        for t in (self.t,self.t+HOUR):
            self.ticker.event(quote(t),t)
            s.event(quote(t),t)
        self.assertEqual(self.q.qsize(),2)
        self.assertFalse(s.quotes)
        self.assertFalse(s.flow)

    def test_duplicate_after_restart_keeps_first_quote(self):
        self.ticker.event(quote(self.t),self.t)
        xrp33.Ticker().event(quote(self.t+5,bid1Price=100),self.t+5)
        with closing(sqlite3.connect(':memory:')) as db:
            xrp33.schema(db)
            xrp33.drain(db,self.t+100)
            self.assertEqual(db.execute('SELECT bid FROM xrp33_quotes').fetchall(),[(99.,)])

    def test_public_subscription_ack_does_not_reset_other_streams(self):
        import websocket
        sock=Mock()
        sock.recv.side_effect=[json.dumps(msg) for msg in (
            dict(op='subscribe',success=True),dict(op='subscribe',req_id='xrp33',success=True),
            quote(self.t))]+[SystemExit]
        with patch.object(websocket,'create_connection',return_value=sock),patch('builtins.print'), \
             patch('tape29.time.time',return_value=self.t/1000),patch('tape29.Tape.flush'), \
             self.assertRaises(SystemExit):
            tape29.worker(None)
        sent = [json.loads(c.args[0]) for c in sock.send.call_args_list]
        self.assertEqual([m['op'] for m in sent],['subscribe','subscribe'])
        self.assertEqual(sent[1]['args'],['tickers.XRPUSDT'])
        self.assertEqual(self.q.qsize(),1)


class Frozen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = direction32.fit(bars(1300,T),False,T)

    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        xrp33.schema(self.db)
        self.start = T+HOUR

    def send(self,t,model=None,rows=None,now=None,symbol=SYMBOL,fx=False):
        packet = (symbol,t,bars(97,t) if rows is None else rows,fx,None)
        with patch('xrp33.clock',return_value=t+1 if now is None else now),patch('builtins.print'):
            xrp33.observe(self.db,packet,model)

    def test_cold_start_rejects_bad_model(self):
        for model in (None,dict(self.model,n=149),dict(self.model,through=T+DAY)):
            self.send(T,model)
        self.send(T,self.model,fx=True)
        self.send(T,self.model,symbol='BTCUSDT')
        self.assertEqual(xrp33.report(self.db,T),{})

    def test_first_future_hour_and_same_frozen_weights_after_restart(self):
        self.send(T,self.model)
        self.assertEqual(xrp33.report(self.db,T)['start'],self.start)
        xrp33.schema(self.db)
        self.send(self.start,dict(self.model,w=[50.]*len(direction32.NAMES)))
        self.send(self.start+DAY)
        calls = self.db.execute('SELECT p,plain,prior FROM xrp33_calls ORDER BY t').fetchall()
        self.assertEqual(len(calls),2)
        self.assertEqual(calls[0],calls[1])
        self.assertNotEqual(calls[0][0],direction32.probability([50.],[1.]))

    def test_no_late_inserts_no_backfill_no_preview(self):
        self.send(T,self.model)
        s = self.start
        self.send(s,now=s+STEP)
        self.send(s+STEP)
        self.send(s+2*HOUR,rows=bars(33,s))
        self.send(s+3*HOUR,rows=bars(33,s+3*HOUR+STEP))
        self.send(s+2*xrp33.WINDOW)
        self.assertEqual(xrp33.report(self.db,s+4*HOUR)['predictions'],0)

    def test_boundary_during_computation(self):
        self.send(T,self.model)
        with patch('xrp33.clock',side_effect=[self.start+1,self.start+STEP]):
            xrp33.observe(self.db,(SYMBOL,self.start,bars(33,self.start),False,None),None)
        self.assertEqual(self.db.execute('SELECT count(*) FROM xrp33_calls').fetchone()[0],0)

    def test_immutable_prediction(self):
        self.send(T,self.model)
        self.send(self.start)
        self.send(self.start,rows=bars(80,self.start))
        self.assertEqual(self.db.execute('SELECT count(*) FROM xrp33_calls').fetchone()[0],1)

    def test_report_does_not_disclose_prices_or_coefficients(self):
        self.send(T,self.model)
        self.send(self.start)
        data = xrp33.report(self.db,self.start+2*HOUR)
        self.assertEqual(data['windows'][0]['counts']['no_entry'],1)
        self.assertNotIn('no_fib',json.dumps(data))
        self.assertNotIn('bid',json.dumps(data))


class Outcomes(unittest.TestCase):
    def setUp(self):
        self.open = T+STEP
        self.end = T+5*STEP
        self.calls = {T:(.7,.3,.5)}
        self.quotes = {self.open:(self.open+5,99.9,100.1,2,2),
                       self.end:(self.end+7,100.9,101.1,2,2)}

    def cohort(self):
        return xrp33.cohort(T,self.end+5000,self.calls,self.quotes)

    def test_round_trip_spread_paid_once_and_signed_symmetry(self):
        r=self.cohort()
        a=r['paired']
        self.assertEqual((a['full']['net'],a['plain']['net'],a['prior']['net']),(67,-133,0))
        self.assertEqual((a['full']['stress'],a['plain']['stress']),(34,-166))
        self.assertEqual((r['per_slot'],r['max_lag_ms']),(67,5))

    def test_missing_entry_on_grid(self):
        del self.quotes[self.open]
        r=self.cohort()
        self.assertEqual(r['counts']['no_entry'],1)
        self.assertEqual(r['paired']['n'],0)
        self.assertIsNone(r['per_slot'])

    def test_unpriced_exit_not_zero_even_with_winning_pair(self):
        self.calls[T+HOUR]=(.7,.3,.5)
        r=xrp33.cohort(T,self.end+HOUR+5000,self.calls,self.quotes)
        self.assertEqual((r['paired']['n'],r['counts']['unpriced_signal']),(1,1))
        self.assertIsNone(r['per_slot'])

    def test_thin_first_quote_never_filled(self):
        for slot,code in ((self.open,'thin_entry'),(self.end,'thin_exit')):
            old=self.quotes[slot]
            self.quotes[slot]=old[:-1]+(.9,)
            r=self.cohort()
            self.assertEqual(r['counts'][code],1)
            self.assertEqual(r['paired']['n'],0)
            self.quotes[slot]=old

    def test_no_early_scoring_and_all_slot_denominator(self):
        r=xrp33.cohort(T,self.end+4999,self.calls,self.quotes)
        self.assertFalse(r['counts'])
        r=xrp33.cohort(T,self.end+5000+HOUR,self.calls,self.quotes)
        self.assertEqual(r['per_slot'],33.5)
        self.assertEqual((r['counts']['no_prediction'],r['counts']['slots']),(1,2))

    def test_non_overlapping_windows_even_after_grace(self):
        w=xrp33.WINDOW
        a=xrp33.cohort(T,T+3*w,self.calls,self.quotes)
        b=xrp33.cohort(T+w,T+3*w,self.calls,self.quotes)
        self.assertEqual(a['counts']['slots'],720)
        self.assertEqual(b['counts']['slots'],720)
        self.assertTrue(a['closed'])
        self.assertTrue(b['closed'])
        self.assertEqual((a['paired']['n'],b['paired']['n']),(1,0))


def final_bar(**change):
    fields = dict(start=T-STEP,end=T-1,interval='15',confirm=True,timestamp=T-4,
                  open=100,high=102,low=98,close=101,volume=100)
    fields.update(change)
    return dict(topic='kline.15.XRPUSDT',type='snapshot',data=[fields],ts=T+5)


class CandleComparison(unittest.TestCase):
    def setUp(self):
        self.feed = kline30.Feed()
        self.feed.wanted[SYMBOL] = None
        self.feed.refreshed(MARKET,T-3000)
        self.feed.ingest(final_bar(),T+50)
        self.rest = [[T-i*STEP,100,102,98,101,100] for i in reversed(range(100))]
        recent = patch('close33.RECENT',deque(maxlen=96))
        recent.start()
        self.addCleanup(recent.stop)
        printer = patch('builtins.print')
        printer.start()
        self.addCleanup(printer.stop)

    def test_strictly_confirmed_never_becomes_forming_tail(self):
        self.assertIn(SYMBOL,self.feed.closed33)
        self.assertFalse(self.feed.live)
        self.assertIsNone(self.feed.tail(MARKET,self.rest[-1],T+60))

    def test_reject_stale_future_bad_volume_and_gap(self):
        for fields in [dict(start=T),dict(end=T),dict(timestamp=T),dict(high=90),
                       dict(interval='240'),dict(confirm=1),dict(low='nan'),dict(volume=-1)]:
            self.assertIsNone(close33.confirmed(final_bar(**fields),T+80))
        for now in (T-1,T+2,T+3500,T+STEP):
            self.assertIsNone(close33.confirmed(final_bar(),now))

    def check(self, rest):
        batch = close33.prepare(self.feed,[MARKET,'OTHER'],T+100)
        close33.finish(batch,rest)
        return Counter(close33.snapshot()[0])

    def test_match_and_bucket_dedup(self):
        item=self.check({MARKET:self.rest})
        self.assertEqual((item['kind'],item['observed'],item['matched'],item['anchored']),('H4',1,1,1))
        self.assertEqual((item['selected'],item['no_rest']),(2,1))
        self.assertIsNone(close33.prepare(self.feed,[MARKET],T+5000))
        self.assertNotIn(SYMBOL,json.dumps(close33.snapshot()))

    def test_difference_not_used_and_rest_untouched(self):
        self.rest[-2][-1] += 1
        item = self.check({MARKET:self.rest})
        self.assertEqual((item['matched'],item['different']),(0,1))
        self.assertEqual(self.rest[-2][-1],101)

    def test_missing_and_invalid_rest_are_unverified(self):
        item = self.check({MARKET:self.rest[-40:]})
        self.assertEqual((item['unverified'],item['no_rest'],item['matched']),(1,2,0))

    def test_no_late_observation_or_wrong_bucket(self):
        self.assertIsNone(close33.prepare(self.feed,[MARKET],T+120000))
        for ms in (T+20,T+HOUR,T+STEP):
            self.assertFalse(close33.prepare(self.feed,[MARKET],ms)[-1])

    def test_immutable_before_dispatch(self):
        batch = close33.prepare(self.feed,[MARKET],T+100)
        self.feed.ingest(final_bar(close=99),T+180)
        close33.finish(batch,{MARKET:self.rest})
        self.assertEqual(close33.snapshot()[0]['matched'],1)

    def test_no_new_fetch_or_trade_path_on_observer_failure(self):
        import async_scanner
        stats={}
        with patch.object(kline30.feed,'request'), patch('close33.prepare',return_value=(T,)), \
             patch('close33.finish',side_effect=RuntimeError), patch('async_scanner.load',
                       return_value=(self.rest,'full',0)) as fetch,patch('async_scanner.PACER'):
            async_scanner.PACER.interval=.2
            result=async_scanner.get_market_data_parallel([MARKET],[('15m',100)],stats=stats)
            self.assertEqual(fetch.call_count,1)
            self.assertIs(result['15m'][MARKET],self.rest)


class Reports(unittest.TestCase):
    def test_private_commands(self):
        with TemporaryDirectory() as d:
            root=Path(d)
            for cmd in ('v33','ab33','fx33','api33','xrp33'):
                self.assertIn(cmd,telegram25.COMMANDS)
                self.assertIn('Очікуємо',telegram25.report(root,cmd))
                with patch('telegram25.OWNER','123'),patch('telegram25.JOBS',Queue(2)) as inbox:
                    msg = dict(text='/'+cmd,chat=dict(type='group',id=123),date=T//1000)
                    msg['from']={'id':123}
                    with patch('telegram25.time.time',return_value=T/1000):
                        self.assertTrue(telegram25.route(dict(message=msg)))
                        self.assertTrue(inbox.empty())
                        msg['chat']['type']='private'
                        self.assertTrue(telegram25.route(dict(message=msg)))
                        self.assertEqual(inbox.get_nowait()[0],cmd)

    def test_complete_views(self):
        r=paired33.breakdown({('EURUSDUSDT',True):[sample(T+8*HOUR,10)]})
        a=xrp33.cohort(T,T+2*HOUR,{T:(.7,.3,.5)},
                       {T+STEP:(T+STEP,99,101,9,9),T+5*STEP:(T+5*STEP,101,103,9,9)})
        book=dict(asof=T,paired33=r,close33=[dict(t=T,kind='H4',selected=52,observed=20,
                  matched=17,different=2,unverified=1)], xrp33=dict(through=T,predictions=1,
                  snapshots=2,windows=[a,xrp33.cohort(T+30*DAY,T,{}, {})]))
        with TemporaryDirectory() as d,patch('builtins.print') as printer:
            root=Path(d)
            forecast32.publish(root,dict(book,counts={},scores={}))
            forecast32.publish33(book)
            self.assertIn('PAIRED33',str(printer.call_args))
            for cmd, word in [('v33','/ab33'),('fx33','LONDON'),('ab33','EURUSDUSDT'),
                              ('api33','17/2/1'),('xrp33','витрати')]:
                msg=telegram25.report(root,cmd)
                self.assertIn(word.lower(),msg.lower())
                self.assertIn('застаріли',view33.show(cmd,book,T+180001))
                self.assertLess(len(msg),3800)

    def test_research_boundaries(self):
        import ast
        for name in ('paired33','xrp33','close33','view33'):
            tree=ast.parse(Path(__file__).with_name(name+'.py').read_text())
            for node in ast.walk(tree):
                if isinstance(node,ast.ImportFrom):
                    self.assertNotIn(node.module,('requests','ccxt','bybit_bot','execution','fx_demo'))
                if isinstance(node,ast.Import):
                    self.assertFalse({a.name for a in node.names}&{'requests','ccxt','bybit_bot','execution','fx_demo'})

class Integration(unittest.TestCase):
    def test_existing_database_startup_and_new_hour(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            with closing(sqlite3.connect(root/'forecast32.db')) as db, db:
                forecast32.schema(db)
                old = dict(p=.6,side=1,prior=.5,plain=.4,cost=15.,active=True,
                           gate='CLEAR',through=T-DAY,mom=1,fib=0)
                forecast32.store(db,'BTCUSDT',False,T-HOUR*2,T-HOUR*2+10,old)
                db.execute("UPDATE forecasts SET state='done',move=30")
            with closing(sqlite3.connect(root/'archive21.db')) as db, db:
                db.execute('CREATE TABLE bars(symbol,t,o,h,l,c,v)')
                db.executemany("INSERT INTO bars VALUES('XRPUSDT',?,?,?,?,?,?)",bars(1300,T))
            for t in (T,T+HOUR):
                packet = (SYMBOL,t,bars(97,t),False,None)
                with patch('forecast32.QUEUE.get',side_effect=[packet,SystemExit]), \
                     patch('forecast32.clock',return_value=t+100),patch('xrp33.clock',return_value=t+100), \
                     patch('fx_signals.cached_events',return_value=[]),patch('builtins.print'), \
                     patch('requests.get') as get,self.assertRaises(SystemExit):
                    forecast32.worker(root)
                get.assert_not_called()
            state = json.loads((root/'forecast32.json').read_text())
            self.assertEqual(state['xrp33']['start'],T+HOUR)
            self.assertEqual(state['xrp33']['predictions'],1)
            self.assertEqual(state['paired33']['BTCUSDT']['full']['net'],15.)
            self.assertEqual(state['counts'],dict(done=1,pending=2))
