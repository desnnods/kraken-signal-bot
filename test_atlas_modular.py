import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from atlas.core import Controller, trade_summary
from atlas.storage import Archive, git_blob
from atlas.contracts import Evidence
import atlas_common
from atlas import indicators
import research_storage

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

if __name__=="__main__":
    unittest.main()
