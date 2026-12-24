import os
import unittest
from unittest.mock import patch, Mock
import market_sources
import research194 as lab
import async_scanner


class Research(unittest.TestCase):
    @patch.dict(os.environ, FINNHUB_API_KEY='sample-secret')
    @patch('market_sources.requests.get')
    def test_entitlement(self, get):
        get.return_value = Mock(status_code=200)
        get.return_value.json.return_value = {'c':201}
        self.assertEqual(market_sources.probe_quote(), {'status':'DATA'})
        self.assertFalse(get.call_args.kwargs['allow_redirects'])
        self.assertNotIn('sample-secret',str(get.call_args.args))
        get.return_value.status_code = 403
        self.assertEqual(market_sources.probe_quote(), {'status':'HTTP_ERROR','code':403})
        get.side_effect = market_sources.requests.Timeout('sample-secret')
        self.assertEqual(market_sources.probe_quote(), {'status':'NETWORK_ERROR'})

    @patch.dict(os.environ, FINNHUB_API_KEY='https://finnhub.io/dashboard')
    @patch('market_sources.requests.get')
    def test_url(self, get):
        self.assertEqual(market_sources.probe_quote()['status'],'CHECK_FORMAT')
        get.assert_not_called()

    @patch('research194.PACER', interval=.2, pause=0)
    @patch('research194.time.sleep')
    @patch('research194.public')
    def test_daily(self, public, sleep, pacer):
        def page(route,p):
            return [[t,1,2,1,2,3,4] for t in reversed(range(p['start'],p['end']+1,900000))]
        public.side_effect = page
        result = lab.history('BTCUSDT',100*lab.DAY)
        self.assertEqual(result['split']['folds'],9)
        self.assertEqual(public.call_count,6)
        self.assertIn('Walk-forward',lab.dashboard({'BTCUSDT':dict(utc='x',data=result)}))
        public.side_effect = None
        public.return_value = []
        with self.assertRaises(ValueError):
            lab.history('BTCUSDT',100*lab.DAY)
        pacer.interval = .4
        with self.assertRaises(TimeoutError):
            lab.history('BTCUSDT',100*lab.DAY)

    @patch('async_scanner.PACER.acquire',return_value=True)
    @patch('async_scanner._SESSION.get')
    def test_symbol(self,get,acquire):
        get.return_value.status_code = 200
        get.return_value.json.return_value = dict(retCode=0,result=dict(symbol='ETHUSDT',list=[[0,1,2,1,2,3]]))
        self.assertIsNone(async_scanner._fetch_kline_direct('BTC/USDT:USDT','15m',deadline=1)[2])

    @patch('research194._inbox')
    @patch('research194._window',lab.deque(maxlen=100))
    def test_coverage(self,inbox):
        lab.observe(1,{},[],2,1,{'s':'4h_STALE'},{},0)
        lab.observe(2,{},[],8,8,{}, {},0)
        report = inbox.put_nowait.call_args.args[0][-1]
        self.assertEqual(report['coverage_pct'],90)
        self.assertEqual(report['misses'],{'4h_STALE':1})
