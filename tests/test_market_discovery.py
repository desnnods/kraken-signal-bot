import unittest
from unittest.mock import patch

from atlas.intelligence import discovery as discovery


class BroadUniverseTests(unittest.TestCase):
    def test_includes_small_usd_markets_without_market_cap_or_volume_floor(self):
        pairs = {
            "BIGUSD": {"status": "online", "wsname": "BIG/USD", "altname": "BIGUSD"},
            "TINYUSD": {"status": "online", "wsname": "TINY/USD", "altname": "TINYUSD"},
            "USDCUSD": {"status": "online", "wsname": "USDC/USD", "altname": "USDCUSD"},
            "XBTUSD": {"status": "online", "wsname": "XBT/USD", "altname": "XBTUSD"},
            "OFFUSD": {"status": "offline", "wsname": "OFF/USD", "altname": "OFFUSD"},
        }
        tickers = {
            "BIGUSD": {"c": ["100"], "v": ["100000", "100000"], "o": "99",
                       "h": ["101", "102"], "l": ["98", "97"]},
            "TINYUSD": {"c": ["0.01"], "v": ["1000", "1000"], "o": "0.009",
                        "h": ["0.011", "0.012"], "l": ["0.008", "0.007"]},
            "USDCUSD": {"c": ["1"], "v": ["1000000", "1000000"], "o": "1",
                        "h": ["1", "1.01"], "l": ["1", "0.99"]},
            "XBTUSD": {"c": ["100"], "v": ["1000", "1000"], "o": "98",
                       "h": ["102", "103"], "l": ["97", "96"]},
            "OFFUSD": {"c": ["1"], "v": ["1000", "1000"], "o": "1",
                       "h": ["1", "1.1"], "l": ["1", "0.9"]},
        }
        rows = discovery.discover_universe(pairs, tickers)
        bases = {row["base"] for row in rows}
        self.assertEqual(bases, {"BIG", "TINY", "XBT"})
        tiny = next(row for row in rows if row["base"] == "TINY")
        self.assertEqual(tiny["liquidity_tier"], "VERY_LOW")


    def test_rotating_coverage_reaches_markets_outside_top_activity(self):
        universe = [
            {"pair": f"P{i}USD", "activity_score": 100 - i}
            for i in range(100)
        ]
        state = {"ohlc_cursor": 0}
        first = discovery.select_ohlc_markets(universe, state, limit=20, priority_count=5)
        second = discovery.select_ohlc_markets(universe, state, limit=20, priority_count=5)
        self.assertEqual(len(first), 20)
        self.assertEqual(len(second), 20)
        self.assertEqual({x["pair"] for x in first[:5]}, {x["pair"] for x in second[:5]})
        self.assertNotEqual(
            {x["pair"] for x in first[5:]},
            {x["pair"] for x in second[5:]},
        )
        self.assertEqual({x["pair"] for x in first[5:]}, {f"P{i}USD" for i in range(5, 20)})
        self.assertEqual({x["pair"] for x in second[5:]}, {f"P{i}USD" for i in range(20, 35)})

    def test_breakout_and_acceleration_are_observations_not_trade_signals(self):
        candles = []
        for i in range(25):
            candles.append({
                "time": i * 900, "open": 100.0, "high": 101.0,
                "low": 99.0, "close": 100.0, "volume": 10.0,
            })
        candles[-1].update({
            "open": 102.0, "high": 104.0, "low": 101.5,
            "close": 103.0, "volume": 40.0,
        })
        candidate = {
            "pair": "TINYUSD", "altname": "TINYUSD", "base": "TINY",
            "last": 103.0, "quote_volume_24h_usd": 1000.0,
            "change_24h_pct": 5.0, "range_24h_pct": 12.0,
            "liquidity_tier": "VERY_LOW", "activity_score": 4.0,
        }
        result = discovery.analyze_market(candidate, candles)
        self.assertIn("BREAKOUT_UP", result["events"])
        self.assertIn("ACCELERATION_UP", result["events"])
        self.assertFalse(result["is_trade_signal"])
        self.assertEqual(result["execution_note"], "LOW_LIQUIDITY_REVIEW")

    def test_closed_ohlc_discards_forming_candle(self):
        rows = [[i, "1", "2", "0.5", "1.5", "0", "10", "1"] for i in range(4)]
        parsed = discovery.parse_closed_ohlc({"PAIR": rows, "last": "x"})
        self.assertEqual(len(parsed), 3)
        self.assertEqual(parsed[-1]["time"], 2)


if __name__ == "__main__":
    unittest.main()
