"""Regression fixtures for the isolated ATLAS strategy lab; artificial data."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from atlas.learning import evolution as e

START = 1704067200  # 2024-01-01 UTC
CUTOFF = START + 15 * e.DAY
VALIDATION_START = START + 16 * e.DAY
END = START + 80 * e.DAY

def fixture(days=80):
    signals = []
    for day in range(days):
        for i in range(8):
            for direction in e.DIRECTIONS:
                entry = START + day * e.DAY + 3600 + i * 60
                net = 1.8 if direction == "LONG" else -2.0
                signals.append({
                    "id": f"{day}-{i}-{direction}", "pair": f"PAIR{i % 2}",
                    "strategy": "trend_continuation", "direction": direction,
                    "entry_time": entry, "entry_price": 100,
                    "execution_model_version": 4,
                    "features": {"relative_volume": 1.5 if i % 2 else 1.0,
                                 "return_4h_pct": 1 if direction == "LONG" else -1},
                    "markouts": {str(h): {"exit_time": entry + h * 3600,
                                         "gross_return_pct": net + .62,
                                         "net_return_pct": net} for h in e.HORIZONS},
                })
    return {"updated_utc": START + days * e.DAY, "signals": signals}

def propose(data):
    return e.propose(data, START, CUTOFF, VALIDATION_START, END)

class EvolutionTests(unittest.TestCase):
    def setUp(self):
        self.data = fixture()

    def test_training_does_not_read_future_outcomes(self):
        original = propose(self.data)
        modified = copy.deepcopy(self.data)
        for s in modified["signals"]:
            if s["entry_time"] >= CUTOFF:
                for m in s["markouts"].values():
                    m["net_return_pct"] = -500
        again = propose(modified)
        self.assertEqual(original["candidates"], again["candidates"])
        self.assertEqual(original["finalists"], again["finalists"])
        self.assertTrue(original["finalists"])
        self.assertGreater(original["trials"], len(e.STRATEGIES)*len(e.DIRECTIONS)*len(e.HORIZONS))

    def test_compound_generation_is_bounded_and_audits_immediate_parent(self):
        manifest = propose(self.data)
        combos = [r for r in manifest["candidates"] if r["generation"] == 3]
        self.assertTrue(combos)
        self.assertLessEqual(len(combos), e.MAX_FINALISTS)
        index = {r["id"]:r for r in manifest["candidates"]}
        for row in combos:
            self.assertIn(row["policy"]["rule"], e.COMPOUND_RULES)
            self.assertEqual(index[row["parent"]]["generation"], 2)
            self.assertIn("immediate_parent_development", row)
        e.load_frozen(manifest)
        changed = copy.deepcopy(manifest)
        record=next(r for r in changed["candidates"] if r["generation"]==3)
        record["parent"] = None
        changed["manifest_sha256"] = e.digest({k:v for k,v in changed.items() if k!="manifest_sha256"})
        with self.assertRaisesRegex(ValueError,"compound parent"):
            e.load_frozen(changed)

    def test_combined_rule_can_find_interaction_and_is_still_screened(self):
        for row in self.data["signals"]:
            i = int(row["id"].split("-")[1])
            row["features"]["relative_volume"] = 1.5 if i % 2 == 0 else .5
            row["features"]["return_4h_pct"] = 1 if i % 4 in (0,1) else -1
            net = 4 if row["direction"] == "LONG" and i%4 == 0 else -3
            for mark in row["markouts"].values():
                mark["net_return_pct"] = net
                mark["gross_return_pct"] = net+.2
        manifest=propose(self.data)
        combo=[r for r in manifest["candidates"] if r["generation"]==3 and r["id"] in manifest["finalists"]]
        self.assertTrue(combo)
        result=e.validate(self.data,manifest)
        for row in result["results"]:
            if row["policy"]["rule"] in e.COMPOUND_RULES:
                self.assertIn("immediate_parent_screen",row)
                self.assertEqual(row["status"],"REJECTED_OR_INSUFFICIENT") # retrospective timestamp

    def test_previous_v3_manifest_still_accepts_confluence(self):
        manifest = propose(self.data)
        manifest["version"] = e.CONFLUENCE_VERSION
        manifest["candidates"] = [r for r in manifest["candidates"] if r["generation"] != 3]
        manifest["finalists"] = [r["id"] for r in manifest["candidates"] if r["id"] in manifest["finalists"]]
        manifest["trials"] = len(manifest["candidates"])
        manifest["manifest_sha256"] = e.digest({k:v for k,v in manifest.items() if k!="manifest_sha256"})
        e.load_frozen(manifest)
        self.assertTrue(any(r["policy"]["strategy"]=="confluence_v1" for r in manifest["candidates"]))

    def test_retrospective_manifest_cannot_pass_even_clear_synthetic_edge(self):
        frozen = propose(self.data)
        result = e.validate(self.data, frozen)
        self.assertTrue(result["results"])
        self.assertTrue(all(r["status"] == "REJECTED_OR_INSUFFICIENT" for r in result["results"]))
        self.assertTrue(all("manifest not frozen before validation window" in r["reasons"]
                            for r in result["results"]))
        policy = e.Policy(**next(r["policy"] for r in frozen["candidates"] if r["id"] == frozen["finalists"][0]))
        rows = e.extract(self.data, policy.horizon, VALIDATION_START, END)
        self.assertEqual(e.independent_screen(policy, rows, frozen["trials"])["status"],
                         "PASSES_RESEARCH_SCREEN")
        self.assertEqual({r["id"] for r in result["results"]}, set(frozen["finalists"]))
        self.assertFalse(result["prospective_manifest_timestamp"])

    def test_forward_regime_reversal_rejects_all_finalists(self):
        frozen = propose(self.data)
        for s in self.data["signals"]:
            if s["entry_time"] >= VALIDATION_START:
                for m in s["markouts"].values():
                    m["net_return_pct"] = -4 if s["direction"] == "LONG" else 4
                    m["gross_return_pct"] = m["net_return_pct"] + .62
        result = e.validate(self.data, frozen)
        self.assertTrue(result["results"])
        self.assertTrue(all(r["status"] == "REJECTED_OR_INSUFFICIENT" for r in result["results"]))

    def test_missing_marks_not_treated_as_zero(self):
        frozen = propose(self.data)
        for s in self.data["signals"]:
            if s["entry_time"] >= VALIDATION_START and s["direction"] == "LONG":
                s["markouts"] = {}
        result = e.validate(self.data, frozen)
        self.assertTrue(all("missing validation outcomes" in r["reasons"] for r in result["results"]))

    def test_late_markouts_and_legacy_excluded(self):
        legacy = self.data["signals"][0]
        legacy["execution_model_version"] = 3
        late = self.data["signals"][1]
        late["markouts"]["1"]["exit_time"] += 4 * 3600
        rows = e.extract(self.data, 1, START, CUTOFF)
        self.assertNotIn(legacy["id"], {r.key for r in rows})
        self.assertIsNone(next(r for r in rows if r.key == late["id"]).net)

    def test_purge_period_boundary(self):
        row = copy.deepcopy(self.data["signals"][0])
        row["id"] = "straddles"
        row["entry_time"] = CUTOFF - 3600
        row["markouts"]["24"]["exit_time"] = CUTOFF + 23*3600
        self.data["signals"].append(row)
        rows = e.extract(self.data, 24, START, CUTOFF)
        self.assertNotIn("straddles", {r.key for r in rows})

    def test_duplicate_signal_id_fails_closed(self):
        self.data["signals"].append(copy.deepcopy(self.data["signals"][0]))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            propose(self.data)

    def test_tampered_frozen_manifest_rejected(self):
        frozen = propose(self.data)
        frozen["end"] += e.DAY
        with self.assertRaisesRegex(ValueError, "manifest hash"):
            e.validate(self.data, frozen)

    def test_validation_cannot_run_on_stale_snapshot(self):
        frozen = propose(self.data)
        self.data["updated_utc"] = END - e.DAY
        with self.assertRaisesRegex(ValueError, "predates"):
            e.validate(self.data, frozen)

    def test_proposal_and_screen_leave_source_unchanged(self):
        copy_before = json.dumps(self.data, sort_keys=True)
        e.validate(self.data, propose(self.data))
        self.assertEqual(copy_before, json.dumps(self.data, sort_keys=True))

    def test_sparse_development_no_finalists(self):
        data = fixture(2)
        data["updated_utc"] = END
        frozen = propose(data)
        self.assertEqual(frozen["finalists"], [])
        self.assertEqual(frozen["status"], "INSUFFICIENT_OR_NO_EDGE")
        self.assertEqual(e.validate(data, frozen)["status"], "NO_FINALISTS")

    def test_cost_stress_uses_observed_drag_without_credit(self):
        rows = e.extract(self.data, 1, START, CUTOFF)
        self.assertAlmostEqual(rows[0].net - rows[0].stress, .62)
        # Locked positive return that becomes unprofitable under extra drag.
        for s in self.data["signals"]:
            for m in s["markouts"].values():
                m["net_return_pct"] = .1
                m["gross_return_pct"] = .72
        self.assertEqual(propose(self.data)["finalists"], [])

    def test_forward_pass_is_never_an_order_or_promotion(self):
        result = e.validate(self.data, propose(self.data))
        self.assertEqual(result["mode"], "paper_research_only")
        self.assertNotIn("orders", result)
        self.assertTrue(all(r["status"] in ("PASSES_RESEARCH_SCREEN", "REJECTED_OR_INSUFFICIENT")
                            for r in result["results"]))

    def test_new_reports_cannot_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "manifest.json"
            e.write_new(path, {"a": 1})
            with self.assertRaises(FileExistsError):
                e.write_new(path, {"a": 2})
            self.assertEqual(json.loads(path.read_text()), {"a": 1})

    def test_compatible_with_real_live_research_markout_schema(self):
        from atlas.strategies import discovery as live_research
        state = live_research.fresh_state()
        signal = {"id": "schema-check", "strategy": "trend_continuation",
                  "pair": "PAIR", "direction": "LONG", "features": {}}
        entry = START + 3600 + 1
        self.assertTrue(live_research.enter_at_quote(signal, {"bid": 99.9, "ask": 100.1}, entry))
        bars = [{"time": START + 7200, "open": 100, "high": 105, "low": 99,
                 "close": 104, "volume": 200}]
        live_research.update_outcome(signal, bars)
        state["signals"] = [signal]
        state["updated_utc"] = START + e.DAY
        rows = e.extract(state, 1, START, START + e.DAY)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].net, signal["markouts"]["1"]["net_return_pct"])
        self.assertLess(rows[0].stress, rows[0].net)

    def test_actual_prospective_flag_uses_later_validation_start(self):
        validation_start = int(e.datetime.now(e.timezone.utc).timestamp() // e.DAY + 1) * e.DAY
        end = validation_start + 65 * e.DAY
        frozen = e.propose(self.data, START, CUTOFF, validation_start, end)
        self.data["updated_utc"] = end
        self.assertTrue(e.validate(self.data, frozen)["prospective_manifest_timestamp"])

if __name__ == "__main__":
    unittest.main()
