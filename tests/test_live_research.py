import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import patch
from atlas.strategies import discovery as lr

class LiveResearchTests(unittest.TestCase):
    def test_compact_state_serialization_preserves_every_record(self):
        state = {
            "signals": [{"id": "keep-me", "markouts": {"24": {"net_return_pct": 1.25}}}],
            "seen": {"PAIR": "signal-id"},
            "candle_board": {"PAIR:123": {"regime": "TRENDING_UP"}},
            "diagnostics": {"errors": []},
        }
        compact = lr.serialize_state(state)
        self.assertEqual(json.loads(compact), state)
        self.assertNotIn(": ", compact)
        self.assertNotIn(", ", compact)
        self.assertLess(len(compact), len(json.dumps(state, indent=2, sort_keys=True)))

    def test_storage_index_compaction_round_trip_preserves_all_evidence(self):
        state = lr.fresh_state()
        state["signals"] = [
            {"id": "keep", "markouts": {"24": {"net_return_pct": -1}}},
            {"id": "special", "status": "TRACKING"},
            {"id": "keep", "different": True},  # conflict must remain for audit
        ]
        state["seen"] = {"keep": True, "special": False, "orphan": True}
        state["candle_board"] = {"pair:1": {"regime": "RANGING"}}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            with patch.object(lr, "STATE_PATH", path):
                lr.save_state(state)
                saved = json.loads(path.read_text())
                loaded = lr.load_state()
                lr.save_state(loaded)
                again = json.loads(path.read_text())
        self.assertEqual(saved["seen"], {"special": False, "orphan": True})
        self.assertEqual(loaded["seen"], state["seen"])
        self.assertEqual(saved["signals"], state["signals"])
        self.assertEqual(saved["candle_board"], state["candle_board"])
        self.assertEqual(again["seen"], saved["seen"])
        self.assertEqual(again["signals"], saved["signals"])
        self.assertEqual(saved["diagnostics"]["storage_hygiene"]["redundant_index_entries_omitted"], 1)

    def test_storage_compaction_saves_space_and_keeps_nonboolean_values(self):
        state = lr.fresh_state()
        state["signals"] = [{"id": f"strategy:PAIR:{i}:LONG"} for i in range(1000)]
        state["seen"] = {s["id"]: True for s in state["signals"]}
        state["seen"]["strategy:PAIR:0:LONG"] = 1
        snapshot, removed = lr.storage_snapshot(state)
        self.assertEqual(removed, 999)
        self.assertEqual(snapshot["seen"], {"strategy:PAIR:0:LONG": 1})
        self.assertEqual(len(state["seen"]), 1000)
        self.assertLess(len(lr.serialize_state(snapshot)), len(lr.serialize_state(state)))

    def test_discovery_records_both_directions_without_strength_filter(self):
        bars = []
        for i in range(60):
            c = 100 + i
            bars.append({"time": i*3600, "open": c-0.2, "high": c+0.5,
                         "low": c-0.5, "close": c, "volume": 1000})
        f = {"close": 200, "ema20": 190, "ema20_3bars_ago": 180,
             "ema50": 170, "rsi14": 75, "prior20_high": 199,
             "prior20_low": 150}
        hits = lr.discover(bars, f)
        self.assertIn(("trend_continuation", "LONG", "close above rising EMA20"), hits)
        self.assertIn(("donchian20_breakout", "LONG", "close above prior 20-bar high"), hits)
        self.assertIn(("rsi_mean_reversion", "SHORT", "RSI14 >= 70"), hits)

    def test_update_outcome_never_invents_an_entry_from_a_candle_open(self):
        signal = {"signal_time": 3600, "direction": "LONG", "entry_price": None,
                  "markouts": {}, "status": "TRACKING"}
        bars = [
            {"time": 3600, "open": 100, "high": 101, "low": 99, "close": 100},
            {"time": 7200, "open": 110, "high": 112, "low": 109, "close": 111},
        ]
        lr.update_outcome(signal, bars)
        self.assertIsNone(signal["entry_price"])
        self.assertIsNone(signal.get("entry_reference"))

    def test_long_enters_at_executable_ask_plus_slippage(self):
        signal = {"direction": "LONG", "entry_price": None}
        entered = lr.enter_at_quote(signal, {"bid": 99.0, "ask": 101.0, "last": 100.0}, 12345)
        self.assertTrue(entered)
        self.assertEqual(signal["entry_reference"], 101.0)
        self.assertEqual(signal["entry_mid_price"], 100.0)
        self.assertGreater(signal["entry_price"], 101.0)
        self.assertEqual(signal["entry_time"], 12345)
        self.assertEqual(signal["entry_reference_source"], "kraken_ticker_ask")
        self.assertAlmostEqual(signal["entry_spread_pct"], (101/99-1)*100, places=5)

    def test_short_enters_at_executable_bid_minus_slippage(self):
        signal = {"direction": "SHORT", "entry_price": None}
        lr.enter_at_quote(signal, {"bid": 99.0, "ask": 101.0, "last": 100.0}, 12345)
        self.assertEqual(signal["entry_reference"], 99.0)
        self.assertLess(signal["entry_price"], 99.0)
        self.assertEqual(signal["entry_reference_source"], "kraken_ticker_bid")

    def test_ticker_quote_parses_kraken_top_of_book(self):
        with patch.object(lr.bot, "kraken", return_value={
            "XXBTZUSD": {"b": ["99.0"], "a": ["101.0"], "c": ["100.0"]}
        }):
            quote = lr.ticker_quote("XXBTZUSD")
        self.assertEqual(quote, {"bid": 99.0, "ask": 101.0, "last": 100.0})

    def test_update_outcome_excludes_entry_candle_from_excursions(self):
        signal = {"direction": "LONG", "entry_price": 100.0, "entry_time": 4500,
                  "markouts": {}, "status": "TRACKING"}
        bars = [
            {"time": 3600, "open": 100, "high": 500, "low": 1, "close": 100},
            {"time": 7200, "open": 100, "high": 102, "low": 99, "close": 101},
        ]
        lr.update_outcome(signal, bars)
        self.assertLess(signal["mfe_pct"], 10)
        self.assertGreater(signal["mae_pct"], -10)

    def test_excursions_are_capped_at_longest_markout_horizon(self):
        signal = {"signal_time": 0, "direction": "LONG", "entry_price": 100,
                  "entry_time": 0, "markouts": {}, "status": "TRACKING"}
        bars = [{"time": i * 3600, "open": 100, "high": 101, "low": 99,
                 "close": 100} for i in range(0, 170)]
        bars[-1]["high"] = 500
        lr.update_outcome(signal, bars)
        self.assertEqual(signal["bars_observed"], max(lr.HORIZONS))
        self.assertLess(signal["mfe_pct"], 10)

    def test_exit_uses_observed_spread_as_adverse_proxy(self):
        bars = [{"time": 0, "open": 100, "high": 101, "low": 99, "close": 100}]
        with_spread = {"direction": "LONG", "entry_price": 101.05,
            "entry_reference": 101.0, "entry_mid_price": 100.0,
            "entry_spread_pct": (101/99-1)*100, "entry_time": 0, "markouts": {}}
        no_spread = {"direction": "LONG", "entry_price": 100.05,
            "entry_reference": 100.0, "entry_mid_price": 100.0,
            "entry_spread_pct": 0.0, "entry_time": 0, "markouts": {}}
        lr.update_outcome(with_spread, bars)
        lr.update_outcome(no_spread, bars)
        self.assertLess(with_spread["markouts"]["1"]["net_return_pct"],
                        no_spread["markouts"]["1"]["net_return_pct"])

    def test_active_pairs_remain_monitored_outside_top_volume_universe(self):
        universe = [{"pair": "XBTUSD", "altname": "XBT/USD", "base": "XBT"}]
        signals = [
            {"pair": "XBTUSD", "status": "TRACKING"},
            {"pair": "OLDUSD", "altname": "OLD/USD", "base": "OLD", "status": "TRACKING"},
            {"pair": "DELISTEDUSD", "status": "COMPLETE"},
            None,
            {"pair": "OLDUSD", "status": "TRACKING"},
        ]
        extended, added = lr.extend_universe_with_active_pairs(universe, signals)
        self.assertEqual(added, 1)
        self.assertEqual({x["pair"] for x in extended}, {"XBTUSD", "OLDUSD"})
        self.assertTrue(next(x for x in extended if x["pair"] == "OLDUSD")["pending_research_pair"])

    def test_execution_model_migration_preserves_legacy_history(self):
        old_state = {
            "version": 3,
            "signals": [
                {"id": "active", "status": "TRACKING", "entry_reference": 100.0,
                 "entry_price": 101.0, "entry_mid_price": 99.5, "entry_time": 123,
                 "entry_status": "ENTERED", "markouts": {"1": {"net_return_pct": -1.0}}},
                {"id": "done", "status": "COMPLETE", "execution_model_version": 3,
                 "markouts": {"24": {"net_return_pct": 2.0}}},
            ],
            "seen": {}, "candle_board": {}, "config": {}, "diagnostics": {},
        }
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            path.write_text(json.dumps(old_state))
            with patch.object(lr, "STATE_PATH", path):
                migrated = lr.load_state()
        active, done = migrated["signals"]
        self.assertEqual(migrated["version"], lr.EXECUTION_MODEL_VERSION)
        self.assertIsNone(active["entry_price"])
        self.assertEqual(active["entry_status"], "AWAITING_EXECUTABLE_QUOTE")
        self.assertEqual(active["legacy_execution_history"][0]["entry_price"], 101.0)
        self.assertEqual(active["legacy_execution_history"][0]["markouts"]["1"]["net_return_pct"], -1.0)
        self.assertEqual(done["markouts"]["24"]["net_return_pct"], 2.0)
        self.assertEqual(done["execution_model_version"], 3)

    def test_state_loader_preserves_and_quarantines_malformed_signal_records(self):
        old_state = {"version": lr.EXECUTION_MODEL_VERSION,
                     "signals": [None, {"id": "valid", "status": "TRACKING"}],
                     "seen": None, "candle_board": [], "config": None, "diagnostics": None}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            path.write_text(json.dumps(old_state))
            with patch.object(lr, "STATE_PATH", path):
                loaded = lr.load_state()
        self.assertEqual(len(loaded["signals"]), 1)
        self.assertEqual(loaded["signals"][0]["id"], "valid")
        self.assertEqual(loaded["invalid_signal_records"], [None])
        self.assertEqual(loaded["seen"], {"valid": True})
        self.assertEqual(loaded["candle_board"], {})
        self.assertIsInstance(loaded["config"], dict)

    def test_short_entry_and_exit_costs_are_adverse(self):
        self.assertLess(lr.fill_price(100, "SHORT", "entry"), 100)
        self.assertGreater(lr.fill_price(100, "SHORT", "exit"), 100)

    def test_markout_is_direction_adjusted_and_net_of_costs(self):
        signal = {"signal_time": 0, "direction": "LONG", "entry_price": 100,
                  "entry_time": 0, "markouts": {}, "status": "TRACKING"}
        bars = [{"time": i*3600, "open": 100, "high": 102, "low": 99,
                 "close": 101} for i in range(1, 170)]
        lr.update_outcome(signal, bars)
        self.assertLess(signal["markouts"]["1"]["net_return_pct"],
                        signal["markouts"]["1"]["gross_return_pct"])
        self.assertEqual(signal["status"], "COMPLETE")
        self.assertGreater(signal["mfe_pct"], 0)
        self.assertLess(signal["mae_pct"], 0)


    def test_opportunity_alert_score_rewards_directional_strength(self):
        signal = {
            "strategy": "trend_continuation", "direction": "LONG",
            "features": {"return_4h_pct": 2.0, "return_24h_pct": 8.0,
                         "relative_volume": 1.4},
        }
        self.assertEqual(lr.opportunity_alert_score(signal), 4.0)

    def test_opportunity_alert_score_does_not_reward_opposite_move(self):
        signal = {
            "strategy": "trend_continuation", "direction": "LONG",
            "features": {"return_4h_pct": -3.0, "return_24h_pct": -8.0,
                         "relative_volume": 0.8},
        }
        self.assertEqual(lr.opportunity_alert_score(signal), 1.0)

    def test_prepare_research_alerts_queues_fresh_actionable_signal_only(self):
        from datetime import datetime, timezone
        now = datetime(2026, 12, 6, 15, 0, tzinfo=timezone.utc).timestamp()
        state = {"signals": [
            {"id": "fresh", "status": "TRACKING", "entry_price": 1.01,
             "detected_utc": "2026-12-06T14:59:00Z", "strategy": "trend_continuation",
             "direction": "LONG", "features": {"return_4h_pct": 2,
                 "return_24h_pct": 5, "relative_volume": 1.3}},
            {"id": "stale", "status": "TRACKING", "entry_price": 1.01,
             "detected_utc": "2026-12-06T12:00:00Z", "strategy": "trend_continuation",
             "direction": "LONG", "features": {"return_4h_pct": 2,
                 "return_24h_pct": 5, "relative_volume": 1.3}},
        ]}
        queued = lr.prepare_research_alerts(state, now_epoch=now)
        self.assertEqual(queued, 1)
        self.assertEqual(state["signals"][0]["alert_status"], "PENDING")
        self.assertEqual(state["signals"][1]["alert_status"], "STALE_NOT_ALERTED")

    def test_research_alert_dispatch_is_capped_and_marks_delivery(self):
        state = {"signals": [
            {"id": str(i), "alert_status": "PENDING", "alert_score": 3,
             "entry_price": 1.0, "direction": "LONG", "strategy": "trend_continuation",
             "features": {}, "detected_utc": "2026-12-06T00:00:00Z"}
            for i in range(lr.MAX_ALERTS_PER_RUN + 2)
        ]}
        now = 1796517000  # 2026-12-06 00:30 UTC
        with patch.object(lr.bot, "send_telegram", return_value=True) as send:
            result = lr.dispatch_research_alerts(state, now_epoch=now)
        self.assertEqual(send.call_count, lr.MAX_ALERTS_PER_RUN)
        self.assertEqual(result["sent"], lr.MAX_ALERTS_PER_RUN)
        self.assertEqual(result["still_pending"], 2)

    def test_dispatch_expires_stale_backlog_without_deleting_research(self):
        state = {"signals": [
            {"id": "stale", "alert_status": "PENDING", "alert_score": 99,
             "entry_price": 1.0, "alert_attempts": 0,
             "detected_utc": "2026-12-05T00:00:00Z"},
            {"id": "fresh", "alert_status": "PENDING", "alert_score": 2,
             "entry_price": 1.0, "alert_attempts": 0,
             "detected_utc": "2026-12-06T00:00:00Z"},
        ]}
        now = 1796517000  # 2026-12-06 00:30 UTC
        with patch.object(lr.bot, "send_telegram", return_value=True) as send:
            result = lr.dispatch_research_alerts(state, now_epoch=now)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(state["signals"][0]["alert_status"], "STALE_PENDING")
        self.assertEqual(state["signals"][1]["alert_status"], "SENT")
        self.assertEqual(result["stale"], 1)
        self.assertEqual(result["still_pending"], 0)
        self.assertEqual(len(state["signals"]), 2)

    def test_dispatch_marks_exhausted_alerts_without_starving_fresh_ones(self):
        state = {"signals": [
            {"id": "exhausted", "alert_status": "PENDING", "alert_score": 99,
             "entry_price": 1.0, "alert_attempts": 5,
             "detected_utc": "2026-12-06T00:00:00Z"},
            {"id": "fresh", "alert_status": "PENDING", "alert_score": 2,
             "entry_price": 1.0, "alert_attempts": 0,
             "detected_utc": "2026-12-06T00:00:00Z"},
        ]}
        now = 1796517000  # 2026-12-06 00:30 UTC
        with patch.object(lr.bot, "send_telegram", return_value=True) as send:
            result = lr.dispatch_research_alerts(state, now_epoch=now)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(state["signals"][0]["alert_status"], "DELIVERY_FAILED")
        self.assertEqual(state["signals"][1]["alert_status"], "SENT")
        self.assertEqual(result["exhausted"], 1)
        self.assertEqual(result["still_pending"], 0)


if __name__ == "__main__":
    unittest.main()
