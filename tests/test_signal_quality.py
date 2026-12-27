import unittest
from atlas.strategies.quality import score_signal


class SignalQualityTests(unittest.TestCase):
    def score(self, **overrides):
        args = dict(direction="LONG", rsi_value=55, distance_pct=1.0,
                    volume_ratio=1.8, quote_volume=5_000_000,
                    trend_aligned=True, price_aligned=True,
                    ema_slope_aligned=True, candle_confirmed=True)
        args.update(overrides)
        return score_signal(**args)

    def test_strong_setup_gets_priority_label(self):
        result = self.score()
        self.assertEqual(result["strength"], "STRONG")
        self.assertGreaterEqual(result["score"], 7.0)

    def test_valid_setup_is_still_classified_when_volume_is_weak(self):
        result = self.score(volume_ratio=0.7, quote_volume=900_000,
                            distance_pct=4.0, rsi_value=75)
        self.assertEqual(result["strength"], "VALID")
        self.assertGreaterEqual(result["score"], 5.0)

    def test_high_score_without_volume_confirmation_is_only_valid(self):
        result = self.score(volume_ratio=0.25, quote_volume=5_000_000)
        self.assertGreaterEqual(result["score"], 7.0)
        self.assertEqual(result["strength"], "VALID")
        self.assertTrue(any("confirmation missing" in x for x in result["reasons"]))

    def test_strong_requires_liquidity_confirmation(self):
        result = self.score(volume_ratio=1.8, quote_volume=1_000_000)
        self.assertEqual(result["strength"], "VALID")

    def test_score_is_not_reported_as_win_probability(self):
        self.assertNotIn("probability", self.score())

    def test_failed_confirmations_reduce_the_score(self):
        baseline = self.score()
        failed = self.score(trend_aligned=False, price_aligned=False,
                            ema_slope_aligned=False, candle_confirmed=False)
        self.assertEqual(failed["strength"], "VALID")
        self.assertLess(failed["score"], baseline["score"])
        self.assertNotIn("higher-timeframe trend aligned", failed["reasons"])
        self.assertNotIn("candle direction confirmed", failed["reasons"])

    def test_rsi_zone_is_direction_aware(self):
        self.assertGreater(self.score(direction="LONG", rsi_value=65)["score"],
                           self.score(direction="SHORT", rsi_value=65)["score"])


if __name__ == "__main__":
    unittest.main()
