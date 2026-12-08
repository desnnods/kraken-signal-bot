import unittest
from market_team import board_consensus, classify_regime, coordinate, match_market_observation, merge_signal_context_archive, strategy_statistics


class MarketTeamTests(unittest.TestCase):
    def test_missing_adx_is_unclear_not_ranging(self):
        self.assertEqual(classify_regime({"adx_trend_strength": {"bias": "UNKNOWN"},
                                          "ema_trend": {"bias": "SHORT"}}), "UNCLEAR")

    def test_board_consensus_does_not_force_tie(self):
        snap = {"readings": {"a": {"bias": "LONG"}, "b": {"bias": "SHORT"}}}
        self.assertEqual(board_consensus(snap)["bias"], "MIXED/NEUTRAL")

    def test_regime_uses_adx_and_ema_direction(self):
        self.assertEqual(classify_regime({"adx_trend_strength": {"bias": "TRENDING"},
            "ema_trend": {"bias": "LONG"}}), "TRENDING_UP")
        self.assertEqual(classify_regime({"adx_trend_strength": {"bias": "RANGING"}}), "RANGING")

    def test_strategy_stats_exclude_incomplete_markouts(self):
        stats = strategy_statistics([
            {"strategy": "trend", "direction": "LONG", "status": "TRACKING", "markouts": {}},
            {"strategy": "trend", "direction": "LONG", "status": "COMPLETE",
             "markouts": {"24": {"net_return_pct": 1.2}}},
            {"strategy": "trend", "direction": "LONG", "status": "COMPLETE",
             "markouts": {"24": {"net_return_pct": -0.2}}},
        ])
        row = stats["trend:LONG:exec_vlegacy"]
        self.assertEqual(row["signals"], 3)
        self.assertEqual(row["completed_24h"], 2)
        self.assertEqual(row["tracking"], 1)
        self.assertEqual(row["win_rate_24h_pct"], 50.0)

    def test_invalid_markout_values_do_not_crash_statistics(self):
        stats = strategy_statistics([
            {"strategy": "trend", "direction": "LONG", "status": "COMPLETE",
             "execution_model_version": 4,
             "markouts": {"24": {"net_return_pct": "not-a-number"}}}
        ])
        row = stats["trend:LONG:exec_v4"]
        self.assertEqual(row["completed_24h"], 0)
        self.assertIsNone(row["mean_net_24h_pct"])

    def test_historical_signal_uses_matching_candle_board_not_latest(self):
        research = {
            "candle_board": {
                "old": {"pair": "XBTUSD", "candle_time": 100, "close": 10,
                        "readings": {"ema_trend": {"bias": "LONG"}, "adx_trend_strength": {"bias": "TRENDING"}}},
                "new": {"pair": "XBTUSD", "candle_time": 200, "close": 8,
                        "readings": {"ema_trend": {"bias": "SHORT"}}},
            },
            "signals": [{"id": "old-signal", "strategy": "trend", "pair": "XBTUSD",
                         "direction": "LONG", "signal_time": 100, "status": "TRACKING"}],
        }
        result = coordinate(research, {})
        discovery = result["specialists"]["strategy_lab"]["recent_discoveries"][0]
        self.assertTrue(discovery["board_agrees"])
        self.assertEqual(discovery["regime"], "TRENDING_UP")

    def test_stale_news_is_not_attached_to_old_signal(self):
        from datetime import datetime, timezone
        context = {"generated_utc": datetime(2026, 12, 3, tzinfo=timezone.utc).isoformat(),
                   "articles": [{"assets": ["BTC"], "title": "BTC exchange exploit",
                                 "risk_flag": True}]}
        result = coordinate({"signals": [{"id": "old", "strategy": "trend",
            "pair": "XXBTZUSD", "base": "BTC", "direction": "LONG",
            "signal_time": 1790000000, "status": "TRACKING"}]}, context)
        news = result["specialists"]["strategy_lab"]["recent_discoveries"][0]["news"]
        self.assertFalse(news["context_applies_to_signal"])
        self.assertEqual(news["matching_articles"], [])

    def test_future_news_is_not_attached_to_historical_signal(self):
        from datetime import datetime, timezone
        signal_time = 1796300000
        context = {"generated_utc": datetime.fromtimestamp(signal_time + 300, timezone.utc).isoformat(),
                   "articles": [
                       {"assets": ["BTC"], "title": "After signal", "risk_flag": True,
                        "published_epoch": signal_time + 1200},
                       {"assets": ["BTC"], "title": "Before signal", "risk_flag": False,
                        "published_epoch": signal_time - 1200},
                   ]}
        result = coordinate({"signals": [{"id": "lookahead", "strategy": "trend",
            "pair": "XXBTZUSD", "base": "BTC", "direction": "LONG",
            "signal_time": signal_time, "detected_utc": datetime.fromtimestamp(signal_time + 600, timezone.utc).isoformat(), "status": "TRACKING"}]}, context)
        news = result["specialists"]["strategy_lab"]["recent_discoveries"][0]["news"]
        self.assertEqual([x["title"] for x in news["matching_articles"]], ["Before signal"])

    def test_coordinator_handles_malformed_specialist_inputs(self):
        result = coordinate(
            {"candle_board": {"bad": {"pair": "XBTUSD", "candle_time": "not-a-time",
                                      "readings": "invalid"}},
             "signals": [None, {"id": "bad-time", "pair": "XBTUSD",
                                "signal_time": "not-a-time", "direction": "LONG"}]},
            {"articles": [None, "bad"], "generated_utc": "invalid"},
        )
        self.assertEqual(result["coordination"]["linked_discoveries"], 1)
        self.assertEqual(result["specialists"]["strategy_lab"]["recent_discoveries"][0]["regime"], "NO_BOARD")
        empty = coordinate([], [])
        self.assertEqual(empty["coordination"]["linked_discoveries"], 0)

    def test_signal_context_archive_retains_older_context(self):
        old = {"older-signal": {"id": "older-signal", "regime": "RANGING",
            "market_discovery": {"available": True, "events": ["ACTIVE_MOVER"]}}}
        merged = merge_signal_context_archive(old, [
            {"id": "new-signal", "regime": "TRENDING_UP", "board_agrees": True,
             "market_discovery": {"available": True, "events": ["BREAKOUT_UP"]}}
        ])
        self.assertIn("older-signal", merged)
        self.assertEqual(merged["older-signal"]["market_discovery"]["events"], ["ACTIVE_MOVER"])
        self.assertIn("new-signal", merged)

    def test_failed_department_does_not_erase_archived_market_context(self):
        old = {"signal-1": {"id": "signal-1", "regime": "TRENDING_UP",
            "board_agrees": True,
            "market_discovery": {"available": True, "events": ["BREAKOUT_UP"]}}}
        merged = merge_signal_context_archive(old, [{
            "id": "signal-1", "regime": "NO_BOARD", "board_agrees": None,
            "market_discovery": {"available": False,
                                 "reason": "NO_FRESH_PRE_SIGNAL_OBSERVATION"},
        }])
        self.assertTrue(merged["signal-1"]["market_discovery"]["available"])
        self.assertEqual(merged["signal-1"]["market_discovery"]["events"], ["BREAKOUT_UP"])
        self.assertEqual(merged["signal-1"]["regime"], "TRENDING_UP")
        self.assertTrue(merged["signal-1"]["board_agrees"])

    def test_market_discovery_links_only_fresh_pre_signal_observations(self):
        from datetime import datetime, timezone
        detected = 5000
        discovery = {"markets": {"XBTUSD": [
            {"pair": "XBTUSD", "candle_time": 2700, "observed_at_epoch": 4000,
             "events": ["ACTIVE_MOVER"], "liquidity_tier": "HIGH"},
            {"pair": "XBTUSD", "candle_time": 3600, "observed_at_epoch": 4510,
             "events": ["BREAKOUT_UP", "ACCELERATION_UP"],
             "return_1h_pct": 2.1, "volume_ratio_15m": 2.0,
             "liquidity_tier": "MEDIUM"},
            # Candle is not closed at detection time.
            {"pair": "XBTUSD", "candle_time": 4500, "observed_at_epoch": 4600,
             "events": ["BREAKOUT_DOWN"]},
            # Scan itself happened after signal detection.
            {"pair": "XBTUSD", "candle_time": 3600, "observed_at_epoch": 5010,
             "events": ["BREAKOUT_DOWN"]},
            {"pair": "ETHUSD", "candle_time": 3600, "observed_at_epoch": 4510,
             "events": ["BREAKOUT_DOWN"]},
        ]}}
        result = match_market_observation(discovery, "XBTUSD", detected)
        self.assertTrue(result["available"])
        self.assertEqual(result["events"], ["BREAKOUT_UP", "ACCELERATION_UP"])
        self.assertEqual(result["observed_at_epoch"], 4510)
        self.assertEqual(result["age_seconds_at_detection"], 490)

        signal = {"id": "s1", "pair": "XBTUSD", "base": "XBT",
                  "strategy": "trend", "direction": "LONG", "signal_time": 3600,
                  "detected_utc": datetime.fromtimestamp(detected, timezone.utc).isoformat()}
        coordinated = coordinate({"signals": [signal]}, {}, discovery=discovery)
        linked = coordinated["specialists"]["strategy_lab"]["recent_discoveries"][0]
        self.assertEqual(linked["market_discovery"]["events"], ["BREAKOUT_UP", "ACCELERATION_UP"])
        self.assertEqual(coordinated["coordination"]["market_observation_links"], 1)
        self.assertEqual(coordinated["coordination"]["market_event_links"], 1)

    def test_market_discovery_context_rejects_future_and_stale_observations(self):
        future = {"markets": {"XBTUSD": [
            {"pair": "XBTUSD", "candle_time": 3600, "observed_at_epoch": 5001,
             "events": ["BREAKOUT_UP"]}
        ]}}
        self.assertFalse(match_market_observation(future, "XBTUSD", 5000)["available"])
        stale = {"markets": {"XBTUSD": [
            {"pair": "XBTUSD", "candle_time": 0, "observed_at_epoch": 1000,
             "events": ["BREAKOUT_UP"]}
        ]}}
        self.assertFalse(match_market_observation(stale, "XBTUSD", 5000)["available"])

    def test_coordinator_links_specialists(self):
        research = {"candle_board": {"x": {"pair": "XXBTZUSD", "altname": "XBTUSD",
            "candle_time": 100, "close": 100,
            "readings": {"ema_trend": {"bias": "LONG"},
                         "adx_trend_strength": {"bias": "TRENDING"}}}},
            "signals": [{"id": "s1", "strategy": "trend", "pair": "XXBTZUSD",
                "base": "XBT", "direction": "LONG", "signal_time": 100,
                "status": "TRACKING", "markouts": {}}]}
        result = coordinate(research, {"articles": [], "fear_greed": {}})
        self.assertEqual(result["specialists"]["candle_analyst"]["markets_with_board"], 1)
        self.assertTrue(result["specialists"]["strategy_lab"]["recent_discoveries"][0]["board_agrees"])
        self.assertEqual(result["coordination"]["board_agreements"], 1)


if __name__ == "__main__":
    unittest.main()
