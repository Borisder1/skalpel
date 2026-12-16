import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing

from trade_report import load


class Analytics(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"test.db"
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TABLE trades(id INTEGER PRIMARY KEY,symbol,direction,status,
                pnl,initial_risk,mae_r,mfe_r,observations,opened_ms,factors_snapshot,confirmed)""")
            db.executemany("INSERT INTO trades VALUES(NULL,'BTC','LONG',?,?,?,?,?,?,?,?,?)",[
                ("WIN",90,90,-.5,3,10,36000000,'{"_setup_type":"PIN"}',1),
                ("LOSS",-45,90,-1,1.65,7,36000010,'invalid',1),
                ("FLAT",0,None,None,None,0,36000020,None,1),
                ("WIN",2000,90,-1,5,8,36000030,None,0),
                ("PENDING_RECONCILIATION",80,90,None,None,0,36000040,None,1),
                ("VIRTUAL_WIN",100,50,None,None,0,1000,None,0),
                ("VIRTUAL_LOSS",-400,None,None,None,0,1000,None,0)])
            db.commit()
        self.report=load(self.path)

    def test_isolation(self):
        self.assertEqual(self.report["demo"]["total"]["net"],45)
        self.assertEqual(self.report["virtual"]["total"]["net"],100)
        self.assertEqual(self.report["demo"]["groups"]["pattern"]["unknown"]["n"],2)

    def test_expectancy(self):
        total=self.report["demo"]["total"]
        self.assertEqual((total["n"],total["r_count"],total["expectancy_r"],total["profit_factor"]),(3,2,.25,2))
        self.assertIsNone(self.report["virtual"]["total"]["profit_factor"])

    def test_no_missing_as_zero(self):
        total=self.report["demo"]["total"]
        self.assertEqual(total["observed"],2)
        self.assertEqual(total["reached"],{"1.65":2,"2.3":1,"3.0":1,"4.8":0})
        self.assertEqual(total["positive_move_nonprofit"],1)
        self.assertIsNone(self.report["virtual"]["total"]["avg_mfe"])

    def test_date(self):
        result=load(self.path,36000000)
        self.assertEqual(result["virtual"]["total"]["n"],0)
        self.assertEqual(result["demo"]["groups"]["session_utc"]["03-18"]["n"],3)
        json.dumps(result,allow_nan=False)

    def test_read_only(self):
        missing=self.path.with_name("missing.db")
        with self.assertRaises(sqlite3.OperationalError):
            load(missing)
        self.assertFalse(missing.exists())
