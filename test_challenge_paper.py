import unittest
from unittest.mock import patch
import challenge_paper as cp


def make_bars(count, start=1_700_000_000, step=86400, rising=True):
    rows = []
    for i in range(count):
        close = 100.0 + i if rising else 500.0 - i
        rows.append({"time": start + i*step, "open": close, "high": close*1.01,
                     "low": close*0.99, "close": close, "volume": 100000.0})
    return rows


class ChallengePaperTests(unittest.TestCase):
    def test_donchian_signal_is_bounded(self):
        signal = cp.donchian_signal([100.0 + i for i in range(400)])
        self.assertGreaterEqual(signal, 0.0)
        self.assertLessEqual(signal, 1.0)
        self.assertEqual(signal, 1.0)

    def test_daily_features_reject_short_history(self):
        self.assertIsNone(cp.daily_features(make_bars(300)))

    def test_daily_features_use_prior_volume_and_recent_returns(self):
        bars = make_bars(400)
        features = cp.daily_features(bars)
        self.assertIsNotNone(features)
        self.assertGreater(features["sigma"], 0)
        self.assertEqual(features["median_volume"], 100000.0 * 483.5)
        self.assertEqual(features["day"], bars[-1]["time"])

    def test_momentum_signal_rejects_insufficient_history(self):
        self.assertIsNone(cp.momentum_signal(make_bars(60, step=3600),
                                             make_bars(100, step=14400)))

    def test_bearish_btc_regime_liquidates_daily_positions(self):
        btc_bars = make_bars(400, rising=False)
        account = {"cash": 9000.0, "positions": {
            "XXBTZUSD": {"qty": 1.0, "last_price": 1000.0}},
            "status": "RUNNING", "last_signal_day": None,
            "equity": 10000.0, "peak": 10000.0}
        universe = [{"pair":"XXBTZUSD","base":"XBT","price":1000.0,"quote_volume":5e8}]
        changed = cp.update_daily_rs(account, universe, {"XXBTZUSD":btc_bars})
        self.assertTrue(changed)
        self.assertEqual(account["positions"], {})
        self.assertGreater(account["cash"], 9990.0)

    def test_held_market_remains_in_universe_below_liquidity_floor(self):
        pairs = {
            "AAAUSD": {"status": "online", "wsname": "AAA/USD", "altname": "AAAUSD"},
            "BBBUSD": {"status": "online", "wsname": "BBB/USD", "altname": "BBBUSD"},
        }
        tickers = {
            "AAAUSD": {"c": ["10"], "v": ["1", "500"]},
            "BBBUSD": {"c": ["10"], "v": ["1", "200000"]},
        }
        with patch.object(cp, "api", side_effect=[pairs, tickers]):
            universe = cp.get_universe({"AAAUSD"})
        names = {x["altname"] for x in universe}
        self.assertIn("AAAUSD", names)
        self.assertIn("BBBUSD", names)

    def test_daily_rebalance_records_execution_and_cost(self):
        bars = make_bars(400)
        account = {"cash": 10000.0, "positions": {}, "status": "RUNNING",
                   "last_signal_day": None, "equity": 10000.0, "peak": 10000.0}
        universe = [
            {"pair": "XXBTZUSD", "base": "XBT", "price": bars[-1]["close"], "quote_volume": 5e8},
            {"pair": "XETHZUSD", "base": "ETH", "price": bars[-1]["close"], "quote_volume": 2e8},
        ]
        changed = cp.update_daily_rs(account, universe,
            {"XXBTZUSD": bars, "XETHZUSD": bars})
        self.assertTrue(changed)
        self.assertTrue(account["transactions"])
        self.assertTrue(all(x["side"] == "BUY" for x in account["transactions"]))
        self.assertTrue(all(x["estimated_cost"] > 0 for x in account["transactions"]))

    def test_challenge_thresholds_are_explicit(self):
        self.assertEqual(cp.START, 10000.0)
        self.assertEqual(cp.TARGET, 11200.0)
        self.assertEqual(cp.FLOOR, 9700.0)


if __name__ == "__main__":
    unittest.main()
