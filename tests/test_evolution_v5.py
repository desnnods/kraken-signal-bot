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

def sources(s):
    # Artificial disjoint development ledgers (not market evidence). The second
    # fixture represents a different set of markets/events with the same shape.
    fit = {"updated_utc": CUTOFF, "signals": []}
    for r in s["signals"]:
        if START <= r["entry_time"] < CUTOFF:
            r=copy.deepcopy(r)
            r["markouts"]={h:m for h,m in r["markouts"].items() if m["exit_time"]<CUTOFF}
            fit["signals"].append(r)
    rebuild=copy.deepcopy(fit)
    for r in rebuild["signals"]:
        r["id"]="independent-"+r["id"]
        r["pair"]="INDEPENDENT-"+r["pair"]
        for mark in r["markouts"].values():
            mark["gross_return_pct"]*=2
            mark["net_return_pct"]*=2
    return e.DevelopmentSources(fit,rebuild,e.digest(fit),e.digest(rebuild),e.rebuild_code_sha256())

def propose(s):
    ds=sources(s)
    return e.propose(ds.fit,START,CUTOFF,VALIDATION_START,END,
                     version=e.EXTENDED_VERSION,development_sources=ds)

def reseal(m):
    m["manifest_sha256"]=e.digest({k:v for k,v in m.items() if k!="manifest_sha256"})
    return m

