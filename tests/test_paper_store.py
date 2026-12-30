from unittest import TestCase
from tempfile import TemporaryDirectory
from pathlib import Path
import json
from unittest.mock import patch
from atlas.legacy_storage import write_research, read_research
from atlas.paper_store import PaperStore
from atlas.learning import decision,register,policy
from atlas.execution import account_risk
from atlas.identity import freeze
from tests.test_signal_identity import signal,T

class PaperStoreTests(TestCase):
    def make(self,p):
        s=signal();s["entry_price"]=None;s["entry_time"]=None;s["identity"]=freeze(s)
        s["shadow_decision"]=policy.decide(s,{},None,T+1)
        d=decision.Session(account_risk.create("isolated-store",T),register.empty())
        d.decide(s,T+1);d.execute(s,T+2)
        (p/"live_research_state.json").write_text(json.dumps({"signals":[s],"updated_utc":T+2,"unknown_field":{"keep":True}},indent=2))
        (p/"isolated_decision_checkpoint.json").write_text(json.dumps(d.checkpoint(),indent=4))
        return d
    def test_lossless_roundtrip_projection_and_idempotence(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp);self.make(p);db=PaperStore(p/"archive.sqlite")
            try:
                k,m=db.import_checkpoint(p,"isolated-store")
                self.assertEqual(m["counts"]["signals"],1);self.assertEqual(m["counts"]["decisions"],1)
                self.assertEqual(db.import_checkpoint(p,"isolated-store")[0],k)
                dest=p/"restored";db.export(k,dest)
                for name in m["files"]:self.assertEqual((p/name).read_bytes(),(dest/name).read_bytes())
                db.archive.backup(p/"backup.sqlite")
                self.assertEqual(db.db.execute("PRAGMA integrity_check").fetchone()[0],"ok")
            finally:db.close()
    def test_orphan_or_rewrite_cannot_advance_head(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp);self.make(p);db=PaperStore(p/"archive.sqlite")
            try:
                k,_=db.import_checkpoint(p,"isolated-store")
                f=p/"live_research_state.json";s=json.loads(f.read_text());s["signals"]=[];f.write_text(json.dumps(s))
                with self.assertRaises(ValueError):db.import_checkpoint(p,"isolated-store",parent=k)
                self.assertEqual(db.head("isolated-store"),k)
            finally:db.close()

    def test_compressed_manifest_and_chunks_roundtrip(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp);self.make(p)
            f=p/"live_research_state.json";logical=json.loads(f.read_text())
            with patch("atlas.legacy_storage.INLINE_BYTES", 1), patch("atlas.legacy_storage.CHUNK_BYTES", 512):
                write_research(f,logical)
            db=PaperStore(p/"archive.sqlite")
            try:
                k,m=db.import_checkpoint(p,"isolated-store")
                self.assertGreater(len(m["files"]),2)
                dest=p/"restored";db.export(k,dest)
                self.assertEqual(read_research(dest/f.name),logical)
                for name in m["files"]:self.assertEqual((p/name).read_bytes(),(dest/name).read_bytes())
            finally:db.close()
