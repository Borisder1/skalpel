from unittest import TestCase
from unittest.mock import patch, Mock
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import json
import review20 as audit
import panel20
import racer20
import forex_lab
import fx_signals
from test_replay194 import bars
from test_v19 import fixture,instrument,NOW


class Tests(TestCase):
    def test_positions(self):
        pos=dict(side='long',symbol='BTC/USDT:USDT',entryPrice=100,stopLossPrice=95,contracts=3)
        self.assertEqual(audit.portfolio([pos],15)['status'],'ALERT')
        self.assertEqual(audit.portfolio([pos,{}],15)['status'],'UNKNOWN')
        short=dict(pos,side='short',stopLossPrice=105)
        self.assertGreater(audit.portfolio([pos,short],300)['known_usdt'],30)
        self.assertLess(audit.portfolio([dict(pos,stopLossPrice=102)],300)['known_usdt'],1)

    def test_drift(self):
        rows=[dict(pnl=-1,initial_risk=2)]*20+[dict(pnl=1,initial_risk=2)]*20
        self.assertEqual(audit.drift(rows)['status'],'ALERT')
        self.assertEqual(audit.drift(rows[:39])['status'],'INSUFFICIENT')
        self.assertEqual(audit.drift(rows[::-1])['status'],'OK')

    @patch('review20.public')
    def test_minutes(self,public):
        trade=dict(symbol='PIEVERSE/USDT:USDT',opened_ms=30000,closed=618000,
                   direction='LONG',entry_price=4.0597,stop_loss=4.0381,initial_qty=2775,pnl=-74.24069888)
        public.return_value=[[i*60000,4.0597,4.0813,4.0381,4.05] for i in range(1,10)]
        r=audit.audit(trade)
        self.assertEqual((r['bars'],r['mfe'],r['mae'],r['excluded_ms']),(9,1,-1,48000))
        self.assertAlmostEqual(r['price_risk'],59.94)
        public.return_value.pop()
        self.assertEqual(audit.audit(trade)['state'],'missing')
        self.assertEqual(audit.audit(dict(trade,closed=60000))['state'],'no_complete_minutes')

    def test_no_script_injection(self):
        payload='</script><script>alert(1)</script>'
        self.assertNotIn(payload,panel20.render(dict(label=payload)))

    def test_purge(self):
        item={name:dict(budget_r=1,ambiguous=False) for name,*_ in racer20.EXITS}
        group=racer20.compare([(76,item),(77,item),(100,item)],100)
        self.assertEqual(group['base']['train']['n'],1)
        self.assertEqual(group['base']['test']['n'],1)

    def test_aligned(self):
        rows=bars(1900)
        self.assertEqual(racer20.run(rows,rows,{})['bars'],1900)
        with self.assertRaises(ValueError):
            racer20.run(rows,rows[1:],{})
        with self.assertRaises(ValueError):
            racer20.run(rows[:1800]+rows[1801:],rows,{})

    def test_future_independence(self):
        rows=bars(2304)
        def states(data):
            frame=racer20.frame(data)
            return [(s.setup.valid,s.setup.born_bar,s.setup.dir,s.is_htf_bullish)
                    for s in racer20.analyze_racer(frame,racer20.higher(frame),{})]
        self.assertEqual(states(rows)[1760:2000],states(rows[:2000])[1760:])

    def test_shadow(self):
        rows=[[i,100,101,99,100] for i in range(50)]
        rows[-1]=[49,100,105,99,104]
        self.assertEqual(fx_signals.research_patterns(rows)['FX20_TREND'],1)
        self.assertNotIn('FX20_TREND',fx_signals.patterns(rows))

    def test_fx_never_submits(self):
        rows,quote=fixture()
        submit=Mock()
        db=sqlite3.connect(':memory:')
        db.executescript('CREATE TABLE scans(a,b,c); CREATE TABLE details191(symbol,bucket,data); CREATE TABLE samples(symbol,birth,side,gate,start,stop,context);')
        with patch.object(forex_lab,'public',return_value=[quote]),patch.object(forex_lab.time,'time',return_value=NOW/1000),patch.object(forex_lab,'patterns',return_value={}),patch.object(forex_lab,'research_patterns',return_value={'FX20_TREND':1}),patch.object(forex_lab,'calendar_gate',return_value='CLEAR'),patch.object(forex_lab.market_sources,'reference',return_value={}),patch.object(forex_lab,'session',return_value=True),patch.object(forex_lab,'plan',side_effect=[('NO_SWEEP',None),('PAPER',dict(side='LONG',stop=1,pattern='FX20_TREND'))]):
            forex_lab.scan(db,'EURUSDUSDT',NOW,instrument(),rows,{},submit,None)
        self.assertEqual(db.execute('select gate from samples').fetchone()[0],'FX20_TREND')
        submit.assert_not_called()
        db.close()

    def test_ledger(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=sqlite3.connect(root/'strategy_lab_v1.db')
            db.executescript("""CREATE TABLE demo_paths(symbol,opened,closed);
                CREATE TABLE trades(symbol,opened_ms,direction,entry_price,stop_loss,initial_qty,
                 initial_risk,pnl,confirmed,status,order_id,id);
                INSERT INTO trades VALUES('BTC/USDT:USDT',1,'LONG',20,19,1,1,-1,1,'LOSS','d',1);
                INSERT INTO trades VALUES('BTC/USDT:USDT',2,'LONG',20,19,1,1,1,1,'WIN','VIRTUAL_2',2);
                INSERT INTO trades VALUES('BTC/USDT:USDT',3,'LONG',20,19,1,1,1,0,'WIN','e',3);""")
            db.close()
            result=audit.report(root,root/'strategy_lab_v1.db',{})
            self.assertEqual(len(result['trades']),1)
            self.assertNotIn('order_id',json.dumps(result))

    def test_execution_boundary(self):
        import fx_demo
        ex=Mock()
        for signal in [dict(pattern='FX20_TREND'),dict(shadow=True)]:
            self.assertEqual(fx_demo.enter(ex,{},None,None,signal,10,3000),'RESEARCH_ONLY')
        self.assertFalse(ex.mock_calls)

    def test_paired(self):
        with TemporaryDirectory() as tmp:
            file=Path(tmp)/'lab.db'
            db=sqlite3.connect(file)
            db.executescript("""CREATE TABLE samples(symbol,birth,side,gate,start);
                CREATE TABLE trials19(symbol,birth,side,result);
                INSERT INTO samples VALUES('ABC','x','LONG','RANGE',1);""")
            pair={k:dict(budget_r=v,ambiguous=False) for k,v in [('1.65',-.5),('1.25',.1)]}
            db.execute("INSERT INTO trials19 VALUES('ABC','x','LONG',?)",(json.dumps(dict(trials=dict(market=pair))),))
            db.commit()
            db.close()
            self.assertEqual(audit.forward(file)['all_candidates/LONG']['early'],.1)
