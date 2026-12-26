import json
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import telegram25 as tg


class TestTerminal(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.msg = {'chat':{'id':7,'type':'private'},'from':{'id':7},'text':'/panel','date':time.time()}

    @patch.object(tg,'OWNER','7')
    @patch.object(tg,'JOBS',Queue(2))
    def test_owner(self):
        for changes in [{'from':{'id':8}},{'date':0},{'chat':{'type':'group','id':7}}]:
            self.assertTrue(tg.route({'message':dict(self.msg,**changes)}))
        self.assertTrue(tg.JOBS.empty())
        self.assertTrue(tg.route({'message':self.msg}))
        self.assertEqual(tg.JOBS.get(),('panel',None))
        cb = {'from':{'id':8},'message':self.msg,'data':'v25:journal','id':'abc'}
        tg.route({'callback_query':cb})
        self.assertTrue(tg.JOBS.empty())
        cb['from']['id'] = 7
        tg.route({'callback_query':cb})
        self.assertEqual(tg.JOBS.get(),('journal','abc'))
        cb['data'] = 'confirm_a'
        self.assertFalse(tg.route({'callback_query':cb}))

    def test_empty(self):
        for cmd in ('panel','lab','journal','fx','radar'):
            self.assertTrue(tg.report(self.root,cmd))

    def test_reports(self):
        (self.root/'screen24.json').write_text(json.dumps(dict(end=1,items={'BTCUSDT':dict(signals={'channel':-1})})))
        self.assertIn('застаріло',tg.report(self.root,'radar'))
        self.assertIn('SHORT',tg.report(self.root,'radar'))
        (self.root/'research194.json').write_text(json.dumps(dict(DEMO20=dict(data=dict(
            trades=[dict(symbol='X',pnl=-5,direction='LONG',fee=1)])))))
        self.assertIn('-5.00 USDT',tg.report(self.root,'journal'))

    @patch('minute_lab.public')
    def test_closed_chart(self,fetch):
        step = 3600000
        now = int(time.time()*1000)//step*step
        rows = [[now-i*step,99,101,98,100,2] for i in range(55)]
        rows[0][4] = 9999
        fetch.return_value = rows
        caption,image = tg.chart(self.root,'chart BTCUSDT 1h')
        self.assertTrue(image.startswith(b'\x89PNG'))
        self.assertNotIn('9999',caption)
        fetch.return_value = rows[2:]
        with self.assertRaises(ValueError):
            tg.chart(self.root,'chart BTCUSDT 1h')

    @patch('minute_lab.public')
    def test_budget(self,fetch):
        self.assertIsNone(tg.chart(self.root,'chart ABCD 1h')[1])
        with patch('minute_lab.PACER.interval',1):
            self.assertIsNone(tg.chart(self.root,'chart BTCUSDT 1h')[1])
        fetch.assert_not_called()

    @patch('telegram25.requests.post')
    def test_receipt(self,post):
        post.return_value.status_code = 200
        post.return_value.json.return_value = {'ok':False}
        with self.assertRaises(RuntimeError):
            tg.send('dummy','hello')
        post.return_value.json.return_value = {'ok':True,'result':{'message_id':9}}
        tg.send('dummy','caption',b'test')
        self.assertTrue(post.call_args.kwargs['data']['protect_content'])
        self.assertFalse(post.call_args.kwargs['allow_redirects'])
