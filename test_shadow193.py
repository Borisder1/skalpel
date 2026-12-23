import json
import sqlite3
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch, Mock

import requests
import minute_lab
import shadow193 as lab
import market_sources
from test_v19 import series


class Shadow(TestCase):
    def setUp(self):
        self.rows=[[i*900000,100,103,97,100,1] for i in range(50)]
        self.bar=SimpleNamespace(atr=1.,rel_vol=1.,adx=22,is_htf_bullish=False,is_htf_bearish=False)

    def test_chop_and_forming_candle(self):
        self.rows[-2][1:5]=[97,98,96.8,97.5]
        a=lab.candidates(self.rows,self.bar,'CHOP')
        self.assertEqual((a[0]['pattern'],a[0]['side'],a[0]['midpoint']),('CHOP','LONG',100))
        self.rows[-1][1:5]=[2,5,1,3]
        self.assertEqual(a,lab.candidates(self.rows,self.bar,'CHOP'))
        self.assertFalse(lab.candidates(self.rows,self.bar,'TREND'))
        self.rows[-2][1:5]=[103,103.2,102,102.5]
        self.assertEqual(lab.candidates(self.rows,self.bar,'CHOP')[0]['side'],'SHORT')

    def test_htf_control(self):
        self.rows[-2][1:5]=[103,104,102.9,103.8]
        candidates=lambda:lab.candidates(self.rows,self.bar,'TREND')
        self.assertEqual(candidates()[0]['pattern'],'HTF_NEUTRAL')
        self.bar.is_htf_bullish=True
        self.assertEqual(candidates()[0]['pattern'],'HTF_ALIGNED')
        self.bar.is_htf_bullish=False
        self.bar.is_htf_bearish=True
        self.assertFalse(candidates())

    def test_recovery(self):
        checks=dict(RSI=True,WALL=True,REV=True,RANGE=False,MTF=True)
        seed=dict(side='SHORT',features=dict(votes=3),checks=dict(structure=checks))
        select=lambda:lab.recovery(seed,'RANGE_MTF_REV')
        self.assertEqual(select()['pattern'],'SHORT_RECOVERY_RANGE')
        checks['MTF']=False
        self.assertIsNone(select())
        checks['RANGE']=True
        seed['features']['votes']=2
        self.assertEqual(select()['pattern'],'SHORT_RECOVERY_MTF')
        checks['REV']=False
        self.assertIsNone(select())
        checks['REV']=True
        seed['side']='LONG'
        self.assertIsNone(select())

    def test_path(self):
        for sign,side in [(1,'LONG'),(-1,'SHORT')]:
            data=lab.midpoint_path([[0,100,103,97,100]],side,100-sign,100+2*sign,{})
            self.assertTrue(data['ambiguous'])
            self.assertEqual(data['budget_r'],-1)
            self.assertFalse(lab.midpoint_path([[0,100,103,97,100]],side,100-sign,100+sign,{})['filled'])

    def test_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            lab.tick(tmp,0,minute_lab.schema,minute_lab.work)
            db=sqlite3.connect(tmp+'/shadow193.db')
            self.addCleanup(db.close)
            ctx=dict(birth='a',side='LONG',pattern='CHOP',atr=1.,stop=99.,midpoint=102,tp1=3.,tp2=4.8)
            batch=[('X/USDT:USDT',ctx)]
            lab.persist(db,-lab.M15,batch)
            lab.persist(db,-lab.M15,batch)
            self.assertEqual(lab.summary(db)['CHOP/LONG']['pending'],1)
            with patch('minute_lab.public',side_effect=[series(),[]]):
                minute_lab.work(db,minute_lab.DAY)
            self.assertEqual(lab.summary(db)['CHOP/LONG']['fills'],1)

    @patch.dict('os.environ',{'FINNHUB_API_KEY':'never-print'})
    @patch('market_sources.secondary')
    def test_safe_probe(self,source):
        response=Mock(status_code=403)
        response.json.return_value={'error':'no access never-print'}
        source.side_effect=requests.HTTPError('never-print',response=response)
        result=market_sources.probe_calendar()
        self.assertEqual(result['reason'],'ACCESS_DENIED')
        self.assertNotIn('never-print',json.dumps(result))