class EvolutionV5Tests(unittest.TestCase):
    def test_trial_family_and_old_manifest_compatibility(self):
        s=data(); ds=sources(s); manifest=propose(s)
        self.assertEqual(manifest["version"],e.EXTENDED_VERSION)
        self.assertEqual(manifest["trials"],len(manifest["candidates"]))
        liquid=[r for r in manifest["candidates"] if r["policy"]["rule"]==e.LIQUID_RULE]
        self.assertEqual(len(liquid),50)
        self.assertEqual({r["policy"]["horizon"] for r in liquid},{1,4,24,72,168})
        self.assertGreaterEqual(manifest["trials"],100)
        e.load_frozen(manifest,development_sources=ds)
        other=copy.deepcopy(manifest)
        # Re-sealing an omitted trial cannot shrink the correction.
        other["candidates"]=[r for r in other["candidates"] if r["id"]!=liquid[0]["id"]]
        other["trials"]-=1
        other["manifest_sha256"]=e.digest({k:v for k,v in other.items() if k!="manifest_sha256"})
        with self.assertRaisesRegex(ValueError,"missing v5"):
            e.load_frozen(other,development_sources=ds)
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
            e.propose(s,START,START+15*e.DAY,VALIDATION_START,END,version=e.EXTENDED_VERSION,development_sources=sources(s))
        for r in s["signals"]:
            r.pop("learning_context")
        m=propose(s)
        self.assertTrue(all("insufficient observed liquidity coverage" in r["reasons"] for r in m["candidates"] if r["policy"]["rule"]==e.LIQUID_RULE))
        self.assertTrue(all(r["id"] not in m["finalists"] for r in m["candidates"] if r["policy"]["rule"]==e.LIQUID_RULE))

    def test_validator_receives_full_trial_count_for_long_horizons(self):
        s=data()
        for row in s["signals"]:
            for h in ("1","4","24"):
                row["markouts"].pop(h,None)
        ds=sources(s);m=propose(s)
        ids=m["finalists"]
        self.assertTrue(ids)
        self.assertTrue(all(r["policy"]["horizon"] in (72,168)
                            for r in m["candidates"] if r["id"] in ids))
        with patch.object(e,"independent_screen", wraps=e.independent_screen) as screen:
            result=e.validate(s,m,development_sources=ds)
        self.assertEqual(len(result["results"]),len(ids))
        self.assertTrue(all(call.args[2]==m["trials"] for call in screen.call_args_list))
        self.assertTrue(all(r["status"]=="REJECTED_OR_INSUFFICIENT" for r in result["results"]))
        self.assertTrue(all("overlap_adjusted" in r["validation"] for r in result["results"]))

    def test_missing_simple_and_compound_trials_rejected_after_reseal(self):
        s=data();ds=sources(s);m=propose(s)
        protected=set(m["finalists"])|{r.get("parent") for r in m["candidates"]}
        for generation in (2,3):
            with self.subTest(generation=generation):
                bad=copy.deepcopy(m)
                trial=next(r for r in bad["candidates"] if r["generation"]==generation
                           and r["policy"]["rule"]!=e.LIQUID_RULE and r["id"] not in protected)
                bad["candidates"].remove(trial);bad["trials"]-=1
                with self.assertRaisesRegex(ValueError,"exact independently rebuilt family"):
                    e.load_frozen(reseal(bad),development_sources=ds)

    def test_extra_valid_simple_and_compound_trials_rejected_after_reseal(self):
        s=data();ds=sources(s);m=propose(s)
        existing={r["id"] for r in m["candidates"]}
        for generation in (2,3):
            bad=copy.deepcopy(m)
            # Add structurally valid but unevaluated policy, including valid
            # parent lineage for compound rules.
            for parent in bad["candidates"]:
                p=e.Policy(**parent["policy"])
                rules=("volume_ge_1_25","directional_4h_positive","directional_4h_not_extended") if generation==2 and p.rule=="all" else (
                    e.COMPOUND_RULES if generation==3 and p.rule=="volume_ge_1_25" else
                    ((e.COMPOUND_RULES[0],) if generation==3 and p.rule=="directional_4h_positive" else
                     (e.COMPOUND_RULES[1],) if generation==3 and p.rule=="directional_4h_not_extended" else ()))
                candidate=next((e.Policy(p.strategy,p.direction,p.horizon,r) for r in rules
                                if e.Policy(p.strategy,p.direction,p.horizon,r).id not in existing),None)
                if candidate is not None:break
            self.assertIsNotNone(candidate)
            extra=copy.deepcopy(parent)
            extra.update(id=candidate.id, policy=e.asdict(candidate), generation=generation, parent=parent["id"])
            bad["candidates"].append(extra);bad["trials"]+=1
            with self.subTest(generation=generation), self.assertRaisesRegex(ValueError,"exact independently rebuilt family"):
                e.load_frozen(reseal(bad),development_sources=ds)

    def test_changed_trial_metrics_lineage_and_finalists_rejected(self):
        s=data();ds=sources(s);m=propose(s)
        for field in ("score","finalists","order"):
            bad=copy.deepcopy(m)
            if field=="score":bad["candidates"][0]["development"]["days"]+=1
            elif field=="finalists":bad["finalists"]=bad["finalists"][:-1]
            else:bad["candidates"][0],bad["candidates"][1]=bad["candidates"][1],bad["candidates"][0]
            with self.subTest(field=field), self.assertRaisesRegex(ValueError,"exact independently rebuilt family"):
                e.load_frozen(reseal(bad),development_sources=ds)

    def test_explicit_distinct_dev_sources_and_independent_pins_required(self):
        s=data();ds=sources(s);m=propose(s)
        with self.assertRaisesRegex(ValueError,"explicit independently pinned"):
            e.load_frozen(m)
        with self.assertRaisesRegex(ValueError,"pin mismatch"):
            e.load_frozen(m,development_sources=e.DevelopmentSources(ds.fit,ds.rebuild,"bad",ds.rebuild_sha256,ds.code_sha256))
        with self.assertRaisesRegex(ValueError,"distinct source"):
            e.load_frozen(m,development_sources=e.DevelopmentSources(ds.fit,ds.fit,ds.fit_sha256,ds.fit_sha256,ds.code_sha256))
        # Changing IDs alone is insufficient to make an independent observation.
        copied=copy.deepcopy(ds.fit)
        for row in copied["signals"]:row["id"]="renamed-"+row["id"]
        with self.assertRaisesRegex(ValueError,"observations overlap"):
            e.load_frozen(m,development_sources=e.DevelopmentSources(ds.fit,copied,ds.fit_sha256,e.digest(copied),ds.code_sha256))
        # A forward ledger cannot be substituted even with a valid content pin.
        with self.assertRaisesRegex(ValueError,"not frozen before validation|out-of-period"):
            e.load_frozen(m,development_sources=e.DevelopmentSources(ds.fit,s,ds.fit_sha256,e.digest(s),ds.code_sha256))

    def test_distinct_snapshot_family_mismatch_in_both_directions(self):
        s=data();ds=sources(s);m=propose(s)
        bad=copy.deepcopy(ds.rebuild)
        for row in bad["signals"]:row["markouts"]={}
        fewer=e.DevelopmentSources(ds.fit,bad,ds.fit_sha256,e.digest(bad),ds.code_sha256)
        more=e.DevelopmentSources(bad,ds.fit,e.digest(bad),ds.fit_sha256,ds.code_sha256)
        for variant in (fewer,more):
            with self.assertRaisesRegex(ValueError,"independent development family mismatch"):
                e.propose(variant.fit,START,CUTOFF,VALIDATION_START,END,
                          version=e.EXTENDED_VERSION,development_sources=variant)
        with self.assertRaisesRegex(ValueError,"independent development family mismatch"):
            e.load_frozen(m,development_sources=fewer)

    def test_overlap_ess_accounts_for_cross_day_cross_market_holding_intervals(self):
        from dataclasses import replace
        p=e.Policy("trend_continuation","LONG",168)
        rows=[e.Observation(str(d),f"PAIR{d%2}",d,p.strategy,p.direction,1,1,1,1,
                            "HIGH",d*e.DAY,(d+7)*e.DAY) for d in range(14)]
        long=e.overlap_report(p,rows)
        short=e.overlap_sample([replace(r,exit_epoch=r.entry_epoch+3600) for r in rows])
        self.assertEqual(short["effective_n"],14.0)
        self.assertLess(long["selected"]["effective_n"],3)
        self.assertEqual(long["evidence_strength"],"WEAKEST_168H")
        # Identical holding intervals across 100 markets still count as one.
        repeated=[replace(rows[0],key=str(i),pair=f"P{i}") for i in range(100)]
        self.assertAlmostEqual(e.overlap_sample(repeated)["effective_n"],1.0)
        screen=e.independent_screen(p,rows,124,overlap_adjusted=True)
        self.assertIn("insufficient overlap-adjusted effective validation blocks",screen["reasons"])

    def test_historical_v5_manifest_is_preserved_but_cannot_be_activated(self):
        import json
        from pathlib import Path
        m=json.loads(Path("research_records/paper_validation/2026-12-30-evolution-v5-manifest.json").read_text())
        self.assertEqual(m["trials"],124)
        self.assertEqual(m["finalists"],[])
        with self.assertRaisesRegex(ValueError,"explicit independently pinned"):
            e.load_frozen(m)

    def test_code_pins_and_horizon_family_hashes_reproducible(self):
        s=data();ds=sources(s);m=propose(s);proof=m["development_proof"]
        self.assertEqual(proof["code_sha256"],e.rebuild_code_sha256())
        self.assertEqual(proof["code_sha256"],e.digest(proof["code_fingerprint"]))
        self.assertEqual(proof["fit_family_sha256"],proof["rebuild_family_sha256"])
        self.assertNotEqual(proof["fit_candidates_sha256"],proof["rebuild_candidates_sha256"])
        self.assertEqual(set(proof["horizon_families"]),{"1","4","24","72","168"})
        self.assertEqual(sum(r["trials"] for r in proof["horizon_families"].values()),m["trials"])
        self.assertEqual(proof["horizon_families"]["168"]["fit_sha256"],proof["horizon_families"]["168"]["rebuild_sha256"])
        self.assertEqual(proof["mismatch_policy"],"REJECT_NO_WINNER_NO_AUTOMATIC_REFIT")
        again=propose(s)
        self.assertEqual(again["development_proof"],proof)
        wrong=e.DevelopmentSources(ds.fit,ds.rebuild,ds.fit_sha256,ds.rebuild_sha256,"wrong")
        with self.assertRaisesRegex(ValueError,"code version pin mismatch"):
            e.load_frozen(m,development_sources=wrong)
        bad=copy.deepcopy(m);bad["development_proof"]["horizon_families"]["168"]["rebuild_sha256"]="wrong"
        with self.assertRaisesRegex(ValueError,"exact independently rebuilt family"):
            e.load_frozen(reseal(bad),development_sources=ds)

    def test_168h_family_disagreement_rejects_both_sources(self):
        s=data()
        for row in s["signals"]:
            for h in ("1","4","24","72"):row["markouts"].pop(h,None)
        ds=sources(s);m=propose(s)
        self.assertTrue(m["finalists"])
        altered=copy.deepcopy(ds.rebuild)
        for row in altered["signals"]:row["markouts"].pop("168",None)
        for changed in (e.DevelopmentSources(ds.fit,altered,ds.fit_sha256,e.digest(altered),ds.code_sha256),
                        e.DevelopmentSources(altered,ds.fit,e.digest(altered),ds.fit_sha256,ds.code_sha256)):
            with self.assertRaisesRegex(ValueError,"independent development family mismatch"):
                e.propose(changed.fit,START,CUTOFF,VALIDATION_START,END,version=e.EXTENDED_VERSION,
                          development_sources=changed)
        out=e.validate(s,m,development_sources=ds)
        row=next(r for r in out["results"] if r["policy"]["horizon"]==168)
        overlap=row["validation"]["overlap_adjusted"]
        self.assertEqual(overlap["evidence_strength"],"WEAKEST_168H")
        self.assertAlmostEqual(overlap["matched"]["effective_n"],9.4815214908,places=7)
        self.assertEqual(overlap["matched"]["completed_markouts"],1024)
        self.assertEqual(overlap["selected"]["completed_markouts"],512)
