import unittest
from candle_board import candle_board, ema, rsi, macd, bollinger, rolling_vwap

class CandleBoardTests(unittest.TestCase):
    def make_bars(self, n=100, rising=True):
        bars=[]
        for i in range(n):
            c=100+i*0.5 if rising else 150-i*0.5
            bars.append({"time":i*3600,"open":c-0.1 if rising else c+0.1,
                "high":c+0.8,"low":c-0.8,"close":c,"volume":1000+i})
        return bars

    def test_indicator_calculations_have_expected_shapes(self):
        closes=[float(100+i) for i in range(60)]
        self.assertEqual(len(ema(closes,20)),60)
        self.assertGreater(rsi(closes),90)
        self.assertIsNotNone(macd(closes))
        self.assertLess(bollinger(closes)["lower"],bollinger(closes)["middle"])
        self.assertGreater(rolling_vwap(self.make_bars()),0)

    def test_board_keeps_strategy_readings_separate(self):
        board=candle_board(self.make_bars())
        self.assertIsNotNone(board)
        expected={"ema_trend","macd_momentum","bollinger_reversion",
            "donchian_breakout","vwap_location","rsi_extremes",
            "adx_trend_strength","candlestick_pattern"}
        self.assertEqual(set(board["readings"]),expected)
        self.assertIn(board["readings"]["ema_trend"]["bias"],("LONG","SHORT","NEUTRAL"))
        self.assertIn(board["readings"]["adx_trend_strength"]["bias"],("TRENDING","RANGING","UNKNOWN"))

    def test_flat_price_rsi_is_neutral(self):
        self.assertEqual(rsi([100.0] * 40), 50.0)

    def test_missing_adx_is_not_mislabeled_as_ranging(self):
        bars = self.make_bars()
        for bar in bars:
            bar["high"] = bar["close"]
            bar["low"] = bar["close"]
            bar["open"] = bar["close"]
        board = candle_board(bars)
        self.assertIsNone(board["adx14"])
        self.assertEqual(board["readings"]["adx_trend_strength"]["bias"], "UNKNOWN")

    def test_insufficient_candles_returns_none(self):
        self.assertIsNone(candle_board(self.make_bars(20)))

if __name__=="__main__":
    unittest.main()
