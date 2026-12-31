import json
from unittest import TestCase
from atlas import recovery
from atlas.cycle import STAGES, public_preflight
from atlas.health import inspect
from tests import test_atlas_cycle as fixtures
from tests.test_health import fresh, T

class RecoveryTests(TestCase):
    def setUp(self):
        self.f=fixtures.CycleTest()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
    def test_failed_producer_blocks_dependents_but_preserves_other_outputs(self):
        def runner(root, stage):
            if stage=="discovery":
                # Failed scratch write is never passed on to another stage.
                (root/"market_discovery_state.json").write_text("{}")
                raise RuntimeError("injected")
            return self.f.runner(root,stage)
        out=self.f.root/"diagnostics"
        result=recovery.diagnose(self.f.archive,self.f.seed,out,runner=runner,
              preflight=lambda: public_preflight(self.f.feed),mode="synthetic-fixture")
        self.assertEqual(result["status"],"DEGRADED")
        self.assertEqual(result["departments"]["discovery"]["status"],"FAILED")
        for stage in ("independent","coordination","learning"):
            self.assertEqual(result["departments"][stage]["status"],"BLOCKED")
        for stage in ("paper","news","challenge"):
            self.assertEqual(result["departments"][stage]["status"],"OBSERVED")
            self.assertTrue(result["departments"][stage]["outputs_sha256"])
        self.assertFalse((out/"discovery").exists())
        self.assertEqual(self.f.archive.read(self.f.seed,"market_discovery_state.json"),
                         (self.f.source/"market_discovery_state.json").read_bytes())
        self.assertEqual(self.f.archive.db.execute("SELECT COUNT(*) FROM cycle_heads").fetchone()[0],0)
        self.assertFalse(result["can_publish_account_state"])
        self.assertEqual(json.loads((out/"department-report.json").read_text()),result)
    def test_preflight_failure_blocks_all_and_does_not_run_scanner(self):
        def fail(): raise RuntimeError("unavailable")
        result=recovery.diagnose(self.f.archive,self.f.seed,self.f.root/"blocked",
                runner=lambda *a:self.fail("must not run"),preflight=fail,mode="synthetic-fixture")
        self.assertTrue(all(row["status"]=="BLOCKED" for row in result["departments"].values()))
    def test_health_reports_diagnostic_failures_without_clearing_production(self):
        r={"mode":"isolated_paper_department_diagnostics","source_mode":"public-shadow",
           "can_publish_account_state":False,"completed_epoch":T,
           "departments":{s:{"status":"OBSERVED"} for s in STAGES}}
        r["departments"]["discovery"]["status"]="FAILED"
        r["departments"]["independent"]["status"]="BLOCKED"
        s=fresh();s["research"]["updated_utc"]=T-10000
        issues=inspect(s,T,expected_slot=T-3600,department_report=r)
        self.assertIn("research:MISSED_SCAN",issues)
        self.assertIn("diagnostic_discovery:DEPARTMENT_FAILED",issues)
        self.assertIn("diagnostic_independent:DEPENDENCY_BLOCKED",issues)
        r["source_mode"]="synthetic-fixture"
        self.assertIn("diagnostic:INVALID_INPUT",inspect(s,T,department_report=r))
