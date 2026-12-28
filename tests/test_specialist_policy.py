"""Synthetic causal handoff tests; no market orders, no claimed trading edge."""
import copy
import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from atlas.learning import policy
from atlas.learning import evolution as evo
from atlas.strategies import discovery as scanner

DAY = evo.DAY

def history(cutoff, reverse=False, days=6):
    """Both directions; opposite volume and board evidence on six UTC days."""
    signals, boards = [], {}
    for day in range(1, days+1):
        for direction in ("LONG", "SHORT"):
            for i in range(12):
                good = i < 6
                entry = cutoff-day*DAY+3600+i*3600
                pair = "GOODUSD" if good else "BADUSD"
                signed = 1 if direction=="LONG" else -1
                net = 2 if good != reverse else -2
                s = {"id": f"{cutoff}-{day}-{direction}-{i}", "pair":pair, "strategy":"hourly_impulse",
                     "direction":direction, "execution_model_version":4,
                     "entry_time":entry, "entry_price":100, "signal_time":entry-3600,
                     "detected_utc":entry, "features":{"relative_volume":2 if good else .5,
                         "return_4h_pct":signed*(1 if good else 4)},
                     "markouts":{"4":{"net_return_pct":net,"gross_return_pct":net+.2,
                                      "exit_time":entry+4*3600}}}
                signals.append(s)
                # Same directional-neutral board value per good market is positive;
                # a distinct value identifies negative training rows.
                boards[f"{pair}:{entry-3600}"] = {"candle_time":entry-3600,
                    "readings":{"adx":{"bias":"TRENDING" if good else "RANGING"}}}
    return {"updated_utc":cutoff+60, "signals":signals, "candle_board":boards}

