import unittest
from types import SimpleNamespace
import daily_donchian_research as dr


class DailyDonchianTests(unittest.TestCase):
    def test_nine_model_ensemble_enters_after_prior_channel_breakouts(self):
        closes = [100.0 + i for i in range(500)]
        signal = dr.donchian_ensemble_positions(closes)
        self.assertEqual(signal[4], 0.0)
        self.assertGreater(signal[5], 0.0)
        self.assertEqual(signal[360], 1.0)
        self.assertEqual(signal[-1], 1.0)

    def test_ensemble_exits_after_close_below_ratchet_stops(self):
        closes = [100.0 + i for i in range(500)]
        closes.extend([50.0, 49.0, 48.0])
        signal = dr.donchian_ensemble_positions(closes)
        self.assertEqual(signal[-1], 0.0)

    def test_volatility_uses_ninety_completed_returns(self):
        closes = [100.0 * (1.001 ** i) for i in range(100)]
        sigma = dr.rolling_sigma90(closes)
        self.assertIsNone(sigma[89])
        self.assertIsNotNone(sigma[90])
        self.assertGreaterEqual(sigma[90], 0.0)

    def test_quote_volume_is_median_of_prior_thirty_days(self):
        bars = [SimpleNamespace(volume=100.0, close=10.0) for _ in range(31)]
        out = dr.rolling_median_quote_volume(bars)
        self.assertIsNone(out[29])
        self.assertEqual(out[30], 1000.0)

    def test_simulation_respects_exposure_cap_and_stops_at_target(self):
        n = 500
        features = {}
        for pair in ("BTC", "ETH", "SOL", "ADA"):
            bars = [SimpleNamespace(time=i * 86400, close=100.0 * (1.01 ** i), volume=50000.0)
                    for i in range(n)]
            signal = [0.0] * n
            for i in range(360, n):
                signal[i] = 1.0
            sigma = [None if i < 90 else 0.5 for i in range(n)]
            quote_vol = [None if i < 30 else 5_000_000.0 for i in range(n)]
            momentum = [None if i < 30 else 0.2 for i in range(n)]
            features[pair] = dr.AssetFeatures(pair, bars, signal, sigma, quote_vol, momentum, [True] * n)
        timeline = [i * 86400 for i in range(n)]
        metrics, daily_returns = dr.simulate(
            features, timeline, spread=0.0004, target_vol=0.25,
            volume_threshold=1_000_000.0, selection="volume",
            btc_filter=False, rebalance_threshold=0.0, daily_stop=0.0,
        )
        self.assertLessEqual(metrics["max_exposure_pct"], 30.0 + 1e-8)
        self.assertEqual(metrics["outcome"], "profit_target_hit")
        self.assertGreater(metrics["total_cost_usd"], 0.0)
        self.assertTrue(daily_returns)

    def test_research_path_continues_after_challenge_target_for_complete_oos_data(self):
        n = 500
        features = {}
        for pair in ("BTC", "ETH", "SOL", "ADA"):
            bars = [SimpleNamespace(time=i * 86400, close=100.0 * (1.01 ** i), volume=50000.0)
                    for i in range(n)]
            signal = [0.0] * n
            for i in range(360, n):
                signal[i] = 1.0
            sigma = [None if i < 90 else 0.5 for i in range(n)]
            quote_vol = [None if i < 30 else 5_000_000.0 for i in range(n)]
            momentum = [None if i < 30 else 0.2 for i in range(n)]
            features[pair] = dr.AssetFeatures(pair, bars, signal, sigma, quote_vol, momentum, [True] * n)
        timeline = [i * 86400 for i in range(n)]
        _metrics, daily_returns = dr.simulate(
            features, timeline, spread=0.0004, target_vol=0.25,
            volume_threshold=1_000_000.0, selection="volume",
            btc_filter=False, rebalance_threshold=0.0, daily_stop=0.0,
            stop_on_challenge=False,
        )
        self.assertEqual(len(daily_returns), n - 1)


if __name__ == "__main__":
    unittest.main()
