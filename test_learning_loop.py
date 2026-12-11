import unittest

from learning_loop import build_feedback


class LearningLoopTests(unittest.TestCase):
    def make_signal(self, i, value, *, version=4, status="TRACKING"):
        return {
            "id": f"s{i}", "strategy": "hourly_impulse", "direction": "LONG",
            "status": status, "entry_price": 10.0, "entry_time": 1000.0 + i * 86400,
            "pair": f"PAIR{i}", "execution_model_version": version,
            "markouts": {"1": {"net_return_pct": value},
                         "24": {"net_return_pct": value}},
            "mfe_pct": 1.2, "mae_pct": -0.5,
        }

    def test_tracking_signal_completed_horizons_are_scored_without_waiting_for_168h(self):
        result = build_feedback({
            "signals": [self.make_signal(1, 1, status="TRACKING"),
                        {"id": "s2", "status": "TRACKING", "markouts": {}}]
        })
        self.assertEqual(result["signals_with_completed_markouts"], 1)
        self.assertEqual({x["horizon_hours"] for x in result["performance_slices"]}, {1, 24})
        self.assertTrue(all(x["completed_observations"] == 1
                            for x in result["performance_slices"]))

    def test_small_sample_never_claims_edge(self):
        result = build_feedback({"signals": [self.make_signal(i, 2.0) for i in range(5)]})
        rows = [x for x in result["performance_slices"] if x["horizon_hours"] == 24]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(x["evidence"] == "INSUFFICIENT_SAMPLE" for x in rows))
        self.assertTrue(all(x["action"] == "OBSERVE_ONLY" for x in rows))

    def test_large_consistent_sample_is_labelled_historical_not_prediction(self):
        result = build_feedback({"signals": [self.make_signal(i, 2.0) for i in range(40)]})
        rows = [x for x in result["performance_slices"] if x["horizon_hours"] == 24]
        self.assertTrue(all(x["evidence"] == "POSITIVE_HISTORICAL_EVIDENCE" for x in rows))
        self.assertTrue(all(x["action"] == "OBSERVE_ONLY" for x in rows))


    def test_overlapping_signals_from_one_pair_day_do_not_fake_sample_size(self):
        signals = [self.make_signal(i, 2.0) for i in range(40)]
        for signal in signals:
            signal["pair"] = "SAMEPAIR"
            signal["entry_time"] = 1700000000
        result = build_feedback({"signals": signals})
        rows = [x for x in result["performance_slices"] if x["horizon_hours"] == 24]
        self.assertTrue(all(x["completed_observations"] == 40 for x in rows))
        self.assertTrue(all(x["independent_pair_days"] == 1 for x in rows))
        self.assertTrue(all(x["evidence"] == "INSUFFICIENT_SAMPLE" for x in rows))

    def test_board_and_regime_context_are_separate_slices(self):
        signals = [self.make_signal(i, 0.5) for i in range(3)]
        team = {"specialists": {"strategy_lab": {"recent_discoveries": [
            {"id": f"s{i}", "regime": "TRENDING_UP", "board_agrees": True}
            for i in range(3)
        ]}}}
        result = build_feedback({"signals": signals}, team)
        rows = [x for x in result["performance_slices"] if x["horizon_hours"] == 24]
        self.assertEqual({x["regime"] for x in rows}, {"ALL", "TRENDING_UP"})
        self.assertIn("AGREES", {x["candle_board_relation"] for x in rows})

    def test_challenge_risk_tiers_flow_into_read_only_learning_feedback(self):
        team = {"specialists": {"risk_manager": {
            "available": True,
            "updated_utc": "2026-12-09T12:00:00Z",
            "risk_tiers": {
                "risk_35": {"risk_usd_per_trade": 35, "status": "RUNNING",
                            "equity_usd": 10100, "max_drawdown_pct": 0.8,
                            "open_positions": 1, "pending_entries": 0, "closed_trades": 4},
                "risk_50": {"risk_usd_per_trade": 50, "status": "RUNNING",
                            "equity_usd": 10050, "max_drawdown_pct": 1.4,
                            "open_positions": 1, "pending_entries": 0, "closed_trades": 4},
                "risk_100": {"risk_usd_per_trade": 100, "status": "FAILED",
                             "equity_usd": 9700, "max_drawdown_pct": 3.0,
                             "open_positions": 0, "pending_entries": 0, "closed_trades": 4},
            },
        }}}
        result = build_feedback({"signals": []}, team)
        review = result["challenge_risk_review"]
        self.assertTrue(review["available"])
        self.assertEqual(set(review["risk_tiers"]), {"risk_35", "risk_50", "risk_100"})
        self.assertEqual(review["risk_tiers"]["risk_100"]["status"], "FAILED")
        self.assertIn("never changes risk sizing", " ".join(result["guardrails"]))

    def test_execution_versions_remain_separate(self):
        signals = [self.make_signal(1, 1, version=3), self.make_signal(2, 1, version=4)]
        result = build_feedback({"signals": signals})
        rows = [x for x in result["performance_slices"] if x["horizon_hours"] == 24]
        self.assertEqual({x["execution_model_version"] for x in rows}, {"3", "4"})

    def test_older_signal_recovers_only_same_candle_board_context(self):
        signal = self.make_signal(7, 0.8)
        signal.update({"pair": "XBTUSD", "signal_time": 3600})
        research = {"signals": [signal], "candle_board": {
            "XBTUSD:3600": {"readings": {
                "adx_trend_strength": {"bias": "TRENDING"},
                "ema_trend": {"bias": "LONG"},
                "macd_momentum": {"bias": "LONG"},
                "rsi_extremes": {"bias": "SHORT"},
            }},
            "XBTUSD:7200": {"readings": {
                "adx_trend_strength": {"bias": "RANGING"},
                "ema_trend": {"bias": "SHORT"},
            }},
        }}
        result = build_feedback(research, {})
        rows = [x for x in result["performance_slices"] if x["horizon_hours"] == 24]
        contextual = [x for x in rows if x["regime"] != "ALL"]
        self.assertEqual({x["regime"] for x in contextual}, {"TRENDING_UP"})
        self.assertEqual({x["candle_board_relation"] for x in contextual}, {"AGREES"})


    def test_discovery_event_and_liquidity_are_separate_learning_cohorts(self):
        signal = self.make_signal(9, 0.7)
        signal["id"] = "archived-event"
        team = {"signal_context_archive": {
            "archived-event": {
                "id": "archived-event", "regime": "TRENDING_UP",
                "board_agrees": True,
                "market_discovery": {
                    "available": True, "events": ["ACCELERATION_UP"],
                    "liquidity_tier": "LOW",
                },
            }
        }}
        result = build_feedback({"signals": [signal]}, team)
        rows = [x for x in result["performance_slices"]
                if x["horizon_hours"] == 24]
        event_rows = [x for x in rows if x["market_event"] != "ALL"]
        self.assertEqual(len(event_rows), 1)
        self.assertEqual(event_rows[0]["market_event"], "ACCELERATION_UP")
        self.assertEqual(event_rows[0]["liquidity_tier"], "LOW")
        self.assertEqual(event_rows[0]["action"], "OBSERVE_ONLY")


if __name__ == "__main__":
    unittest.main()
