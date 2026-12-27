from datetime import datetime,timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import audit27
import engine24
import fx27
import telegram25


class Diagnostics(unittest.TestCase):
    def test_pnl(self):
        rows = [dict(pnl=v,closed=i,initial_risk=10,fee=.2,symbol='BTC/USDT:USDT',direction='LONG')
                for i,v in [(3,-2),(1,10),(2,-6),(4,0)]]
        report = audit27.demo(rows)
        r = report['all']
        self.assertEqual((r['net'],r['dd'],r['pf'],r['known_fee']),(2,8,1.25,.8))
        self.assertEqual((r['mean_r'],r['without_best'],r['flat']),(.05,-8,1))
        self.assertEqual(report['crypto/LONG'],r)
        rows[0]['closed'] = None
        rows[1]['initial_risk'] = 0
        self.assertIsNone(audit27.summary(rows)['dd'])
        self.assertEqual(audit27.summary(rows)['risk_n'],3)

    def test_no_fake_pf(self):
        self.assertIsNone(audit27.summary([])['pf'])
        self.assertIsNone(audit27.summary([{'pnl':1}])['pf'])
        with self.assertRaises(ValueError):
            audit27.summary([{'pnl':float('nan')}])

    @patch('review20.read')
    def test_gates(self,read):
        rows=[]
        for hour,value,amb in [(0,1,False),(1,2,False),(8,-1,False),(9,2,True)]:
            trial=dict(budget_r=value,ambiguous=amb)
            rows.append(dict(start=hour*3600000,side='SHORT',gate='SCORE',symbol='X',
                             result=json.dumps({'trials':{'market':{'1.65':trial}}})))
        read.return_value=rows[::-1]
        r=audit27.trials(None)
        g=r['groups']['SHORT/SCORE']
        self.assertEqual((g['n'],g['spaced_n'],g['spaced'],r['excluded']['ambiguous']),(3,2,0,1))

    def test_quotes(self):
        now=1800000000
        tick=dict(symbol='EURUSD',marketState='open',stale=False,quoteAgeSeconds=1,
                  timestamp=datetime.fromtimestamp(now,timezone.utc).isoformat(),bid=1.,ask=1.0001)
        result=fx27.check('EURUSD',tick,now,(now,1.00005,3))
        self.assertEqual((result['status'],result['pips'],result['delta_bps']),('PAIRED',1,0))
        self.assertEqual(fx27.check('EURUSD',tick,now,(now-30,1.,2))['status'],'REFERENCE')
        self.assertEqual(fx27.check('EURUSD',tick,now+31)['status'],'STALE')
        self.assertEqual(fx27.check('EURUSD',dict(tick,stale=True),now)['status'],'CLOSED_OR_STALE')
        with self.assertRaises(ValueError):
            fx27.check('EURUSD',dict(tick,ask=.99),now)

    def test_models(self):
        x=[1,1,1,0]
        samples=[(x,1),([1,-1,1,0],-1)]*25
        r=engine24.compare27(samples,[(1,x,1),(3,x,-1),(17,x,1)],[0]*4)
        self.assertEqual((r['n'],r['logit'],r['status']),(2,0,'COLLECT'))
        self.assertGreater(r['bins'],0)

    def test_ui(self):
        with tempfile.TemporaryDirectory() as root:
            for cmd in ('pnl','usage','quotes','gates','ml'):
                self.assertIn(cmd,telegram25.COMMANDS)
                self.assertTrue(telegram25.report(Path(root),cmd))

    def test_ledger_privacy(self):
        row=dict(pnl=1,closed=10,symbol='EURUSD/USDT:USDT',direction='LONG',order_id='private-id')
        data=audit27.demo([row])
        self.assertIn('FX/LONG',data)
        self.assertNotIn('private-id',json.dumps(data))

    def test_loss_excursions(self):
        rows = [dict(pnl=v,path={'state':'done','mfe':m}) for v,m in [(-1,1.2),(1,3),(-1,.3)]]
        report=audit27.exits(rows+[{'path':{'state':'missing'}}])
        self.assertEqual((report['measured'],report['losses'],report['loss_after_one']),(3,2,1))

    @patch('lab24.UNIVERSE',['TEST'])
    @patch('lab24.history')
    @patch('lab24.compute')
    def test_cache(self,compute,history):
        from test_v24 import bars
        import lab24
        sample=bars(500)
        now=sample[-1][0]+lab24.STEP
        history.return_value=sample
        compute.return_value={'grid':324}
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/'research194.json').write_text('{}')
            cache={}
            with patch('lab24.time.sleep'):
                a=lab24.batch(root,now,cache)
                b=lab24.batch(root,now+1,cache)
            self.assertEqual(a['research'],b['research'])
            self.assertIn('TEST',b['research'])
            history.assert_called_once()
