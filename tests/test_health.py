import copy
from unittest import TestCase
from atlas.health import check, inspect, REPEAT_SECONDS

T=1798626000
def fresh():
    return {"paper":{"last_scan_utc":T},"discovery":{"last_scan_utc":T,"scans":[{"observations":[{}]}]},
        "research":{"updated_utc":T,"signals":[],"diagnostics":{"markets_observed":1}},
        "news":{"generated_utc":T,"articles":[{}]},"learning":{"source_updated_utc":T}}

class HealthTests(TestCase):
    def test_zero_new_signals_is_not_empty_market_input(self):
        self.assertEqual(inspect(fresh(),T),{})
    def test_stale_missed_and_empty(self):
        s=fresh();s["research"]["updated_utc"]=T-10000;s["research"]["diagnostics"]["markets_observed"]=0
        self.assertEqual(set(inspect(s,T,expected_slot=T-3600)),{"research:MISSED_SCAN","research:STALE_DATA","research:EMPTY_INPUT"})
        self.assertNotIn("research:MISSED_SCAN",inspect(s,T))
    def test_failure_retry_dedup_recovery(self):
        s=fresh();s["news"]["feed_errors"]=["unavailable"]; old=copy.deepcopy(s)
        a=check(s,T,deliver=lambda m:False);self.assertEqual(a["notified"],{})
        b=check(s,T+1,previous=a,deliver=lambda m:True)
        self.assertEqual(b["notified"],{"news:PARTIAL_FEEDS":T+1})
        c=check(s,T+2,previous=b,deliver=lambda m:True);self.assertEqual(c["events"],[])
        s["news"].pop("feed_errors");d=check(s,T+3,previous=c,deliver=lambda m:True)
        self.assertEqual(d["events"],[{"key":"news:PARTIAL_FEEDS","status":"SENT"}])
        self.assertEqual(d["notified"],{}); self.assertEqual(old["research"],s["research"])
    def test_missing_and_future_inputs(self):
        s=fresh();s.pop("learning");s["news"]["generated_utc"]=T+1
        self.assertEqual(set(inspect(s,T)),{"learning:MISSING_OR_INVALID_INPUT","news:INVALID_TIMESTAMP"})
