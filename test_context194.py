from unittest import TestCase
from unittest.mock import patch, Mock
import json
import math
import context194 as c

NOW = 2_000*c.M15
SYM = 'BTCUSDT'


def response(data):
    r = Mock(status_code=200)
    r.json.return_value = dict(retCode=0,time=NOW,result=data)
    return r


@patch('context194.time.time',return_value=NOW/1000)
class TestContext(TestCase):
    def setUp(self):
        self.book = dict(s=SYM,ts=NOW,b=[[99.99,2],[99,8]],a=[[100.01,1],[101,3]])
        self.ticker = {'list':[dict(symbol=SYM,openInterestValue='320',
                                     fundingRate='-0.0001',nextFundingTime=NOW+999)]}
        self.oi = dict(symbol=SYM,list=[dict(timestamp=NOW-i*c.M15,openInterest=120-5*i)
                                       for i in range(5)])

    @patch('context194.PACER')
    @patch('context194.requests.get')
    def test_snapshot(self,get,pacer,clock):
        get.side_effect=[response(x) for x in (self.book,self.ticker,self.oi)]
        data=c.snapshot(SYM)
        json.dumps(data,allow_nan=False)
        self.assertEqual(data['status'],'OK')
        self.assertEqual(data['liquidity']['spread_bps'],2)
        self.assertEqual(data['liquidity']['bid_10bps_usdt'],199.98)
        self.assertEqual(data['funding']['rate_bps'],-1)
        self.assertEqual(data['oi']['change_1h_pct'],20)
        self.assertEqual(pacer.acquire.call_count,3)
        self.assertFalse(any('headers' in x.kwargs for x in get.call_args_list))

    @patch('context194.PACER')
    @patch('context194.requests.get')
    def test_throttle(self,get,pacer,clock):
        self.assertEqual(c.snapshot('USDJPYUSDT')['status'],'INVALID_SYMBOL')
        get.assert_not_called()
        get.return_value.status_code=429
        self.assertEqual(c.snapshot(SYM)['status'],'UNAVAILABLE')
        pacer.backoff.assert_called_once()
        get.assert_called_once()

    @patch('context194.PACER')
    @patch('context194.requests.get')
    def test_invalid(self,get,pacer,clock):
        self.book['ts']-=20000
        self.oi['list'][-1]['timestamp']-=c.M15
        get.side_effect=[response(x) for x in (self.book,self.ticker,self.oi)]
        data=c.snapshot(SYM)
        self.assertEqual(data['status'],'PARTIAL')
        self.assertEqual(set(data['errors']),{'liquidity','oi'})

    def test_book(self,clock):
        self.book['a'][0][0]=99
        with self.assertRaises(ValueError):
            c._book(self.book,SYM)
        self.book['a'][0][0]=100.01
        self.book['a'][0][1]=float('nan')
        with self.assertRaises(ValueError):
            c._book(self.book,SYM)

    def test_correlations(self,clock):
        def bars(sign):
            return [[NOW-(97-i)*c.M15,0,0,0,math.exp(sign*math.sin(i)*.01),0] for i in range(98)]
        data={'A':bars(1),'B':bars(-1),'C':bars(1),'D':bars(0),'E':bars(1)}
        data['A'][-1][4]=float('nan')
        data['E'][42][0]+=1
        pos=[dict(symbol=s,side=side) for s,side in zip('ABCX',['long','short','short','long'])]
        result=c.correlations(data,pos)
        self.assertEqual(result['clusters'],[['A LONG','B SHORT']])
        self.assertEqual(result['unmatched'],1)
        self.assertEqual(result['valid'],3)
        self.assertEqual(result['pairs'],3)
        self.assertEqual(result['status'],'PARTIAL')
        self.assertEqual(c.correlations({},[])['status'],'INSUFFICIENT')
        json.dumps(result,allow_nan=False)
