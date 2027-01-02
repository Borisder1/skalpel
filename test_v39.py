from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from tempfile import TemporaryDirectory
import json

import demo32
from test_v32 import fixture, T
import depth39 as book
import events39
import study39 as s
import telegram25
from context38 import M,F


class Paths(TestCase):
    def setUp(self):
        self.row = dict(entry=100,side=1,start=T+200,end=T+4*M+600,net=-1,
                        gross=-.9,stop=99,symbol='BTCUSDT')
        self.rows = [[T+i*M,100,100.1,99.9,100,10] for i in range(-59,481)]
        self.rows[59][2] = 999
        self.rows[60][2] = 102
        self.rows[63][3] = 98

    def test_fill_minutes_excluded(self):
        x = s.analyze(self.row,self.rows[::-1])
        self.assertEqual((x['mfe'],x['mae'],x['minutes'],x['label']),(2,-.1,3,'gave_back_1R'))
        self.assertEqual(x['grid']['2'],[1.85,False])
        self.assertEqual(x['grid']['3'],[-1.15,False])
        self.assertEqual(len(x['grid']),5)

    def test_gap(self):
        with self.assertRaises(ValueError):
            s.analyze(self.row,self.rows[1:][::-1])

    def test_short_and_same_bar(self):
        self.rows[60][3] = 95
        x = s.analyze(dict(self.row,side=-1,stop=101),self.rows[::-1])
        self.assertEqual(x['grid']['5'],[-1.15,True])
        self.assertEqual(x['mfe'],5)
        self.assertEqual(x['mae'],-2)

    def test_gap_stop(self):
        self.assertEqual(s.replay([[0,100,100,100,100,1],[1,96,106,96,101,1]],1,1,2),[-4.15,False])

    def test_partial(self):
        x = s.analyze(dict(self.row,end=T+M),self.rows[::-1])
        self.assertIsNone(x['mfe'])
        self.assertEqual(x['label'],'partial')

    def test_cost(self):
        x = s.analyze(dict(self.row,gross=.04),self.rows[::-1])
        self.assertEqual(x['label'],'cost')

    def test_remove_best(self):
        self.assertIsNone(s.stats([1])['ex'])
        self.assertAlmostEqual(s.stats([-1,.5,5])['ex'],-.25)

    def test_only_matched(self):
        row,records = fixture()
        samples = []
        demo32.summarize([row],records[:-1],T+100,samples)
        self.assertFalse(samples)
        demo32.summarize([row],records,T+100,samples)
        self.assertEqual(samples[0]['start'],T+1)
        self.assertEqual(samples[0]['end'],T+9)
        self.assertNotIn('entry-id',str(samples))

    def test_cache_and_privacy(self):
        with TemporaryDirectory() as td, patch('minute_lab.public',return_value=self.rows[::-1]) as get, patch('study39.quiet',return_value=True):
            root = Path(td)
            s.write(root,'matched39',dict(rows=[self.row],asof=T,ledger=1))
            for _ in range(2):
                s.step(root,{},T+500*M)
            self.assertEqual(get.call_count,1)
            for cmd in ('v39','loss39','flow39','events39'):
                self.assertIn(cmd,telegram25.COMMANDS)
                self.assertIn('V39',telegram25.report(root,cmd))
            self.assertIn('BTCUSDT',telegram25.report(root,'loss39 1'))


class Public(TestCase):
    def setUp(self):
        self.d = book.Depth()
        self.msg = dict(topic=book.BOOK,type='snapshot',ts=T,data=dict(s='BTCUSDT',u=14,
            b=[[100,10]]+[[x,1] for x in range(91,100)],a=[[101,2]]))
        self.d.accept(self.msg,T)

    def test_reset_and_delta(self):
        self.d.accept(dict(topic=book.BOOK,type='delta',ts=T,
                       data=dict(s='BTCUSDT',u=15,b=[[100,0]],a=[])),T)
        self.assertNotIn(100,self.d.bids)
        self.d.accept(self.msg,T)
        self.assertIn(100,self.d.bids)
        with self.assertRaises(ValueError):
            self.d.accept(dict(self.msg,type='delta'),T)

    def test_expiry(self):
        self.assertFalse(self.d.sample(T)['walls'])
        with self.assertRaises(TimeoutError):
            self.d.sample(T+10001)

    def test_persistent_wall(self):
        for i in range(11):
            self.d.last=T+i*1000
            x=self.d.sample(self.d.last)
        self.assertEqual(x['walls'],['bid'])

    def test_liquidated_side(self):
        self.d.accept(dict(topic=book.LIQ,data=[dict(s='BTCUSDT',T=T,S='Buy',v='2')]),T)
        self.assertEqual(self.d.sample(T)['long'],2)
        self.assertFalse(self.d.sample(T)['complete'])
        self.d.last=T+300000
        self.assertEqual(self.d.sample(T+300000)["long"],0)

    def test_news_seen_and_gap(self):
        with TemporaryDirectory() as td:
            root = Path(td)
            news = dict(fed=dict(items=[[T-2*F,'test',T+1,'FED']]))
            bars = [[T+i*F,100+i] for i in range(6)]
            events39.update(root,news,bars,T+2*F)
            self.assertFalse(s.read(root,'events39.json')['groups'])
            events39.update(root,news,bars,T+6*F)
            x = s.read(root,'events39.json')
            self.assertEqual(x['n'],1)
            self.assertAlmostEqual(x['groups']['FED']['5']['avg'],10000/101,3)
            self.assertFalse('60' in x['groups']['FED'])
