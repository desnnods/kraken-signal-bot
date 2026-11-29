import unittest
from unittest.mock import patch

import bot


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

    def test_successful_retry_marks_alert_delivered(self):
        state = self.make_state()
        state["alert_outbox"][0]["attempts"] = 1
        with patch.object(bot, "send_telegram", return_value=True), patch.object(bot, "save_state"):
            delivered = bot.dispatch_alert_outbox(state)
        self.assertEqual(delivered, 1)
        self.assertEqual(state["alert_outbox"][0]["status"], "DELIVERED")
        self.assertEqual(state["alert_outbox"][0]["attempts"], 2)
        self.assertIn("delivered_at", state["alert_outbox"][0])


if __name__ == "__main__":
    unittest.main()
