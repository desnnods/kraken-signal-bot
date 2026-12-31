import copy
import json
import unittest
from unittest.mock import patch
from atlas.strategies.discovery import extend_shadow_discovery
from atlas.learning.coordination import strategy_statistics,coordinate
from atlas.learning.challenge_cost_sensitivity import report
from atlas.execution import paper,challenge
from atlas.cycle import run_stage

class HardeningTests(unittest.TestCase):
    def test_discovery_expansion_fresh_only_preserves_base(self):
        now=20000000
        def row(pair,at,liquidity="VERY_LOW"):
            return {"pair":pair,"base":pair[:-3],"altname":pair,"is_trade_signal":False,
                    "observed_at_epoch":at,"candle_time":at-901,
                    "quote_volume_24h_usd":100,"liquidity_tier":liquidity}
        base=[{"pair":"BTCUSD"}]
        snapshot={"last_scan_utc":now,"markets":{p:[row(p,t)] for p,t in
                 (("BTCUSD",now-1),("ALTUSD",now-1),("STALEUSD",now-3601),("FUTUREUSD",now+1),("USDTUSD",now-1))}}
        original=copy.deepcopy(snapshot)
        result,n=extend_shadow_discovery(base,snapshot,now)
        self.assertEqual(n,1)
        self.assertEqual([x["pair"] for x in result],["BTCUSD","ALTUSD"])
        self.assertTrue(result[1]["shadow_discovery_pair"])
        self.assertNotIn("quote_volume",result[1]) # old broad ticker never masquerades as fresh
        self.assertEqual(snapshot,original)
        self.assertEqual(base,[{"pair":"BTCUSD"}])
    def test_expanded_scanner_only_in_shadow_and_freezes_actual_discovery_time(self):
        from atlas.strategies import discovery as scanner
        from tests.test_news_capture import T,digest
        hour=int(T//3600)*3600
        bars=[{"time":hour-(60-i)*3600,"open":100,"close":101,"high":102,"low":99,"volume":1} for i in range(60)]
        d={"last_scan_utc":T-1,"markets":{"ALTUSD":[{"pair":"ALTUSD","base":"ALT",
            "observed_at_epoch":T-2,"candle_time":T-1000,"quote_volume_24h_usd":1000,
            "liquidity_tier":"VERY_LOW","events":["BREAKOUT_UP"],"is_trade_signal":False}]}}
        for enabled in (False,True):
            state=scanner.fresh_state()
            with patch.object(scanner,"load_state",return_value=state), \
                    patch.object(scanner,"read_context",side_effect=lambda p:d if p=="market_discovery_state.json" else digest() if p=="market_context.json" else {}), \
                    patch.object(scanner.bot,"get_universe",return_value=[]), \
                    patch.object(scanner,"hourly_bars",return_value=bars), \
                    patch.object(scanner,"calc_features",return_value={"relative_volume":2}), \
                    patch.object(scanner,"candle_board",return_value={}), \
                    patch.object(scanner.confluence,"evaluate",return_value=None), \
                    patch.object(scanner,"discover",return_value=[("hourly_impulse","LONG","test")]), \
                    patch.object(scanner,"ticker_quote",return_value={"bid":99,"ask":101}) as quote, \
                    patch.object(scanner,"save_state",return_value=0), \
                    patch.object(scanner,"dispatch_research_alerts",return_value={}), \
                    patch.object(scanner.time,"time",return_value=T), patch.object(scanner.time,"sleep"):
                diagnostic=scanner.run(include_discovery_candidates=enabled)
            self.assertEqual(len(state["signals"]),int(enabled))
            self.assertEqual(quote.call_count,int(enabled))
            if enabled:
                signal=state["signals"][0]
                self.assertEqual(signal["alert_status"],"OBSERVATION_ONLY")
                self.assertEqual(signal["learning_context"]["market"]["as_of_epoch"],T-2)
                self.assertNotIn("market_ticker",signal["learning_context"])
                self.assertEqual(diagnostic["research_alerts_queued"],0)
                pending,_=scanner.extend_universe_with_active_pairs([],state["signals"])
                self.assertTrue(pending[0]["shadow_discovery_pair"])

    def test_cost_sensitivity_uses_verified_fill_notional_and_never_mutates(self):
        row={"pair":"X","direction":"LONG","signal_time":100,"entry_time":3700,
             "exit_time":7300,"entry":100,"exit":110,"qty":2,"net_pnl":20,
             "total_execution_cost":1,"execution_cost_model":"spread_plus_slippage_only"}
        unknown={**row,"pair":"Y","execution_cost_model":"UNKNOWN"}
        state={"updated_utc":8000,"momentum":{"closed":[row,unknown]},
               "momentum_risk_scenarios":{"risk_35":{"closed":[row,row]}},
               "daily_rs":{"transactions":[{"time":3700,"pair":"X","side":"BUY",
                    "quantity":2,"price":100,"notional":200,"estimated_cost":.12}]}}
        original=copy.deepcopy(state)
        r=report(state)
        self.assertEqual(r["legacy_momentum"]["known_spread_slippage_only"],1)
        self.assertEqual(r["legacy_momentum"]["gross_before_existing_friction_usd"],21)
        self.assertAlmostEqual(r["legacy_momentum"]["scenarios"]["26"]["additional_commission_usd"],1.092)
        self.assertAlmostEqual(r["legacy_momentum"]["scenarios"]["26"]["adjusted_closed_pnl_usd"],18.908)
        self.assertIsNone(r["risk_tiers"]["risk_35"]["scenarios"]["26"]["adjusted_closed_pnl_usd"])
        self.assertAlmostEqual(r["daily_relative_strength"]["additional_commission_usd"]["26"],.52)
        self.assertEqual(state,original)
        with self.assertRaises(ValueError):report(state,[-1])
    def test_nonfinite_values_never_count_as_completed_or_account_numbers(self):
        signals=[{"strategy":"x","direction":"LONG","markouts":{"24":{"net_return_pct":v}}}
                 for v in ("NaN","Inf",1)]
        stats=next(iter(strategy_statistics(signals).values()))
        self.assertEqual(stats["completed_24h"],1)
        self.assertEqual(stats["mean_net_24h_pct"],1)
        r=coordinate({}, {},challenge={"momentum":{"equity":float("inf"),"max_drawdown_pct":float("nan")}})
        json.dumps(r,allow_nan=False)
    def test_paper_scanner_has_no_hidden_challenge_call(self):
        # The canonical paper scanner owns only its ledger; verify the existing
        # source boundary without running scanners or touching real history.
        import ast,inspect
        tree=ast.parse(inspect.getsource(paper.main))
        self.assertFalse(any(isinstance(n,ast.Call) and
              (getattr(n.func,"attr",None)=="run_shadow" or getattr(n.func,"id",None)=="run_shadow")
              for n in ast.walk(tree)))
        self.assertTrue(callable(challenge.run_shadow))
