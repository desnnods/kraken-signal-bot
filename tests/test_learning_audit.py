"""Regression cases for defects found during the A.T.L.A.S. structure audit."""
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
from atlas.learning import feedback as learning_loop
from copy import deepcopy
from datetime import datetime, timezone

from atlas.strategies import discovery as lr
from atlas.learning import adapters as cross
from atlas.learning import evolution as evo
from atlas.learning.feedback import build_feedback
from tests.test_strategy_evolution import fixture, START, CUTOFF, END


class AuditTests(unittest.TestCase):
    def bar(self, i, high=102, low=99):
        return {"time": i*3600, "open": 100, "high": high, "low": low, "close": 101}

    def test_gap_cannot_be_fabricated_as_one_hour_return(self):
        s = {"entry_time": 0, "entry_price": 100, "direction": "LONG", "markouts": {}}
        lr.update_outcome(s, [self.bar(5), self.bar(6)])
        self.assertNotIn("1", s["markouts"])
        self.assertEqual(s["markout_gaps"]["1"]["reason"], "first_available_close_too_late")
        self.assertEqual(s["markouts"]["4"]["path_coverage"], "INCOMPLETE")
        self.assertIsNone(s["markouts"]["4"]["mae_pct"])

    def test_24_hour_excursion_does_not_use_later_crash(self):
        s = {"id": "x", "pair": "PAIR", "strategy": "trend_continuation", "execution_model_version": 4,
             "entry_time": 0, "entry_price": 100, "direction": "LONG", "markouts": {}}
        bars = [self.bar(i) for i in range(72)]
        bars[30]["low"] = 20
        lr.update_outcome(s, bars)
        self.assertEqual(s["mae_pct"], -80)
        self.assertAlmostEqual(s["markouts"]["24"]["mae_pct"], -1)
        rows = build_feedback({"signals": [s], "updated_utc": 72*3600})["performance_slices"]
        self.assertTrue(all(r["mean_mae_pct"] == -1 for r in rows if r["horizon_hours"] == 24))

    def test_bad_timing_duplicate_and_legacy_path_preserved(self):
        t = 1700006400
        base = {"id":"a","pair":"P","strategy":"hourly_impulse","direction":"LONG",
                "signal_time":t-3600,"entry_time":t,"entry_price":100,
                "execution_model_version":4,"features":{"relative_volume":2},
                "mfe_pct":45,"mae_pct":-30,
                "markouts":{"24":{"net_return_pct":1,"exit_time":t+86400}}}
        late = deepcopy(base); late["id"]="late"; late["markouts"]["24"]["exit_time"] += 4*3600
        future = deepcopy(base); future["id"]="future"; future["markouts"]["24"]["exit_time"] = t+25*3600
        duplicate = deepcopy(base); duplicate["id"]="dup"
        research = {"signals":[base, late, future, duplicate, duplicate], "updated_utc":t+86400}
        saved = deepcopy(research)
        report = build_feedback(research)
        self.assertEqual(report["signals_with_completed_markouts"],1)
        self.assertEqual(report["excluded_or_missing"]["invalid_markout_timing"],2)
        self.assertEqual(report["excluded_or_missing"]["duplicate_or_missing_signal_id"],2)
        self.assertTrue(all(r["mean_mae_pct"] is None for r in report["performance_slices"]))
        self.assertEqual(cross.summarize(research)["completed_signals"],1)
        self.assertEqual(research,saved)

    def test_mutation_must_improve_its_parent(self):
        data = fixture()
        validation_start = int(datetime.now(timezone.utc).timestamp() // evo.DAY + 1)*evo.DAY
        frozen = evo.propose(data,START,CUTOFF,validation_start,validation_start+63*evo.DAY)
        bad = [r for r in frozen["candidates"] if r["policy"]["strategy"]=="trend_continuation"
               and r["policy"]["direction"]=="LONG" and r["policy"]["rule"]=="volume_ge_1_25"]
        self.assertTrue(bad)
        self.assertTrue(all("does not improve unchanged parent" in r["reasons"] for r in bad))
        self.assertTrue(all(r["id"] not in frozen["finalists"] for r in bad))

    def test_bad_source_cannot_replace_existing_feedback(self):
        with tempfile.TemporaryDirectory() as work:
            source = Path(work) / "research.json"
            output = Path(work) / "feedback.json"
            output.write_text('{"history":[{"completed_signals_seen":42}]}')
            original = output.read_bytes()
            with patch.object(learning_loop, "RESEARCH", source), patch.object(learning_loop, "OUT", output):
                for invalid in (None, "{ broken", '{"signals":[]}', '{"updated_utc":1700000000}'):
                    if invalid is not None:
                        source.write_text(invalid)
                    with self.assertRaisesRegex(ValueError, "Research input missing or invalid"):
                        learning_loop.run()
                    self.assertEqual(output.read_bytes(), original)

    def test_v1_frozen_manifest_remains_readable(self):
        data = fixture()
        start = int(datetime.now(timezone.utc).timestamp() // evo.DAY + 1)*evo.DAY
        frozen = evo.propose(data,START,CUTOFF,start,start+63*evo.DAY)
        frozen.pop("manifest_sha256")
        frozen["version"] = evo.LEGACY_VERSION
        frozen["candidates"] = [r for r in frozen["candidates"] if r["policy"]["strategy"] in evo.LEGACY_STRATEGIES
                                and r["generation"] != 3]
        valid_ids = {r["id"] for r in frozen["candidates"]}
        frozen["finalists"] = [i for i in frozen["finalists"] if i in valid_ids]
        frozen["trials"] = len(frozen["candidates"])
        frozen["manifest_sha256"] = evo.digest(frozen)
        body, policies = evo.load_frozen(frozen)
        self.assertEqual(body["version"],evo.LEGACY_VERSION)


if __name__ == "__main__":
    unittest.main()
