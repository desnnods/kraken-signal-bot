import json
import random
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from atlas.learning import adapters as learning
from atlas.strategies import confluence as c
from atlas.strategies import discovery as lr
from atlas.learning import evolution as evo
from tests.test_strategy_evolution import fixture, START, CUTOFF, END


def bars(seed=14, n=220):
    rnd = random.Random(seed)
    price = 100
    out = []
    for i in range(n):
        op = price
        price = op + rnd.uniform(-1.5, 1.5)
        out.append({"time": i*3600, "open":op,"close":price,
                    "high":max(op,price)+.4,"low":min(op,price)-.4,
                    "volume":rnd.uniform(400,2000)})
    return out


class ConfluenceTest(unittest.TestCase):
    def test_feature_scores_and_closed_timeframes(self):
        data = bars()
        s = c.snapshot(data)
        self.assertIsNotNone(s)
        for side in ("LONG","SHORT"):
            self.assertEqual(s[side]["score"], sum(s[side]["factors"].values()))
            self.assertTrue(all(0 <= v <= 20 for v in s[side]["factors"].values()))
        # The newest partial UTC 4h candle cannot change higher timeframe bias.
        partial = data[:219]
        changed = deepcopy(partial)
        changed[-1]["close"] *= 2
        self.assertEqual(c.higher_timeframe(partial),c.higher_timeframe(changed))
        self.assertIsNone(c.higher_timeframe(data[:199]))

    def test_stale_gapped_duplicate_or_unclosed_bars_are_missing_not_wait(self):
        data = bars()
        end = data[-1]["time"]+3600
        self.assertIsNotNone(c.evaluate(data,end))
        self.assertIsNone(c.evaluate(data,end-1))
        self.assertIsNone(c.evaluate(data,end+3600))
        self.assertIsNone(c.evaluate(data[:100]+data[101:],end))
        self.assertIsNone(c.evaluate(data[:100]+data[99:],end))

    def test_threshold_crossing_and_regime_gates_both_directions(self):
        data = bars()
        end = data[-1]["time"]+3600
        def snap(long, short, regime="RANGE"):
            return {"LONG":{"score":long},"SHORT":{"score":short},"regime":regime,"htf":"UP","atr_percentile":30}
        for current, previous, expected in (
            (snap(70,20),snap(69,20),"LONG"), (snap(20,70),snap(20,69),"SHORT"),
            (snap(80,10),snap(70,10),"WAIT"), (snap(70,20,"TREND_DOWN"),snap(69,20),"WAIT"),
            (snap(20,70,"HIGH_VOLATILITY"),snap(20,69),"WAIT"), (snap(70,70),snap(69,69),"WAIT")):
            with patch.object(c,"snapshot",side_effect=[current,previous]):
                self.assertEqual(c.evaluate(data,end)["decision"],expected)

    def test_real_formula_generates_both_sides_on_synthetic_paths(self):
        found=set()
        for seed in range(500):
            data=bars(seed)
            s=c.evaluate(data,data[-1]["time"]+3600)
            if s: found.add(s["decision"])
            if {"LONG","SHORT"} <= found: break
        self.assertTrue({"LONG","SHORT"} <= found)

    def test_integration_uses_quote_preserves_existing_discovery_and_suppresses_alert(self):
        data=bars()
        end=data[-1]["time"]+3600
        snapshot=c.evaluate(data,end)
        snapshot["decision"]="LONG"
        universe=[{"pair":"P","altname":"P","base":"P"}]
        with tempfile.TemporaryDirectory() as work:
            path=Path(work)/"state.json"
            with patch.object(lr,"STATE_PATH",path), patch.object(lr.bot,"get_universe",return_value=universe), patch.object(lr,"hourly_bars",return_value=data), patch.object(lr.confluence,"evaluate",return_value=snapshot), patch.object(lr,"discover",return_value=[("hourly_impulse","LONG","baseline")]), patch.object(lr,"ticker_quote",return_value={"bid":99,"ask":101,"last":100}), patch.object(lr.time,"time",return_value=end+5), patch.object(lr.time,"sleep"), patch.object(lr,"dispatch_research_alerts",return_value={}):
                lr.run()
            state=json.loads(path.read_text())
        self.assertEqual({s["strategy"] for s in state["signals"]},{"confluence_v1","hourly_impulse"})
        new=next(s for s in state["signals"] if s["strategy"]=="confluence_v1")
        self.assertGreater(new["entry_price"],101)
        self.assertEqual(new["alert_status"],"OBSERVATION_ONLY")
        self.assertEqual(new["features"]["confluence_v1"],snapshot)
        self.assertTrue(learning.confluence_features(new,{}))
        baseline=next(s for s in state["signals"] if s["strategy"]=="hourly_impulse")
        self.assertEqual(baseline["features"]["confluence_context_v1"], snapshot)
        self.assertIn("context_score_band",learning.confluence_features(baseline,{}))
        self.assertNotIn("score_band",learning.confluence_features(baseline,{}))
        baseline["direction"]="SHORT"
        self.assertIn("context_score_band",learning.confluence_features(baseline,{}))
        baseline["signal_time"]+=3600
        self.assertEqual(learning.confluence_features(baseline,{}),{})

        changed=deepcopy(new);changed["signal_time"]+=3600
        self.assertEqual(learning.confluence_features(changed,{}),{})

    def test_strategy_extraction_can_freeze_old_universe(self):
        data=fixture()
        s=deepcopy(data["signals"][0])
        s["strategy"]="confluence_v1";s["id"]="new"
        data["signals"].append(s)
        # use its actual entry-containing window
        start=s["entry_time"]-1;end=s["entry_time"]+10*86400
        self.assertTrue(any(x.strategy=="confluence_v1" for x in evo.extract(data,1,start,end)))
        self.assertFalse(any(x.strategy=="confluence_v1" for x in evo.extract(data,1,start,end,strategies=evo.LEGACY_STRATEGIES)))

if __name__=="__main__":
    unittest.main()
