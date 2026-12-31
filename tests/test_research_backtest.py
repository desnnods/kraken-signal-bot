import unittest

from atlas.strategies.backtest import (
    Candle, ema, metrics, resample, Trade, execution_price,
    stop_fill_price, walk_forward_windows, walk_forward_metrics,
    EXECUTION_COST_PER_SIDE, SPREAD_PER_SIDE, SLIPPAGE_PER_SIDE,
    MOMENTUM_VARIANTS, holding_window_end,
)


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

    def test_execution_prices_include_spread_and_slippage_on_both_sides(self):
        self.assertAlmostEqual(EXECUTION_COST_PER_SIDE,
                               SPREAD_PER_SIDE + SLIPPAGE_PER_SIDE)
        self.assertAlmostEqual(execution_price(100.0, "LONG", "entry"), 100.06)
        self.assertAlmostEqual(execution_price(100.0, "LONG", "exit"), 99.94)
        self.assertAlmostEqual(execution_price(100.0, "SHORT", "entry"), 99.94)
        self.assertAlmostEqual(execution_price(100.0, "SHORT", "exit"), 100.06)

    def test_stop_gap_fills_at_adverse_candle_open(self):
        self.assertEqual(stop_fill_price("LONG", 80.0, 90.0), 80.0)
        self.assertEqual(stop_fill_price("LONG", 95.0, 90.0), 90.0)
        self.assertEqual(stop_fill_price("SHORT", 110.0, 105.0), 110.0)
        self.assertEqual(stop_fill_price("SHORT", 100.0, 105.0), 105.0)

    def test_walk_forward_windows_are_chronological_and_non_overlapping(self):
        windows = walk_forward_windows(0, 100, folds=4, warmup_fraction=0.5)
        self.assertEqual(windows, [(50, 62), (62, 75), (75, 87), (87, 100)])
        for previous, current in zip(windows, windows[1:]):
            self.assertEqual(previous[1], current[0])

    def test_walk_forward_metrics_separate_forward_folds(self):
        def trade(pnl, stamp):
            return Trade("x", "PAIR", "LONG", stamp, stamp + 1,
                         100, 101, 99, 103, 1, pnl, 0, pnl, "TARGET", "OOS")
        windows = [(10, 20), (20, 30)]
        result = walk_forward_metrics(
            [trade(5, 12), trade(-2, 22), trade(9, 31)], windows
        )
        self.assertEqual(result[0]["trades"], 1)
        self.assertEqual(result[0]["net_pnl_usd"], 5)
        self.assertEqual(result[1]["trades"], 1)
        self.assertEqual(result[1]["net_pnl_usd"], -2)

    def test_momentum_variants_match_live_shadow_and_strict_benchmark(self):
        self.assertEqual(MOMENTUM_VARIANTS["momentum_volume"], {
            "breakout_lookback": 55,
            "adx_min": 25.0,
            "relative_volume_min": 1.20,
            "max_holding_bars": 96,
        })
        self.assertEqual(MOMENTUM_VARIANTS["momentum_volume_live"], {
            "breakout_lookback": 20,
            "adx_min": 18.0,
            "relative_volume_min": 1.05,
            "max_holding_bars": 96,
        })

    def test_momentum_variants_apply_96_elapsed_hour_time_stop(self):
        self.assertEqual(holding_window_end("momentum_volume_live", 100, 500), 197)
        self.assertEqual(holding_window_end("momentum_volume", 100, 500), 197)
        self.assertEqual(holding_window_end("breakout", 100, 500), 197)
        self.assertEqual(holding_window_end("momentum_volume_live", 100, 150), 150)

    def test_metrics_apply_commission_to_entry_and_exit_notional(self):
        trade = Trade("x", "PAIR", "LONG", 1, 2, 100, 110, 90, 130,
                      2, 20, 0, 20, "TARGET", "OOS")
        base = metrics([trade])
        costed = metrics([trade], commission_bps_per_side=10)
        self.assertEqual(base["net_pnl_usd"], 20.0)
        self.assertEqual(costed["net_pnl_usd"], 19.58)
        self.assertAlmostEqual(costed["expectancy_usd"], 19.58)

    def test_metrics_reject_negative_commission(self):
        trade = Trade("x", "PAIR", "LONG", 1, 2, 100, 110, 90, 130,
                      2, 20, 0, 20, "TARGET", "OOS")
        with self.assertRaises(ValueError):
            metrics([trade], commission_bps_per_side=-1)

    def test_walk_forward_metrics_include_commission_sensitivity(self):
        trade = Trade("x", "PAIR", "LONG", 12, 13, 100, 101, 90, 120,
                      1, 1, 0, 1, "TARGET", "OOS")
        result = walk_forward_metrics([trade], [(10, 20)], commission_bps_per_side=10)
        self.assertEqual(result[0]["trades"], 1)
        self.assertAlmostEqual(result[0]["net_pnl_usd"], 0.8)

    def test_metrics_calculate_net_and_profit_factor(self):
        def trade(pnl, stamp):
            return Trade("x", "PAIR", "LONG", stamp, stamp + 1,
                         100, 101, 99, 103, 1, pnl, 0, pnl, "TARGET", "IS")
        result = metrics([trade(10, 1), trade(-5, 2), trade(5, 3)])
        self.assertEqual(result["trades"], 3)
        self.assertEqual(result["wins"], 2)
        self.assertEqual(result["net_pnl_usd"], 10)
        self.assertEqual(result["profit_factor"], 3.0)


    def test_daily_rs_signal_series_matches_every_prefix_reference(self):
        from atlas.strategies.backtest import daily_rs_donchian, daily_rs_signal_series
        closes = [
            100.0 + i * 0.035 + ((i % 13) - 6) * 0.42
            + ((i % 7) - 3) * 0.19
            for i in range(260)
        ]
        actual = daily_rs_signal_series(closes)
        self.assertEqual(len(actual), len(closes))
        for end in range(len(closes)):
            self.assertAlmostEqual(
                actual[end], daily_rs_donchian(closes[:end+1]), places=12
            )

    def test_daily_rs_features_require_history_and_score_uptrend(self):
        from atlas.strategies.backtest import daily_rs_features, daily_rs_donchian
        short = [Candle(i*86400, 100+i, 101+i, 99+i, 100+i, 10000)
                 for i in range(60)]
        self.assertIsNone(daily_rs_features(short))
        long = [Candle(i*86400, 100+i, 101+i, 99+i, 100+i, 10000)
                for i in range(120)]
        features = daily_rs_features(long)
        self.assertIsNotNone(features)
        self.assertGreater(features["signal"], 0)
        self.assertGreater(features["sigma"], 0)
        self.assertGreater(features["median_volume"], 750_000)
        self.assertGreaterEqual(daily_rs_donchian([100+i for i in range(120)]), 0)

    def test_daily_rs_performance_reports_equity_and_drawdown(self):
        from atlas.strategies.backtest import daily_rs_performance
        history = [
            {"time": 1, "equity": 10000, "exposure_pct": 20, "positions": 2},
            {"time": 2, "equity": 10100, "exposure_pct": 25, "positions": 3},
            {"time": 3, "equity": 10000, "exposure_pct": 10, "positions": 1},
        ]
        result = daily_rs_performance(history)
        self.assertEqual(result["net_pnl_usd"], 0)
        self.assertAlmostEqual(result["max_drawdown_pct"], 0.99, places=2)
        self.assertEqual(result["avg_positions"], 2)

    def test_strict_btc_regime_is_research_only_and_invalid_modes_fail(self):
        from atlas.strategies.backtest import daily_btc_regime, run_daily_rs_research
        self.assertTrue(daily_btc_regime(101, 99, 100))
        self.assertFalse(daily_btc_regime(101, 99, 100, mode="AND"))
        self.assertTrue(daily_btc_regime(99, 101, 100))
        self.assertFalse(daily_btc_regime(99, 101, 100, mode="AND"))
        self.assertTrue(daily_btc_regime(101, 101, 100, mode="AND"))
        self.assertFalse(daily_btc_regime(99, 99, 100, mode="AND"))
        self.assertFalse(daily_btc_regime(101, None, 100, mode="AND"))
        with self.assertRaises(ValueError):
            run_daily_rs_research([], [], btc_regime="bad")

    def test_daily_rs_research_runs_on_completed_bars_and_caps_exposure(self):
        from atlas.strategies.backtest import run_daily_rs_research
        start = 1609459200
        loaded = []
        for pair, base in (("XBTUSD", 100.0), ("ETHUSD", 50.0)):
            candles = []
            for day in range(220):
                price = base + day*0.1
                for quarter in range(96):
                    stamp = start + day*86400 + quarter*900
                    candles.append(Candle(stamp, price, price, price, price, 1000.0, 1.0))
            loaded.append((pair, candles))
        result = run_daily_rs_research(loaded, [(start+200*86400, start+220*86400)])
        self.assertNotIn("error", result)
        self.assertGreater(result["portfolio_all"]["days"], 0)
        self.assertLessEqual(result["portfolio_all"]["avg_exposure_pct"], 30.0)
        self.assertIn("5_bps_per_side", result["commission_sensitivity"])
        self.assertEqual(result, run_daily_rs_research(loaded, [(start+200*86400, start+220*86400)], btc_regime="OR"))
        strict = run_daily_rs_research(loaded, [(start+200*86400, start+220*86400)], btc_regime="AND")
        self.assertTrue(strict["research_only"])
        self.assertEqual(strict["portfolio_all"], result["portfolio_all"])
        self.assertEqual(strict["commission_sensitivity"], result["commission_sensitivity"])


if __name__ == "__main__":
    unittest.main()
