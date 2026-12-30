import copy
from unittest import TestCase
from atlas.learning import register as r, evolution as e
from tests.test_strategy_evolution import fixture, START, CUTOFF, VALIDATION_START, END

class RegisterTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data=fixture()
        development={"updated_utc":CUTOFF,"signals":[s for s in cls.data["signals"] if s["entry_time"]<CUTOFF]}
        m=e.propose(development,START,CUTOFF,VALIDATION_START,END)
        m["created_utc"]=e.iso(CUTOFF)
        m["manifest_sha256"]=e.digest({k:v for k,v in m.items() if k!="manifest_sha256"})
        result=e.validate(cls.data,m)
        passed=next(x for x in result["results"] if x["status"]=="PASSES_RESEARCH_SCREEN")
        cls.policy=e.Policy(**passed["policy"]);cls.manifest=m
    def test_testing_paper_retired_immutable(self):
        blank=r.empty();s,k=r.register(blank,self.policy,"v1",CUTOFF)
        self.assertEqual(s["entries"][k]["status"],"TESTING")
        self.assertEqual(blank["entries"],{})
        paper=r.promote(s,k,self.data,self.manifest,END)
        self.assertEqual(paper["entries"][k]["status"],"PAPER")
        retired=r.retire(paper,k,"predeclared underperformance",END+1);r.verify(retired)
        self.assertEqual(retired["entries"][k]["status"],"RETIRED")
        with self.assertRaises(ValueError): r.promote(retired,k,self.data,self.manifest,END+2)
    def test_no_promotion_early_or_retrospective(self):
        s,k=r.register(r.empty(),self.policy,"v1",CUTOFF)
        with self.assertRaises(ValueError):r.promote(s,k,self.data,self.manifest,END-1)
        m=copy.deepcopy(self.manifest);m["created_utc"]=e.iso(END);m["manifest_sha256"]=e.digest({k:v for k,v in m.items() if k!="manifest_sha256"})
        with self.assertRaises(ValueError):r.promote(s,k,self.data,m,END)
        late,key=r.register(r.empty(),self.policy,"v1",VALIDATION_START+1)
        with self.assertRaises(ValueError):r.promote(late,key,self.data,self.manifest,END)
    def test_modified_entry_rejected(self):
        s,k=r.register(r.empty(),self.policy,"v1",CUTOFF)
        s["entries"][k]["status"]="PAPER";r.seal(s)
        with self.assertRaises(ValueError):r.verify(s)
