import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock,patch
import queue

import adaptive37 as a
import manual37 as m
import telegram25 as tg


class Watch(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.cfg = dict(use_demo=True,dry_run=False)
        self.ex = Mock(urls={'api':{'private':m.HOST}})
        self.ex.implode_hostname.side_effect = lambda x:x
        self.ex.market.return_value = dict(linear=True,id='XUSDT',settle='USDT',
            info=dict(priceFilter={'tickSize':'0.1'}))
        self.ex.price_to_precision.side_effect = lambda s,p:p
        self.post = self.ex.private_post_v5_position_trading_stop
        self.post.return_value = {'retCode':0}
        self.sym = 'X/USDT:USDT'
        self.info = dict(symbol='XUSDT',positionIdx=0,side='Buy',size='5',avgPrice='100',
            markPrice='110',stopLoss='90',takeProfit='130',seq=9,positionStatus='Normal',
            tpslMode='Full',trailingStop='0')
        notices = patch.object(m,'NOTICES',queue.Queue())
        notices.start()
        self.addCleanup(notices.stop)
        self.ex.private_get_v5_position_list.side_effect = lambda _:self.response(
            stopLoss='100' if self.post.called else self.info['stopLoss'])

    def response(self,**changes):
        return dict(retCode=0,result=dict(list=[dict(self.info,**changes)]))

    def observe(self,t,occupied=(),pending=(),closed=False):
        pos = [] if closed else [dict(symbol=self.sym,info=self.info)]
        m.watch(self.root,self.ex,self.cfg,pos,occupied,pending,t)
        path = self.root/'manual37.json'
        return list(json.loads(path.read_text())['rows'].values()) if path.exists() else []

    def test_long_once_persisted(self):
        self.observe(100)
        self.post.assert_not_called()
        self.assertEqual(self.observe(115)[0]['status'],'MOVED')
        self.observe(130)
        self.post.assert_called_once_with(dict(category='linear',symbol='XUSDT',
            tpslMode='Full',positionIdx=0,stopLoss='100'))
        self.assertFalse(self.observe(145,closed=True))

    def test_hedged_short(self):
        self.info.update(side='Sell',positionIdx=2,markPrice='90',stopLoss='110',takeProfit='70')
        self.observe(100)
        self.assertEqual(self.observe(115)[0]['status'],'MOVED')
        self.assertEqual(self.post.call_args.args[0]['positionIdx'],2)

    def test_no_sl_repeated_reminders(self):
        self.info.update(stopLoss='')
        for t in (100,110,990,1000):
            self.assertEqual(self.observe(t)[0]['status'],'NO_SL')
        self.assertEqual(m.NOTICES.qsize(),2)
        self.post.assert_not_called()

    def test_never_mix_pending_or_bot_positions(self):
        self.observe(100)
        self.assertFalse(self.observe(115,occupied={self.sym}))
        self.assertFalse(self.observe(130,pending={self.sym}))
        self.post.assert_not_called()

    def test_manual_edit_or_better_stop(self):
        self.observe(100)
        for t,price in enumerate(('95','101','100'),1):
            self.info.update(stopLoss=price)
            self.observe(100+15*t)
        self.post.assert_not_called()

    def test_partial_or_trailing(self):
        for mode,trail in [('Partial',0),('Full',1)]:
            self.info.update(tpslMode=mode,trailingStop=trail)
            self.observe(100)
            self.assertEqual(self.observe(115)[0]['status'],'OBSERVE')
        self.post.assert_not_called()

    def test_guardrails(self):
        self.observe(100)
        for field in ('use_demo','dry_run'):
            self.cfg[field]=not self.cfg[field]
            self.observe(115)
            self.cfg[field]=not self.cfg[field]
        self.ex.urls['api']['private']='https://api.bybit.com'
        self.observe(130)
        self.post.assert_not_called()

    def test_changed_at_last_check(self):
        self.observe(100)
        for k,v in dict(seq=20,avgPrice='101',size='1',markPrice='109',takeProfit='120',
                        stopLoss='100',positionStatus='Liq').items():
            self.ex.private_get_v5_position_list.side_effect=lambda _:self.response(**{k:v})
            self.observe(115)
        self.post.assert_not_called()

    def test_timeout_not_retried(self):
        self.post.side_effect=TimeoutError()
        self.observe(100)
        for t in [115,130,2000]:
            self.assertEqual(self.observe(t)[0]['status'],'VERIFY')
        self.post.assert_called_once()

    def test_unverified_tp_survives_restart(self):
        self.observe(100)
        self.ex.private_get_v5_position_list.side_effect=[
            self.response(),self.response(stopLoss='100',takeProfit='0')]
        self.assertEqual(self.observe(115)[0]['status'],'VERIFY')
        self.info.update(stopLoss='100',takeProfit='0')
        self.assertEqual(self.observe(130)[0]['status'],'VERIFY')
        self.info.update(takeProfit='130')
        self.assertEqual(self.observe(145)[0]['status'],'MOVED')
        self.assertEqual(self.observe(160)[0]['status'],'PROTECTED')
        self.post.assert_called_once()

    def test_sub_tick_rounding(self):
        self.info.update(avgPrice='100.01',markPrice='111')
        self.observe(100)
        self.observe(115)
        self.assertEqual(self.post.call_args.args[0]['stopLoss'],'100.1')

    def test_terminal(self):
        self.assertTrue({'manual','v37'}<=tg.COMMANDS)
        self.observe(100)
        self.assertIn('свіжої',tg.report(self.root,'manual'))
        self.assertIn('Очікую',tg.report(self.root,'v37'))


class Adaptive(unittest.TestCase):
    def hour(self,t,**values):
        return dict(t=t,side=1,bad=False,closed=True,arms={
            k:dict(entry_ts=t+1,exit_ts=t+2,side=1,due=0,entry=100,exit=100+v,
                   fee=0,slip=0,risk=1,signal=t,fib=True,footprint=False)
            for k,v in values.items()})

    def test_paired_hours_and_selection(self):
        x=a.review([self.hour(0,C=2,B=1,A=1),self.hour(a.H,B=-1,C=-1),self.hour(2*a.H)],{})
        self.assertEqual(x['net'],.5)
        self.assertEqual(x['lost'],1)
        self.assertEqual(x['without_best'],-1)
        self.assertEqual(x['per_hour_vs_A'],0)
        self.assertEqual(x['wait_cost_delta'],.5)
        self.assertEqual(x['groups']['flow']['per_hour'],0)

    def test_missing_settlement_excludes_whole_hour(self):
        h=self.hour(0,A=2,C=1)
        h['arms']['C']['due']=None
        self.assertEqual(a.review([h],{})['hours'],0)

    def test_forward_anchor_survives_restart(self):
        with TemporaryDirectory() as root:
            a.publish(root,[],{},5)
            a.publish(root,[self.hour(0,C=-1),self.hour(a.DAY,C=1)],{},a.DAY*2)
            d=json.loads((Path(root)/'adaptive37.json').read_text())
            self.assertEqual(d['forward']['net'],1)
            self.assertEqual(d['recent']['net'],0)
