import unittest

from research_backtest import Candle, ema, metrics, resample, Trade, bar_exit_fill


class ResearchBacktestTests(unittest.TestCase):
    def make_15m(self, count=16):
        return [
            Candle(1700006400 + i * 900, 100 + i, 101 + i, 99 + i,
                   100.5 + i, 10.0, 3.0)
            for i in range(count)
        ]

    def test_resample_requires_complete_bucket(self):
        candles = self.make_15m(16)
        hourly = resample(candles, 3600)
        self.assertEqual(len(hourly), 4)
        self.assertEqual(hourly[0].open, candles[0].open)
        self.assertEqual(hourly[0].close, candles[3].close)
        self.assertEqual(hourly[0].volume, 40.0)

    def test_resample_rejects_missing_candle(self):
        candles = self.make_15m(16)
        hourly = resample(candles[:3] + candles[4:], 3600)
        self.assertEqual(len(hourly), 3)

    def test_ema_does_not_emit_before_warmup(self):
        values = ema([1, 2, 3, 4, 5], 3)
        self.assertIsNone(values[0])
        self.assertIsNone(values[1])
        self.assertAlmostEqual(values[2], 2.0)
        self.assertGreater(values[4], values[3])

    def test_long_stop_gap_fills_at_open_not_stop(self):
        bar = Candle(100, 95, 98, 94, 97, 10)
        self.assertEqual(bar_exit_fill("LONG", bar, 96, 105), (95, "STOP_GAP"))

    def test_ambiguous_long_bar_uses_stop_first(self):
        bar = Candle(100, 100, 106, 94, 101, 10)
        self.assertEqual(bar_exit_fill("LONG", bar, 96, 104), (96, "STOP"))

    def test_short_stop_gap_fills_at_open_not_stop(self):
        bar = Candle(100, 105, 107, 102, 103, 10)
        self.assertEqual(bar_exit_fill("SHORT", bar, 104, 96), (105, "STOP_GAP"))

    def test_metrics_calculate_net_and_profit_factor(self):
        def trade(pnl, stamp):
            return Trade("x", "PAIR", "LONG", stamp, stamp + 1,
                         100, 101, 99, 103, 1, pnl, 0, pnl, "TARGET", "IS")
        result = metrics([trade(10, 1), trade(-5, 2), trade(5, 3)])
        self.assertEqual(result["trades"], 3)
        self.assertEqual(result["wins"], 2)
        self.assertEqual(result["net_pnl_usd"], 10)
        self.assertEqual(result["profit_factor"], 3.0)


if __name__ == "__main__":
    unittest.main()
