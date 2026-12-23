from datetime import datetime, timezone, timedelta
from unittest import TestCase
from unittest.mock import patch, Mock

from test_v19 import fixture, instrument, NOW
import fx_demo as demo
import fx_signals as signals
import forex_lab as fx


class Pro(TestCase):
    def setUp(self):
        self.rows,self.quote=fixture()
        self.info=instrument()
        self.ex=Mock()
        self.ex.urls={"api":{"private":demo.HOST}}
        self.ex.implode_hostname.side_effect=lambda v:v
        self.ex.market.return_value=dict(info=self.info,contractSize=1,active=True,id=self.info["symbol"])
        self.ex.amount_to_precision.side_effect=lambda s,v:str(v)
        self.ex.price_to_precision.side_effect=lambda s,v:str(round(v,5))
        self.cfg=dict(use_demo=True,fx_demo=True,dry_run=False,require_confirmation=False,base_url=demo.HOST)
        self.signal=dict(news="CLEAR",side="LONG",pattern="FX_SWEEP",usd_bps=-1,correlation=.9)

    def test_calendar(self):
        now=datetime.fromtimestamp(NOW/1000,timezone.utc)
        event=dict(country="USD",title="CPI",impact="Medium",date=now.isoformat())
        gate=lambda t:signals.event_gate([event],"EURUSDUSDT",t)
        self.assertEqual(gate(now+timedelta(minutes=30)),"NEWS")
        self.assertEqual(gate(now+timedelta(minutes=31)),"CLEAR")
        self.assertEqual(gate(now+timedelta(days=7)),"CALENDAR_UNKNOWN")
        event["date"]="2026-12-22"
        self.assertEqual(gate(now),"CALENDAR_UNKNOWN")

    def test_closed(self):
        bars=self.rows[:-1]
        self.assertEqual(signals.patterns(bars)["ASIA_SWEEP"],1)
        for b in bars:
            b[0]-=2*3600000
        bars[-1][1:5]=[1.1,1.101,1.0998,1.1007]
        self.assertEqual(signals.patterns(bars)["LONDON_BREAK"],1)
        bars[-1][1:5]=[1.1,1.1001,1.099,1.0992]
        self.assertEqual(signals.patterns(bars)["LONDON_BREAK"],-1)
        for b in bars:
            b[0]+=5*3600000
        bars[-1][1:5]=[1.1004,1.1008,1.0995,1.0999]
        self.assertEqual(signals.patterns(bars)["NY_REVERSAL"],-1)

    def test_basket(self):
        for i,b in enumerate(self.rows):
            b[4]+=i*i*.000001
        self.rows[-1][4]=0
        result=signals.basket(dict.fromkeys(fx.FX,self.rows),fx.FX)
        self.assertLess(result[fx.FX[-1]]["usd_bps"],0)
        self.assertEqual(result[fx.FX[0]]["correlation"],1.)
        self.assertFalse(signals.basket({},fx.FX))

    def test_fail_closed(self):
        for key,val in (("fx_demo",False),("dry_run",True),("require_confirmation",True),("use_demo",False)):
            self.assertFalse(demo.enabled(self.ex,{**self.cfg,key:val}))
        self.ex.urls["api"]["private"]="https://api.bybit.com"
        self.assertFalse(demo.enabled(self.ex,self.cfg))

    def test_account(self):
        check=lambda *a:demo.check_account(self.ex,self.cfg,*a)
        for i in range(3):
            args=[[],[],[]]
            args[i]=[dict(symbol="EURUSD/USDT:USDT")]
            self.assertEqual(check(*args),"FX_BUSY")
        result={"retCode":0,"result":{"list":[]}}
        self.ex.private_get_v5_position_list.return_value=result
        self.ex.private_get_v5_order_realtime.return_value=result
        self.assertEqual(check([],[],[]),"CLEAR")
        result["retCode"]="0"
        self.assertEqual(check([],[],[]),"CLEAR")
        result["retCode"]="10006"
        self.assertEqual(check([],[],[]),"INCOMPLETE")
        result["retCode"]=0
        result["result"]["nextPageCursor"]="more"
        self.assertEqual(check([],[],[]),"INCOMPLETE")

    @patch("execution.submit")
    def test_demo(self,submit):
        call=lambda risk:demo.enter(self.ex,self.cfg,self.info,self.rows,self.signal,risk,3000)
        with patch("forex_lab.public",return_value=[self.quote]),patch("time.time",return_value=NOW/1000):
            self.assertEqual(call(11),"BUDGET")
            self.signal["usd_bps"]=1
            self.assertEqual(call(10),"USD_CONFLICT")
            self.signal["usd_bps"]=-1
            self.signal["news"]="CALENDAR_UNKNOWN"
            self.assertEqual(call(10),"DISABLED")
            submit.assert_not_called()
            self.signal["news"]="CLEAR"
            self.assertEqual(call(10),"FILLED")
            _,_,side,qty,data,params=submit.call_args.args
            price=submit.call_args.kwargs["limit_price"]
            self.assertEqual((side,params["timeInForce"]),("buy","IOC"))
            self.assertLessEqual(qty*(price-data["sl"]+.0015*price),10)
            self.assertTrue(data["sl"]<price<data["tp1"]<data["tp2"])
            self.rows[-2][1:5]=[1.1004,1.1008,1.0995,1.1]
            self.signal.update(side="SHORT",usd_bps=1)
            self.assertEqual(call(10),"FILLED")
            self.assertEqual(submit.call_args.args[2],"sell")
            self.quote["ask1Price"]="1.101"
            self.assertEqual(call(10),"SPREAD")
            self.assertEqual(submit.call_count,2)

    def test_ioc_durable(self):
        import db_logger as db
        import execution
        import tempfile
        with tempfile.TemporaryDirectory() as tmp, patch.object(db,"DB_PATH",tmp+"/orders.db"):
            db.init_db()
            self.ex.create_order.return_value={"id":"ioc1"}
            self.ex.fetch_order.return_value={"id":"ioc1","filled":0,"status":"canceled"}
            def attempt():
                return execution.submit(self.ex,"EURUSD/USDT:USDT","buy",1,dict(kind="entry"),
                                        dict(timeInForce="IOC"),limit_price=1.1)
            self.assertIsNone(attempt())
            self.assertEqual(self.ex.create_order.call_args.kwargs["type"],"limit")
            self.assertIsNone(execution.pending("EURUSD/USDT:USDT"))
            self.ex.create_order.side_effect=Exception('bybit {"retCode":110126,"retMsg":"agreement"}')
            with self.assertRaises(PermissionError):
                attempt()
            self.assertIsNone(execution.pending("EURUSD/USDT:USDT"))
            self.ex.create_order.side_effect=TimeoutError()
            with self.assertRaises(TimeoutError):
                attempt()
            self.assertIsNotNone(execution.pending("EURUSD/USDT:USDT"))

    @patch("market_sources.labor_events",lambda:[])
    @patch("market_sources.secondary",lambda now:[])
    @patch("fx_signals._calendar_file",None)
    @patch("fx_signals._ff_retry",0)
    @patch("fx_signals._cache",(0,None))
    @patch("fx_signals.requests.get")
    def test_calendar_restart(self,get):
        import tempfile
        import os
        import time
        with tempfile.TemporaryDirectory() as directory:
            file=signals.restore_calendar(directory)
            get.return_value.status_code=200
            get.return_value.json.return_value=[dict(country="USD",impact="High",title="CPI",
                date=datetime.now(timezone.utc).isoformat())]
            self.assertEqual(signals.calendar_gate("EURUSDUSDT",file),"NEWS")
            signals._cache=(0,None)
            signals.restore_calendar(directory)
            self.assertEqual(signals.calendar_gate("USDJPYUSDT",file),"NEWS")
            get.assert_called_once()
            signals._cache=(0,None)
            old=time.time()-901
            os.utime(file,(old,old))
            signals.restore_calendar(directory)
            get.return_value.status_code=429
            get.return_value.headers={"Retry-After":"600"}
            self.assertEqual(signals.calendar_gate("GBPUSDUSDT",file),"CALENDAR_UNKNOWN")
            self.assertEqual(signals.calendar_gate("GBPUSDUSDT",file),"CALENDAR_UNKNOWN")
            self.assertEqual(get.call_count,2)
