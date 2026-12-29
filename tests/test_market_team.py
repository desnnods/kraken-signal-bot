import unittest
from atlas.learning.coordination import board_consensus, classify_regime, coordinate, strategy_statistics


class MarketTeamTests(unittest.TestCase):
    def test_discovery_audit_deduplicates_and_matches_both_directions(self):
        from atlas.learning.coordination import discovery_review
        from datetime import datetime, timezone
        t = 1700006400
        def event(pair, direction, when):
            return {"pair": pair, "candle_time": when-900, "observed_at_epoch": when,
                    "events": ["BREAKOUT_" + direction, "ACCELERATION_" + direction]}
        def signal(pair, direction, when):
            return {"pair": pair, "direction": direction, "id": pair+direction,
                    "signal_time": when-3600, "detected_utc": datetime.fromtimestamp(when, timezone.utc).isoformat()}
        old = [event("A", "UP", t), event("B", "DOWN", t), event("C", "UP", t)]
        pending = event("D", "UP", t+7200)
        data = {"scans": [{"generated_utc": t+60, "observations": old},
                          {"generated_utc": t+7300, "observations": old+[pending]},
                          {"generated_utc": t+99999, "observations": [event("F", "UP", t+99998)]}]}
        research = {"updated_utc": t+7500, "signals": [
            signal("A","LONG",t-600), signal("B","SHORT",t+600),
            signal("C","SHORT",t+30), signal("D","LONG",t+99999)]}
        result = discovery_review(research, data)
        self.assertEqual(result["counts"], {"SIGNAL_BEFORE_EVENT": 1, "SIGNAL_AFTER_EVENT": 1,
                                             "NO_RECORDED_MATCH": 1, "AWAITING_SCAN_WINDOW": 1})
        self.assertEqual(len(result["events"]), 4)
        self.assertEqual(result["events"][0]["signal_delay_seconds"], -600)
        self.assertIsNone(next(e for e in result["events"] if e["pair"] == "C")["matched_signal_id"])
        self.assertEqual(coordinate(research, {}, discovery=data)["specialists"]["market_discovery"]["opportunity_review"], result)

    def test_challenge_losses_are_directional_and_tier_matches_not_tripled(self):
        from atlas.learning.coordination import challenge_loss_review, matched_challenge_review
        from atlas.learning.feedback import build_feedback
        def trade(pair, direction, pnl, t):
            return {"pair": pair, "direction": direction, "net_pnl": pnl,
                    "signal_time": t, "entry_time": t+3600, "exit_time": t+7200,
                    "exit_reason": "TARGET" if pnl > 0 else "STOP",
                    "execution_cost_model": "spread_plus_slippage_only"}
        a = trade("A", "LONG", -10, 1700000000)
        b = trade("B", "SHORT", 30, 1700003600)
        c = trade("C", "LONG", -5, 1700007200)
        invalid = trade("D", "LONG", 999, 1700010800); invalid["exit_time"] = 1
        account = {"closed": [a,b,c,invalid]}
        report = challenge_loss_review(account)
        self.assertEqual(report["excluded_or_duplicate_rows"], 1)
        self.assertEqual([x["pair"] for x in report["recent_losses_for_review"]],["A","C"])
        self.assertEqual(report["by_direction"]["LONG"]["win_rate_pct"], 0)
        self.assertEqual(report["by_direction"]["SHORT"]["win_rate_pct"], 100)
        self.assertEqual(report["all"]["longest_losing_streak"], 1)
        self.assertEqual(report["all"]["break_even_win_rate_pct_before_unmodeled_costs"], 20)
        self.assertEqual(challenge_loss_review({"closed":[a,a,b]})["all"]["completed_trades"],1)
        tiers = {f"risk_{risk}": account for risk in (35,50,100)}
        matched = matched_challenge_review(tiers)
        self.assertEqual(matched["distinct_opportunities"],3)
        self.assertEqual(matched["matched_across_available_tiers"],3)
        team = coordinate({}, {}, challenge={"momentum_risk_scenarios":tiers})
        feedback = build_feedback({}, team)
        self.assertEqual(feedback["challenge_risk_review"]["matched_opportunity_review"], matched)
        handoff = feedback["department_research"]["execution_risk.v1"]["challenge_loss_handoff"]
        self.assertEqual(set(handoff["negative_recorded_expectancy_by_direction"]["LONG"]),set(tiers))
        self.assertNotIn("SHORT",handoff["negative_recorded_expectancy_by_direction"])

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


if __name__ == "__main__":
    unittest.main()
