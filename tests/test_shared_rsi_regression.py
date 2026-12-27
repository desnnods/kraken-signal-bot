import unittest
from atlas.indicators import rsi, rsi_series
from atlas.strategies.backtest import rsi as historical_rsi

class SharedRSIRegression(unittest.TestCase):
    def test_flat_compatibility(self):
        values = [10.0] * 30
        self.assertEqual(rsi(values), 50.0)
        self.assertEqual(historical_rsi(values)[-1], 100.0)
    def test_monotonic(self):
        for values, expected in [(list(range(30)), 100.0), (list(range(30, 0, -1)), 0.0)]:
            self.assertEqual(rsi(values), expected)
            self.assertEqual(historical_rsi(values)[-1], expected)
    def test_warmup(self):
        self.assertIsNone(rsi([1, 2]))
        self.assertEqual(rsi_series([1, 2]), [None, None])
    def test_prefix_causality(self):
        values = [100 + (i * 17 % 23) for i in range(80)]
        series = rsi_series(values)
        for i in range(len(values)):
            self.assertEqual(series[i], rsi(values[:i+1]))
    def test_golden(self):
        values = [1, 2, 3, 2, 4]
        self.assertAlmostEqual(rsi(values, 3), 83.33333333333333)
        self.assertAlmostEqual(historical_rsi(values, 3)[-1], 83.33333333333333)

if __name__ == "__main__":
    unittest.main()
