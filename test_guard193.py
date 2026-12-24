import sqlite3
from unittest import TestCase
from reflection_agent import persistent_guard


class Guard(TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE runtime(name TEXT PRIMARY KEY,value TEXT,updated REAL)')
        self.stats=dict(total_trades=300,trades=[dict(time='x',symbol='A',direction='SHORT',pnl=-1)]*300)

    def test_expiry_and_restart(self):
        first,signal=persistent_guard(self.db,self.stats,100)
        self.assertEqual(signal['block_direction'],'SHORT')
        self.assertEqual(first['until']['SHORT'],5500)
        for t in (101,5499,5501,90000):
            state,signal=persistent_guard(self.db,self.stats,t)
            self.assertIsNone(signal)
            self.assertEqual(state,first)

    def test_capped_history(self):
        persistent_guard(self.db,self.stats,100)
        self.stats['total_trades']+=1
        state,new=persistent_guard(self.db,self.stats,123)
        self.assertEqual(new['losses'],300)
        self.assertEqual(state['until']['SHORT'],5523)

    def test_win_and_flip(self):
        persistent_guard(self.db,self.stats,100)
        self.stats['trades'].append(dict(time='y',symbol='B',direction='LONG',pnl=1))
        state,new=persistent_guard(self.db,self.stats,200)
        self.assertIsNone(new)
        self.assertEqual(state['until']['SHORT'],5500)
        self.stats['trades'].extend([dict(time='z',symbol='B',direction='LONG',pnl=-1)]*3)
        state,new=persistent_guard(self.db,self.stats,300)
        self.assertEqual(state['until'],dict(SHORT=5500,LONG=5700))
        self.assertEqual(new['block_direction'],'LONG')

    def test_mixed(self):
        self.stats['trades']=self.stats['trades'][:2]+[dict(time='z',symbol='A',direction='LONG',pnl=-1)]
        state,new=persistent_guard(self.db,self.stats,100)
        self.assertEqual(state['bump'],dict(val=.05,until=2800))
        self.assertEqual(state['until'],dict(SHORT=0,LONG=0))
