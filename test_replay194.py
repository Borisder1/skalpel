import json
import random
from unittest import TestCase
from unittest.mock import patch

import replay194 as replay


def bars(n):
    rows = []
    rng = random.Random(123)
    x = 100
    for i in range(n):
        y = x + rng.uniform(-.7,.7)
        rows.append([i*replay.STEP,x,max(x,y)+.1,min(x,y)-.1,y,1])
        x = y
    return rows


class ReplayTests(TestCase):
    def test_quality(self):
        for v in (0,-1,float('nan')):
            rows = bars(30)
            rows[1][3] = v
            with self.assertRaises(ValueError):
                replay.run(rows)
        rows = bars(50)
        for sample in (rows[::-1],rows[:5]+rows[6:],rows[:5]+rows[4:]):
            with self.assertRaises(ValueError):
                replay.run(sample)
        self.assertEqual(replay.run(bars(1463))['status'],'INSUFFICIENT')
        self.assertEqual(replay.run(bars(1464))['split']['folds'],1)

    def test_next_open_and_stop_first(self):
        for side in (-1,1):
            rows = bars(40)
            rows[1]=[replay.STEP,100,103,97,100,1]
            setup = ('case',side,100-side,None,1.)
            event = replay._trade(rows,0,setup)
            self.assertTrue(event[3])
            self.assertAlmostEqual(event[2],-1)
            rows[1]=[replay.STEP,100,100,100,100,1]
            rows[2]=[2*replay.STEP,100-side*3,104,96,100,1]
            self.assertLess(replay._trade(rows,0,setup)[2],-2)

    def test_no_overlap_or_window_leak(self):
        key = replay.RULES[0]
        events = [(i,key,1,False) for i in (0,1,31,32,63,64,96)]
        self.assertEqual([x[0] for x in replay._window(events,0,128)[key]],[0,32,64])

    def test_no_test_selection(self):
        # Make the training winner lose, and the runner-up win out of sample.
        key,other = replay.RULES[:2]
        def trade(rows,i,setup):
            name = key if i%2 else other
            return i,name,1 if (i<984)==(name==key) else -1,False
        with patch.object(replay,'_setup',return_value=True),patch.object(replay,'_trade',trade):
            report = replay.run(bars(1464))
        self.assertEqual(report['selected']['picks'],{key:1})
        self.assertEqual(report['ranking'][0]['rule'],other)
        self.assertEqual(report['selected']['mean'],-1)

    def test_bootstrap(self):
        self.assertIsNone(replay._bootstrap([-1]*19)['dd95_r'])
        result = replay._bootstrap([-1]*20)
        self.assertEqual((result['dd95_r'],result['loss_pct']),(20,100))
        values = [1,-1,.4,-1]*6
        self.assertEqual(replay._bootstrap(values),replay._bootstrap(values))

    def test_roundtrip(self):
        report = replay.run(bars(5000))
        json.dumps(report,allow_nan=False)
        self.assertEqual(len(report['ranking']),4)
        self.assertEqual(report['split']['folds'],8)
        self.assertTrue(sum(x['n'] for x in report['ranking'])>0)
