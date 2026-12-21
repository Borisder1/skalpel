from unittest import TestCase
from fill_metrics import fill_metrics
from telegram_notifier import format_tabular_order_opened, format_tabular_signal


class FillMetrics(TestCase):
    def test_long(self):
        data = dict(direction="LONG", sl=.0434, tp1=.04883685816, tp2=.05128297306)
        metrics = fill_metrics(data, .04468)
        self.assertAlmostEqual(metrics["fill_tp1_r"], 3.24755, places=4)
        self.assertNotIn("adverse_bps", metrics)
        message = format_tabular_order_opened(dict(data, side="Buy", entry_price=.04468,
                                                  risk_usd=65.128252, quant_score=.9299))
        for value in ("92.99/100", "65.13 USDT", "3.25R", "1.65R", "40%", "30%"):
            self.assertIn(value, message)
        for value in ("$100", "60%", "93%", "⚠️"):
            self.assertNotIn(value, message)

    def test_short(self):
        data = dict(direction="SHORT", sl=.06524, tp1=.062014819, tp2=.06056571)
        metrics = fill_metrics(data, .06426)
        self.assertAlmostEqual(metrics["fill_tp1_r"], 2.291, places=3)
        message = format_tabular_order_opened(dict(data, side="Sell", entry_price=.06426))
        self.assertIn("2.29R", message)
        self.assertIn("⚠️", message)

    def test_adverse_both_sides(self):
        for direction, sign in (("LONG", 1), ("SHORT", -1)):
            data = dict(direction=direction, sl=100-sign, tp1=100+3*sign, tp2=100+4.8*sign,
                        factors_snapshot={"_planned_entry": 100})
            result = fill_metrics(data, 100 + .1*sign)
            self.assertEqual(result["adverse_bps"], 10)
            self.assertEqual(result["plan_tp1_r"], 3)
            self.assertLess(result["fill_tp1_r"], 3)
            message = format_tabular_signal(dict(data, entry=100, be_trigger_rr=1.5))
            self.assertIn("1.5R", message)
            self.assertNotIn("$100", message)

    def test_quote_and_rounded_stop(self):
        data = dict(direction="LONG", sl=99.01, tp1=103, tp2=104.8,
                    factors_snapshot={"_planned_entry": 100, "_planned_sl": 99, "_entry_quote": 100.1})
        result = fill_metrics(data, 100.1)
        self.assertEqual(result["quote_to_fill_bps"], 0)
        self.assertEqual(result["adverse_bps"], 10)
        self.assertEqual(result["plan_tp1_r"], 3)

    def test_missing_or_invalid(self):
        self.assertEqual(fill_metrics({}, 100), {})
        self.assertEqual(fill_metrics(dict(direction="LONG", sl=100, tp1=103, tp2=105), 100), {})
