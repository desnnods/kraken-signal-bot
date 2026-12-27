import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from atlas.execution import paper as bot


class IndicatorEdgeCaseTests(unittest.TestCase):
    def test_flat_price_rsi_is_neutral(self):
        self.assertEqual(bot.rsi([100.0] * 40), 50.0)


class DailyContextFreshnessTests(unittest.TestCase):
    def test_expired_coin_headlines_are_not_attached_to_a_recent_briefing(self):
        now = datetime.now(timezone.utc)
        context = {
            "generated_utc": (now - timedelta(hours=13)).isoformat(),
            "market": {"XXBTZUSD": {"change_24h_pct": 1.2}},
            "fear_greed": {},
            "articles": [
                {
                    "source": "CoinDesk", "title": "Old BTC headline",
                    "url": "https://example.com/old", "assets": ["BTC"],
                    "risk_flag": True, "age_hours": 28.0,
                    "published_epoch": int((now - timedelta(hours=41)).timestamp()),
                },
                {
                    "source": "CoinDesk", "title": "Fresh BTC headline",
                    "url": "https://example.com/fresh", "assets": ["BTC"],
                    "risk_flag": False, "age_hours": 7.0,
                    "published_epoch": int((now - timedelta(hours=20)).timestamp()),
                },
            ],
        }
        with patch.object(bot, "Path") as path:
            path.return_value.exists.return_value = True
            path.return_value.read_text.return_value = json.dumps(context)
            note = bot.daily_context_note("BTC")

        self.assertIn("Fresh BTC headline", note)
        self.assertNotIn("Old BTC headline", note)
        self.assertIn("20h old", note)


class AlertOutboxTests(unittest.TestCase):
    def make_state(self):
        return {"alert_outbox": [{
            "alert_id": "PAIR:123:LONG",
            "message": "PAPER ONLY test alert",
            "status": "PENDING",
            "attempts": 0,
            "created_at": 123,
        }]}

    def test_failed_telegram_send_keeps_alert_for_retry(self):
        state = self.make_state()
        with patch.object(bot, "send_telegram", side_effect=TimeoutError("network timeout")), patch.object(bot, "save_state") as save:
            delivered = bot.dispatch_alert_outbox(state)
        self.assertEqual(delivered, 0)
        self.assertEqual(state["alert_outbox"][0]["status"], "PENDING")
        self.assertEqual(state["alert_outbox"][0]["attempts"], 1)
        self.assertIn("TimeoutError", state["alert_outbox"][0]["last_error"])
        self.assertGreaterEqual(save.call_count, 2)

    def test_dispatch_caps_attempts_per_run_and_preserves_backlog(self):
        state = {"alert_outbox": [
            {"alert_id": str(i), "message": "alert", "status": "PENDING", "attempts": 0}
            for i in range(12)
        ]}
        with patch.object(bot, "send_telegram", return_value=True) as send, patch.object(bot, "save_state"), patch.object(bot.time, "time", return_value=1000):
            delivered = bot.dispatch_alert_outbox(state)
        self.assertEqual(delivered, bot.ALERT_OUTBOX_MAX_PER_RUN)
        self.assertEqual(send.call_count, bot.ALERT_OUTBOX_MAX_PER_RUN)
        self.assertEqual(sum(x["status"] == "PENDING" for x in state["alert_outbox"]), 7)

    def test_failed_alert_gets_backoff_and_is_not_retried_early(self):
        state = self.make_state()
        with patch.object(bot, "send_telegram", side_effect=TimeoutError("network timeout")) as send, patch.object(bot, "save_state"), patch.object(bot.time, "time", return_value=1000):
            bot.dispatch_alert_outbox(state)
            bot.dispatch_alert_outbox(state)
        self.assertEqual(send.call_count, 1)
        item = state["alert_outbox"][0]
        self.assertEqual(item["attempts"], 1)
        self.assertEqual(item["next_attempt_epoch"], 1000 + bot.ALERT_RETRY_BASE_SECONDS)

    def test_successful_retry_marks_alert_delivered(self):
        state = self.make_state()
        state["alert_outbox"][0]["attempts"] = 1
        with patch.object(bot, "send_telegram", return_value=True), patch.object(bot, "save_state"):
            delivered = bot.dispatch_alert_outbox(state)
        self.assertEqual(delivered, 1)
        self.assertEqual(state["alert_outbox"][0]["status"], "DELIVERED")
        self.assertEqual(state["alert_outbox"][0]["attempts"], 2)
        self.assertIn("delivered_at", state["alert_outbox"][0])



