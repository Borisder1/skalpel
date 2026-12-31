"""Public scanner tests. No network, private clients or account state."""
from unittest import TestCase
from unittest.mock import patch, Mock
import json

import market_transport
import public31 as p
from market_transport import boundary_delay, Pacer
from view31 import show

BTC = 'BTC/USDT:USDT'


class Timing(TestCase):
    def wait(self, ms, seconds=.2):
        return p.scan_wait(ms, boundary_delay(ms, 52, seconds))

    def test_shared_close(self):
        for t in (0, 2500, 29999, 30000, 94999, -11000, -1):
            self.assertEqual(self.wait(p.H4+t), (95000-t)/1000)
        self.assertEqual(self.wait(p.H4+95000), 0)
        self.assertEqual(self.wait(p.H4-40000), 0)
        self.assertEqual(self.wait(p.H4-40000, .5), 135)

    def test_other_m15_unmodified(self):
        for i in range(1, 16):
            if i%4 == 0:
                continue
            for delta in (-11000, 0, 5000, 30000):
                ms = i*p.M15+delta
                self.assertEqual(self.wait(ms), boundary_delay(ms, 52, .2))

    def test_no_wait_loop(self):
        for gap in (.20, .5):
            for ms in range(p.H4-65000, p.H4+65001, 131):
                wait = self.wait(ms, gap)
                self.assertLessEqual(wait, 160)
                self.assertEqual(self.wait(ms + round(1000*wait), gap), 0)

    def test_background_defer_edges(self):
        for delta, delay in [(-5001,0), (-5000,185), (0,180), (35000,145),
                             (179999,.001), (180000,0), (300000,20)]:
            self.assertAlmostEqual(p.defer(p.H4+delta), delay)

    def test_cold_budget(self):
        for ms in [30000, 35000, 95000, 179999]:
            self.assertEqual(p.floor(ms), .5)
            self.assertEqual(p.dispatch_budget(ms, 28.8), 60)
        self.assertEqual(p.floor(180000), .2)
        self.assertEqual(p.dispatch_budget(180000, 28.8), 40)
        self.assertEqual(p.dispatch_budget(35000, 120), 65)
        self.assertEqual(p.dispatch_budget(p.M15+34999, 28.8), 60)
        self.assertEqual(p.dispatch_budget(p.M15+35000, 28.8), 40)

    def test_paced_cold_batch(self):
        # Virtual clock, 104 dispatches under no server limits.
        now = [30.]
        def advance(duration):
            now[0] += duration
        with patch('market_transport.time.monotonic', side_effect=lambda: now[0]), \
             patch('market_transport.time.time', side_effect=lambda: now[0]), \
             patch('market_transport.time.sleep', side_effect=advance):
            pacer = Pacer()
            deadline = now[0] + p.dispatch_budget(30000, 28.8)
            for i in range(104):
                self.assertTrue(pacer.acquire(deadline, scanner=True))
                self.assertEqual(now[0], 30+i/2)
            pacer.backoff(Mock(status_code=429, headers={'Retry-After':'25'}), 0)
            self.assertFalse(pacer.acquire(deadline, scanner=True))
            self.assertEqual(now[0], 81.5)

    @patch('public31._RECENT', p.deque(maxlen=100))
    @patch('builtins.print')
    def test_observed_dispatch_offsets(self, printer):
        # Timestamps of rate limits in the three consecutive V31 batches,
        # relative to the shared close. This checks classification only.
        offsets = [5409, 7200, 9744, 14286, 27866, 36530, 53922, 94381,
                   103054, 111718, 122383, 130547, 138710, 149375, 183202]
        p.record([(p.H4+x, '15', 0, 165, 10006) for x in offsets], {}, 0)
        s = p.snapshot()
        self.assertEqual((s['h4_window'], s['h4_limited']), (14,14))
        self.assertEqual((s['M15_limited'],s['other_limited']), (5,10))
        self.assertEqual(sum(s.get(k,0) for k in ('M15','M5','other')), 15)
        self.assertIn('14/14', show('api31', {'PACE31':{'data':s}}, {}))
        self.assertEqual(len(json.loads(printer.call_args.args[1])['attempts']), 15)

    def test_private_and_non_scanner_pacing(self):
        with patch('market_transport.time.monotonic', return_value=80), \
             patch('market_transport.time.time', return_value=80):
            pacer = Pacer()
            self.assertTrue(pacer.acquire(90))
            self.assertEqual(pacer.next, 80.2)
            pacer.backoff(Mock(status_code=403, headers={}), 0)
            self.assertFalse(pacer.acquire(679, scanner=True))


class Recovery(TestCase):
    def setUp(self):
        self.r = p.Recovery()
        self.selected = [BTC, 'A', 'B', 'C', 'D']
        self.r.order(self.selected, 30000)
        self.r.observe(40000, {BTC:'STRUCTURE', 'A':'ZONE', 'B':'15m_MISSING',
                               'C':'4h_MISSING', 'D':'TRIGGER'}, {BTC,'A','D'})

    def test_only_selected_and_original_unchanged(self):
        radar = [BTC,'D','A','C','F']
        self.assertEqual(self.r.order(radar, 90000), [BTC,'C','D','A','F'])
        self.assertEqual(radar, [BTC,'D','A','C','F'])
        self.assertEqual(self.r.order(['D','A','C'], 95000), ['C','D','A'])

    def test_recovery_requires_two_valid_frames(self):
        self.assertEqual(self.r.order(self.selected, 90000), [BTC,'B','C','A','D'])
        metrics = self.r.observe(120000, {'B':'4h_STALE','C':'ZONE'}, {'C'})
        self.assertEqual(metrics, dict(recheck=2, recovered=1, pending_data=1))
        self.assertEqual(self.r.order(self.selected, 135000), [BTC,'B','A','C','D'])
        self.assertEqual(self.r.observe(140000, {'B':'ZONE'}, {'B'})['pending_data'], 0)

    def test_expiry_and_crossed_boundary(self):
        self.assertEqual(self.r.order(self.selected, p.M15), self.selected)
        self.r.observe(2*p.M15, {'D':'15m_MISSING'}, set())
        self.assertEqual(self.r.order(self.selected, 2*p.M15+5000), self.selected)
        self.assertFalse(self.r.pending)

    def test_bounded_and_stable(self):
        self.r.observe(70000, {str(k):'15m_MISSING' for k in range(1000)}, set())
        self.assertEqual(len(self.r.pending), 320)
        self.assertEqual(self.r.order([BTC,'1','900','800'], 80000), [BTC,'900','800','1'])
        self.assertEqual(self.r.order([], 85000), [])

    def test_partial_scans_progress_without_extra_requests(self):
        # With a synthetic 13-pair budget each time, every pair can get fresh
        # data by cycle five. BTC remains first and consumes one slot per cycle.
        radar = [BTC] + list(map(str,range(51)))
        r = p.Recovery()
        seen = set()
        for i in range(5):
            t = i*90000+30000
            order = r.order(radar, t)
            self.assertEqual(order[0], BTC)
            self.assertCountEqual(order, radar)
            good = set(order[:13])
            seen.update(good)
            r.observe(t+30000, {s:'ZONE' if s in good else '15m_MISSING' for s in order}, good)
        self.assertEqual(len(seen), 52)
