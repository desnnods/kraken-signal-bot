import copy
from datetime import datetime, timezone
import unittest

from atlas.learning.adapters import capture_context, summarize
from atlas.learning.feedback import build_feedback
from atlas.learning.coordination import coordinate

T = 1700006400


def signal(i, value, *, time=T, volume=2.0, marked=True):
    return {"id": str(i), "pair": "XBTUSD", "strategy": "test", "direction": "LONG",
            "signal_time": time - 3600, "detected_utc": datetime.fromtimestamp(time, timezone.utc).isoformat(),
            "entry_time": time, "entry_price": 100, "execution_model_version": 4,
            "features": {"relative_volume": volume, "return_4h_pct": 4},
            "entry_spread_pct": 0.1,
            "markouts": {"1": {"net_return_pct": value, "exit_time": time + 3600}} if marked else {}}


class CrossLearningTest(unittest.TestCase):
    def test_feature_registry_extends_without_core_changes(self):
        s = signal(1, 2)
        def new_adapter(inputs, board):
            self.assertNotIn("markouts", inputs)
            inputs["features"]["relative_volume"] = 999
            return {"prediction_band": "HIGH"}
        original = copy.deepcopy(s)
        a = summarize({"signals": [s]}, {"quant_tree.v1": new_adapter})
        self.assertEqual(a["cohorts"][0]["department"], "quant_tree.v1")
        self.assertEqual(a["cohorts"][0]["mean_modeled_net_pct"], 2)
        self.assertEqual(s, original)

    def test_missing_and_future_context_never_becomes_neutral(self):
        s = signal(1, -2)
        s["learning_context"] = {"version": 1, "news": {"as_of_epoch": T+1, "risk_headlines": 0},
                                 "market": {"as_of_epoch": T-3601, "liquidity": "HIGH"}}
        result = summarize({"signals": [s]})
        for name in ("market_news.v1", "market_discovery.v1", "indicators.v1"):
            self.assertEqual(result["coverage"][name]["observed_signals"], 0)

    def test_context_capture_and_departments(self):
        from datetime import datetime, timezone
        news = {"generated_utc": datetime.fromtimestamp(T-60, timezone.utc).isoformat(),
                "feed_errors": [], "articles": [{"assets": ["BTC"], "published_epoch": T-120,
                                                  "risk_flag": True}]}
        market = {"markets": {"XBTUSD": [{"pair": "XBTUSD", "observed_at_epoch": T-60,
                   "candle_time": T-1800, "liquidity_tier": "HIGH", "events": ["BREAKOUT_UP"]},
                   {"pair": "XBTUSD", "observed_at_epoch": T+60, "candle_time": T-900,
                    "liquidity_tier": "LOW", "events": ["BREAKOUT_DOWN"]}]}}
        s = signal(1, 2)
        s["learning_context"] = capture_context("XBTUSD", "BTC", T, news, market)
        self.assertEqual(s["learning_context"]["news"]["risk_headlines"], 1)
        self.assertEqual(s["learning_context"]["market"]["liquidity"], "HIGH")
        board = {"candle_time": T-3600, "readings": {"rsi_extremes": {"bias": "SHORT"}}}
        state = {"signals": [s], "candle_board": {f"XBTUSD:{T-3600}": board}}
        result = build_feedback(state)
        cross = result["cross_department_learning"]
        self.assertTrue(all(x["observed_signals"] == 1 for k,x in cross["coverage"].items() if k != "confluence.v1"))
        self.assertEqual(cross["coverage"]["confluence.v1"]["observed_signals"], 0)
        self.assertEqual(coordinate(state, {}, result)["specialists"]["learning_loop"]["cross_department_learning"], cross)

    def test_failed_or_undated_news_excluded(self):
        from datetime import datetime, timezone
        news = {"generated_utc": datetime.fromtimestamp(T-60, timezone.utc).isoformat(),
                "feed_errors": ["failed"], "articles": []}
        self.assertNotIn("news", capture_context("XBTUSD", "BTC", T, news, {}))
        news.update(feed_errors=[], articles=[{"assets": ["BTC"]}])
        self.assertNotIn("news", capture_context("XBTUSD", "BTC", T, news, {}))

    def test_partial_digest_and_ticker_are_frozen_separately_from_full_feed(self):
        news = {"generated_utc": datetime.fromtimestamp(T-60, timezone.utc).isoformat(),
                "feed_errors": ["CoinDesk: HTTP 429"], "articles": [
                    {"source": "Cointelegraph", "url": "https://example.test/1",
                     "assets": ["ETH"], "published_epoch": T-120, "risk_flag": True,
                     "sponsored_or_press_release_flag": False},
                    {"source": "CoinDesk", "url": "https://example.test/2",
                     "assets": ["BTC"], "published_epoch": T-120, "risk_flag": True,
                     "sponsored_or_press_release_flag": False},
                    {"source": "Decrypt", "url": "https://example.test/3",
                     "assets": ["BTC"], "published_epoch": T+1, "risk_flag": True,
                     "sponsored_or_press_release_flag": False}]}
        s = signal(1, -2)
        ticker = {"pair": "XBTUSD", "quote_volume": 600000, "change_pct": -12.4}
        s["learning_context"] = capture_context("XBTUSD", "BTC", T, news, {},
                                                ticker=ticker, ticker_as_of=T-30)
        self.assertNotIn("news", s["learning_context"])
        self.assertNotIn("market", s["learning_context"])
        self.assertEqual(s["learning_context"]["market_ticker"]["quote_volume_24h_usd"], 600000)
        self.assertEqual(s["learning_context"]["market_ticker"]["change_24h_pct"], -12.4)
        self.assertEqual(s["learning_context"]["news_observed_digest"]["sources"], ["Cointelegraph"])
        result = summarize({"signals": [s]})
        values = {(r["department"], r["feature"]): r["value"] for r in result["cohorts"]}
        self.assertEqual(values["market_news.v1", "observed_digest_asset_match"], "NOT_OBSERVED")
        self.assertEqual(values["market_news.v1", "observed_digest_digest_risk"], "PRESENT")
        self.assertEqual(values["market_discovery.v1", "ticker_liquidity"], "MEDIUM")
        self.assertEqual(values["market_discovery.v1", "ticker_move_24h"], "DOWN_3_PLUS")
        self.assertNotIn(("market_news.v1", "asset_headlines"), values)
        self.assertNotIn(("market_discovery.v1", "aligned_event"), values)
        stale = capture_context("XBTUSD", "BTC", T, news, {}, ticker=ticker, ticker_as_of=T-3601)
        self.assertNotIn("market_ticker", stale)
        self.assertNotIn("market_ticker", capture_context("ETHUSD", "ETH", T, {}, {}, ticker=ticker, ticker_as_of=T))
        self.assertNotIn("news_observed_digest", capture_context("XBTUSD", "BTC", T-100, news, {}))
        news["feed_errors"] = ["unclassified error"]
        self.assertNotIn("news_observed_digest", capture_context("XBTUSD", "BTC", T, news, {}))

    def test_duplicate_invalid_and_unmatured_outcomes_excluded(self):
        a, b, c, d = (signal(i, 1) for i in range(4))
        b["markouts"]["1"]["exit_time"] = T+30
        c["execution_model_version"] = 3
        d["entry_time"] = T-1
        self.assertEqual(summarize({"signals": [a, a, b, c, d]})["completed_signals"], 0)

    def test_paired_results_and_no_small_sample_promotion(self):
        signals = []
        for i in range(35):
            t = T + i*86400
            for j in range(3):
                signals.append(signal(f"{i}-{j}-yes", 2, time=t))
                signals.append(signal(f"{i}-{j}-no", -1, time=t, volume=0.5))
        rows = summarize({"signals": signals})["cohorts"]
        high = next(r for r in rows if r["feature"] == "relative_volume" and r["value"] == "HIGH")
        low = next(r for r in rows if r["feature"] == "relative_volume" and r["value"] == "NORMAL_OR_LOW")
        self.assertEqual(high["paired_utc_days"], 35)
        self.assertEqual(high["paired_difference_pct"], 3)
        self.assertEqual(high["action"], "PROPOSE_FRESH_PAPER_TEST")
        self.assertEqual(low["action"], "INVESTIGATE_LOSSES")
        self.assertEqual(low["losses"], 105)
        rows = summarize({"signals": signals[:12]})["cohorts"]
        self.assertTrue(all(r["action"] == "OBSERVE_ONLY" for r in rows))

    def test_faulty_adapter_is_isolated(self):
        def bad(s, b):
            raise RuntimeError("unavailable")
        result = summarize({"signals": [signal(1, 2)]}, {"bad.v1": bad, "ok.v1": lambda s,b: {"x": "Y"}})
        self.assertEqual(result["coverage"]["bad.v1"]["adapter_errors"], 1)
        self.assertEqual(result["coverage"]["ok.v1"]["observed_signals"], 1)


if __name__ == "__main__":
    unittest.main()
