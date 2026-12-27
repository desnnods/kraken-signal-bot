"""A.T.L.A.S. cleanup regression tests; never call public or private APIs."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from atlas.intelligence import market_data as market
from atlas import indicators as common
from atlas.execution import paper as bot
from atlas.intelligence import candles as board
from atlas.execution import challenge as challenge
from atlas.strategies import discovery as research
from atlas.intelligence import discovery as discovery
from atlas.intelligence import news as intelligence
from atlas.learning import coordination as team
from atlas.strategies import backtest as backtest

NOW = 1_800_000  # exactly at an hourly boundary
def raw_bars(interval=60, now=NOW):
    seconds = interval*60
    current = (now//seconds)*seconds
    return {"PAIR": [[current - 2*seconds, "100","103","99","101","0","20"],
                     [current - seconds,"101","105","100","103","0","25"],
                     [current, "103","999","1","999","0","99"]],
            "last": current}

def synthetic_bars(n=100):
    return [{"time": 3600*i, "open": 100+i*.2, "high": 102+i*.2,
             "low": 99+i*.2, "close": 101+i*.2, "volume": 1000+i}
            for i in range(n)]

class SharedMarketTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = patch.dict("os.environ", {"ATLAS_MARKET_CACHE_DIR": self.temp.name,
                                        "ATLAS_MARKET_CACHE_DISABLE": "0"})
        env.start()
        self.addCleanup(env.stop)

    def test_exact_candles_reused_by_departments_with_different_counts(self):
        with patch.object(market.time, "time", return_value=NOW), patch.object(market, "_fetch", return_value=raw_bars()) as fetch:
            self.assertEqual(len(bot.closed_ohlc("PAIR", 60, 1)), 1)
            result = research.hourly_bars("PAIR", 2)
            self.assertEqual(len(result), 2)
            self.assertEqual(result, challenge.candles("PAIR", 60, 50))
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(result[-1]["close"], 103.0)

    def test_distinct_pair_or_interval_gets_distinct_cache_key(self):
        with patch.object(market.time, "time", return_value=NOW), patch.object(market, "_fetch", side_effect=lambda e,p: raw_bars(p["interval"])) as fetch:
            market.public_market("OHLC", {"pair":"PAIR","interval":60})
            market.public_market("OHLC", {"interval":60,"pair":"PAIR"})
            market.public_market("OHLC", {"pair":"DIFFERENT","interval":60})
            market.public_market("OHLC", {"pair":"PAIR","interval":15})
            self.assertEqual(fetch.call_count, 3)

    def test_candle_rollover_forces_new_request(self):
        payload = raw_bars()
        with patch.object(market.time, "time", return_value=NOW), patch.object(market, "_fetch", return_value=payload) as fetch:
            challenge.candles("PAIR", 60)
            # Even within the 300-second TTL, crossing the candle boundary
            # invalidates a cache entry from the prior interval.
            with patch.object(market.time, "time", return_value=NOW+3599):
                fetch.return_value = raw_bars(now=NOW+3599)
                challenge.candles("PAIR", 60)
            with patch.object(market.time, "time", return_value=NOW+3601):
                fetch.return_value = raw_bars(now=NOW+3601)
                challenge.candles("PAIR", 60)
            self.assertEqual(fetch.call_count, 3)

    def test_stale_forming_candle_is_not_cached(self):
        with patch.object(market.time, "time", return_value=NOW+3600), patch.object(market, "_fetch", return_value=raw_bars()) as fetch:
            bot.closed_ohlc("PAIR", 60)
            bot.closed_ohlc("PAIR", 60)
            self.assertEqual(fetch.call_count, 2)

    def test_metadata_shared_but_all_tickers_are_fresh(self):
        with patch.object(market.time, "time", return_value=NOW), patch.object(market, "_fetch", return_value={"PAIR": {}}) as fetch:
            bot.kraken("AssetPairs")
            discovery.kraken("AssetPairs")
            challenge.api("Ticker")
            challenge.api("Ticker")
            bot.kraken("Ticker", {"pair":"PAIR"})
            bot.kraken("Ticker", {"pair":"PAIR"})
            self.assertEqual(fetch.call_count, 5)

    def test_errors_not_cached_and_cache_can_be_disabled(self):
        with patch.object(market.time, "time", return_value=NOW), patch.object(market, "_fetch", side_effect=[RuntimeError("remote error"), raw_bars(), raw_bars()]) as fetch:
            with self.assertRaises(RuntimeError):
                bot.closed_ohlc("PAIR",60)
            research.hourly_bars("PAIR")
            with patch.dict("os.environ", {"ATLAS_MARKET_CACHE_DISABLE":"1"}):
                challenge.candles("PAIR",60)
            self.assertEqual(fetch.call_count,3)

    def test_private_endpoint_is_not_supported(self):
        with patch.object(market, "_fetch") as fetch:
            with self.assertRaises(ValueError):
                market.public_market("AddOrder")
            fetch.assert_not_called()

    def test_empty_ohlc_is_consistently_empty(self):
        with patch.object(market, "_fetch", return_value={"last":NOW}):
            self.assertEqual(research.hourly_bars("PAIR"), [])

class ConsolidationTests(unittest.TestCase):
    def test_scanner_never_invokes_shadow_account(self):
        state = {"pending":[], "open":[], "closed":[], "last_signal":{},
                 "alert_outbox":[], "recent_signals":[]}
        with patch.object(bot, "load_state", return_value=state), patch.object(bot,"get_universe",return_value=[]), patch.object(bot, "save_state"), patch.object(bot,"dispatch_alert_outbox",return_value=0), patch.object(bot,"send_telegram") as send, patch.object(challenge,"run_shadow") as shadow:
            bot.main()
        shadow.assert_not_called()
        self.assertIn("A.T.L.A.S.", send.call_args.args[0])

    def test_shared_signal_cache_preserves_independent_accounts(self):
        universe=[{"pair":"PAIR","altname":"PAIR","price":100}]
        h1={"PAIR": synthetic_bars()}
        h4={"PAIR": synthetic_bars(220)}
        state=challenge.fresh_state()
        accounts=[state["momentum"], *state[challenge.RISK_SCENARIO_KEY].values()]
        signal={"direction":"LONG","signal_time":123,"stop_distance":2,"target_distance":4}
        shared={}
        with patch.object(challenge, "momentum_signal", return_value=signal) as score:
            for account in accounts:
                self.assertEqual(challenge.update_momentum(account, universe, h1, h4, shared),1)
            self.assertEqual(score.call_count,1)
        self.assertEqual(len({id(a["pending"][0]) for a in accounts}),4)
        self.assertEqual([a["risk_usd"] for a in accounts[1:]], [35,50,100])

    def test_shared_calculations_preserve_short_array_contract(self):
        self.assertEqual(bot.ema([1.0], 5), [])
        self.assertEqual(board.ema([1.0],5), [])
        self.assertEqual(challenge.ema([1.0], 5), [None])
        self.assertEqual(backtest.ema([1.0],5), [None])
        self.assertEqual(common.rsi([100.0]*40),50.0)
        self.assertEqual(challenge.atr(synthetic_bars()),bot.atr(synthetic_bars()))
        self.assertEqual(bot.stop_fill_price("SHORT", 110,105),110)

    def test_board_can_reuse_features_with_identical_result(self):
        bars=synthetic_bars()
        f=research.calc_features(bars)
        expected=board.candle_board(bars)
        with patch.object(board,"rsi",side_effect=AssertionError("duplicate RSI")):
            self.assertEqual(board.candle_board(bars,shared_features=f),expected)

    def test_no_truncation_of_old_completed_observations(self):
        # The former 25k cap silently discarded completed observations.
        state=research.fresh_state()
        state["signals"]=[{"id":str(i),"pair":"PAIR","status":"COMPLETE",
                           "strategy":"trend_continuation","direction":"LONG"}
                          for i in range(25001)]
        state["seen"]={s["id"]:True for s in state["signals"]}
        state["candle_board"]={str(i):{"candle_time":i} for i in range(12001)}
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"live_research_state.json"
            with patch.object(research,"STATE_PATH",path), patch.object(research,"load_state",return_value=state), patch.object(bot,"get_universe",return_value=[]):
                research.run()
            saved=json.loads(path.read_text())
            with patch.object(research,"STATE_PATH",path):
                restored=research.load_state()
        self.assertEqual(len(saved["signals"]),25001)
        self.assertEqual(len(saved["candle_board"]),12001)
        self.assertEqual(saved["seen"], {})
        self.assertIn("0",restored["seen"])
        self.assertEqual(len(restored["seen"]),25001)

    def test_duplicate_research_signal_does_not_fetch_unneeded_quote(self):
        bars=synthetic_bars()
        signal_id=f"trend_continuation:PAIR:{bars[-1]['time']}:LONG"
        state=research.fresh_state()
        state["signals"]=[{"id":signal_id,"pair":"PAIR","status":"COMPLETE",
                           "strategy":"trend_continuation","direction":"LONG"}]
        state["seen"]={signal_id:True}
        universe=[{"pair":"PAIR","altname":"PAIR","base":"P"}]
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"live_research_state.json"
            with patch.object(research,"STATE_PATH",path), patch.object(research,"load_state",return_value=state), patch.object(bot,"get_universe",return_value=universe), patch.object(research,"hourly_bars",return_value=bars), patch.object(research,"discover",return_value=[("trend_continuation","LONG","test")]), patch.object(research,"ticker_quote") as quote, patch.object(research.time,"sleep"):
                research.run()
                quote.assert_not_called()
            self.assertEqual(len(json.loads(path.read_text())["signals"]),1)

    def test_coordinator_only_builds_news_for_retained_discoveries(self):
        signals=[{"id":str(i),"pair":"P","direction":"LONG","strategy":"test","signal_time":i}
                 for i in range(150)]
        with patch.object(team,"news_context",return_value={}) as news:
            result=team.coordinate({"signals":signals}, {})
        self.assertEqual(news.call_count,100)
        self.assertEqual(result["coordination"]["linked_discoveries"],150)
        recent=result["specialists"]["strategy_lab"]["recent_discoveries"]
        self.assertEqual(len(recent),100)
        self.assertEqual(recent[0]["id"],"149")
        self.assertNotIn("_news_base",recent[0])

    def test_silent_news_only_reuses_recent_healthy_context(self):
        now=datetime.now(timezone.utc)
        context={"generated_utc":(now-timedelta(minutes=2)).isoformat(),
                 "feed_errors":[],"market":{"PAIR":{}}, "fear_greed":{"value":50},
                 "macro_calendar":[], "articles":[]}
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"context.json"
            path.write_text(json.dumps(context))
            self.assertTrue(intelligence.fresh_context_for_silent_refresh(path,now))
            self.assertFalse(intelligence.fresh_context_for_silent_refresh(path,now+timedelta(minutes=20)))
            with patch.object(intelligence,"OUT",path), patch.dict("os.environ",{"ATLAS_INTEL_TELEGRAM":"0"}), patch.object(intelligence,"parse_feed",side_effect=AssertionError("redundant fetch")):
                intelligence.main()
            context["feed_errors"]=["feed failed"]
            path.write_text(json.dumps(context))
            self.assertFalse(intelligence.fresh_context_for_silent_refresh(path,now))

if __name__ == "__main__":
    unittest.main()
