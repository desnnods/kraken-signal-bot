"""Prospective recovery: no historical markout replacement."""
import copy
import unittest
from unittest.mock import patch
from atlas.strategies import discovery as scanner
from atlas.learning.adapters import markout_rejection

def bar(i):
    return {"time": i * 3600, "open": 100, "close": 101, "high": 102, "low": 99, "volume": 1}

class MarkoutRecoveryTests(unittest.TestCase):
    def signal(self):
        return {"entry_time": 0, "entry_price": 100, "direction": "LONG", "markouts": {}}

    def test_long_recovery_fetch_does_not_change_feature_window(self):
        with patch.object(scanner.bot, "closed_ohlc", return_value=[]) as fetch:
            scanner.hourly_bars("P")
            fetch.assert_called_once_with("P", 60, 719)
        self.assertEqual(scanner.FEATURE_BARS, 220)

    def test_after_outage_recover_exact_horizons_if_in_history(self):
        s = self.signal()
        scanner.update_outcome(s, [bar(i) for i in range(400)], as_of=400*3600)
        for h in scanner.HORIZONS:
            mark = s["markouts"][str(h)]
            self.assertEqual(mark["exit_time"], h*3600)
            self.assertIsNone(markout_rejection(mark, 0, h, 400*3600))

    def test_outage_without_target_history_never_rewrites_late_record(self):
        s = self.signal()
        s["markouts"]["1"] = {"exit_time": 180*3600, "net_return_pct": 5}
        previous = copy.deepcopy(s["markouts"]["1"])
        scanner.update_outcome(s, [bar(i) for i in range(180,400)], as_of=400*3600)
        self.assertEqual(s["markouts"]["1"], previous)
        self.assertEqual(set(s["markouts"]), {"1"})
        self.assertEqual(set(s["markout_gaps"]), {"4","24","72","168"})

    def test_future_candle_cannot_be_used(self):
        s = self.signal()
        scanner.update_outcome(s, [bar(0),bar(1)], as_of=3599)
        self.assertEqual(s["markouts"], {})

    def test_recovery_precedes_indicator_gate(self):
        state=scanner.fresh_state()
        state["signals"]=[dict(self.signal(),id="old",pair="P",strategy="hourly_impulse",status="TRACKING")]
        universe=[{"pair":"P"}]
        with patch.object(scanner,"load_state",return_value=state), patch.object(scanner.bot,"get_universe",return_value=universe), patch.object(scanner,"hourly_bars",return_value=[bar(0)]), patch.object(scanner,"save_state",return_value=0), patch.object(scanner,"dispatch_research_alerts",return_value={}), patch.object(scanner.time,"sleep"):
            scanner.run()
        self.assertIn("1",state["signals"][0]["markouts"])
