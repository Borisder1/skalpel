from collections import deque
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

import context38 as c
from context38 import H,F,DAY
import feeds38
import lab38
import pressure38
import study38
import telegram25 as tg

T=DAY*20000


def series(n,step,end=T,sign=1):
    rows=[]
    for i in range(n):
        p=100+sign*math.sin(i/9)
        rows.append((end-(n-i)*step,p,p+.4,p-.4,p+.1,100))
    return rows


class Market(unittest.TestCase):
    def test_alignment_and_no_partial(self):
        bars=series(27,F,T)
        self.assertEqual(len(c.aggregate(bars,F,9*F,T)),3)
        self.assertEqual(len(c.aggregate(bars,F,9*F,T-F)),2)
        bars.pop(12)
        self.assertEqual(len(c.aggregate(bars,F,9*F,T)),2)
        self.assertIsNone(c.structure(bars,F,T))

    def test_reject_stale_future_duplicates(self):
        rows=series(10,F)
        for data in [rows[:-1],rows+[rows[-1]],rows+[(T,*rows[-1][1:])]]:
            with self.assertRaises(ValueError):
                c.parse(list(reversed(data)),F,T)

    def test_bos_and_recovery(self):
        bars=series(21,F)
        bars[-1]=(T-F,100,103,99,102,300)
        self.assertEqual(c.structure(bars,F,T)['bos'],1)
        bars[-1]=(T-F,100,101,95,100,100)
        self.assertEqual(c.structure(bars,F,T)['sweep'],1)

    def test_timeframes(self):
        card=c.inspect(series(1000,F),series(800,H),series(120,DAY),T)
        self.assertEqual(len(card['frames']),7)
        self.assertTrue(all(v['through']<=T for v in card['frames'].values()))
        self.assertGreaterEqual(card['model']['n'],30)
        self.assertIsNone(c.analog(series(100,F)))

    def test_missing_htf_abstains(self):
        x=c.inspect(series(1000,F),[],[],T)
        self.assertEqual((x['side'],x['reason']),(0,'MISSING'))

    def test_inverse_is_not_assumed(self):
        btc=series(800,H)
        x=c.link(btc,btc,T)
        self.assertEqual(x['month'][1],1)
        self.assertAlmostEqual(x['test']['same']+x['test']['inverse'],-30,3)
        self.assertLess(c.link(btc,series(800,H,sign=-1),T)['week'][1],-.99)
        self.assertEqual(c.link(btc,[],T)['month'],[0,None])

    def test_zero_volume_excluded(self):
        rows=[(*x[:-1],0) for x in series(100,H)]
        self.assertEqual(c.link(rows,rows,T)['test']['n'],0)

    def test_feed_publication_and_receipt(self):
        x=feeds38.collect('bybit',[(T+1,'future'),(T-4,'BTCUSDT maintenance')],T,{})
        self.assertEqual(len(x['items']),1)
        self.assertFalse(feeds38.tags({'bybit':x},'BTCUSDT',T-1))
        self.assertEqual(feeds38.tags({'bybit':x},'BTCUSDT',T)[0][1],'RISK')
        self.assertFalse(feeds38.tags({'bybit':x},'ETHUSDT',T))
        self.assertFalse(feeds38.tags({'bybit':x},'BTCUSDT',T+2*H))


class Follow(unittest.TestCase):
    def setUp(self):
        self.items={}
        self.manual={'ABC:0:1':dict(position=dict(symbol='ABCUSDT',side=1,entry='123'),first=723)}
        self.card=dict(side=-1,reason='test',model={'up':.6},frames={})
        self.bars=series(13,F,T+14*F)
        study38.schedule(self.items,'ABCUSDT',self.card,self.manual,T)
        self.row=next(iter(self.items.values()))

    def test_never_backdate(self):
        self.assertEqual(self.row['start'],T+F)
        study38.schedule(self.items,'ABCUSDT',dict(self.card,side=1),self.manual,T+H)
        self.assertEqual(len(self.items),1)
        self.assertEqual(self.row['decision'],-1)
        study38.settle(self.items,'ABCUSDT',self.bars,T+H)
        self.assertNotIn('out',self.row)
        study38.settle(self.items,'ABCUSDT',self.bars,T+14*F)
        x=self.row['out']
        self.assertAlmostEqual(x['manual']+x['bot'],-30)
        self.assertAlmostEqual(x['wait2'],10000*(self.bars[-1][1]/self.bars[2][1]-1)-15,4)
        self.assertIsNone(study38.summarize(self.items)['manual']['without_best'])

    def test_gap_not_loss(self):
        study38.settle(self.items,'ABCUSDT',self.bars[1:],T+14*F)
        self.assertTrue(self.row['gap'])
        self.assertNotIn('out',self.row)

    def test_api_does_not_store_sensitive_fields(self):
        ex=Mock()
        ex.on_rest_response.return_value='unchanged'
        with patch.object(pressure38,'history',deque(maxlen=50)):
            pressure38.attach(ex)
            response=ex.on_rest_response(200,'ok','https://host/v5/position/list?token=secret','GET',
                {'X-Bapi-Limit-Status':'0','X-Bapi-Limit':'3'},'{"retCode":10006}',{'secret':'x'},'secret')
            self.assertEqual(response,'unchanged')
            r=pressure38.report()
            self.assertNotIn('secret',str(r))
            self.assertEqual(r['counts']['10006'],1)
            self.assertEqual(r['minimum']['demo/position/list'],[0,3])

    def test_private_views_and_background(self):
        with tempfile.TemporaryDirectory() as td,patch.object(lab38,'clock',return_value=T+90000),patch.object(
                lab38,'quiet',return_value=True),patch.object(lab38.time,'sleep'),patch.object(
                lab38,'fetch',side_effect=lambda s,step,end:series(1000 if step==F else 200,step,end)),patch.object(
                lab38.Lab,'sources'):
            root=Path(td)
            (root/'manual37.json').write_text(json.dumps(dict(time=T//1000+90,rows=self.manual)))
            lab=lab38.Lab(root)
            lab.update()
            lab.update()
            self.assertEqual(len(lab.events),2)
            for cmd in ('v38','api38','compare38','news38','cross38'):
                self.assertIn(cmd,tg.COMMANDS)
                self.assertIn('V38',tg.report(root,cmd))
