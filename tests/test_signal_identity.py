from unittest import TestCase
import copy
from atlas.identity import opportunity_id, freeze, verify, execution_id
from atlas.strategies.discovery import update_outcome
T=1798626000//3600*3600
def signal():
    return {"id":opportunity_id("trend_continuation","XBTUSD",T-3600,"LONG"),
            "strategy":"trend_continuation","pair":"XBTUSD","direction":"LONG","signal_time":T-3600,
            "detected_utc":T,"learning_context":{"version":1},"features":{"relative_volume":2},
            "entry_time":T,"entry_price":100,"markouts":{}}
class IdentityTests(TestCase):
    def test_stable_identity_and_scope(self):
        s=signal();s["identity"]=freeze(s)
        self.assertEqual(verify(s),s["id"])
        self.assertNotEqual(execution_id("a",s["id"],"v1"),execution_id("b",s["id"],"v1"))
        self.assertNotEqual(execution_id("a",s["id"],"v1"),execution_id("a",s["id"],"v2"))
        s["learning_context"]["news"]="retrospective"
        with self.assertRaises(ValueError): verify(s)
    def test_new_markout_links_same_id_without_editing_old(self):
        s=signal();s["identity"]=freeze(s)
        s["markouts"]["4"]={"net_return_pct":1}
        old=copy.deepcopy(s["markouts"]["4"])
        update_outcome(s,[{"time":T,"close":101,"high":102,"low":99}],as_of=T+3600)
        self.assertEqual(s["markouts"]["1"]["signal_id"],s["id"])
        self.assertEqual(s["markouts"]["4"],old)
    def test_no_preclose_or_identity_collision(self):
        s=signal();s["detected_utc"]=T-1
        with self.assertRaises(ValueError): freeze(s)
        with self.assertRaises(ValueError): opportunity_id("a:b","X",T,"LONG")
