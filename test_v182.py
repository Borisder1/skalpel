import json
from unittest import TestCase
from unittest.mock import Mock, patch

import execution
from market_transport import Pacer, M15, next_scan_delay


class Diagnostics(TestCase):
    def test_rollover(self):
        for errors in ({}, {1: "STALE"}):
            self.assertEqual(next_scan_delay(25, M15-1, M15, errors), 3)
        self.assertEqual(next_scan_delay(25, M15, M15+1, {}), 25)

    def test_no_acceleration_on_errors(self):
        for error in ("BYBIT_10006_EMPTY", "HTTP_429", "DEFERRED", "HTTP_403", "Timeout"):
            self.assertEqual(next_scan_delay(25, 1, M15, {1: "STALE", 2: error}), 25)

    @patch("market_transport.time.monotonic")
    def test_recovery(self, clock):
        pacer = Pacer()
        clock.return_value = 10
        pacer.backoff(Mock(status_code=429, headers={}), 0)
        clock.return_value = 309
        pacer.recover()
        self.assertAlmostEqual(pacer.interval, .225)
        clock.return_value = 310
        pacer.recover()
        self.assertAlmostEqual(pacer.interval, .2)

    @patch("builtins.print")
    def test_telemetry(self, output):
        execution.log_event("closed", "BTC", "SHORT", 100, pnl_usdt=-12, secret="ignored")
        self.assertEqual(json.loads(output.call_args.args[1]), dict(
            event="closed", symbol="BTC", direction="SHORT", opened_ms=100, pnl_usdt=-12))
        output.side_effect = OSError()
        execution.log_event("entry", "BTC", "LONG", 100, filled=1, average=12)
