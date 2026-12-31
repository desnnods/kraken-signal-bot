"""Prospective #33 timing repair on main; no network or order access."""
import copy
import unittest
from unittest.mock import patch
import live_research as lr


def bar(i):
    return {"time": i * 3600, "open": 100, "close": 101,
            "high": 102, "low": 99, "volume": 1}


def signal(entry=0, **kwargs):
    return {"id": "active", "pair": "PAIR", "strategy": "hourly_impulse",
            "entry_time": entry, "entry_price": 100, "direction": "LONG",
            "markouts": {}, "status": "TRACKING", **kwargs}


class MarkoutRecoveryTests(unittest.TestCase):
    def test_fetch_full_window_keeps_feature_window(self):
        with patch.object(lr.bot, "closed_ohlc", return_value=[]) as fetch:
            lr.hourly_bars("PAIR")
        fetch.assert_called_once_with("PAIR", 60, 719)
        self.assertEqual(lr.FEATURE_BARS, 220)

    def test_full_recovery_compared_to_220_on_identical_candles(self):
        bars = [bar(i) for i in range(719)]
        s, old = signal(), signal()
        report = lr.recovery_diagnostics()
        lr.update_outcome(s, bars, as_of=719*3600, recovery_counts=report,
                          legacy_closes=[b["time"]+3600 for b in bars[-220:]])
        lr.update_outcome(old, bars[-220:], as_of=719*3600)
        self.assertEqual(set(s["markouts"]), {str(h) for h in lr.HORIZONS})
        self.assertEqual(old["markouts"], {})
        for h in lr.HORIZONS:
            k = str(h)
            self.assertEqual(report["by_horizon"][k], {"full_new": 1,
                "old_220_eligible": 0, "extra_from_lookback": 1,
                "old_220_different_exit": 0})
            self.assertEqual(s["markouts"][k]["exit_time"], h*3600)
        # A second pass may not count an existing mark again or replace it.
        original = copy.deepcopy(s["markouts"])
        lr.update_outcome(s, bars, as_of=719*3600, recovery_counts=report,
                          legacy_closes=[b["time"]+3600 for b in bars[-220:]])
        self.assertEqual(s["markouts"], original)
        self.assertTrue(all(v["full_new"] == 1 for v in report["by_horizon"].values()))

    def test_recent_mark_matches_old_window(self):
        bars = [bar(i) for i in range(719)]
        s = signal(entry=718*3600)
        report = lr.recovery_diagnostics()
        lr.update_outcome(s, bars, as_of=719*3600, recovery_counts=report,
                          legacy_closes=[b["time"]+3600 for b in bars[-220:]])
        self.assertEqual(report["by_horizon"]["1"], {"full_new": 1,
            "old_220_eligible": 1, "extra_from_lookback": 0,
            "old_220_different_exit": 0})

    def test_old_window_later_but_still_eligible_is_not_extra(self):
        bars = [bar(i) for i in range(221)]
        s = signal()
        report = lr.recovery_diagnostics()
        lr.update_outcome(s, bars, as_of=221*3600, recovery_counts=report,
                          legacy_closes=[b["time"]+3600 for b in bars[-220:]])
        self.assertEqual(report["by_horizon"]["1"], {"full_new": 1,
            "old_220_eligible": 1, "extra_from_lookback": 0,
            "old_220_different_exit": 1})

    def test_future_and_out_of_window_marks_never_created(self):
        s = signal()
        lr.update_outcome(s, [bar(0)], as_of=3599)
        self.assertEqual(s["markouts"], {})
        lr.update_outcome(s, [bar(i) for i in range(800, 1519)], as_of=1519*3600)
        self.assertEqual(s["markouts"], {})
        self.assertEqual(set(s["markout_gaps"]), {str(h) for h in lr.HORIZONS})

    def test_run_preserves_completed_and_existing_marks_and_220_features(self):
        bars = [bar(i) for i in range(720)]  # final forming candle must be removed
        historical = {"exit_time": 14*3600, "net_return_pct": -3.2, "legacy": True}
        done = signal(id="done", status="COMPLETE", markouts={"1": historical})
        active = signal(markouts={"1": copy.deepcopy(historical)})
        orig = copy.deepcopy(done)
        state = lr.fresh_state(); state["signals"] = [done, active]
        universe = [{"pair": "PAIR", "altname": "PAIR", "base": "P"}]
        with patch.object(lr, "load_state", return_value=state), \
             patch.object(lr, "read_context", return_value={}), \
             patch.object(lr.bot, "get_universe", return_value=universe), \
             patch.object(lr, "hourly_bars", return_value=bars), \
             patch.object(lr.time, "time", return_value=719*3600), \
             patch.object(lr, "calc_features", return_value=None) as features, \
             patch.object(lr, "prepare_research_alerts", return_value=0), \
             patch.object(lr, "dispatch_research_alerts", return_value={}), \
             patch.object(lr, "save_state", return_value=1), \
             patch.object(lr.time, "sleep"):
            report = lr.run()
        self.assertEqual(features.call_args.args[0], bars[499:719])
        self.assertEqual(done, orig)
        self.assertEqual(active["markouts"]["1"], historical)
        self.assertEqual(report["markout_recovery"]["by_horizon"]["1"]["full_new"], 0)
        self.assertEqual(report["markout_recovery"]["by_horizon"]["168"]["extra_from_lookback"], 1)

    def test_recover_before_short_feature_history(self):
        state = lr.fresh_state(); state["signals"] = [signal()]
        with patch.object(lr, "load_state", return_value=state), \
             patch.object(lr, "read_context", return_value={}), \
             patch.object(lr.bot, "get_universe", return_value=[{"pair": "PAIR"}]), \
             patch.object(lr, "hourly_bars", return_value=[bar(0)]), \
             patch.object(lr.time, "time", return_value=3600), \
             patch.object(lr, "calc_features") as features, \
             patch.object(lr, "prepare_research_alerts", return_value=0), \
             patch.object(lr, "dispatch_research_alerts", return_value={}), \
             patch.object(lr, "save_state", return_value=1):
            report = lr.run()
        features.assert_not_called()
        self.assertIn("1", state["signals"][0]["markouts"])
        self.assertEqual(report["markout_recovery"]["by_horizon"]["1"]["full_new"], 1)


if __name__ == "__main__":
    unittest.main()
