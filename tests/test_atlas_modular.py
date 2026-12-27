import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from atlas.core import Controller, trade_summary
from atlas.storage import Archive, git_blob
from atlas.contracts import Evidence
from atlas.legacy import atlas_common
from atlas import indicators
from atlas import legacy_storage as research_storage

class ModularTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.source=self.root/"source"
        self.source.mkdir()
        self.archive=Archive(self.root/"research.sqlite")
        self.addCleanup(self.archive.close)
        trade={"pair":"X","direction":"LONG","entry_time":1,"exit_time":2,
               "entry":100,"exit":90,"net_pnl_est":-10,"net_pnl":-10}
        account={"closed":[trade],"open":[],"equity":9990}
        values={"paper_state.json":{"closed":[trade]},
                "challenge_paper_state.json":{"daily_rs":{"transactions":[]},
                    "momentum":account,"momentum_risk_scenarios":{
                        "risk_35":account,"risk_50":account,"risk_100":account}},
                "learning_feedback_state.json":{"cross_department_learning":{"coverage":{}},
                    "experiments":{"rounds":[{"manifest":{"sha256":"old"}}]}},
                "market_context.json":{},"market_discovery_state.json":{},
                "market_team_state.json":{"history":[{"old":1}]},
                "research_records/example.json":{"loss":-100}}
        for name,value in values.items():
            f=self.source/name
            f.parent.mkdir(parents=True,exist_ok=True)
            f.write_text(json.dumps(value))
        with patch.object(research_storage,"INLINE_BYTES",1),patch.object(research_storage,"CHUNK_BYTES",16):
            research_storage.write_research(self.source/"live_research_state.json",
                                           {"signals":[],"candle_board":{},"unknown":"preserve"})
        self.inventory={"source_commit":"a"*40,"files":{
            str(p.relative_to(self.source)):git_blob(p.read_bytes())
            for p in self.source.rglob("*") if p.is_file()}}

    def ingest(self,**kwargs):
        return self.archive.ingest(self.source,self.inventory,**kwargs)

    def test_roundtrip_idempotent_backup(self):
        with patch.object(research_storage,"CHUNK_BYTES",16):
            sid=self.ingest()
            self.assertEqual(self.ingest(),sid)
        self.assertEqual(self.archive.db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0],1)
        self.assertFalse(self.archive.manifest(sid)["missing"])
        export=self.root/"export"
        self.archive.export(sid,export)
        for name in self.inventory["files"]:
            self.assertEqual((self.source/name).read_bytes(),(export/name).read_bytes())
        messages=Controller(self.archive,sid).run()
        self.assertEqual(len(messages),7)
        Controller(self.archive,sid).run()
        self.assertEqual(self.archive.db.execute("SELECT COUNT(*) FROM evidence").fetchone()[0],7)
        backup=self.root/"backup.sqlite"
        self.archive.backup(backup)
        with sqlite3.connect(backup) as copy:
            self.assertEqual(copy.execute("PRAGMA integrity_check").fetchone()[0],"ok")
            self.assertEqual(copy.execute("SELECT COUNT(*) FROM evidence").fetchone()[0],7)
        with self.assertRaises(FileExistsError):
            self.archive.backup(backup)

    def test_missing_chunks_fail_closed(self):
        next((self.source/"live_research_state.json.chunks").glob("*.gz")).unlink()
        with self.assertRaises(ValueError):
            self.ingest()
        self.assertEqual(self.archive.db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0],0)
        sid=self.ingest(allow_partial=True)
        self.assertTrue(self.archive.manifest(sid)["missing"])
        statuses={x.department:x.status for x in Controller(self.archive,sid).run()}
        self.assertEqual(statuses["research.replay"],"blocked")
        with self.assertRaises(ValueError):
            Controller(self.archive,sid).replay()

    def test_hash_mismatch_never_commits(self):
        (self.source/"paper_state.json").write_text("{}")
        with self.assertRaises(ValueError):
            self.ingest(allow_partial=True)
        self.assertEqual(self.archive.db.execute("SELECT COUNT(*) FROM blobs").fetchone()[0],0)

    def test_transaction_rollback_on_invalid_handoff(self):
        with patch.object(research_storage,"CHUNK_BYTES",16):
            sid=self.ingest()
        good=Evidence.create("good","a"*40,sid,"observed",{})
        bad=Evidence.create("bad","b"*40,sid,"observed",{})
        with self.assertRaises(ValueError):
            self.archive.publish([good,bad])
        self.assertEqual(self.archive.db.execute("SELECT COUNT(*) FROM evidence").fetchone()[0],0)

    def test_paths_and_inventory(self):
        self.inventory["files"]["../escape"]="a"*40
        with self.assertRaises(ValueError):
            self.ingest(allow_partial=True)
        del self.inventory["files"]["../escape"]
        del self.inventory["files"]["paper_state.json"]
        with self.assertRaises(ValueError):
            self.ingest(allow_partial=True)

    def test_duplicate_and_unknown_identity(self):
        t=json.loads((self.source/"paper_state.json").read_text())["closed"][0]
        s=trade_summary([t,t,{}],"net_pnl_est")
        self.assertEqual((s["raw_closed"],s["distinct_composite"],s["duplicate_composite"],
                          s["missing_identity"],s["losses"]),(3,1,1,1,2))
        self.assertEqual(s["modeled_pnl_measured"],-20)

    def test_compatibility(self):
        self.assertIs(atlas_common.rsi,indicators.rsi)
        self.assertIs(atlas_common.stop_fill_price,indicators.stop_fill_price)


