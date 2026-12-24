from unittest import TestCase
from unittest.mock import patch
from market_transport import boundary_delay,M15
from review20 import apply_verified
from reconcile20 import match


class Alignment(TestCase):
    def test_batch(self):
        self.assertEqual(boundary_delay(M15-11000,52,.2),13.5)
        self.assertEqual(boundary_delay(M15-40000,52,.2),0)
        self.assertEqual(boundary_delay(M15-40000,52,.4),42.5)
        self.assertEqual(boundary_delay(M15,52,.2),2.5)
        self.assertEqual(boundary_delay(M15+2500,52,.2),0)

    def test_no_loop(self):
        for size in (1,52,200):
            for interval in (.2,.25,.5):
                for ms in range(0,M15,411):
                    delay=boundary_delay(ms,size,interval)
                    self.assertLessEqual(delay,67.5)
                    self.assertEqual(boundary_delay(ms+round(delay*1000),size,interval),0)


class Repair(TestCase):
    def setUp(self):
        self.t=dict(close_ids='["a","b"]',symbol='ONE/USDT:USDT',opened_ms=5,pnl=-2.)
        self.r=[dict(orderId=i,updatedTime=t,closedPnl=-1,symbol='ONEUSDT',openFee=.1,closeFee=.2)
                for i,t in [('a',8),('b',12)]]

    def test_verified(self):
        item=match([self.t],self.r[::-1])['ONE/USDT:USDT@5']
        self.assertEqual(item,dict(pnl=-2.,closed=12,fee=.6,legs=2))
        row=dict(self.t,closed=None)
        apply_verified(row,item)
        self.assertEqual(row['closed'],12)

    def test_incomplete(self):
        for rows in [self.r[:1],self.r+self.r,self.r[:1]*2]:
            self.assertFalse(match([self.t],rows))
        for change in [dict(closedPnl=9),dict(symbol='TWOUSDT'),dict(updatedTime=4)]:
            self.assertFalse(match([self.t],[self.r[0],dict(self.r[1],**change)]))
        with self.assertRaises(ValueError):
            match([self.t,self.t],self.r)

    def test_refuse_conflicts(self):
        row=dict(self.t,closed=10)
        apply_verified(row,dict(pnl=-2,closed=12,legs=2))
        self.assertEqual(row['closed'],10)
        for change in [dict(pnl=1),dict(closed=4),dict(closed=10**16)]:
            row=dict(self.t,closed=None)
            entry=dict(pnl=-2,closed=12,legs=2)
            entry.update(change)
            apply_verified(row,entry)
            self.assertIsNone(row['closed'])
