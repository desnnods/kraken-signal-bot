import unittest
from market_team import board_consensus, classify_regime, coordinate, strategy_statistics, market_discovery_context, build_department_handoffs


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

    def test_coordinator_receives_all_independent_challenge_risk_tiers(self):
        challenge = {
            "updated_utc": "2026-12-09T12:00:00Z",
            "momentum_risk_scenarios": {
                "risk_35": {"risk_usd": 35, "equity": 10120, "status": "RUNNING",
                            "max_drawdown_pct": 1.2, "open": [{}], "pending": [], "closed": [{}]},
                "risk_50": {"risk_usd": 50, "equity": 9950, "status": "RUNNING",
                            "max_drawdown_pct": 2.0, "open": [], "pending": [{}], "closed": [{}]},
                "risk_100": {"risk_usd": 100, "equity": 9700, "status": "FAILED",
                             "max_drawdown_pct": 3.0, "open": [], "pending": [], "closed": [{}]},
            },
            "momentum": {"balance": 10010, "status": "RUNNING", "open": [], "closed": []},
            "daily_rs": {"equity": 10030, "status": "RUNNING", "positions": {"XBTUSD": {} }},
        }
        result = coordinate({}, {}, challenge=challenge)
        risk = result["specialists"]["risk_manager"]
        self.assertTrue(risk["available"])
        self.assertEqual(set(risk["risk_tiers"]), {"risk_35", "risk_50", "risk_100"})
        self.assertEqual(risk["risk_tiers"]["risk_35"]["equity_usd"], 10120.0)
        self.assertEqual(risk["risk_tiers"]["risk_50"]["pending_entries"], 1)
        self.assertEqual(risk["risk_tiers"]["risk_100"]["status"], "FAILED")
        self.assertEqual(risk["daily_relative_strength"]["open_positions"], 1)
        self.assertEqual(risk["risk_tiers"]["risk_100"]["risk_usd_per_trade"], 100)

    def test_malformed_challenge_collections_do_not_crash_or_fake_counts(self):
        result = coordinate({}, {}, challenge={
            "momentum_risk_scenarios": {
                "risk_35": {"open": "not-a-list", "pending": 7, "closed": None}
            }
        })
        tier = result["specialists"]["risk_manager"]["risk_tiers"]["risk_35"]
        self.assertEqual(tier["open_positions"], 0)
        self.assertEqual(tier["pending_entries"], 0)
        self.assertEqual(tier["closed_trades"], 0)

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


    def test_market_discovery_context_rejects_future_or_incomplete_observations(self):
        discovery = {"markets": {"PAIR": [
            {"observed_at_epoch": 1800, "candle_time": 800,
             "events": ["ACCELERATION_UP"], "liquidity_tier": "LOW"},
            {"observed_at_epoch": 2200, "candle_time": 1500,
             "events": ["BREAKOUT_UP"], "liquidity_tier": "HIGH"},
        ]}}
        result = market_discovery_context(discovery, "PAIR", 2000)
        self.assertTrue(result["available"])
        self.assertEqual(result["market_event"], "ACCELERATION_UP")
        self.assertEqual(result["liquidity_tier"], "LOW")

    def test_learning_feedback_is_routed_to_all_specialists(self):
        feedback = {
            "generated_utc": "2026-12-11T00:00:00Z",
            "minimum_sample_for_evidence_label": 30,
            "performance_slices": [
                {"horizon_hours": 24, "strategy": "trend", "direction": "SHORT",
                 "regime": "TRENDING_DOWN", "candle_board_relation": "AGREES",
                 "execution_model_version": "4", "completed_observations": 90,
                 "independent_pair_days": 35, "mean_net_return_pct": 1.4,
                 "evidence": "POSITIVE_HISTORICAL_EVIDENCE", "action": "OBSERVE_ONLY"},
                {"horizon_hours": 24, "strategy": "trend", "direction": "LONG",
                 "regime": "TRENDING_UP", "candle_board_relation": "DISAGREES",
                 "execution_model_version": "4", "completed_observations": 80,
                 "independent_pair_days": 32, "mean_net_return_pct": -1.1,
                 "evidence": "NEGATIVE_HISTORICAL_EVIDENCE", "action": "OBSERVE_ONLY"},
                {"horizon_hours": 24, "strategy": "new", "direction": "LONG",
                 "regime": "RANGING", "candle_board_relation": "UNRESOLVED",
                 "execution_model_version": "4", "completed_observations": 4,
                 "independent_pair_days": 2, "mean_net_return_pct": 0.3,
                 "evidence": "INSUFFICIENT_SAMPLE", "action": "OBSERVE_ONLY"},
            ],
        }
        packets = build_department_handoffs(feedback)
        for name in ("strategy_lab", "candle_analyst", "market_intelligence",
                     "market_discovery", "risk_manager", "coordinator"):
            self.assertIn("purpose", packets[name])
        self.assertEqual(len(packets["strategy_lab"]["validated_slices"]), 2)
        self.assertEqual(len(packets["strategy_lab"]["watchlist"]), 1)
        self.assertEqual(len(packets["risk_manager"]["validated_negative_slices"]), 1)

    def test_coordinator_routes_learning_packets_and_same_cycle_summary(self):
        result = coordinate({"signals": []}, {}, {
            "generated_utc": "2026-12-11T00:00:00Z",
            "minimum_sample_for_evidence_label": 30,
            "performance_slices": [],
        })
        specialists = result["specialists"]
        for name in ("strategy_lab", "candle_analyst", "market_intelligence",
                     "market_discovery", "risk_manager"):
            self.assertIn("learning_handoff", specialists[name])
        self.assertEqual(result["coordination"]["learning_review"]["validated_slices"], 0)

    def test_invalid_non_finite_markouts_are_not_counted_as_completed(self):
        stats = strategy_statistics([
            {"strategy": "trend", "direction": "LONG", "status": "COMPLETE",
             "execution_model_version": 4,
             "markouts": {"24": {"net_return_pct": float("nan")}}},
            {"strategy": "trend", "direction": "LONG", "status": "COMPLETE",
             "execution_model_version": 4,
             "markouts": {"24": {"net_return_pct": float("inf")}}},
        ])
        row = stats["trend:LONG:exec_v4"]
        self.assertEqual(row["completed_24h"], 0)
        self.assertIsNone(row["mean_net_24h_pct"])


if __name__ == "__main__":
    unittest.main()
