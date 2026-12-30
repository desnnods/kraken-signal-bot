from unittest import TestCase
from atlas.execution import account_risk as r
T=1798626000
class RiskTests(TestCase):
    def account(self):return r.create("isolated-test",T)
    def test_account_wide_reservations_duplicate_and_market_cap(self):
        a=self.account()
        for i in range(10):
            a,status=r.reserve(a,str(i),"P" if i<5 else "Q","LONG","version",4,{},T)
            self.assertEqual(status,"RESERVED")
        self.assertEqual(r.reserve(a,"extra","R","SHORT","v2",4,{},T)[1],"GROSS_EXPOSURE_LIMIT")
        self.assertEqual(r.reserve(a,"0","P","SHORT","version",4,{},T)[1],"DUPLICATE")
        b=self.account()
        for i in range(5):b,_=r.reserve(b,str(i),"P","LONG",str(i),4,{},T)
        self.assertEqual(r.reserve(b,"extra","P","SHORT","v2",4,{},T)[1],"MARKET_EXPOSURE_LIMIT")
    def test_missing_quote_fails_closed_and_intraday_loss_latches(self):
        a,status=r.reserve(self.account(),"s","P","LONG","v",4,{},T)
        k=next(iter(a["pending"]));a,status=r.fill(a,k,{"P":{"bid":99,"ask":101,"observed_epoch":T}},T)
        self.assertEqual(status,"ENTERED_PAPER")
        self.assertEqual(r.reserve(a,"x","Q","LONG","v",4,{},T+1)[1],"STALE_OR_MISSING_OPEN_POSITION_QUOTE")
        # Model a realized loss in an artificial fixture, not actual trading.
        a["realized_equity_usd"]-=101;r.seal(a)
        q={"P":{"bid":99,"ask":101,"observed_epoch":T+1}}
        a,status=r.reserve(a,"x","Q","LONG","v",4,q,T+1)
        self.assertEqual(status,"DAILY_LOSS_LIMIT");self.assertTrue(a["daily_halted"])
    def test_settlement_link_and_timing(self):
        a,_=r.reserve(self.account(),"s","P","LONG","v",1,{},T);key=next(iter(a["pending"]))
        a,_=r.fill(a,key,{"P":{"bid":99,"ask":100,"observed_epoch":T}},T)
        with self.assertRaises(ValueError):r.settle(a,key,{"signal_id":"other","exit_time":T+3600,"net_return_pct":1},T+3600,{})
        b,_=r.settle(a,key,{"signal_id":"s","exit_time":T+3600,"net_return_pct":1},T+3600,{})
        self.assertEqual(b["realized_equity_usd"],10001);self.assertEqual(a["realized_equity_usd"],10000)