class IntegrationContractsTest(unittest.TestCase):
    def test_legacy_modules_are_same_objects(self):
        import importlib
        for old,new in {
            "bot":"atlas.execution.paper","challenge_paper":"atlas.execution.challenge",
            "atlas_market":"atlas.intelligence.market_data","candle_board":"atlas.intelligence.candles",
            "market_discovery":"atlas.intelligence.discovery","market_intelligence":"atlas.intelligence.news",
            "signal_quality":"atlas.strategies.quality","confluence_research":"atlas.strategies.confluence",
            "live_research":"atlas.strategies.discovery","research_backtest":"atlas.strategies.backtest",
            "atlas_learning":"atlas.learning.adapters","learning_loop":"atlas.learning.feedback",
            "market_team":"atlas.learning.coordination","learning_experiments":"atlas.learning.experiments",
            "strategy_evolution":"atlas.learning.evolution","research_storage":"atlas.legacy_storage"
        }.items():
            self.assertIs(importlib.import_module('atlas.legacy.'+old),importlib.import_module(new))

    def test_partial_news_only_positive_observed_from_healthy_source(self):
        from atlas.learning.adapters import capture_context, news_features
        from datetime import datetime, timezone
        t=1700006400
        article={"source":"Cointelegraph","assets":["ETH"],"published_epoch":t-200,
                 "url":"https://example.org/article","risk_flag":True}
        news={"generated_utc":datetime.fromtimestamp(t-60,timezone.utc).isoformat(),
              "feed_errors":["CoinDesk: HTTP 429"],"articles":[article]}
        context=capture_context("ETHUSD","ETH",t,news,{})
        features=news_features({"learning_context":context,"detected_utc":t},{})
        self.assertEqual(features,{"partial_asset_headlines":"PRESENT","partial_risk_headlines":"PRESENT"})
        self.assertNotIn("news",context)
        self.assertEqual(news_features({"learning_context":capture_context("BTCUSD","BTC",t,news,{}),
                                       "detected_utc":t},{}),{})
        article["source"]="CoinDesk"
        self.assertNotIn("news_partial",capture_context("ETHUSD","ETH",t,news,{}))
        article["source"]="Cointelegraph"
        article["published_epoch"]=t+1
        self.assertNotIn("news_partial",capture_context("ETHUSD","ETH",t,news,{}))
        article["published_epoch"]=t-200
        news["feed_errors"]=["unknown failure"]
        self.assertNotIn("news_partial",capture_context("ETHUSD","ETH",t,news,{}))

    def test_overdue_classification_preserves_invalid_records(self):
        from atlas.learning.feedback import overdue_diagnostics,build_feedback
        from copy import deepcopy
        s={"id":"unique","pair":"X","direction":"LONG","entry_time":100,
           "entry_price":100,"execution_model_version":4,"status":"TRACKING",
           "markouts":{"1":{"net_return_pct":1,"exit_time":101}}}
        research={"updated_utc":200*3600,"signals":[s]}
        old=deepcopy(research)
        d=overdue_diagnostics(research)
        self.assertEqual(d["total"],build_feedback(research)["outcome_completeness"]["overdue"])
        self.assertEqual(sum(r["measurements"] for r in d["breakdown"] if r["reason"]=="premature_exit"),1)
        self.assertEqual(research,old)

if __name__=="__main__":
    unittest.main()
