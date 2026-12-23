import json
import sqlite3
import time
from datetime import datetime, timezone, timedelta
from unittest import TestCase
from unittest.mock import patch

import crypto_research as research
import fx_signals as signals
import market_sources as sources
import minute_lab as lab
import news_oracle as news
from test_v19 import series


class Crypto(TestCase):
    def test_reclaim_both(self):
        for sign in (-1,1):
            bars=series()
            bars[1][3 if sign==1 else 2]=100-sign*.3
            bars[2][4]=100+sign*.05
            self.assertEqual(research.reclaim(bars,sign,1),(3,100))
            bars[1][3 if sign==1 else 2]=100-sign*1.1
            r=lab.experiment(bars,0,'LONG' if sign==1 else 'SHORT',100-sign,
                dict(atr=1,tp1=3,tp2=4.8,features=dict(adx=26,volume=2)),{})
            self.assertNotIn('reclaim',r['trials'])
            self.assertNotIn('regime',r['trials'])

    def test_profiles(self):
        for adx,vol,expected in [(26,1,'TREND'),(12,1,'RANGE'),(23,2,'IMPULSE'),(21,1,'TRANSITION')]:
            self.assertEqual(research.classify(dict(birth_metrics=dict(adx=adx,volume=vol))),expected)
        self.assertEqual(research.classify({}),'UNKNOWN')

    def test_audit_and_cache(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        lab.schema(db)
        db.execute('create table samples(symbol,birth,side,start,stop,context,gate)')
        ctx=dict(atr=1,tp1=3,tp2=4.8,pattern='A',birth_metrics=dict(adx=28,volume=1),
                 checks=dict(runtime=dict(ADX=True,VOL=False,FVG=True)))
        db.execute('insert into samples values(?,?,?,?,?,?,?)',('X/USDT:USDT','a','LONG',0,99,json.dumps(ctx),'VOL'))
        bars=series()
        bars[-1]=[bars[-1][0],100,101,100,101]
        with patch('minute_lab.public',side_effect=[bars,[]]):
            lab.work(db,lab.DAY)
        db.execute("update trials19 set result='{}'")
        research.upgrade(db,lab.experiment)
        data=research.audit(db,lab.stats,lab.evaluate)
        self.assertEqual(data['legacy'],0)
        self.assertEqual(data['groups']['entry/reclaim']['missed'],1)
        self.assertEqual(data['groups']['profile/TREND/LONG']['fills'],0)
        self.assertGreater(data['groups']['only/runtime/VOL/LONG']['mean'],0)


class Markets(TestCase):
    @patch('market_sources.requests.get')
    def test_reference(self,get):
        now=time.time()
        book=dict(bids=[['1.10',1,now]],asks=[['1.1001',1,now]])
        get.return_value.json.return_value=dict(error=[],result=dict(ZEURZUSD=book))
        ref=lambda:sources.reference('EURUSDUSDT',1.10005,now)
        self.assertEqual(ref()['spread_pips'],1)
        book['asks'][0][2]-=70
        self.assertEqual(ref()['status'],'STALE_OR_INVALID')

    def test_bls(self):
        events=sources.parse_bls('BEGIN:VEVENT\nSUMMARY:Employment Situation\nDTSTART;TZID=America/New_York:20260708T083000\nEND:VEVENT')
        self.assertTrue(events[0]['date'].endswith('-04:00'))

    @patch('market_sources.labor_events',return_value=[])
    @patch('fx_signals.snapshot')
    def test_no_fake_calendar(self,snap,bls):
        snap.return_value=[]
        self.assertEqual(news.get_us_macro_events(),[])
        self.assertTrue(news.check_macro_volatility_window()['in_danger_zone'])
        now=datetime.now(timezone.utc)
        snap.return_value=[dict(title='Payroll',date=(now+timedelta(minutes=8)).isoformat(),country='USD',impact='High'),
                           dict(title='Other',date=now.isoformat(),country='USD',impact='Medium')]
        result=news.check_macro_volatility_window()
        self.assertTrue(result['in_danger_zone'])
        self.assertEqual(result['next_event']['title'],'Payroll')

    @patch('fx_signals._ff_retry',0)
    @patch('fx_signals._cache',(0,None))
    @patch('fx_signals._calendar_file',None)
    @patch('market_sources.secondary')
    @patch('fx_signals.requests.get')
    def test_secondary(self,get,secondary):
        get.return_value.status_code=429
        get.return_value.headers={}
        secondary.return_value=[dict(title='Low',date=datetime.now(timezone.utc).isoformat(),country=c,impact='Low') for c in ('EUR','USD')]
        self.assertEqual(signals.calendar_gate('EURUSDUSDT'),'CLEAR')
        self.assertEqual(signals.calendar_gate('GBPUSDUSDT'),'CALENDAR_UNKNOWN')
        get.assert_called_once()

    @patch('market_sources.requests.get')
    @patch.dict('os.environ',{'FINNHUB_API_KEY':'fixture'})
    def test_calendar_mapping(self,get):
        now=datetime.now(timezone.utc)
        get.return_value.json.return_value=dict(economicCalendar=[
            dict(country='US',event='CPI',time=now.isoformat(),impact='high')])
        self.assertEqual(sources.secondary(now)[0]['country'],'USD')
        self.assertFalse(get.call_args.kwargs['allow_redirects'])

    @patch('news_oracle.check_macro_volatility_window',return_value=dict(in_danger_zone=True))
    def test_halt(self,check):
        import bybit_bot as bot
        from unittest.mock import Mock
        ex=Mock()
        with patch.object(bot,'datetime') as clock:
            clock.now.return_value=datetime(2026,1,1,12)
            self.assertIsNone(bot.execute_demo_order(ex,'BTC/USDT:USDT','LONG',100,99,103,104.8,.3,
                config=dict(dry_run=False,use_demo=True),factors={},score=.88))
            check.assert_called_once()
            ex.create_order.assert_not_called()

    def test_tiny_stop_budget_both_directions(self):
        for sign in (-1,1):
            entry=.005135500012908341
            stop=entry-sign*.000000349990964161
            bars=[[0,entry,entry+.000003,entry-.000003,entry]]
            trial=lab.path(bars,sign,entry,stop,1.65,{},3,4.8)
            self.assertLess(trial['r'],-22)
            self.assertAlmostEqual(trial['budget_r'],-1)
            self.assertGreater(trial['cost_to_stop'],21)

    def test_gap_not_clipped(self):
        bars=[[0,100,100,100,100],[60000,97,97,96,96]]
        self.assertLess(lab.path(bars,1,100,99,1.65,{},3,4.8)['budget_r'],-2)
