import copy
import unittest
from atlas.learning.cost_report import cost_breakdown,liquidity_group

T=1700006400
def row(i,tier="HIGH"):
    return {"id":str(i),"pair":"P","strategy":"trend_continuation","direction":"SHORT",
            "entry_time":T,"entry_price":100,"execution_model_version":4,"detected_utc":T-1,
            "learning_context":{"version":1,"market_ticker":{"as_of_epoch":T-2,"liquidity":tier}},
            "markouts":{"1":{"exit_time":T+3600,"gross_return_pct":2,"net_return_pct":1.3},
                        "72":{"exit_time":T+72*3600,"gross_return_pct":-1,"net_return_pct":-1.6}}}

class CostReportTests(unittest.TestCase):
    def test_matched_gross_cost_net_and_late_missing(self):
        a,b,c=row(1),row(2,"LOW"),row(3,"HIGH")
        c["markouts"]["1"]["exit_time"]=T+4*3600
        data={"signals":[a,b,c],"updated_utc":T+100*3600}
        original=copy.deepcopy(data)
        report=cost_breakdown(data)
        cells={(r["horizon_hours"],r["liquidity_group"]):r for r in report["rows"]}
        high=cells[1,"HIGH"]
        self.assertEqual((high["completed"],high["mean_gross_return_pct"],high["mean_cost_pct"],high["mean_net_return_pct"]),(1,2,.7,1.3))
        self.assertEqual(high["excluded_or_pending"]["late_exit"],1)
        self.assertEqual(cells[72,"LOW"]["mean_net_return_pct"],-1.6)
        self.assertEqual(data,original)
    def test_unknown_stale_and_duplicate(self):
        a,b=row(1),row(2)
        a["learning_context"]["market_ticker"]["as_of_epoch"]=T+1
        self.assertEqual(liquidity_group(a),"UNKNOWN")
        report=cost_breakdown({"signals":[a,b,b],"updated_utc":T+3600})
        self.assertEqual(report["excluded_signals"]["duplicate_or_missing_id"],2)
        self.assertEqual(report["rows"][0]["liquidity_group"],"UNKNOWN")
        self.assertEqual(report["rows"][0]["completed"],1)
    def test_missing_gross_not_counted_as_zero(self):
        a=row(1); del a["markouts"]["1"]["gross_return_pct"]
        report=cost_breakdown({"signals":[a],"updated_utc":T+3600})
        r=report["rows"][0]
        self.assertIsNone(r["mean_cost_pct"])
        self.assertEqual(r["excluded_or_pending"],{"missing_or_invalid_gross":1})
