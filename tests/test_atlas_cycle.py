"""Integration with explicitly synthetic public-feed fixtures; never market performance."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from urllib.error import HTTPError, URLError
from atlas.cycle import PaperCycle, STAGES, run_stage, public_preflight, retry_public_request, validate_transition, handoff_evidence
from atlas.storage import Archive,git_blob
from atlas.execution.challenge import fresh_state as challenge_state
from atlas.strategies.discovery import fresh_state as research_state

class PublicRetryTest(unittest.TestCase):
    def test_transient_retries_preserve_valid_response(self):
        feed=Mock(side_effect=[TimeoutError("temporary"),URLError("temporary"),{"pair":[] }])
        retried=Mock()
        with patch("atlas.cycle.time.sleep") as sleep:
            self.assertEqual(retry_public_request(feed,"OHLC",{},on_retry=retried),{"pair":[]})
        self.assertEqual(feed.call_count,3)
        self.assertEqual(retried.call_count,2)
        self.assertEqual([x.args[0] for x in sleep.call_args_list],[1,3])

    def test_nontransient_and_invalid_responses_not_retried(self):
        for exc in (ValueError("invalid"),HTTPError("https://api.kraken.com",404,"missing",{},None),
                    HTTPError("https://api.kraken.com",429,"busy",{"Retry-After":"60"},None)):
            feed=Mock(side_effect=exc)
            with patch("atlas.cycle.time.sleep") as sleep, self.assertRaises(type(exc)):
                retry_public_request(feed,"OHLC",{})
            self.assertEqual(feed.call_count,1)
            sleep.assert_not_called()

    def test_retry_exhausted_does_not_create_data(self):
        feed=Mock(side_effect=TimeoutError("temporary"))
        with patch("atlas.cycle.time.sleep"), self.assertRaises(TimeoutError):
            retry_public_request(feed,"Ticker")
        self.assertEqual(feed.call_count,3)


class ResearchLookaheadTest(unittest.TestCase):
    def test_prefetch_preserves_market_order_and_reads_no_quotes(self):
        from atlas.strategies import discovery as scanner
        markets=[{"pair":str(n)} for n in range(5)]
        with patch.object(scanner,"hourly_bars",side_effect=lambda p:[p]) as fetch, \
                patch.object(scanner,"ticker_quote") as quote:
            rows=[(c["pair"],f.result()) for c,f in scanner.hourly_lookahead(markets,2)]
        self.assertEqual(rows,[(str(n),[str(n)]) for n in range(5)])
        self.assertEqual(fetch.call_count,5)
        quote.assert_not_called()

    def test_prefetched_candle_rollover_forces_fresh_fetch(self):
        from atlas.strategies import discovery as scanner
        from concurrent.futures import Future
        f=Future(); f.set_result([{"time":0}])
        with patch.object(scanner.time,"time",return_value=7201), \
                patch.object(scanner,"hourly_bars",return_value=[{"time":3600}]) as fetch:
            self.assertEqual(scanner.current_hourly_bars("PAIR",f),[{"time":3600}])
        fetch.assert_called_once_with("PAIR")

    def test_default_scanner_stays_sequential(self):
        from atlas.strategies import discovery as scanner
        market=[{"pair":"A"}]
        with patch.object(scanner,"hourly_bars") as fetch:
            self.assertEqual(list(scanner.hourly_lookahead(market)),[(market[0],None)])
        fetch.assert_not_called()


class HandoffTest(unittest.TestCase):
    def test_news_partial_coverage_is_not_full_health(self):
        result=handoff_evidence("news",{},{"generated_utc":"2026-12-27T18:00:00Z",
            "feed_errors":["CoinDesk: HTTPError: 429","BLS Macro: HTTPError: 403"],
            "articles":[{"source":"Decrypt","published_epoch":1798390800}]})
        self.assertEqual(result["context_status"],"PARTIAL")
        self.assertEqual(result["available_feeds"],4)
        self.assertEqual(result["failed_feeds"],["BLS Macro","CoinDesk"])

    def test_missing_new_decision_rejects_checkpoint(self):
        before={"updated_utc":time.time()-30,"signals":[],"candle_board":{}}
        after={"updated_utc":time.time(),"signals":[{"id":"new"}],"candle_board":{}}
        with self.assertRaisesRegex(ValueError,"lacks a frozen shadow decision"):
            validate_transition("independent",before,after)

    def test_new_post_quote_decision_rejects_checkpoint(self):
        from atlas.learning import policy
        t=time.time()-10
        signal={"id":"new","pair":"TESTUSD","direction":"LONG","strategy":"hourly_impulse",
                "detected_utc":t,"entry_time":t+1}
        signal["shadow_decision"]=policy.sealed({"signal_id":"new","pair":"TESTUSD","direction":"LONG",
            "strategy":"hourly_impulse","action":"ABSTAIN","decision_epoch":t+2})
        before={"updated_utc":t-30,"signals":[],"candle_board":{}}
        after={"updated_utc":t+3,"signals":[signal],"candle_board":{}}
        with self.assertRaisesRegex(ValueError,"before quote"):
            validate_transition("independent",before,after)

class CycleTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.source=self.root/"source";self.source.mkdir()
        self.archive=Archive(self.root/"atlas.sqlite");self.addCleanup(self.archive.close)
        old="2025-01-01T00:00:00Z"
        paper={"pending":[],"open":[],"closed":[],"last_signal":{},"recent_signals":[],"alert_outbox":[],"last_scan_utc":old}
        ch=challenge_state();ch["updated_utc"]=old
        research=research_state();research["updated_utc"]=old
        files={"paper_state.json":paper,"challenge_paper_state.json":ch,
               "live_research_state.json":research,"market_context.json":{"generated_utc":old,"feed_errors":["old"],"articles":[]},
               "market_discovery_state.json":{"markets":{},"scans":[],"last_scan_utc":old},
               "market_team_state.json":{"generated_utc":old,"history":[]},
               "learning_feedback_state.json":{"generated_utc":old,"history":[]},
               "research_records/original.json":{"loss":-25}}
        for name,value in files.items():
            p=self.source/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(value))
        inv={"source_commit":"a"*40,"files":{name:git_blob((self.source/name).read_bytes()) for name in files}}
        self.seed=self.archive.ingest(self.source,inv)
        self.calls=[]
    def feed(self,endpoint,params=None):
        pair_keys={"SOLUSD":"SOL/USD","XXBTZUSD":"XBT/USD"}
        if endpoint=="AssetPairs":
            return {k:{"status":"online","wsname":v,"altname":k} for k,v in pair_keys.items()}
        ticker={"c":["100"],"v":["100000","100000"],"o":"99","h":["105","105"],"l":["95","95"],
                "p":["100","100"],"b":["99.9"],"a":["100.1"]}
        if endpoint=="Ticker":
            return {k:ticker for k in pair_keys}
        if endpoint=="OHLC":
            interval=int(params["interval"])*60
            current=int(time.time()//interval)*interval
            bars=[]
            for i in range(600):
                price=100+(i%7)*0.1
                bars.append([current-(599-i)*interval,price,price+0.3,price-0.3,price,price,1000,10])
            return {params["pair"]:bars,"last":current}
        raise AssertionError(endpoint)
    def runner(self,root,stage):
        self.calls.append(stage)
        cwd=Path.cwd()
        try:
            os.chdir(root)
            with patch("time.sleep"),patch("atlas.intelligence.news.parse_feed",return_value=([],None)),\
                 patch("atlas.intelligence.news.fear_greed",return_value={}),\
                 patch("atlas.intelligence.news.upcoming_bls_events",return_value=[]),\
                 patch("atlas.intelligence.news.upcoming_fomc_events",return_value=[]),\
                 patch("atlas.intelligence.news.kraken_market",return_value={"SOLUSD":{"last":100,"change_24h_pct":1,"volume_24h_base":100000}}),\
                 patch("urllib.request.urlopen",side_effect=AssertionError("unexpected network")):
                return run_stage(stage,self.feed)
        finally:
            os.chdir(cwd)
    def cycle(self,runner=None,slot="fixture-1",parent=None):
        return PaperCycle(self.archive).run(parent or self.seed,slot,stream="fixture-test",
            runner=runner or self.runner,preflight=lambda:public_preflight(self.feed),mode="synthetic-fixture")
    def test_direct_publish_without_complete_stage_evidence_rejected(self):
        manifest=self.archive.manifest(self.seed)
        data={name:self.archive.read(self.seed,name) for name in manifest["included"]}
        with self.assertRaisesRegex(ValueError,"all validated stages"):
            self.archive.commit_cycle("fixture-test","bad",self.seed,data,"synthetic-fixture",{})
        self.assertIsNone(self.archive.cycle_result("fixture-test","bad"))
        with self.assertRaisesRegex(ValueError,"inventory changed"):
            self.archive.commit_cycle("fixture-test","bad",self.seed,
                {k:v for k,v in data.items() if k!="challenge_paper_state.json"},
                "synthetic-fixture",{})
        bad=dict(data);bad["research_records/original.json"]=b"{}"
        with self.assertRaisesRegex(ValueError,"Historical research record modified"):
            self.archive.commit_cycle("fixture-test","bad",self.seed,bad,"synthetic-fixture",{})

    def test_complete_staged_bytes_required_and_prior_commit_unchanged(self):
        # Interrupt at the last transaction boundary, after all stages staged.
        with patch.object(self.archive,"commit_cycle",side_effect=RuntimeError("crash")):
            with self.assertRaises(RuntimeError):
                self.cycle()
        staged=self.archive.staged_progress("fixture-test","fixture-1")
        self.assertEqual(len(staged["stages"]),len(STAGES))
        files=self.archive.manifest(staged["snapshot"])["included"]
        data={name:self.archive.read(staged["snapshot"],name) for name in files}
        report={"stages":staged["stages"],"code_sha256":staged["code_sha256"]}
        changed=dict(data);changed["paper_state.json"]+=b" "
        with self.assertRaisesRegex(ValueError,"identical staged bytes"):
            self.archive.commit_cycle("fixture-test","fixture-1",self.seed,changed,
                                      "synthetic-fixture",report)
        self.assertIsNone(self.archive.cycle_result("fixture-test","fixture-1"))
        self.assertEqual(self.cycle()["status"],"COMMITTED")
        self.assertEqual(self.archive.read(self.seed,"paper_state.json"),
                         (self.source/"paper_state.json").read_bytes())

    def test_complete_real_specialist_chain_fixture(self):
        result=self.cycle()
        self.assertEqual(self.calls,list(STAGES))
        self.assertEqual(result["status"],"COMMITTED")
        sid=result["snapshot"]
        self.assertEqual(self.archive.manifest(sid)["cycle_mode"],"synthetic-fixture")
        feedback=json.loads(self.archive.read(sid,"learning_feedback_state.json"))
        research=json.loads(self.archive.read(sid,"live_research_state.json"))
        self.assertEqual(feedback["source_updated_utc"],research["updated_utc"])
        self.assertEqual(self.archive.read(sid,"research_records/original.json"),self.archive.read(self.seed,"research_records/original.json"))
        self.assertEqual(self.cycle(),result)
        self.assertEqual(self.calls,list(STAGES))
        with self.assertRaises(ValueError):
            PaperCycle(self.archive).run(sid,"other",mode="public-shadow",preflight=lambda:{})
        with self.assertRaises(ValueError):
            self.cycle(slot="other")
    def test_failure_leaves_parent_and_can_retry(self):
        def fail(root,stage):
            result=self.runner(root,stage)
            if stage=="challenge":
                raise RuntimeError("injected crash after staged write")
            return result
        with self.assertRaises(RuntimeError):
            self.cycle(fail)
        self.assertIsNone(self.archive.cycle_result("fixture-test","fixture-1"))
        self.assertEqual(self.archive.db.execute("SELECT COUNT(*) FROM cycle_heads").fetchone()[0],0)
        self.assertEqual(self.archive.db.execute("SELECT stage FROM cycle_failures").fetchone()[0],"challenge")
        self.assertEqual(self.archive.read(self.seed,"paper_state.json"),(self.source/"paper_state.json").read_bytes())
        self.assertEqual(self.cycle()["status"],"COMMITTED")
    def test_degraded_cycle_records_context_and_refuses_checkpoint(self):
        def degraded(root,stage):
            result=self.runner(root,stage)
            if stage=="paper":
                result["coverage_status"]="DEGRADED"
                result["failed_requests"]=[{"endpoint":"OHLC","pair":"TESTUSD","error":"TimeoutError"}]
            return result
        with self.assertRaisesRegex(ValueError,"TESTUSD"):
            self.cycle(degraded)
        error=self.archive.db.execute("SELECT error FROM cycle_failures").fetchone()[0]
        self.assertIn("TESTUSD",error)
        self.assertIsNone(self.archive.cycle_result("fixture-test","fixture-1"))
        self.assertEqual(self.archive.db.execute("SELECT COUNT(*) FROM cycle_heads").fetchone()[0],0)

    def test_backup_resume_reuses_only_validated_stages(self):
        def fail(root,stage):
            result=self.runner(root,stage)
            if stage=="challenge":
                raise RuntimeError("interrupted after stage write")
            return result
        with self.assertRaises(RuntimeError):
            self.cycle(fail)
        staged=self.archive.staged_progress("fixture-test","fixture-1")
        self.assertEqual([x["stage"] for x in staged["stages"]],list(STAGES[:4]))
        self.assertIsNone(self.archive.cycle_result("fixture-test","fixture-1"))
        self.assertIsNone(self.archive.db.execute("SELECT snapshot_id FROM cycle_heads").fetchone())
        self.assertEqual(self.archive.db.execute("SELECT complete FROM snapshots WHERE id=?",(staged["snapshot"],)).fetchone(),(0,))
        backup=self.root/"resume.sqlite"
        self.archive.backup(backup)
        recovered=Archive(backup)
        try:
            self.calls.clear()
            result=PaperCycle(recovered).run(self.seed,"fixture-1",stream="fixture-test",
                runner=self.runner,preflight=lambda:public_preflight(self.feed),mode="synthetic-fixture")
            self.assertEqual(self.calls,list(STAGES[4:]))
            self.assertEqual(result["status"],"COMMITTED")
            self.assertEqual([x["stage"] for x in result["report"]["stages"]],list(STAGES))
            self.assertIsNone(recovered.staged_progress("fixture-test","fixture-1"))
            self.assertEqual(recovered.read(result["snapshot"],"research_records/original.json"),
                             self.archive.read(self.seed,"research_records/original.json"))
            self.assertEqual(recovered.db.execute("PRAGMA integrity_check").fetchone(),("ok",))
        finally:
            recovered.close()

    def test_stage_checkpoint_is_not_a_valid_parent_and_code_change_refused(self):
        def fail(root,stage):
            if stage=="discovery":
                raise RuntimeError("test failure")
            return self.runner(root,stage)
        with self.assertRaises(RuntimeError):
            self.cycle(fail)
        staged=self.archive.staged_progress("fixture-test","fixture-1")
        from atlas.core import Controller
        with self.assertRaisesRegex(ValueError,"not a complete audit/replay source"):
            Controller(self.archive,staged["snapshot"])
        with self.assertRaisesRegex(ValueError,"staged state cannot be a cycle parent"):
            self.cycle(slot="other",parent=staged["snapshot"])
        with patch("atlas.cycle.code_fingerprint",return_value="changed-code"):
            with self.assertRaisesRegex(ValueError,"code changed"):
                self.cycle()
        self.assertIsNone(self.archive.cycle_result("fixture-test","fixture-1"))

    def test_expired_stage_progress_cannot_resume(self):
        def fail(root,stage):
            if stage=="discovery":
                raise RuntimeError("test failure")
            return self.runner(root,stage)
        with self.assertRaises(RuntimeError):
            self.cycle(fail)
        later=time.time()+3601
        with patch("time.time",return_value=later):
            with self.assertRaisesRegex(ValueError,"expired"):
                self.cycle()
        self.assertIsNone(self.archive.cycle_result("fixture-test","fixture-1"))

    def test_preflight_stale_no_checkpoint(self):
        def stale(endpoint,params):
            data=self.feed(endpoint,params)
            data["XBTUSD"][-1][0]-=7200
            return data
        with self.assertRaises(ValueError):
            PaperCycle(self.archive).run(self.seed,"fixture-2",stream="fixture-test",runner=self.runner,
                preflight=lambda:public_preflight(stale),mode="synthetic-fixture")
        self.assertFalse(self.calls)
        self.assertEqual(self.archive.db.execute("SELECT COUNT(*) FROM cycle_results").fetchone()[0],0)
if __name__=="__main__":
    unittest.main()
