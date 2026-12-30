from datetime import datetime, timezone
from unittest.mock import patch
import copy
import unittest
from atlas.learning import evolution as e
from tests.test_strategy_evolution import START,fixture

CUTOFF=START+38*e.DAY
VALIDATION_START=CUTOFF+e.DAY
END=VALIDATION_START+71*e.DAY

def data():
    s=fixture(111)
    for r in s["signals"]:
        t=r["entry_time"]
        r["detected_utc"]=t-1
        r["learning_context"]={"version":1,"market_ticker":{"as_of_epoch":t-2,
                                      "liquidity":"HIGH" if r["direction"]=="LONG" else "LOW"}}
        net=2 if r["direction"]=="LONG" else -2
        for h in (72,168):
            r["markouts"][str(h)]={"exit_time":t+h*3600,"gross_return_pct":net+.6,"net_return_pct":net}
    return s

def propose(s):
    return e.propose(s,START,CUTOFF,VALIDATION_START,END,version=e.EXTENDED_VERSION)

class EvolutionV5Tests(unittest.TestCase):
    def test_trial_family_and_old_manifest_compatibility(self):
        manifest=propose(data())
        self.assertEqual(manifest["version"],e.EXTENDED_VERSION)
        self.assertEqual(manifest["trials"],len(manifest["candidates"]))
        liquid=[r for r in manifest["candidates"] if r["policy"]["rule"]==e.LIQUID_RULE]
        self.assertEqual(len(liquid),50)
        self.assertEqual({r["policy"]["horizon"] for r in liquid},{1,4,24,72,168})
        self.assertGreaterEqual(manifest["trials"],100)
        e.load_frozen(manifest)
        other=copy.deepcopy(manifest)
        # Re-sealing an omitted trial cannot shrink the correction.
        other["candidates"]=[r for r in other["candidates"] if r["id"]!=liquid[0]["id"]]
        other["trials"]-=1
        other["manifest_sha256"]=e.digest({k:v for k,v in other.items() if k!="manifest_sha256"})
        with self.assertRaisesRegex(ValueError,"missing v5"):
            e.load_frozen(other)
        old=e.propose(data(),START,CUTOFF,VALIDATION_START,END)
        self.assertEqual(old["version"],e.VERSION)
        self.assertTrue(all(r["policy"]["horizon"] in (1,4,24) for r in old["candidates"]))
        e.load_frozen(old)

    def test_maturity_and_liquidity_do_not_use_future_context(self):
        s=data()
        a=s["signals"][0];a["learning_context"]["market_ticker"]["as_of_epoch"]=a["entry_time"]+1
        rows=e.extract(s,168,START,CUTOFF)
        self.assertTrue(all(r.day < (CUTOFF//e.DAY)-7 for r in rows))
        row=next(r for r in rows if r.key==a["id"])
        self.assertEqual(row.liquidity,"UNKNOWN")
        self.assertFalse(e.Policy(row.strategy,row.direction,168,e.LIQUID_RULE).accepts(row))
        self.assertTrue(any(r.net is not None for r in rows))

    def test_extended_window_and_unknown_liquidity_gate(self):
        s=data()
        with self.assertRaisesRegex(ValueError,"v5 requires"):
            e.propose(s,START,START+15*e.DAY,VALIDATION_START,END,version=e.EXTENDED_VERSION)
        for r in s["signals"]:
            r.pop("learning_context")
        m=propose(s)
        self.assertTrue(all("insufficient observed liquidity coverage" in r["reasons"] for r in m["candidates"] if r["policy"]["rule"]==e.LIQUID_RULE))
        self.assertTrue(all(r["id"] not in m["finalists"] for r in m["candidates"] if r["policy"]["rule"]==e.LIQUID_RULE))

    def test_validator_receives_full_trial_count_for_long_horizons(self):
        s=data();m=propose(s)
        ids=[r["id"] for r in m["candidates"] if r["policy"]["horizon"] in (72,168) and r["policy"]["rule"]=="all"][:2]
        m["finalists"]=ids
        m["manifest_sha256"]=e.digest({k:v for k,v in m.items() if k!="manifest_sha256"})
        with patch.object(e,"independent_screen", wraps=e.independent_screen) as screen:
            result=e.validate(s,m)
        self.assertEqual(len(result["results"]),2)
        self.assertTrue(all(call.args[2]==m["trials"] for call in screen.call_args_list))
        self.assertTrue(all(r["status"]=="REJECTED_OR_INSUFFICIENT" for r in result["results"]))
