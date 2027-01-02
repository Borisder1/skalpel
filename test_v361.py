from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

import guard361


class GuardDiagnostics(unittest.TestCase):
    def run_guard(self,file,permitted,synced,margin):
        with patch.object(guard361,'print',create=True) as output:
            guard361.emit(file,{'pool_reset_id':'private'},permitted,synced,margin,False,True)
        output.assert_called_once()
        tag,msg=output.call_args.args
        self.assertEqual(tag,'GUARD361')
        self.assertNotIn('private',msg)
        self.assertNotIn('secret',msg)
        return json.loads(msg)

    def test_missing_database_does_not_create(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'none.db'
            x=self.run_guard(path,True,False,False)
            self.assertFalse(path.exists())
            self.assertEqual(x['block'],['SYNC','MARGIN'])
            self.assertEqual(x['diagnostic_error'],'OperationalError')

    def test_only_aggregate_status_and_no_mutation(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'ledger.db'
            with closing(sqlite3.connect(path)) as db:
                db.executescript("""
                    CREATE TABLE risk_days(pool,day,halted);
                    INSERT INTO risk_days VALUES('private','1970-01-01',1);
                    CREATE TABLE intents(oid);
                    INSERT INTO intents VALUES(NULL),('secret');
                    CREATE TABLE trades(status);
                    INSERT INTO trades VALUES('PENDING_RECONCILIATION'),('OPEN'),('WIN');
                    CREATE TABLE runtime(name,value,updated);
                    INSERT INTO runtime VALUES('positions','{"exchange":2,"managed":1,"unmatched":["secret"]}',1);
                """)
            old=path.read_bytes()
            with patch.object(time,'time',return_value=3):
                x=self.run_guard(path,False,True,True)
            self.assertEqual(x['block'],['PERMISSION'])
            self.assertTrue(x['halted'])
            self.assertEqual((x['intents'],x['unacknowledged'],x['pending_pnl']),(2,1,1))
            self.assertEqual((x['exchange'],x['managed'],x['unmatched'],x['age_s']),(2,1,1,2))
            self.assertEqual(path.read_bytes(),old)
            self.assertIsNone(guard361.snapshot(path,{},3)['halted'])

    def test_no_sensitive_exception_and_all_causes(self):
        with patch.object(guard361,'snapshot',side_effect=ValueError('secret')):
            x=self.run_guard('none',False,False,False)
        self.assertEqual(x['block'],['PERMISSION','SYNC','MARGIN'])
        self.assertEqual(x['diagnostic_error'],'ValueError')
