"""Gated challenger tests use artificial ledger only, not a real promotion."""
import copy
import unittest
from unittest.mock import patch
from atlas.learning import challenger as c
from atlas.learning import evolution as e
from tests.test_evolution_v5 import data, sources, START, CUTOFF, VALIDATION_START, END

class ChallengerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.research=data()
        cls.sources=sources(cls.research)
        cls.manifest=e.propose(cls.sources.fit,START,CUTOFF,VALIDATION_START,END,version=e.EXTENDED_VERSION,
                               development_sources=cls.sources)
        # Synthetic prior registration, not a real forward-validation claim.
        cls.manifest["created_utc"]=e.iso(CUTOFF)
        cls.manifest["manifest_sha256"]=e.digest({k:v for k,v in cls.manifest.items() if k!="manifest_sha256"})
        result=e.validate(cls.research,cls.manifest,development_sources=cls.sources)
        cls.passing=next(r["id"] for r in result["results"] if r["status"]=="PASSES_RESEARCH_SCREEN")
        cls.now=cls.research["updated_utc"]+1

    def account(self):
        return c.start(self.research,self.manifest,self.passing,now=self.now,development_sources=self.sources)

    def signal(self,state,key,entry,detected=None):
        p=state["policy"]
        return {"id":key,"pair":"P","strategy":p["strategy"],"direction":p["direction"],
                "entry_time":entry,"detected_utc":entry-1 if detected is None else detected,
                "signal_time":entry-3601,"entry_price":100,"execution_model_version":4,
                "features":{"relative_volume":2,"return_4h_pct":1},
                "learning_context":{"version":1,"market_ticker":{"as_of_epoch":entry-2,"liquidity":"HIGH"}},
                "markouts":{}}

    def test_168h_forward_pass_requires_review_without_account(self):
        # Exercise the admission boundary with a synthetic passing screen.
        # The real validator and independent family gate have their own tests.
        p=e.Policy("trend_continuation","LONG",168)
        body={"version":e.EXTENDED_VERSION,"end":self.now-1,
              "candidates":[{"id":p.id,"reasons":[]}]}
        overlap={"matched":{"effective_n":9.2},"selected":{"effective_n":8.8},
                 "effective_weekly_blocks":8.8}
        result={"prospective_manifest_timestamp":True,
                "results":[{"id":p.id,"status":"PASSES_RESEARCH_SCREEN",
                            "reasons":[],"validation":{"overlap_adjusted":overlap}}]}
        with patch.object(e,"load_frozen",return_value=(body,[p])), \
                patch.object(e,"validate",return_value=result) as validated:
            with self.assertRaises(c.ReviewRequired) as raised:
                c.start(self.research,self.manifest,p.id,now=self.now,development_sources=self.sources)
        validated.assert_called_once_with(self.research,self.manifest,development_sources=self.sources)
        report=raised.exception.report
        self.assertEqual(report["status"],"REVIEW_REQUIRED_168H")
        self.assertEqual(report["overlap_adjusted"],overlap)
        self.assertNotIn("accounts",report)
        self.assertNotIn("open",report)
        self.assertEqual(report["policy"]["horizon"],168)

    def test_168h_rejected_screen_is_not_reported_as_pass(self):
        p=e.Policy("trend_continuation","LONG",168)
        body={"version":e.EXTENDED_VERSION,"end":self.now-1,
              "candidates":[{"id":p.id,"reasons":[]}]}
        result={"prospective_manifest_timestamp":True,"results":[{"id":p.id,
                "status":"REJECTED_OR_INSUFFICIENT","reasons":["weak overlap"]}]}
        with patch.object(e,"load_frozen",return_value=(body,[p])), patch.object(e,"validate",return_value=result):
            with self.assertRaisesRegex(ValueError,"forward validation did not pass") as raised:
                c.start(self.research,self.manifest,p.id,now=self.now,development_sources=self.sources)
        self.assertNotIsInstance(raised.exception,c.ReviewRequired)

    def test_only_real_recomputed_forward_pass_can_start(self):
        state=self.account()
        self.assertEqual(state["mode"],"isolated_paper_shadow_only")
        self.assertEqual(state["status"],"ACTIVE")
        self.assertEqual(state["accounts"]["baseline"]["equity_usd"],10000)
        with self.assertRaises(ValueError):
            c.start(self.research,self.manifest,"unvalidated",now=self.now,development_sources=self.sources)
        retrospective=copy.deepcopy(self.manifest)
        retrospective["created_utc"]=e.iso(END)
        retrospective["manifest_sha256"]=e.digest({k:v for k,v in retrospective.items() if k!="manifest_sha256"})
        with self.assertRaisesRegex(ValueError,"did not pass"):
            c.start(self.research,retrospective,self.passing,now=self.now,development_sources=self.sources)
        with self.assertRaises(ValueError):
            c.start({"updated_utc":CUTOFF,"signals":[]},self.manifest,self.passing,now=self.now,development_sources=self.sources)

    def test_fresh_entry_then_settlement_no_backfill_or_mutation(self):
        state=self.account();old=copy.deepcopy(state)
        entry=self.now+5
        a=self.signal(state,"new",entry)
        b=self.signal(state,"prior",self.now-10)
        research={"updated_utc":entry+1,"signals":[a,b]}
        original=copy.deepcopy(research)
        opened=c.advance(state,research,now=entry+1)
        self.assertEqual(set(opened["open"]),{"new"})
        self.assertEqual(state,old);self.assertEqual(research,original)
        h=state["policy"]["horizon"]
        a["markouts"][str(h)]={"exit_time":entry+h*3600,"net_return_pct":2}
        research["updated_utc"]=entry+h*3600+1
        settled=c.advance(opened,research,now=research["updated_utc"])
        self.assertFalse(settled["open"])
        self.assertEqual(settled["accounts"]["baseline"]["equity_usd"],10002)
        self.assertEqual(settled["accounts"]["challenger"]["equity_usd"],10002)
        self.assertIn("new",settled["seen"])
        with self.assertRaises(ValueError):
            c.advance(settled,research,now=research["updated_utc"])

    def test_missing_outcome_retires_and_does_not_fabricate_pnl(self):
        state=self.account();entry=self.now+5
        research={"updated_utc":entry+1,"signals":[self.signal(state,"new",entry)]}
        opened=c.advance(state,research,now=entry+1)
        later=entry+(state["policy"]["horizon"]+3)*3600
        research["updated_utc"]=later
        research["signals"].append(self.signal(state,"another",later-1))
        retired=c.advance(opened,research,now=later)
        self.assertEqual(retired["status"],"RETIRED")
        self.assertIn("new",retired["open"])
        self.assertNotIn("another",retired["open"])
        self.assertEqual(retired["accounts"]["challenger"]["equity_usd"],10000)

    def test_predeclared_limits_are_immutable_and_retire(self):
        state=self.account()
        bad=copy.deepcopy(state);bad["limits"]["max_relative_lag_pct_of_start"]=99;c.seal(bad)
        with self.assertRaisesRegex(ValueError,"modified"):
            c.check(bad)
        state["accounts"]["baseline"].update(equity_usd=10200,settlements=30)
        c.risk_check(state,self.now)
        self.assertEqual(state["retired_reason"],"challenger_relative_lag_limit")
        state=self.account()
        state["accounts"]["challenger"]["equity_usd"]=9700
        c.risk_check(state,self.now)
        self.assertEqual(state["retired_reason"],"challenger_realized_drawdown_limit")

    def test_challenger_refuses_missing_or_legacy_development_proof(self):
        with self.assertRaisesRegex(ValueError,"explicit independently pinned"):
            c.start(self.research,self.manifest,self.passing,now=self.now)
        state=self.account()
        wrong_code=copy.deepcopy(state)
        wrong_code["validation_proof"]["development_proof"]["code_sha256"]="wrong"
        c.seal(wrong_code)
        with self.assertRaisesRegex(ValueError,"lacks passing screen"):
            c.check(wrong_code)
        state["validation_proof"].pop("development_proof")
        c.seal(state)
        with self.assertRaisesRegex(ValueError,"lacks passing screen"):
            c.check(state)

    def test_challenger_refuses_resealed_smaller_or_larger_family(self):
        for delta in (-1,1):
            m=copy.deepcopy(self.manifest)
            if delta<0:
                protected=set(m["finalists"])|{r.get("parent") for r in m["candidates"]}
                r=next(r for r in m["candidates"] if r["generation"]==3 and r["id"] not in protected)
                m["candidates"].remove(r)
            else:
                parent=next(r for r in m["candidates"] if r["generation"]==1 and
                            r["policy"]["strategy"]=="confluence_v1")
                p=e.Policy(**parent["policy"])
                candidate=e.Policy(p.strategy,p.direction,p.horizon,"volume_ge_1_25")
                r=copy.deepcopy(parent);r.update(id=candidate.id,policy=e.asdict(candidate),generation=2,parent=parent["id"])
                m["candidates"].append(r)
            m["trials"]+=delta
            m["manifest_sha256"]=e.digest({k:v for k,v in m.items() if k!="manifest_sha256"})
            with self.subTest(delta=delta),self.assertRaisesRegex(ValueError,"exact independently rebuilt family"):
                c.start(self.research,m,self.passing,now=self.now,development_sources=self.sources)
