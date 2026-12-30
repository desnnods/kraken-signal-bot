"""Gated challenger tests use artificial ledger only, not a real promotion."""
import copy
import unittest
from atlas.learning import challenger as c
from atlas.learning import evolution as e
from tests.test_evolution_v5 import data, START, CUTOFF, VALIDATION_START, END

class ChallengerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.research=data()
        development={"updated_utc":CUTOFF,"signals":[s for s in cls.research["signals"] if s["entry_time"]<CUTOFF]}
        cls.manifest=e.propose(development,START,CUTOFF,VALIDATION_START,END,version=e.EXTENDED_VERSION)
        # Synthetic prior registration, not a real forward-validation claim.
        cls.manifest["created_utc"]=e.iso(CUTOFF)
        cls.manifest["manifest_sha256"]=e.digest({k:v for k,v in cls.manifest.items() if k!="manifest_sha256"})
        result=e.validate(cls.research,cls.manifest)
        cls.passing=next(r["id"] for r in result["results"] if r["status"]=="PASSES_RESEARCH_SCREEN")
        cls.now=cls.research["updated_utc"]+1

    def account(self):
        return c.start(self.research,self.manifest,self.passing,now=self.now)

    def signal(self,state,key,entry,detected=None):
        p=state["policy"]
        return {"id":key,"pair":"P","strategy":p["strategy"],"direction":p["direction"],
                "entry_time":entry,"detected_utc":entry-1 if detected is None else detected,
                "signal_time":entry-3601,"entry_price":100,"execution_model_version":4,
                "features":{"relative_volume":2,"return_4h_pct":1},
                "learning_context":{"version":1,"market_ticker":{"as_of_epoch":entry-2,"liquidity":"HIGH"}},
                "markouts":{}}

    def test_only_real_recomputed_forward_pass_can_start(self):
        state=self.account()
        self.assertEqual(state["mode"],"isolated_paper_shadow_only")
        self.assertEqual(state["status"],"ACTIVE")
        self.assertEqual(state["accounts"]["baseline"]["equity_usd"],10000)
        with self.assertRaises(ValueError):
            c.start(self.research,self.manifest,"unvalidated",now=self.now)
        retrospective=copy.deepcopy(self.manifest)
        retrospective["created_utc"]=e.iso(END)
        retrospective["manifest_sha256"]=e.digest({k:v for k,v in retrospective.items() if k!="manifest_sha256"})
        with self.assertRaisesRegex(ValueError,"did not pass"):
            c.start(self.research,retrospective,self.passing,now=self.now)
        with self.assertRaises(ValueError):
            c.start({"updated_utc":CUTOFF,"signals":[]},self.manifest,self.passing,now=self.now)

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
