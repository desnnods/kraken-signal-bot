import unittest
from quant_tree import samples, partitions, risk_replay, walk_forward, Sample

class QuantTreeTests(unittest.TestCase):
    def bars(self):
        return [dict(time=i*3600,open=100+i,close=100+i,volume=100+i) for i in range(40)]

    def test_future_changes_label_not_features(self):
        bars=self.bars()
        a=samples(bars)[0]
        bars[28]["close"]*=2
        b=samples(bars)[0]
        self.assertEqual(a.features,b.features)
        self.assertNotEqual(a.long_return,b.long_return)

    def test_costs_and_gap(self):
        bars=[dict(time=i*3600,open=100,close=100,volume=1) for i in range(40)]
        a=samples(bars)[0]
        self.assertLess(a.long_return,0)
        self.assertLess(a.short_return,0)
        bars[25]["time"]+=1
        self.assertTrue(all(r.time>25*3600 for r in samples(bars)))

    def test_purge(self):
        rows=[Sample(t,t+4,(),0,0,4) for t in range(30)]
        train,cal,test=partitions(rows,10,20,30)
        self.assertTrue(all(r.end<10 for r in train))
        self.assertTrue(all(r.time>=10 and r.end<20 for r in cal))
        self.assertTrue(all(r.time>=20 and r.end<30 for r in test))

    def test_risk(self):
        self.assertEqual(risk_replay([-1]*10,100)["closed"],3)
        self.assertEqual(risk_replay([-1]*10,50)["closed"],6)
        self.assertEqual(risk_replay([-1]*10,35)["closed"],9)
        self.assertEqual(risk_replay([5,-4],100,True)["status"],"FAIL")
        self.assertEqual(risk_replay([5,-4],100,False)["status"],"INCOMPLETE")

    def test_walk_forward(self):
        rows=[Sample(i,i+1,(float(i%7),float(i%3)),.01 if i%7>2 else -.01,
                     -.01 if i%7>2 else .01,4) for i in range(600)]
        result=walk_forward(rows,[(200,400,600)])
        self.assertEqual(len(result),2)
        for fold in result:
            self.assertEqual(fold["test_count"],199)
            self.assertTrue(all(0<=p["probability"]<=1 for p in fold["predictions"]))

if __name__=="__main__":
    unittest.main()
