from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest import TestCase
from unittest.mock import patch, Mock
import requests
import os
import time

import calendar26 as cal
import fx_signals as fx
import telegram25 as tg


class CalendarTests(TestCase):
    def setUp(self):
        for obj,values in [(cal,dict(_next=0,_last={},_shadow='off')),
                           (fx,dict(_cache=(0,None),_ff_retry=0,_finn_retry=0,_calendar_file=None))]:
            ctx = patch.multiple(obj,**values)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.now = datetime.now(timezone.utc)
        self.row = dict(Country='Japan',Date='2026-12-26T13:00:00',Event='CPI',DateSpan='0',Importance=3)
        self.event = dict(country='USD',date=self.now.isoformat(),impact='High',title='CPI')

    def test_calendar_button(self):
        self.assertIn('calendar',tg.COMMANDS)
        self.assertIn('USD · CALENDAR_UNKNOWN',tg.report(None,'calendar'))

    def test_retry(self):
        self.assertEqual(cal.retry('600',self.now),600)
        self.assertEqual(cal.retry('bad',self.now),300)
        self.assertTrue(599<=cal.retry(format_datetime(self.now+timedelta(seconds=600)),self.now)<=601)

    def test_truncation(self):
        day = datetime(2026,12,26).date()
        for data in [[],[self.row]*1000,[dict(self.row,DateSpan=None)]]:
            with self.assertRaises(ValueError):
                cal.normalize(data,day,day)
        rows = cal.normalize([self.row]*2,day,day)
        self.assertEqual(len(rows),1)
        self.assertEqual(next(iter(rows))[0].tzinfo,timezone.utc)

    @patch.dict(os.environ,{'TRADING_ECONOMICS_API_KEY':''})
    @patch('calendar26.requests.get')
    def test_no_key(self,get):
        cal.probe(self.now)
        get.assert_not_called()

    @patch.dict(os.environ,{'TRADING_ECONOMICS_API_KEY':'fixture'})
    @patch('calendar26.requests.get')
    def test_shadow(self,get):
        get.return_value.status_code = 200
        get.return_value.json.return_value = [self.row]
        cal.probe(datetime(2026,12,26,tzinfo=timezone.utc))
        cal.probe(self.now)
        get.assert_called_once()
        self.assertNotIn('fixture',get.call_args.args[0])
        self.assertFalse(get.call_args.kwargs['allow_redirects'])
        self.assertIn('JPY',cal._shadow)
        self.assertEqual(fx._cache,(0,None))
        self.assertIn('JPY · CALENDAR_UNKNOWN',cal.report())

    @patch('fx_signals.market_sources.secondary')
    @patch('fx_signals.requests.get')
    def test_recovery(self,get,secondary):
        get.return_value.status_code = 429
        get.return_value.headers = {'Retry-After':'600'}
        secondary.side_effect = requests.HTTPError(response=Mock(status_code=403))
        self.assertFalse(fx.snapshot())
        self.assertIn('HTTP 403',cal.report())
        fx._cache = (0,None)
        self.assertFalse(fx.snapshot())
        secondary.assert_called_once()
        get.assert_called_once()
        fx._cache = (0,None)
        fx._ff_retry = 0
        get.return_value.status_code = 200
        get.return_value.json.return_value = [self.event]
        self.assertEqual(fx.snapshot(),[self.event])
        self.assertIn('USD · NEWS',cal.report())
        self.assertIn('EUR · CALENDAR_UNKNOWN',cal.report())
        self.assertEqual(fx._source,'FF')

    def test_expired(self):
        fx._cache = (time.monotonic()-1,[self.event])
        self.assertIn('USD · CALENDAR_UNKNOWN',cal.report())

    def test_malformed_after_news(self):
        self.assertEqual(fx.event_gate([self.event,dict(self.event,impact='?')],'USD',self.now),'CALENDAR_UNKNOWN')
