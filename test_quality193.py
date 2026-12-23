from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase

from execution_quality193 import report


class Quality(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name)/'test db #.sqlite'
        with closing(sqlite3.connect(self.file)) as conn:
            conn.execute("""CREATE TABLE trades (id INTEGER PRIMARY KEY, symbol, direction,
                entry_price, initial_qty, stop_loss, take_profit_1, take_profit_2,
                factors_snapshot, confirmed,pnl,opened_ms,order_id,status)""")

    def add(self, side='LONG', price=101, qty=2, symbol='BTC/USDT:USDT',
            raw='{"_entry_quote":100,"_planned_entry":100,"_entry_fee_usdt":0.1}',
            confirmed=1, pnl=-5, oid='private', status='LOSS'):
        levels = (98,106,110) if side=='LONG' else (102,94,90)
        with closing(sqlite3.connect(self.file)) as conn, conn:
            conn.execute('INSERT INTO trades VALUES (NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                         (symbol,side,price,qty,*levels,raw,confirmed,pnl,1,oid,status))

    def test_signed_prices_and_fee(self):
        self.add()
        self.add('SHORT',99)
        before = self.file.read_bytes()
        audit = report(self.file)
        self.assertEqual(self.file.read_bytes(),before)
        self.assertNotIn('private',json.dumps(audit))
        c = audit['crypto']
        self.assertEqual(c['quote_mean_bps'],100)
        self.assertEqual(c['quote_cost_usdt'],4)
        self.assertEqual(c['quote_above_2bps'],2)
        self.assertEqual(c['entry_fee_usdt'],.2)
        self.assertEqual(c['closed_pnl_usdt'],-10)
        self.assertLess(c['tp1_delta_r'],0)

    def test_virtual_and_malformed(self):
        self.add(oid='VIRTUAL_X')
        self.add(status='CANCELLED')
        self.add(raw='bad')
        self.add(raw='{"_entry_quote":"nan"}',status='OPEN',confirmed=0)
        self.add('SHORT',101,symbol='EURUSD/USDT:USDT')
        result = report(self.file)
        self.assertEqual(result['crypto']['n'],2)
        self.assertEqual(result['crypto']['closed_n'],1)
        self.assertIsNone(result['crypto']['quote_mean_bps'])
        self.assertIsNone(result['crypto']['entry_fee_usdt'])
        self.assertEqual(result['fx']['quote_mean_bps'],-100)

    def test_missing_no_create(self):
        absent = self.file.with_name('absent')
        self.assertEqual(report(absent)['status'],'UNAVAILABLE')
        self.assertFalse(absent.exists())
