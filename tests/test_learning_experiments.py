import copy
from datetime import datetime, timezone
import unittest
from unittest.mock import patch

from atlas.learning import experiments as enter
from atlas.learning import evolution as evo
from atlas.learning.feedback import build_feedback


def fixture(now, days=8):
    cutoff = int(now // evo.DAY) * evo.DAY
    start = cutoff - days * evo.DAY
    signals = []
    for day in range(days):
        for i in range(12):
            t = start + day * evo.DAY + 3600 + i * 60
            # Same pair/day with both high and low relative-vol opportunities.
            net = 2 if i % 2 == 0 else -2
            signals.append({"id": f"{day}-{i}", "pair": "PAIR", "strategy": "trend_continuation",
                            "direction": "LONG", "signal_time": t - 3600, "entry_time": t,
                            "detected_utc": datetime.fromtimestamp(t, timezone.utc).isoformat(),
                            "entry_price": 100, "execution_model_version": 4,
                            "features": {"relative_volume": 2 if i % 2 == 0 else 0.5,
                                         "return_4h_pct": 1},
                            "markouts": {str(h): {"exit_time": t + h * 3600,
                                                  "net_return_pct": net, "gross_return_pct": net+.2}
                                         for h in evo.HORIZONS}})
    return {"updated_utc": now, "signals": signals, "candle_board": {}}


class ExperimentLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc).timestamp()
        self.research = fixture(self.now)

    def test_freezes_real_candidate_and_is_idempotent(self):
        before = copy.deepcopy(self.research)
        first = enter.advance(self.research, now=self.now)
        self.assertEqual(self.research, before)
        self.assertEqual(first["status"], "FROZEN_AWAITING_FORWARD_WINDOW")
        frozen = first["rounds"][0]["manifest"]
        self.assertTrue(frozen["cohorts"]["finalists"])
        self.assertGreater(frozen["validation_start"], self.now)
        second = enter.advance(self.research, first, now=self.now+30)
        self.assertEqual(second["status"], "COLLECTING_FORWARD_EVIDENCE")
        self.assertEqual(second["rounds"], first["rounds"])

    def test_no_finalists_wait_and_archive_retry(self):
        empty = {"updated_utc": self.now, "signals": []}
        first = enter.advance(empty, now=self.now)
        self.assertEqual(first["status"], "NO_FINALISTS_RETRY_NEXT_WEEK")
        self.assertEqual(enter.advance(empty, first, now=self.now+30)["rounds"], first["rounds"])
        later = self.now + 8*evo.DAY
        empty["updated_utc"] = later
        second = enter.advance(empty, first, now=later)
        self.assertEqual(len(second["rounds"]), 2)
        self.assertEqual(second["rounds"][0]["validation"]["status"], "NO_FINALISTS")

    def test_validate_only_after_close_and_leave_manifest_unchanged(self):
        first = enter.advance(self.research, now=self.now)
        frozen = first["rounds"][0]["manifest"]
        later = frozen["validation_end"]+10
        research = {"updated_utc": later, "signals": []}
        second = enter.advance(research, first, now=later)
        self.assertEqual(second["status"], "SCREEN_COMPLETE_NOT_DEPLOYED")
        self.assertEqual(second["rounds"][0]["manifest"], frozen)
        self.assertTrue(all(x["status"] == "REJECTED_OR_INSUFFICIENT"
                            for x in second["rounds"][0]["validation"]["cohorts"]))
        self.assertIsNone(first["rounds"][0]["validation"])
        third = enter.advance(research, second, now=later+10)
        self.assertEqual(third["status"], "WAITING_FOR_NEW_DEVELOPMENT_PERIOD")

    def test_tampering_and_stale_source(self):
        first = enter.advance(self.research, now=self.now)
        self.assertEqual(enter.advance(self.research, first, now=self.now+4*3600)["status"],
                         "WAITING_FOR_FRESH_SOURCE")
        modified = copy.deepcopy(first)
        modified["rounds"][0]["manifest"]["cohorts"]["finalists"] = []
        end = modified["rounds"][0]["manifest"]["validation_end"]
        with self.assertRaises(ValueError):
            enter.validate_round({"updated_utc": end, "signals": []}, modified["rounds"][0]["manifest"])

    def test_maturity_counts_pending_and_overdue(self):
        t = self.now-6*3600
        row = copy.deepcopy(self.research["signals"][0])
        row.update(entry_time=t, markouts={})
        feedback = build_feedback({"updated_utc": self.now, "signals": [row]})
        c = feedback["outcome_completeness"]
        self.assertEqual(c["pending"], 3)
        self.assertEqual(c["overdue"], 1)
        self.assertEqual(c["processing_grace"], 1)
        self.assertEqual(c["pending"]+c["overdue"]+c["processing_grace"], 5)

    def test_wrong_archive_version_fails_closed(self):
        with self.assertRaises(ValueError):
            enter.advance(self.research, {"version": 999, "rounds":[]}, self.now)


if __name__ == "__main__":
    unittest.main()
