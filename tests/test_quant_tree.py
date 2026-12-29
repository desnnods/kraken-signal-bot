"""Isolated tree research; optional estimator dependency is not production."""
import copy
import importlib.util
import unittest
from atlas.learning import quant_tree as qt, evolution as evo

T = 1700006400 // evo.DAY * evo.DAY

def fixture():
    rows = []
    for day in range(8):
        for i in range(120):
            entry = T+day*evo.DAY+3600+i*60
            direction = "LONG" if i%2 == 0 else "SHORT"
            good = i//2%2 == 0
            net = 2 if good else -1
            rows.append({"id":f"{day}:{i}", "pair":f"P{i%8}", "strategy":"trend_continuation",
                 "direction":direction,"signal_time":entry-3600,"detected_utc":entry,"entry_time":entry,
                 "entry_price":100,"execution_model_version":4,"features":{"relative_volume":2 if good else .5,
                 "return_4h_pct":1 if direction=="LONG" else -1},
                 "markouts":{"4":{"exit_time":entry+14400,"net_return_pct":net,"gross_return_pct":net+.1}}})
    return {"updated_utc":T+8*evo.DAY,"signals":rows}

class QuantTreeTests(unittest.TestCase):
    def test_feature_vector_excludes_outcomes_and_handles_missing(self):
        s=fixture()["signals"][0]
        v=qt.vector(s);self.assertIsNotNone(v)
        s["markouts"]["4"]["net_return_pct"]=999
        s["entry_price"]=999
        self.assertEqual(qt.vector(s),v)
        s["features"]["relative_volume"]=None
        self.assertIsNone(qt.vector(s))

    def test_weights_balance_pair_days(self):
        from types import SimpleNamespace
        rows=[SimpleNamespace(day=1,pair="A")]*10+[SimpleNamespace(day=1,pair="B"),
               SimpleNamespace(day=2,pair="C")]
        w=qt.weights(rows)
        self.assertAlmostEqual(sum(w[:10]),w[10])
        self.assertAlmostEqual(sum(w[:11]),w[11])

    @unittest.skipUnless(importlib.util.find_spec("sklearn"),"optional research dependency")
    def test_walk_forward_no_future_labels_and_unchanged_source(self):
        r=fixture()
        original=copy.deepcopy(r)
        start,end=T+7*evo.DAY,T+8*evo.DAY
        first=qt.walk_forward(r,start,end)
        self.assertEqual(r,original)
        self.assertTrue(all(w["status"]=="HISTORICAL_SCORED" for w in first["windows"]))
        self.assertTrue(all(w["selected"]>0 for w in first["windows"]))
        self.assertEqual(first["comparison"]["metrics"]["eligible"],120)
        for s in r["signals"]:
            if s["entry_time"]>=start:
                s["markouts"]["4"]["net_return_pct"]=-5
                s["markouts"]["4"]["gross_return_pct"]=-4.9
        second=qt.walk_forward(r,start,end)
        for a,b in zip(first["windows"],second["windows"]):
            self.assertEqual(a["calibration_payoffs"],b["calibration_payoffs"])
            self.assertEqual(a["top_ranked_examples"],b["top_ranked_examples"])
            self.assertEqual(a["selected"],b["selected"])
        self.assertNotEqual(first["comparison"]["metrics"]["selected_mean_net_pct"],
                            second["comparison"]["metrics"]["selected_mean_net_pct"])

    @unittest.skipUnless(importlib.util.find_spec("sklearn"),"optional research dependency")
    def test_insufficient_data_abstains_and_keeps_baseline(self):
        r=fixture()
        result=qt.walk_forward(r,T,T+evo.DAY)
        self.assertTrue(all(w["status"]=="INSUFFICIENT_TRAINING_OR_CALIBRATION" for w in result["windows"]))
        self.assertEqual(result["comparison"]["metrics"]["eligible"],120)
        self.assertEqual(result["comparison"]["metrics"]["selected"],0)
