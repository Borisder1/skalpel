from unittest import TestCase
from unittest.mock import patch, Mock
from market_transport import History, Alert, Reference, eligible, load, Pacer, H4, M15
from async_scanner import get_market_data_parallel, fetch_klines_rest
import time


class TransportTests(TestCase):
    def setUp(self):
        cache = patch('market_transport.CACHE', History())
        cache.start()
        self.addCleanup(cache.stop)

    def test_cache_rollover(self):
        requests = []
        def fetch(sym, tf, n, *args, **kwargs):
            requests.append(n)
            step = M15 if tf == '15m' else H4
            bucket = int(time.time()*1000)//step*step
            return sym, tf, [[bucket-i*step,1,1,1,1,1] for i in reversed(range(n))]
        with patch('market_transport.time.time',return_value=2000*H4/1000) as clock:
            for i in (0,0,1):
                clock.return_value = (2000+i)*H4/1000
                for tf in ('4h','15m'):
                    rows, _, _ = load('A',tf,100,fetch,{},time.monotonic()+2)
                    self.assertEqual(len(rows),100)
                    self.assertEqual(rows[-1][0],(2000+i)*H4)
        self.assertEqual(requests,[100,100,5,5,19])

    def test_memory(self):
        cache = History(2)
        for i in range(3):
            cache.put(i,[i])
        self.assertIsNone(cache.get(0))
        self.assertEqual(len(cache.rows),2)

    def test_coverage(self):
        self.assertTrue(eligible(52,50,True,'CHOP',[]))
        self.assertFalse(eligible(52,49,True,'CHOP',[]))
        self.assertFalse(eligible(52,51,False,'CHOP',[]))
        self.assertFalse(eligible(52,52,True,'TREND',['ERROR']))

    def test_priority(self):
        with patch('async_scanner.PACER.acquire',return_value=False), patch('async_scanner._SESSION.get') as get:
            get.return_value.status_code=200
            get.return_value.json.return_value={'retCode':0,'result':{'list':[[0,1,1,1,1,1]]}}
            errors={}
            self.assertEqual(get_market_data_parallel(['A'],[('4h',100)],errors=errors),{'4h':{}})
            self.assertEqual(errors['A','4h',0],'DEFERRED')
            self.assertTrue(fetch_klines_rest('A'))
            self.assertEqual(get.call_count,1)

    def test_backoff(self):
        pacer=Pacer()
        pacer.backoff(Mock(status_code=429,headers={'Retry-After':'4'}),0)
        self.assertFalse(pacer.acquire(time.monotonic()+3))
        pacer.backoff(Mock(status_code=403,headers={}),0)
        self.assertFalse(pacer.acquire(time.monotonic()+590))

    def test_alert(self):
        a=Alert()
        self.assertEqual([a.due(True) for _ in range(4)],[False,False,True,False])

    def test_reference(self):
        with patch('market_transport.requests.get') as get:
            get.return_value.status_code=200
            get.return_value.json.return_value=dict(symbol='BTCUSDT',price='101',time=time.time()*1000)
            ref=Reference()
            self.assertEqual(ref.sample('100',time.time()),{'btc_perp_delta_bps':100})
            self.assertEqual(ref.sample('100',time.time()),'SKIP')
            get.side_effect=TimeoutError
            self.assertEqual(Reference().sample('100',time.time()),'TimeoutError')

    def test_votes(self):
        from strategy_diagnostics import matrix
        import pandas as pd
        def frame(freq, n):
            return pd.DataFrame(dict(timestamp=pd.date_range('2026-01-01',freq=freq,periods=n,tz='UTC'),
                                     close=list(reversed(range(1,n+1)))))
        votes = matrix(frame('15min',500),frame('4h',110))
        self.assertEqual(len(votes),5)
        self.assertEqual(set(votes.values()),{'BEARISH'})