class UniverseFilteringTests(unittest.TestCase):
    def test_kraken_stablecoins_are_excluded_from_new_candidates(self):
        stable_bases = ["EURC", "PYUSD", "USDE", "USDG", "USDS", "RLUSD"]
        pairs = {
            f"{base}USD": {
                "status": "online", "wsname": f"{base}/USD",
                "altname": f"{base}USD",
            }
            for base in stable_bases
        }
        pairs["ETHUSD"] = {
            "status": "online", "wsname": "ETH/USD", "altname": "ETHUSD"
        }
        tickers = {
            key: {
                "c": ["1.0"], "v": ["1000000", "1000000"],
                "o": "1.0", "h": ["1.0", "1.01"], "l": ["1.0", "0.99"],
            }
            for key in pairs
        }
        tickers["ETHUSD"] = {
            "c": ["2000.0"], "v": ["1000", "1000"],
            "o": "1900.0", "h": ["2000.0", "2050.0"], "l": ["1900.0", "1850.0"],
        }

        with patch.object(bot, "kraken", side_effect=[pairs, tickers]):
            universe = bot.get_universe()

        self.assertEqual({row["base"] for row in universe}, {"ETH"})


if __name__ == "__main__":
    unittest.main()


class PaperExecutionTests(unittest.TestCase):
    def test_stop_fill_uses_adverse_open_when_gap_crosses_stop(self):
        self.assertEqual(bot.stop_fill_price("LONG", 90.0, 95.0), 90.0)
        self.assertEqual(bot.stop_fill_price("LONG", 98.0, 95.0), 95.0)
        self.assertEqual(bot.stop_fill_price("SHORT", 110.0, 105.0), 110.0)
        self.assertEqual(bot.stop_fill_price("SHORT", 100.0, 105.0), 105.0)

    def test_entry_candle_is_checked_and_signal_quality_is_kept_in_ledger(self):
        signal = {
            "pair": "PAIR", "altname": "PAIR", "direction": "LONG",
            "signal_time": 900, "created_at": 1800, "signal_close": 100.0,
            "stop": 95.0, "target_reference": 110.0,
            "strength": "STRONG", "quality_score": 8.5,
            "quality_reasons": ["trend aligned"], "volume_ratio": 1.8,
            "quote_volume": 5_000_000.0, "reason": "test setup",
        }
        candles = {"PAIR": [
            {"time": 900, "open": 100.0, "high": 101.0, "low": 99.0,
             "close": 100.0, "volume": 100.0},
            {"time": 1800, "open": 100.0, "high": 101.0, "low": 94.0,
             "close": 96.0, "volume": 120.0},
        ]}
        state = {
            "pending": [signal], "open": [], "closed": [],
            "recent_signals": [dict(signal)],
        }

        bot.activate_pending(state, candles)
        self.assertEqual(len(state["open"]), 1)
        trade = state["open"][0]
        self.assertEqual(trade["last_checked_time"], 1799)
        self.assertEqual(trade["strength"], "STRONG")
        self.assertEqual(trade["quality_score"], 8.5)
        self.assertEqual(trade["signal_reason"], "test setup")

        bot.manage_open(state, candles)
        self.assertEqual(state["open"], [])
        self.assertEqual(len(state["closed"]), 1)
        closed = state["closed"][0]
        self.assertEqual(closed["exit_reason"], "STOP")
        self.assertEqual(closed["exit_time"], 1800)
        self.assertAlmostEqual(
            closed["exit"], 95.0 * (1.0 - bot.SLIPPAGE_PER_SIDE)
        )
        self.assertEqual(closed["strength"], "STRONG")
        self.assertEqual(closed["quality_score"], 8.5)

    def test_gap_stop_is_filled_at_open_before_exit_slippage(self):
        state = {
            "open": [{
                "pair": "PAIR", "altname": "PAIR", "direction": "LONG",
                "entry": 100.0, "quantity": 1.0, "entry_fee": 0.0,
                "stop": 95.0, "target": 110.0, "last_checked_time": 0,
            }],
            "closed": [],
        }
        candles = {"PAIR": [{
            "time": 900, "open": 90.0, "high": 96.0, "low": 88.0,
            "close": 92.0, "volume": 100.0,
        }]}
        bot.manage_open(state, candles)
        self.assertEqual(len(state["closed"]), 1)
        self.assertEqual(state["closed"][0]["exit_reason"], "STOP")
        self.assertAlmostEqual(
            state["closed"][0]["exit"], 90.0 * (1.0 - bot.SLIPPAGE_PER_SIDE)
        )
