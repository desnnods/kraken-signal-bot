"""New-signal news attribution through scanner and matured learner."""
from datetime import datetime, timezone
from unittest.mock import patch
import unittest
from atlas.strategies import discovery as scanner
from atlas.learning.adapters import summarize, capture_context

T=1798282946.9
def digest():
    return {"generated_utc":datetime.fromtimestamp(T-.1,timezone.utc).isoformat(),
            "feed_errors":["CoinDesk: HTTP 429"],"articles":[
                {"source":"Cointelegraph","url":"https://example.test/eth","assets":["ETH"],
                 "published_epoch":T-10,"risk_flag":True,"sponsored_or_press_release_flag":False}]}

class NewsCaptureTests(unittest.TestCase):
    def test_scanner_freezes_subsecond_news_and_learner_observes_on_maturity(self):
        state=scanner.fresh_state()
        hour=int(T//3600)*3600
        bars=[{"time":hour-(60-i)*3600,"open":100,"close":101,"high":102,"low":99,"volume":1} for i in range(60)]
        historical={"id":"old","status":"COMPLETE","strategy":"hourly_impulse","direction":"LONG","learning_context":{"version":1}}
        state["signals"]=[historical]
        with patch.object(scanner,"load_state",return_value=state), patch.object(scanner,"read_context",side_effect=lambda p:digest() if p=="market_context.json" else {}), patch.object(scanner.bot,"get_universe",return_value=[{"pair":"P","base":"ETH","quote_volume":1e6}]), patch.object(scanner,"hourly_bars",return_value=bars), patch.object(scanner,"calc_features",return_value={"relative_volume":1}), patch.object(scanner,"candle_board",return_value={}), patch.object(scanner.confluence,"evaluate",return_value=None), patch.object(scanner,"discover",return_value=[("hourly_impulse","LONG","test")]), patch.object(scanner,"ticker_quote",return_value={"bid":99,"ask":101}), patch.object(scanner,"save_state",return_value=0), patch.object(scanner,"dispatch_research_alerts",return_value={}), patch.object(scanner.time,"time",return_value=T), patch.object(scanner.time,"sleep"):
            report=scanner.run()
        self.assertEqual(report["new_signal_news_capture"],{"OBSERVED_HEALTHY_SUBSET":1})
        self.assertEqual(historical["learning_context"],{"version":1})
        self.assertEqual(summarize(state)["coverage"]["market_news.v1"]["observed_signals"],0)
        s=state["signals"][1]
        s["markouts"]["1"]={"exit_time":T+3600,"net_return_pct":1}
        state["updated_utc"]=T+3600
        self.assertEqual(summarize(state)["coverage"]["market_news.v1"]["observed_signals"],1)

    def test_stale_future_or_unknown_sources_are_not_observed(self):
        n=digest()
        for delta,status in ((-1,"FUTURE_DIGEST"),(37*3600,"STALE_DIGEST")):
            c=capture_context("P","ETH",T+delta,n,{})
            self.assertEqual(c["news_capture_status"],status)
            self.assertNotIn("news_observed_digest",c)
        n["feed_errors"]=["unknown error"]
        self.assertEqual(capture_context("P","ETH",T,n,{})["news_capture_status"],"NO_VERIFIED_NEWS_EVIDENCE")
