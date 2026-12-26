from datetime import datetime,timezone
import json
from unittest import TestCase
from unittest.mock import patch
import free26
import engine24
import telegram25


class FreeCalendar(TestCase):
    def setUp(self):
        self.now = datetime(2026,12,26,tzinfo=timezone.utc)
        self.row = dict(countryCode='US',currency='USD',importance='high',name='CPI',
                        timeMode='exact',type='indicator',time='2026-12-27T13:30:00Z',eventId='CPI')
        ctx = patch.multiple(free26,_due=0.,_state=(0.,'',()))
        ctx.start()
        self.addCleanup(ctx.stop)

    def test_invalid(self):
        for rows in [[],[self.row]*500,[dict(self.row,currency='JPY')],
                     [dict(self.row,time='2026-12-20T13:30:00Z')],
                     [dict(self.row,time='2026-12-27T13:30:00')]]:
            with self.assertRaises(ValueError):
                free26.parse(rows,self.now)

    def test_approximate(self):
        row = dict(self.row,timeMode='tentative')
        events = free26.parse([row,row],self.now)
        self.assertEqual(len(events),1)
        self.assertFalse(events[0][3])

    @patch('free26.requests.get')
    def test_shadow(self,get):
        res = get.return_value.__enter__.return_value
        res.status_code = 200
        res.iter_content.return_value = [json.dumps([self.row]).encode()]
        baseline = [{'country':'USD','impact':'High','date':self.row['time']}]
        free26.refresh(self.now,baseline)
        free26.refresh(self.now,baseline)
        get.assert_called_once()
        self.assertFalse(get.call_args.kwargs['allow_redirects'])
        self.assertIn('1/1',free26.report(self.now)[0])
        self.assertIn('CPI',free26.report(self.now)[1])
        self.assertEqual(len(baseline),1)

    @patch('free26.requests.get')
    def test_cooldown(self,get):
        res = get.return_value.__enter__.return_value
        res.status_code = 429
        res.headers = {'Retry-After':'3600'}
        free26.refresh(self.now,[])
        self.assertIn('429',free26.report(self.now)[0])
        self.assertGreater(free26._due,free26.time.monotonic()+3500)

    def test_score(self):
        x = [1.,0.,0.,0.]
        train = [(x,-1),(x,1)]*20
        self.assertIsNone(engine24.score_local(train[:10],[(x,1)],x)['gain'])
        self.assertGreater(engine24.score_local(train,[(x,1)],x)['gain'],0)
        self.assertLess(engine24.score_local(train,[(x,-1)],x)['gain'],0)
        self.assertIn('ml',telegram25.COMMANDS)

    def test_isolation(self):
        from test_v24 import bars
        rows = bars(1600)
        normal = engine24.run(rows)
        report = engine24.run(rows,diagnostics=True)
        self.assertGreater(report.pop('local_ml')['n'],0)
        self.assertEqual(normal,report)

    def test_unranked_holiday(self):
        day = dict(self.row,eventId='day',importance='none',type='holiday',timeMode='date')
        sample = free26.parse([day,self.row],self.now)
        self.assertEqual(len(sample),2)
        self.assertFalse(next(r for r in sample if r[-1]=='holiday')[3])
        with self.assertRaises(ValueError):
            free26.parse([dict(day,type='indicator')],self.now)
