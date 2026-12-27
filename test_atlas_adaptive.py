import copy
import unittest
from atlas.learning import adaptive as a
from atlas.learning.evolution import DAY

D=20000*DAY

def signal(key,entry,net=None,*,direction="LONG",volume=2,momentum=1):
    return {"id":key,"pair":"SOLUSD","strategy":"hourly_impulse","direction":direction,
            "execution_model_version":4,"entry_time":entry,"entry_price":100,
            "signal_time":entry-3600,"detected_utc":entry,"features":{"relative_volume":volume,"return_4h_pct":momentum},
            "markouts":{} if net is None else {"4":{"net_return_pct":net,"gross_return_pct":net+0.2,"exit_time":entry+4*3600}}}

def history():
    return [signal(f"{d}-{i}",D+d*DAY+3600+i,1 if i<6 else -1,volume=2 if i<6 else 0.7)
            for d in range(6) for i in range(12)]

class AdaptiveTest(unittest.TestCase):
    def test_past_only_and_positive_group(self):
        cutoff=D+6*DAY
        past=history()
        future=signal("future",cutoff+60,100)
        research={"updated_utc":cutoff+DAY,"signals":past+[future]}
        model=a.fit(research,cutoff)
        self.assertEqual(model,a.fit({"updated_utc":cutoff+DAY,"signals":past},cutoff))
        self.assertTrue(a.predict(model,"hourly_impulse","LONG",2,1)["selected"])
        self.assertFalse(a.predict(model,"hourly_impulse","LONG",0.7,1)["selected"])
        self.assertFalse(a.predict(model,"hourly_impulse","SHORT",2,None)["selected"])

    def test_prospective_freeze_score_once_and_no_retroactive_prediction(self):
        t=D+6*DAY+3600
        new=signal("new",t-60)
        already=signal("already",t-60,1)
        research={"updated_utc":t,"signals":history()+[new,already]}
        state=a.advance(research,now=t)
        self.assertEqual(set(state["predictions"]),{"new"})
        self.assertTrue(state["predictions"]["new"]["selected"])
        self.assertEqual(state["counts"]["pending"],1)
        completed=signal("new",t-60,1)
        later=t+4*3600
        updated=a.advance({"updated_utc":later,"signals":history()+[completed,already]},state,now=later)
        self.assertEqual(updated["predictions"],state["predictions"])
        self.assertEqual(updated["counts"]["completed"],1)
        self.assertEqual(updated["outcomes"]["new"]["net_pct"],1)
        self.assertEqual(a.advance({"updated_utc":later,"signals":history()+[completed,already]},updated,now=later),updated)
        tampered=copy.deepcopy(updated);tampered["predictions"]["new"]["selected"]=False
        with self.assertRaises(ValueError):a.advance(research,tampered,now=t)

    def test_stale_and_missing_are_not_success(self):
        t=D+6*DAY+3600
        s=signal("new",t-30)
        state=a.advance({"updated_utc":t,"signals":history()+[s]},now=t)
        late=t+7*3600
        out=a.advance({"updated_utc":late,"signals":history()+[s]},state,now=late)
        self.assertEqual(out["counts"]["missing"],1)
        self.assertEqual(out["comparison"]["metrics"]["coverage"],0)
        stale=a.advance({"updated_utc":t,"signals":history()+[s]},now=late)
        self.assertEqual(stale["counts"] if "counts" in stale else len(stale["predictions"]),0)

    def test_walk_forward_no_future_training_and_separate_mode(self):
        end=D+8*DAY
        research={"updated_utc":end,"signals":history()+[signal("new",D+6*DAY+3600,1)]}
        report=a.walk_forward(research,D+6*DAY,end)
        self.assertEqual(report["mode"],"retrospective_walk_forward_only")
        self.assertEqual(report["models"][0]["cutoff"],D+6*DAY)
        self.assertEqual(report["comparison"]["metrics"]["completed"],1)
        self.assertEqual(report["comparison"]["screen"],"REJECTED_OR_INSUFFICIENT")
if __name__=="__main__":unittest.main()
