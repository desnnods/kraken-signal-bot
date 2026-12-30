import copy
from unittest import TestCase
from atlas.learning import decision, register, policy
from atlas.execution import account_risk as risk
from atlas.identity import freeze
from tests.test_signal_identity import signal,T

class DecisionSessionTests(TestCase):
    def make(self):
        return decision.Session(risk.create("isolated-decision",T),register.empty())
    def new(self):
        s=signal();s["entry_time"]=None;s["entry_price"]=None;s["identity"]=freeze(s)
        s["shadow_decision"]=policy.decide(s,{},None,T+1)
        return s
    def test_no_validated_strategy_is_logged_and_not_filled(self):
        d=self.make();s=self.new()
        original=copy.deepcopy(s)
        row=d.decide(s,T+1);self.assertEqual(row["reason"],"NO_VALIDATED_PAPER_STRATEGY")
        d.execute(s,T+1)
        self.assertEqual(d.account["open"],{});self.assertEqual(s,original)
        self.assertEqual(d.execution_results[s["id"]]["status"],"SKIPPED")
        s.update(entry_time=T+1,entry_price=100,markouts={"4":{"signal_id":s["id"],"exit_time":T+1+14400,"net_return_pct":1}})
        d.reconcile({"signals":[s]},T+1+14400)
        self.assertEqual(d.outcomes[s["id"]]["classification"],"SKIPPED_COUNTERFACTUAL")
        cp=d.checkpoint();restored=decision.Session(d.account,d.registry,previous=cp)
        self.assertEqual(restored.checkpoint(),cp)
    def test_no_post_quote_decision_and_repeat(self):
        d=self.make();s=self.new();d.decide(s,T+1)
        with self.assertRaises(ValueError):d.decide(s,T+1)
        s=self.new();s["entry_price"]=100
        with self.assertRaises(ValueError):self.make().decide(s,T+1)
    def test_session_error_fails_closed(self):
        d=self.make();d.errors.append("ValueError")
        row=d.decide(self.new(),T+1)
        self.assertEqual(row["reason"],"SESSION_FAILURE")
    def test_synthetic_validated_select_risk_fill_and_settlement(self):
        from tests.test_strategy_register import RegisterTests
        from tests.test_strategy_evolution import CUTOFF, END
        RegisterTests.setUpClass()
        v=RegisterTests
        reg,key=register.register(register.empty(),v.policy,"synthetic-v1",CUTOFF)
        reg=register.promote(reg,key,v.data,v.manifest,END)
        d=decision.Session(risk.create("isolated-decision",T),reg)
        s=self.new();s["shadow_decision"]=policy.sealed({"signal_id":s["id"],"action":"SELECT",
            "decision_epoch":T+1,"reason":"synthetic verified specialist evidence"})
        row=d.decide(s,T+1);self.assertEqual(row["action"],"SELECT")
        d.observe_quote("XBTUSD",{"bid":99,"ask":100},T+2)
        s.update(entry_time=T+2,entry_price=100*(1+risk.SLIPPAGE_PER_SIDE))
        d.execute(s,T+2)
        self.assertEqual(d.execution_results[s["id"]]["status"],"ENTERED_PAPER")
        h=row["horizon"];s["markouts"][str(h)]={"signal_id":s["id"],"exit_time":T+2+h*3600,"net_return_pct":1}
        d.reconcile({"signals":[s]},T+2+h*3600)
        self.assertEqual(d.account["realized_equity_usd"],10001)
        self.assertEqual(d.outcomes[s["id"]]["classification"],"PAPER_SETTLED")
