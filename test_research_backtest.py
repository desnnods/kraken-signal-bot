import unittest

from research_backtest import (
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


    def test_daily_rs_features_require_history_and_score_uptrend(self):
        from research_backtest import daily_rs_features, daily_rs_donchian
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

    def test_btc_regime_variants_keep_baseline_ranking_separate(self):
        from research_backtest import rank_daily_rs_candidates

        candidates = [
            ("A", {"momentum": 0.30, "median_volume": 1_000_000,
                   "relative_strength": 0.05}, None),
            ("B", {"momentum": 0.20, "median_volume": 2_000_000,
                   "relative_strength": 0.25}, None),
            ("C", {"momentum": 0.10, "median_volume": 3_000_000,
                   "relative_strength": -0.10}, None),
        ]
        strict = rank_daily_rs_candidates(candidates, "strict_btc")
        risk_scaled = rank_daily_rs_candidates(candidates, "btc_risk_scaled")
        independent = rank_daily_rs_candidates(candidates, "independent_strength")

        self.assertEqual([x[0] for x in strict], ["A", "B", "C"])
        self.assertEqual([x[0] for x in risk_scaled], ["A", "B", "C"])
        self.assertEqual([x[0] for x in independent], ["B", "A", "C"])

    def test_daily_rs_feature_series_matches_scalar_reference_for_every_prefix(self):
        from research_backtest import daily_rs_feature_series, daily_rs_features

        bars = []
        for i in range(180):
            close = 100.0 + i * 0.08 + ((i * 17) % 19) * 0.2
            volume = 10000.0 + (i % 7) * 250.0
            bars.append(Candle(i * 86400, close, close * 1.01,
                               close * 0.99, close, volume, 5.0))

        series = daily_rs_feature_series(bars)
        self.assertEqual(len(series), len(bars))
        self.assertTrue(all(x is None for x in series[:90]))
        for end in range(90, len(bars)):
            expected = daily_rs_features(bars[:end+1])
            actual = series[end]
            self.assertIsNotNone(actual)
            for key in ("signal", "sigma", "median_volume", "momentum"):
                self.assertAlmostEqual(actual[key], expected[key], places=12)

    def test_altcoin_strength_can_trade_while_bitcoin_regime_is_bearish(self):
        from research_backtest import run_daily_rs_research
        start = 1609459200
        loaded = []
        # Bitcoin trends down while an independently strong altcoin trends up.
        for pair, price_fn in (
            ("XBTUSD", lambda day: 500.0 - day * 0.5),
            ("ALTUSD", lambda day: 50.0 + day * 0.2),
        ):
            candles = []
            for day in range(230):
                price = price_fn(day)
                for quarter in range(96):
                    stamp = start + day*86400 + quarter*900
                    candles.append(Candle(stamp, price, price*1.002,
                                          price*0.998, price, 20000.0, 5.0))
            loaded.append((pair, candles))
        result = run_daily_rs_research(loaded, [
            (start+210*86400, start+217*86400),
            (start+217*86400, start+224*86400),
            (start+224*86400, start+227*86400),
            (start+227*86400, start+230*86400),
        ])
        variants = result["btc_regime_variants"]
        self.assertGreater(variants["strict_btc"]["execution"]["btc_bear_days"], 0)
        self.assertGreater(variants["strict_btc"]["execution"]["blocked_candidate_days"], 0)
        self.assertGreater(variants["btc_risk_scaled"]["portfolio_all"]["avg_positions"], 0)
        self.assertGreater(variants["independent_strength"]["portfolio_all"]["avg_positions"], 0)
        self.assertGreater(
            variants["independent_strength"]["execution"]["average_market_breadth_pct"],
            0,
        )

    def test_daily_rs_performance_reports_equity_and_drawdown(self):
        from research_backtest import daily_rs_performance
        history = [
            {"time": 1, "equity": 10000, "exposure_pct": 20, "positions": 2},
            {"time": 2, "equity": 10100, "exposure_pct": 25, "positions": 3},
            {"time": 3, "equity": 10000, "exposure_pct": 10, "positions": 1},
        ]
        result = daily_rs_performance(history)
        self.assertEqual(result["net_pnl_usd"], 0)
        self.assertAlmostEqual(result["max_drawdown_pct"], 0.99, places=2)
        self.assertEqual(result["avg_positions"], 2)

    def test_daily_rs_research_runs_on_completed_bars_and_caps_exposure(self):
        from research_backtest import run_daily_rs_research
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


if __name__ == "__main__":
    unittest.main()