def candidate(name, now, good, direction="LONG"):
    signed=1 if direction=="LONG" else -1
    s={"id":name,"pair":"GOODUSD" if good else "BADUSD","strategy":"hourly_impulse",
       "direction":direction,"signal_time":int(now//3600)*3600-3600,"detected_utc":now,
       "features":{"relative_volume":2 if good else .5,"return_4h_pct":signed*(1 if good else 4)},
       "entry_time":None,"entry_price":None,"markouts":{},"execution_model_version":4}
    board={"candle_time":s["signal_time"],"readings":{"adx":{"bias":"TRENDING" if good else "RANGING"}}}
    return s,board

class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.cutoff=20000*DAY
        self.now=self.cutoff+90
        self.source=history(self.cutoff)
        self.state=policy.publish(self.source,now=self.now-10)
        self.active=policy.current({"specialist_policy":self.state})

    def test_frozen_smoke_waits_then_scores_exact_original_quote(self):
        s,b=candidate("smoke",self.now,False)
        s["shadow_decision"]=policy.decide(s,b,self.active,self.now)
        scanner.enter_at_quote(s,{"ask":100.1,"bid":99.9,"last":100},self.now+1)
        record=policy.sealed({"mode":"bounded_real_public_shadow_prospective_decisions_only",
            "source_commit":"a"*40,"policy_archive":self.state,"signal_records":[s]})
        with patch("atlas.intelligence.market_data.public_market") as fetch:
            result=policy.score_frozen_smoke(record,now=self.now+3600)
            self.assertEqual(result["status"],"NOT_DUE")
            fetch.assert_not_called()
        due=result["due_epoch"]
        current=int(due//3600)*3600
        def feed(endpoint,params):
            self.assertEqual(endpoint,"OHLC")
            return {params["pair"]:[[current-(7-i)*3600,100,104,96,103,103,200,10]
                                      for i in range(8)],"last":current}
        result=policy.score_frozen_smoke(record,now=due+15,feed=feed)
        self.assertEqual(result["status"],"OUTCOMES_EVALUATED")
        self.assertEqual(result["evaluation"]["counts"]["matched_outcomes"],1)
        self.assertEqual(result["evaluation"]["counts"]["ABSTAIN"],1)
        self.assertEqual(result["outcomes"][0]["decision_sha256"],s["shadow_decision"]["sha256"])
        self.assertFalse(s["markouts"])
        bad=copy.deepcopy(record);bad["signal_records"][0]["entry_price"]=999
        with self.assertRaises(ValueError):
            policy.score_frozen_smoke(bad,now=due+15,feed=feed)

    def test_learned_departments_select_and_abstain_long_and_short(self):
        for side in ("LONG","SHORT"):
            for good in (True,False):
                s,b=candidate(f"{side}-{good}",self.now,good,side)
                d=policy.decide(s,b,self.active,self.now)
                self.assertEqual(d["action"],"SELECT" if good else "ABSTAIN")
                self.assertEqual(set(d["specialist_scores"]),{"strategy.v1","indicators.v1"})
                self.assertNotIn("market_news.v1",d["specialist_scores"])
                self.assertNotIn("execution_risk.v1",d["specialist_scores"])

    def test_outcome_learning_actually_changes_later_decision(self):
        good,b=candidate("first",self.now,True)
        first=policy.decide(good,b,self.active,self.now)
        self.assertEqual(first["action"],"SELECT")
        # A later training window with reversed matured outcomes changes the
        # model. Neither the old model nor its old decision may change.
        next_cutoff=self.cutoff+14*DAY
        later=history(next_cutoff,reverse=True,days=12)
        later["signals"]=self.source["signals"]+later["signals"]
        later["candle_board"]={**self.source["candle_board"],**later["candle_board"]}
        fresh=policy.publish(later,self.state,now=next_cutoff+80)
        nxt,b=candidate("next",next_cutoff+90,True)
        second=policy.decide(nxt,b,policy.current({"specialist_policy":fresh}),next_cutoff+90)
        self.assertEqual(second["action"],"ABSTAIN")
        self.assertNotEqual(first["model_sha256"],second["model_sha256"])
        self.assertEqual(fresh["models"][first["model_sha256"]],self.state["models"][first["model_sha256"]])
        self.assertEqual(first["action"],"SELECT")

    def test_daily_model_frozen_and_stale_fail_closed(self):
        changed=history(self.cutoff,reverse=True)
        changed["updated_utc"]=self.cutoff+120
        new=policy.publish(changed,self.state,now=self.cutoff+121)
        self.assertEqual(new["models"],self.state["models"])
        s,b=candidate("stale",self.now+policy.MAX_SOURCE_AGE+1,True)
        self.assertEqual(policy.decide(s,b,self.active,self.now+policy.MAX_SOURCE_AGE+1)["action"],"UNAVAILABLE")
        s,b=candidate("future",self.now-20,True)
        self.assertEqual(policy.decide(s,b,self.active,self.now-20)["action"],"UNAVAILABLE")

    def test_future_outcome_cannot_affect_frozen_model(self):
        altered=copy.deepcopy(self.source)
        s,b=candidate("future",self.now,True)
        s.update(entry_time=self.now,entry_price=100,markouts={"4":{"net_return_pct":999,
            "gross_return_pct":999,"exit_time":self.now+4*3600}})
        altered["signals"].append(s)
        self.assertEqual(policy.fit(altered,self.cutoff),policy.fit(self.source,self.cutoff))

    def test_real_scanner_handoff_before_quote_and_matched_outcomes(self):
        # Enter the existing scanner with actual learned output; fixtures only
        # replace external feeds, not the policy, decision or accounting code.
        now=int(time.time())
        cutoff=int(now//DAY)*DAY
        source=history(cutoff)
        source["updated_utc"]=now-60
        learned=policy.publish(source,now=now-30)
        state=scanner.fresh_state()
        markets=[{"pair":p,"base":p,"altname":p} for p in ("GOODUSD","BADUSD")]
        events=[]
        from tests.test_atlas_cleanup import synthetic_bars
        bars=synthetic_bars()
        last=int(now//3600)*3600-3600
        for i,b in enumerate(bars):b["time"]=last-(len(bars)-1-i)*3600
        evidence=lambda good: {"relative_volume":2 if good else .5,"return_4h_pct":1 if good else 4}
        features=iter([evidence(True),evidence(False)])
        board_values=iter([{"candle_time":last,"readings":{"adx":{"bias":"TRENDING"}}},
                           {"candle_time":last,"readings":{"adx":{"bias":"RANGING"}}}])
        original_decide=policy.decide
        def decide(*args,**kwargs):
            result=original_decide(*args,**kwargs)
            events.append(("decision",result["action"]))
            return result
        def quote(pair):
            events.append(("quote",pair))
            return {"bid":99.99,"ask":100.01,"last":100}
        def context(path):
            return {"specialist_policy":learned} if path=="learning_feedback_state.json" else {}
        with TemporaryDirectory() as folder, patch.object(scanner,"STATE_PATH",Path(folder)/"research.json"),\
             patch.object(scanner,"load_state",return_value=state),patch.object(scanner,"read_context",side_effect=context),\
             patch.object(scanner.bot,"get_universe",return_value=markets),patch.object(scanner,"hourly_bars",return_value=bars),\
             patch.object(scanner,"calc_features",side_effect=lambda _:next(features)),\
             patch.object(scanner,"candle_board",side_effect=lambda *a,**k:next(board_values)),\
             patch.object(scanner.confluence,"evaluate",return_value=None),\
             patch.object(scanner,"discover",return_value=[("hourly_impulse","LONG","fixture")]),\
             patch.object(scanner,"ticker_quote",side_effect=quote),patch.object(scanner.time,"sleep"),\
             patch.object(scanner,"dispatch_research_alerts",return_value={"sent":0}),\
             patch.object(policy,"decide",side_effect=decide):
            scanner.run(prefetch_workers=2)
            saved=scanner.read_research(Path(folder)/"research.json")
            self.assertEqual(len(saved["signals"]),2)
        self.assertEqual(events,[("decision","SELECT"),("quote","GOODUSD"),("decision","ABSTAIN"),("quote","BADUSD")])
        good,bad=state["signals"]
        self.assertIsNotNone(good["entry_price"])
        self.assertIsNotNone(bad["entry_price"])
        self.assertEqual(good["shadow_entry"]["status"],"ENTERED_PAPER")
        self.assertNotIn("shadow_entry",bad)
        # Actual outcome function estimates both sides with the same cost model.
        for s in (good,bad):
            entry=s["entry_time"]
            start=(int(entry//3600)+1)*3600
            mark=103 if s is good else 97
            candles=[{"time":start+i*3600,"open":100,"high":max(100,mark),"low":min(100,mark),"close":mark}
                     for i in range(4)]
            scanner.update_outcome(s,candles)
        state["updated_utc"]=now+5*3600
        report=policy.evaluate(state,learned)
        self.assertEqual(report["counts"]["paper_entries"],1)
        self.assertEqual(report["counts"]["matched_outcomes"],2)
        self.assertEqual(report["counts"]["selected_completed"],1)
        self.assertGreater(report["comparison"]["metrics"]["stress_delta_pct"],0)
        self.assertEqual(report["comparison"]["screen"],"REJECTED_OR_INSUFFICIENT")
        # Tampering must not turn a rejected decision into a selected trade.
        bad["shadow_decision"]["action"]="SELECT"
        with self.assertRaises(ValueError):policy.evaluate(state,learned)

    def test_bootstrap_from_prior_checkpoint_and_resume_without_retraining(self):
        from atlas.cycle import bootstrap_policy
        now=int(time.time())
        source=history(int(now//DAY)*DAY)
        source["updated_utc"]=now-60
        with TemporaryDirectory() as folder:
            root=Path(folder)
            source_path=root/"live_research_state.json"
            feedback_path=root/"learning_feedback_state.json"
            source_path.write_text(json.dumps(source))
            source_bytes=source_path.read_bytes()
            feedback_path.write_text(json.dumps({"history":[{"old":"preserved"}]}))
            result=bootstrap_policy(root)
            self.assertEqual(result["status"],"BOOTSTRAPPED_FROM_PARENT_RESEARCH")
            saved=json.loads(feedback_path.read_text())
            self.assertEqual(saved["history"],[{"old":"preserved"}])
            self.assertEqual(source_path.read_bytes(),source_bytes)
            self.assertEqual(result["publication_sha256"],saved["specialist_policy"]["latest"])
            before=feedback_path.read_bytes()
            self.assertEqual(bootstrap_policy(root)["status"],"RESUMED_PRIOR_POLICY")
            self.assertEqual(feedback_path.read_bytes(),before)

    def test_existing_decisions_and_models_cannot_be_rewritten_by_cycle(self):
        from atlas.cycle import validate_transition
        s,b=candidate("old",self.now,True)
        s["shadow_decision"]=policy.decide(s,b,self.active,self.now)
        before={"updated_utc":self.now,"signals":[s],"candle_board":{}}
        after=copy.deepcopy(before)
        after["updated_utc"]=self.now+1
        after["signals"][0]["shadow_decision"]["action"]="ABSTAIN"
        with self.assertRaises(ValueError):
            validate_transition("independent",before,after)
        before={"generated_utc":self.now,"specialist_policy":self.state}
        after=copy.deepcopy(before)
        after["generated_utc"]=self.now+1
        after["specialist_policy"]["models"].clear()
        with self.assertRaises(ValueError):
            validate_transition("learning",before,after)

    def test_expired_fill_not_selected_and_missing_marks_not_invented(self):
        s,b=candidate("late",self.now,True)
        s["shadow_decision"]=policy.decide(s,b,self.active,self.now)
        s.update(entry_time=self.now+policy.MAX_ENTRY_DELAY+1,entry_price=100)
        policy.record_fill(s)
        self.assertEqual(s["shadow_entry"]["status"],"EXPIRED_OR_INVALID")
        report=policy.evaluate({"signals":[s],"updated_utc":self.now+8*3600},self.state)
        self.assertEqual(report["counts"]["selected_no_valid_fill"],1)
        self.assertEqual(report["counts"]["missing_or_invalid_outcomes"],1)
        self.assertEqual(report["comparison"]["metrics"]["completed"],0)
        self.assertEqual(report["comparison"]["metrics"]["selected"],0)

if __name__=="__main__":unittest.main()
