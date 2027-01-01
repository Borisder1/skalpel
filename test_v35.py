import asyncio
from contextlib import closing
import csv
import gzip
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch,AsyncMock

import capture35 as c
import lab35
import pine35
import replay35 as r
import telegram25 as tg
import walk35 as w

H = r.H
T = w.YEAR+124*r.DAY


def seed(e,down=False):
    for i in reversed(range(1,9)):
        e.push(['seed',T,T-1 if i>1 else T,T-i*H,100,102,98,99 if down else 101,10])
    return e


def tick(e,x,p=103):
    e.push(['trade',T+x,T+x,p,1,1,x,str(x)])


def quote(e,x,p=103,size=5):
    e.push(['book',T+x,T+x,p,p+.1,size,size,x])


def pos(t,side=1,change=2):
    return dict(signal=t,side=side,risk=1,entry=100,exit=100+change*side,entry_ts=t+500,
                exit_ts=t+1000,fee=5.5,slip=2,due=t+2*H,state='done',fib=False,footprint=True)


def hour(t,change=2):
    return dict(t=t,market='linear',side=1,bad=False,closed=True,arms={
        'A':pos(t+H,change=change),'B':pos(t+60000,change=change),'C':pos(t+360000,change=change)})


class Stream(unittest.TestCase):
    def test_decoding_and_symbol_and_level(self):
        d = c.Decoder()
        m = dict(topic=c.TOPICS[0],ts=T,data=[dict(T=T,s='BTCUSDT',S='Sell',p='99',v='1',seq=6,i='x')])
        self.assertEqual(list(d.events(m,T)),[['trade',T,T,99.,1.,0,6,'x']])
        m['data'][0]['s']='ETHUSDT'
        with self.assertRaises(ValueError):
            list(d.events(m,T))
        m = dict(topic=c.TOPICS[1],type='snapshot',ts=T,data=dict(s='BTCUSDT',b=[['100','1']],a=[['101','2']],u=7))
        self.assertEqual(list(d.events(m,T))[0][3:],[100.,101.,1.,2.,7])
        with self.assertRaises(ValueError):
            list(d.events(dict(m,type='delta'),T))

    def test_funding_snapshot_and_close(self):
        d = c.Decoder()
        m = dict(topic=c.TOPICS[3],type='snapshot',ts=T,data=dict(symbol='BTCUSDT',nextFundingTime=T+H,
                 fundingRate='.0001',markPrice='100'))
        self.assertFalse(list(d.events(dict(m,type='delta'),T)))
        self.assertEqual(list(d.events(m,T))[0][3:],[T+H,.0001,100])
        row = dict(start=T,end=T+H-1,interval='60',open=100,high=104,low=97,close=103,volume=1,confirm=False)
        m = dict(topic=c.TOPICS[2],ts=T+H,data=[row])
        self.assertFalse(list(d.events(m,T+H)))
        row['confirm']=True
        self.assertEqual(list(d.events(m,T+H))[0][0],'close')

    def test_no_same_tick_and_sizing(self):
        e = seed(r.Engine())
        tick(e,100)
        p = e.hours[T]['arms']['B']
        for t in (100,349):
            quote(e,t)
            self.assertEqual(p['state'],'wait')
        quote(e,350)
        self.assertEqual(p['entry'],103.1)
        quote(e,351,90)
        self.assertEqual(p['state'],'exit')
        quote(e,601,89)
        self.assertEqual(p['exit'],89)
        e = seed(r.Engine())
        tick(e,100)
        quote(e,400,size=.01)
        self.assertEqual(e.hours[T]['arms']['B']['state'],'thin')

    def test_duplicate_late_trade_and_silence(self):
        e = seed(r.Engine())
        tick(e,500)
        tick(e,500)
        self.assertEqual(e.hours[T]['n'],1)
        e.push(['trade',T+300,T+600,103,1,1,8,'other'])
        self.assertTrue(e.hours[T]['bad'])
        tick(e,360000)
        self.assertGreater(e.counters['trade_silence'],0)
        self.assertTrue(e.counters['stream_silence'])

    def test_intrabar_reset_and_frozen_features(self):
        e = seed(r.Engine())
        tick(e,0)
        tick(e,1000,101)
        for t in range(2000,302000,1000):
            tick(e,t)
        h = e.hours[T]
        self.assertNotIn('C',h['arms'])
        tick(e,302000)
        self.assertEqual((h['episodes'],h['vanished']),(2,1))
        self.assertEqual(h['arms']['C']['signal'],T+302000)
        self.assertFalse(h['arms']['B']['fib'])
        self.assertTrue(h['arms']['B']['footprint'])
        tick(e,303000,100)
        self.assertNotIn('A',h['arms'])
        self.assertFalse(h['arms']['B']['fib'])

    def test_complete_replay_and_settlement_boundary(self):
        e = seed(r.Engine('spot'))
        for i in range(0,2*H,2000):
            if i==H:
                e.push(['close',T+H,T+H,T,103,103,103,103,H//2000])
            if i<H:
                tick(e,i)
            quote(e,i)
        self.assertFalse(list(e.drain(T+2*H-1)))
        h, = e.drain(T+2*H)
        self.assertFalse(h['bad'])
        self.assertEqual(set(h['arms']),set(r.ARMS))
        x = r.benchmark([h],{})['models']
        self.assertEqual([x[k]['lead_min'] for k in r.ARMS],[0,60,55])
        self.assertEqual([x[k]['n'] for k in r.ARMS],[1,1,1])

    def test_close_volume_mismatch_and_buffer(self):
        e = seed(r.Engine())
        tick(e,50)
        e.close([T,100,103,98,102,2],T+H)
        self.assertTrue(e.hours[T]['bad'])
        e = seed(r.Engine())
        e.trade(T+H,T+H,104,1,1,1,'id')
        self.assertTrue(e.buffer)
        e.close([T,100,103,98,102,2],T+H+1000)
        self.assertEqual(e.hours[T+H]['arms']['B']['seen'],T+H+1000)

    def test_no_future_bar_or_invented_context(self):
        e = r.Engine()
        tick(e,100)
        self.assertFalse(e.hours)
        with self.assertRaises(ValueError):
            e.close([T,100,101,99,100,1],T+100)
        with self.assertRaises(ValueError):
            tick(e,99)

    def test_short_and_spot_are_independent(self):
        for market in ('spot','linear'):
            e = seed(r.Engine(market),True)
            tick(e,100,97)
            self.assertEqual('B' in e.hours[T]['arms'],market=='linear')

    def test_gap_rotation_and_expiry(self):
        s = c.Scanner()
        s.observe(T,{'A':'15m_MISSING','B':'4h_STALE'},set())
        s.observe(T+500,{'C':'TRIGGER'},{'C'})
        self.assertEqual(s.report()['pending'],2)
        s.observe(T+1000,{'A':'ZONE'},{'A'})
        s.observe(T+H,{},set())
        x=s.report()
        self.assertEqual((x['gaps'],x['max_ms'],x['recovered'],x['expired'],x['missed_buckets']),(2,1000,1,1,3))


class Statistics(unittest.TestCase):
    def test_signed_carry_and_stress(self):
        for sign in (-1,1):
            p = dict(pos(T,sign),due=T+600)
            self.assertIsNone(r.costs(p,{}))
            vals = r.costs(p,{T+600:.2})
            self.assertAlmostEqual(vals[0],2-(p['entry']+p['exit'])*.00075-sign*.2)
            self.assertGreater(vals[0],vals[1])
            self.assertGreater(vals[1],vals[2])
            self.assertGreater(vals[2],vals[3])

    def test_missing_censors_all_arms_and_unconfirmed_is_lost(self):
        a,b = hour(T),hour(T+H)
        a['arms'].pop('A')
        b['arms']['C']['due']=None
        x = r.benchmark([a,b],{})
        self.assertEqual(x['hours'],1)
        self.assertEqual(x['models']['B']['lost'],1)
        self.assertEqual(x['excluded']['funding'],1)
        self.assertEqual(x['models']['A']['n'],0)

    def test_paired_ablation_split_and_bootstrap(self):
        rows = [hour(T+i*r.DAY,1 if i%2 else -1) for i in range(20)]
        a = w.score(rows,{},20)
        self.assertEqual(a['models']['C']['delta_ci95'],[0,0])
        self.assertGreater(a['models']['B']['dd'],0)
        self.assertEqual(a['sides']['SHORT']['hours'],0)
        self.assertEqual(a['ablation']['fib']['models']['B']['per'],0)
        self.assertEqual(a['ablation']['footprint']['models']['C']['delta_per'],0)

    def test_walk_forward_never_uses_final_by_default(self):
        original = [hour(T),hour(w.FINAL-2*H)]
        x = w.study(original,{})
        self.assertEqual(len(x['folds']),7)
        self.assertEqual(x,w.study(original+[hour(w.FINAL)],{}))
        self.assertEqual(x['pooled']['expected'],7*719)
        self.assertEqual(x['holdout'],'sealed')
        self.assertFalse(x['folds'][0]['choice'])
        self.assertTrue(w.study(original,{},unlock=True)['folds'][-1]['holdout'])
        self.assertEqual(w.window([hour(T-H),hour(T),hour(T+H)],T,T+2*H),[hour(T)])

    def test_mixed_markets_and_duplicate_hours_rejected(self):
        for h in [hour(T),dict(hour(T+H),market='spot')]:
            with self.assertRaises(ValueError):
                w.study([hour(T),h],{})

    def test_gate_thresholds(self):
        x = dict(n=200,pf=1.2,vanished=.1,lead_min=10,dd=11,expectancy=[.1,.1,-.2,-.4])
        control = dict(x,dd=10)
        self.assertTrue(w.eligible('B',x,control,.95))
        for key,bad in [('pf',1.19),('dd',11.1),('vanished',.11),('n',199),('lead_min',9),('expectancy',[.1,0])]:
            self.assertFalse(w.eligible('B',dict(x,**{key:bad}),control,1))


class Integration(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_ring_roundtrip_and_storage_guard(self):
        ring = c.Ring(self.root,limit=400)
        for i in range(50):
            ring.add(['trade',T+i,T+i,100,1,1,i,str(i)])
            ring.flush(T+i)
        files=list(ring.root.glob('*.jsonl.gz'))
        self.assertLessEqual(sum(f.stat().st_size for f in files),400)
        self.assertEqual(list(w.events(ring.root))[-1][-1],'49')
        with patch('capture35.shutil.disk_usage',return_value=SimpleNamespace(free=0)),self.assertRaises(OSError):
            ring.add(['gap',T+H,T+H,'restart'])

    def test_journal_config_restart_and_report(self):
        with closing(sqlite3.connect(self.root/'capture35.db')) as db:
            c.schema(db)
            cfg = c.config(self.root,db)
            self.assertEqual(cfg,c.config(self.root,db))
            with db:
                db.execute('INSERT INTO hours VALUES(?,?)',(T,c.encode(hour(T))))
                db.execute('INSERT INTO marks VALUES(?,100,NULL)',(T,))
            c.funding(db,T+H,lambda *_:[dict(fundingRateTimestamp=T,fundingRate=.001)])
            with patch('builtins.print'):
                c.publish(self.root,db,r.Engine(),c.Ring(self.root),T+3*H,cfg,0)
        rows,f = w.journal(self.root/'capture35.db',T+3*H)
        self.assertEqual((len(rows),f[T]),(1,.1))
        self.assertIn('BTCUSDT',tg.report(self.root,'v35'))
        self.assertTrue({'v35','m535','loss35'}<=tg.COMMANDS)

    def test_ledger_details(self):
        path = self.root/'trades.db'
        with closing(sqlite3.connect(path)) as db,db:
            db.execute('CREATE TABLE trades(symbol,direction,opened_ms,pnl,initial_risk,mae_r,mfe_r,observations,confirmed,status,order_id)')
            for n,mfe in [(50,1),(3,.55),(30,.1),(0,None)]:
                db.execute("INSERT INTO trades VALUES('BTC','LONG',?,-7,10,-1,?,?,1,'LOSS','order')",(T,mfe,n))
        result = lab35.losses(path)
        self.assertEqual(result['counts'],dict(one=1,half=1,small=1,unknown=1))
        (self.root/'replay28.json').write_text(json.dumps(dict(loss35=result)))
        self.assertNotIn('order',tg.report(self.root,'loss35'))
        self.assertIn('BTC',tg.report(self.root,'loss35 1'))

    def test_selection_retest_and_causal_sweep(self):
        rows = [[T+i*60000,100,100.1,99.9,100] for i in range(480)]
        rows[9][2] = rows[9][4] = 101
        rows[10][1:] = [101,110,99,100]
        ctx = dict(atr=1,entry21=dict(confirmed=True,asof=T-900000))
        a = lab35.study(rows,'LONG',99,ctx,{})
        self.assertEqual(a['select5'],a['base5'])
        self.assertEqual(a['sweep3'],a['base3'])
        self.assertLess(a['limit3']['net'],0)
        self.assertIn('m5_3',a)
        ctx['entry21']['asof']=T
        self.assertNotIn('sweep3',lab35.study(rows,'LONG',99,ctx,{}))

    def test_archive_inventory_not_promoted_to_ticks(self):
        with gzip.open(self.root/'BTCUSDT2026-01-01.csv.gz','wt') as file:
            file.write('symbol,price,size,timestamp,side,trdMatchID\nBTCUSDT,100,1,1767225600,Buy,id\n')
        check = w.inspect_trades(self.root)
        self.assertEqual((check['validated_trades'],len(check['missing']),check['executable']),(1,364,False))

    def test_mcp_never_saves_script(self):
        name='validate_pine_script'
        tool=SimpleNamespace(name=name,inputSchema={'properties':{'source':{'type':'string'}}})
        client=AsyncMock()
        client.list_tools.return_value=SimpleNamespace(tools=[tool])
        client.call_tool.return_value=SimpleNamespace(isError=False,model_dump=lambda **kw:{'test':1})
        result=asyncio.run(pine35.run(client,Path('BTC35.pine'),name,{}))
        self.assertEqual(result,{'test':1})
        client.call_tool.assert_awaited_once()
        with self.assertRaises(ValueError):
            asyncio.run(pine35.run(client,Path('BTC35.pine'),'create_pine_script',{}))


class Causality(unittest.TestCase):
    def test_receipt_latency_and_volume_ablation(self):
        e = seed(r.Engine())
        e.push(['trade',T+100,T+800,103,1,1,1,'X'])
        e.push(['book',T+450,T+1100,103,104,10,10,1])
        self.assertEqual(e.hours[T]['arms']['B']['state'],'wait')
        e.push(['book',T+1101,T+1200,103,104,10,10,5])
        self.assertEqual(e.hours[T]['arms']['B']['entry'],104)
        self.assertEqual(e.counters['update_jumps'],1)
        self.assertFalse(e.hours[T]['bad'])

    def test_forward_split_isolated(self):
        results = w.study([hour(w.YEAR+i*r.DAY+j*H) for i in range(365) for j in range(24)],{})
        self.assertEqual(results['pooled']['coverage'],1)
        self.assertEqual(len(results['folds']),7)
        self.assertEqual(results['folds'][-1]['start']+30*r.DAY,w.FINAL)
        self.assertTrue(all(x['choice']=='A' for x in results['folds']))

    def test_pine_variants_have_separate_capabilities(self):
        a,b = [Path(f).read_text() for f in ('BTC35.pine','BTC35_history.pine')]
        self.assertNotIn('calc_on_every_history_tick',a)
        self.assertIn('calc_on_every_history_tick = true',b)
        self.assertNotIn('barstate.isconfirmed',b)
        for source in (a,b):
            self.assertIn('open[1]',source)
            self.assertIn('close[1]',source)
            self.assertIn('process_orders_on_close = false',source)

    def test_owner_export_roundtrip(self):
        import view35
        with TemporaryDirectory() as temp:
            root=Path(temp)
            with closing(sqlite3.connect(root/'capture35.db')) as db,db:
                c.schema(db)
                db.execute('INSERT INTO hours VALUES(?,?)',(T,c.encode(hour(T))))
                db.execute('INSERT INTO marks VALUES(?,100,.001)',(T,))
                db.execute('CREATE TABLE private_data(secret)')
                db.execute("INSERT INTO private_data VALUES('hidden')")
            file=root/'BTC35.jsonl.gz'
            file.write_bytes(view35.export(root))
            self.assertNotIn(b'hidden',gzip.decompress(file.read_bytes()))
            self.assertEqual(w.panel(file,T+2*H),([hour(T)],{T:.1}))
            self.assertEqual(w.panel(file,T+H)[0],[])
            self.assertIn('export35',tg.COMMANDS)
