import unittest
from unittest.mock import patch
import live_research as lr

class LiveResearchTests(unittest.TestCase):
    def test_discovery_records_both_directions_without_strength_filter(self):
        bars = []
        for i in range(60):
            c = 100 + i
            bars.append({"time": i*3600, "open": c-0.2, "high": c+0.5,
                         "low": c-0.5, "close": c, "volume": 1000})
        f = {"close": 200, "ema20": 190, "ema20_3bars_ago": 180,
             "ema50": 170, "rsi14": 75, "prior20_high": 199,
             "prior20_low": 150}
        hits = lr.discover(bars, f)
        self.assertIn(("trend_continuation", "LONG", "close above rising EMA20"), hits)
        self.assertIn(("donchian20_breakout", "LONG", "close above prior 20-bar high"), hits)
        self.assertIn(("rsi_mean_reversion", "SHORT", "RSI14 >= 70"), hits)

    def test_short_entry_and_exit_costs_are_adverse(self):
        self.assertLess(lr.fill_price(100, "SHORT", "entry"), 100)
        self.assertGreater(lr.fill_price(100, "SHORT", "exit"), 100)

    def test_markout_is_direction_adjusted_and_net_of_costs(self):
        signal = {"signal_time": 0, "direction": "LONG", "entry_price": 100,
                  "markouts": {}, "status": "TRACKING"}
        bars = [{"time": i*3600, "open": 100, "high": 102, "low": 99,
                 "close": 101} for i in range(1, 170)]
        lr.update_outcome(signal, bars)
        self.assertLess(signal["markouts"]["1"]["net_return_pct"],
                        signal["markouts"]["1"]["gross_return_pct"])
        self.assertEqual(signal["status"], "COMPLETE")
        self.assertGreater(signal["mfe_pct"], 0)
        self.assertLess(signal["mae_pct"], 0)

if __name__ == "__main__":
    unittest.main()
