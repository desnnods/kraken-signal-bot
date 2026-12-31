import copy
import unittest
from unittest.mock import patch
from atlas.learning import evolution as e, alert_priority as ap
from atlas.strategies.discovery import MIN_OPPORTUNITY_ALERT_SCORE as MIN

class AlertPriorityTests(unittest.TestCase):
    def setUp(self):
        self.now=20000000
        def row(sid, strategy, score, version=4, status="PENDING"):
            return {"id":sid,"strategy":strategy,"direction":"LONG","pair":"P",
                    "alert_status":status,"alert_score":score,"entry_price":100,
                    "detected_utc":e.iso(self.now-60),"entry_time":self.now-59,
                    "execution_model_version":version,"features":{}}
        self.s={"updated_utc":self.now,"signals":[row("baseline","hourly_impulse",MIN+.1),
                row("boost","trend_continuation",MIN),row("old_model","trend_continuation",MIN,3),
                row("skipped","trend_continuation",MIN-1),row("filtered","trend_continuation",MIN,status="OBSERVATION_ONLY")]}
        self.manifest={"version":e.EXTENDED_VERSION}
        self.p=e.Policy("trend_continuation","LONG",24,"all")
        self.screen={"prospective_manifest_timestamp":True,"end":self.now-100,
            "results":[{"policy":e.asdict(self.p),"id":self.p.id,"status":"PASSES_RESEARCH_SCREEN","reasons":[],
            "validation":{"overlap_adjusted":{"effective_weekly_blocks":float(e.MIN_VALIDATION_WEEKS)}}}]}
    def test_no_proof_neutral_and_no_mutation(self):
        original=copy.deepcopy(self.s)
        r=ap.rank(self.s,now=self.now)
        self.assertEqual(r["baseline_order"],r["shadow_order"])
        self.assertEqual(self.s,original)
        with patch.object(e,"validate",side_effect=ValueError("family mismatch")):
            r=ap.rank(self.s,self.manifest,now=self.now)
            self.assertEqual(r["status"],"REJECTED_EVIDENCE")
            self.assertEqual(r["baseline_order"],r["shadow_order"])
    def test_validated_24h_only_bounded_rank_and_no_suppression(self):
        # Mock only the independent validator boundary; its real gate is
        # separately exercised by existing evolution regression tests.
        with patch.object(e,"validate",return_value=self.screen) as v:
            result=ap.rank(self.s,self.manifest,development_sources="provided",now=self.now)
        v.assert_called_once_with(self.s,self.manifest,development_sources="provided")
        self.assertEqual(result["baseline_order"],["baseline","boost","old_model"])
        self.assertEqual(result["shadow_order"],["boost","baseline","old_model"])
        self.assertEqual(set(result["baseline_order"]),set(result["shadow_order"]))
        self.assertEqual(result["alerts"][1]["shadow_score"],MIN+ap.UPLIFT)
    def test_weak_overlap_and_long_horizon_are_neutral(self):
        for horizon, blocks in ((24,e.MIN_VALIDATION_WEEKS-1),(168,e.MIN_VALIDATION_WEEKS)):
            p=e.Policy("trend_continuation","LONG",horizon)
            self.screen["results"][0].update(policy=e.asdict(p),id=p.id)
            self.screen["results"][0]["validation"]["overlap_adjusted"]["effective_weekly_blocks"]=blocks
            with patch.object(e,"validate",return_value=self.screen):
                result=ap.rank(self.s,self.manifest,now=self.now)
            self.assertEqual(result["baseline_order"],result["shadow_order"])
    def test_future_and_prevalidation_inputs_fail_closed(self):
        self.screen["end"]=self.now-30
        with patch.object(e,"validate",return_value=self.screen):
            result=ap.rank(self.s,self.manifest,now=self.now)
        self.assertEqual(result["baseline_order"],result["shadow_order"])
        with self.assertRaises(ValueError):
            ap.rank(self.s,now=self.now-1)
