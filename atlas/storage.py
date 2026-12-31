"""Transactional, content-addressed archive; legacy files are never modified."""
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
import hashlib
import json
import re
import sqlite3

from .contracts import canonical

HEX = re.compile(r"[0-9a-f]{40}")
SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
 id TEXT PRIMARY KEY, source_commit TEXT NOT NULL, manifest BLOB NOT NULL,
 complete INTEGER NOT NULL CHECK(complete IN (0,1))
);
CREATE TABLE IF NOT EXISTS blobs (
 sha256 TEXT PRIMARY KEY, git_sha TEXT NOT NULL, payload BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
 snapshot_id TEXT NOT NULL REFERENCES snapshots(id), path TEXT NOT NULL,
 sha256 TEXT NOT NULL REFERENCES blobs(sha256), PRIMARY KEY(snapshot_id,path)
);
CREATE TABLE IF NOT EXISTS evidence (
 snapshot_id TEXT NOT NULL REFERENCES snapshots(id), department TEXT NOT NULL,
 digest TEXT NOT NULL, status TEXT NOT NULL, payload BLOB NOT NULL,
 PRIMARY KEY(snapshot_id,department,digest,status)
);
CREATE TABLE IF NOT EXISTS cycle_heads (
 stream TEXT PRIMARY KEY, snapshot_id TEXT NOT NULL REFERENCES snapshots(id)
);
CREATE TABLE IF NOT EXISTS cycle_results (
 stream TEXT NOT NULL, slot TEXT NOT NULL, parent_id TEXT NOT NULL REFERENCES snapshots(id),
 snapshot_id TEXT NOT NULL REFERENCES snapshots(id), result BLOB NOT NULL,
 PRIMARY KEY(stream,slot)
);
CREATE TABLE IF NOT EXISTS cycle_progress (
 stream TEXT NOT NULL, slot TEXT NOT NULL, parent_id TEXT NOT NULL REFERENCES snapshots(id),
 snapshot_id TEXT NOT NULL REFERENCES snapshots(id), progress BLOB NOT NULL,
 PRIMARY KEY(stream,slot)
);
CREATE TABLE IF NOT EXISTS cycle_failures (
 id INTEGER PRIMARY KEY, stream TEXT NOT NULL, slot TEXT NOT NULL,
 parent_id TEXT NOT NULL REFERENCES snapshots(id), stage TEXT NOT NULL,
 error TEXT NOT NULL, recorded_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""
def git_blob(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()

def safe_path(root, name):
    rel = PurePosixPath(name)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts or "\\" in name:
        raise ValueError(f"Unsafe snapshot path: {name}")
    root = Path(root).resolve()
    target = root.joinpath(*rel.parts).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"Path escapes snapshot root: {name}")
    return target

class Archive:
    def __init__(self, path):
        self.path = Path(path)
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.rollback()
            raise
        else:
            self.db.commit()

    def ingest(self, root, inventory, *, allow_partial=False):
        source = inventory["source_commit"]
        expected = inventory["files"]
        if not HEX.fullmatch(source) or not expected:
            raise ValueError("Pinned commit and nonempty file inventory required")
        records, missing = {}, []
        roots = {"paper_state.json", "challenge_paper_state.json", "live_research_state.json",
                 "learning_feedback_state.json", "market_context.json",
                 "market_discovery_state.json", "market_team_state.json"}
        if not roots.issubset(expected):
            raise ValueError("Inventory omits required state ledgers")
        for name, sha in sorted(expected.items()):
            if not HEX.fullmatch(sha):
                raise ValueError("Invalid Git blob SHA")
            path = safe_path(root, name)
            if not path.is_file():
                missing.append(name)
                continue
            data = path.read_bytes()
            if git_blob(data) != sha:
                raise ValueError(f"Git blob mismatch: {name}")
            records[name] = (hashlib.sha256(data).hexdigest(), sha, data)
        if missing and not allow_partial:
            raise ValueError("Missing state files; migration refused: " + ", ".join(missing))
        if not records:
            raise ValueError("No verified files")
        # A complete mirror also verifies logical compressed-ledger integrity.
        if not missing:
            from .legacy_storage import verify_research
            verify_research(safe_path(root, "live_research_state.json"))
        manifest = {"source_commit": source, "expected": expected,
                    "included": {k:v[0] for k,v in records.items()}, "missing": missing}
        encoded = canonical(manifest)
        identity = hashlib.sha256(encoded).hexdigest()
        with self.transaction():
            self.db.execute("INSERT OR IGNORE INTO snapshots VALUES (?,?,?,?)",
                            (identity, source, encoded, int(not missing)))
            for name,(digest,sha,data) in records.items():
                self.db.execute("INSERT OR IGNORE INTO blobs VALUES (?,?,?)", (digest,sha,data))
                self.db.execute("INSERT OR IGNORE INTO files VALUES (?,?,?)", (identity,name,digest))
        return identity

    def manifest(self, snapshot_id):
        row = self.db.execute("SELECT manifest FROM snapshots WHERE id=?", (snapshot_id,)).fetchone()
        if row is None:
            raise KeyError(snapshot_id)
        return json.loads(row[0])

    def read(self, snapshot_id, name):
        row = self.db.execute("""SELECT b.payload,b.sha256,b.git_sha FROM files f
            JOIN blobs b ON b.sha256=f.sha256 WHERE f.snapshot_id=? AND f.path=?""",
            (snapshot_id,name)).fetchone()
        if row is None:
            raise KeyError(name)
        data, digest, sha = row
        if hashlib.sha256(data).hexdigest()!=digest or git_blob(data)!=sha:
            raise ValueError(f"Archive integrity check failed: {name}")
        return data

    def export(self, snapshot_id, destination):
        destination = Path(destination)
        destination.mkdir(parents=True, exist_ok=False)
        for name in self.manifest(snapshot_id)["included"]:
            out = safe_path(destination,name)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(self.read(snapshot_id,name))

    def publish(self, messages):
        messages = tuple(messages)
        with self.transaction():
            for e in messages:
                if self.manifest(e.snapshot_id)["source_commit"] != e.source_commit:
                    raise ValueError("Evidence source differs from archived source")
                self.db.execute("INSERT OR IGNORE INTO evidence VALUES (?,?,?,?,?)",
                    (e.snapshot_id,e.department,e.digest,e.status,e.payload_json))

    def backup(self, destination):
        # SQLite's backup API includes committed WAL data, unlike plain file copy.
        target = Path(destination)
        if target.resolve() == self.path.resolve():
            raise ValueError("Backup cannot overwrite database")
        with target.open("xb"):
            pass
        try:
            with sqlite3.connect(target) as copy:
                self.db.backup(copy)
                if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Backup integrity failed")
        except BaseException:
            target.unlink(missing_ok=True)
            raise

    def cycle_result(self,stream,slot):
        row=self.db.execute("SELECT result FROM cycle_results WHERE stream=? AND slot=?",(stream,slot)).fetchone()
        return json.loads(row[0]) if row else None

    def assert_cycle_head(self,stream,parent):
        row=self.db.execute("SELECT snapshot_id FROM cycle_heads WHERE stream=?",(stream,)).fetchone()
        if row and row[0]!=parent:
            raise ValueError("Stale cycle parent; use the current stream head")

    def staged_progress(self,stream,slot):
        row=self.db.execute("SELECT snapshot_id,progress FROM cycle_progress WHERE stream=? AND slot=?",
                            (stream,slot)).fetchone()
        if row is None:
            return None
        progress=json.loads(row[1])
        manifest=self.manifest(row[0])
        if (manifest.get("origin")!="staged_paper_checkpoint"
                or manifest.get("progress_sha256")!=hashlib.sha256(canonical(progress)).hexdigest()):
            raise ValueError("Staged checkpoint evidence integrity failure")
        return {"snapshot":row[0],**progress}

    def _checkpoint_records(self, parent, data, mode):
        """Guard the transaction boundary, not just the caller's scratch directory."""
        baseline = self.manifest(parent)
        if baseline.get("missing") or baseline.get("origin") == "staged_paper_checkpoint":
            raise ValueError("Incomplete checkpoint parent")
        if baseline.get("cycle_mode") not in (None, mode):
            raise ValueError("Cross-mode checkpoint is forbidden")
        chunk_prefix = "live_research_state.json.chunks/"
        # Chunk layout may change after a lossless rewrite; all previous blobs
        # stay in the immutable parent snapshot. All other paths must survive.
        old = {n for n in baseline["included"] if not n.startswith(chunk_prefix)}
        new = {n for n in data if not n.startswith(chunk_prefix)}
        if old != new:
            raise ValueError("Checkpoint file inventory changed")
        for name, raw in data.items():
            if name.startswith(chunk_prefix) and not re.fullmatch(
                    r"live_research_state[.]json[.]chunks/[0-9a-f]{64}[.]gz", name):
                raise ValueError("Invalid checkpoint chunk path")
            if name.startswith("research_records/") and raw != self.read(parent, name):
                raise ValueError("Historical research record modified")
        return baseline, {name:(hashlib.sha256(raw).hexdigest(),git_blob(raw),raw)
                          for name,raw in data.items()}

    def save_stage(self,stream,slot,parent,data,mode,progress):
        """Persist validated scratch state without advancing the committed stream."""
        from .cycle import STAGES
        baseline, records = self._checkpoint_records(parent, data, mode)
        stages = progress.get("stages", [])
        if (progress.get("parent_snapshot") != parent or progress.get("mode") != mode
                or not stages or tuple(row.get("stage") for row in stages) != STAGES[:len(stages)]
                or any(row.get("result", {}).get("coverage_status") != "OBSERVED" for row in stages)):
            raise ValueError("Invalid or degraded stage evidence")
        manifest={"source_commit":baseline["source_commit"],"origin":"staged_paper_checkpoint",
                  "parent_snapshot":parent,"cycle_mode":mode,"stream":stream,"slot":slot,
                  "progress_sha256":hashlib.sha256(canonical(progress)).hexdigest(),
                  "expected":{n:v[1] for n,v in records.items()},
                  "included":{n:v[0] for n,v in records.items()},"missing":[]}
        encoded=canonical(manifest)
        sid=hashlib.sha256(encoded).hexdigest()
        with self.transaction():
            if self.cycle_result(stream,slot):
                raise ValueError("Slot already committed; stale stage writer")
            self.assert_cycle_head(stream,parent)
            old=self.staged_progress(stream,slot)
            if old:
                if (old["parent_snapshot"]!=parent or old["mode"]!=mode
                        or old["code_sha256"]!=progress["code_sha256"]
                        or old["started_epoch"]!=progress["started_epoch"]
                        or old["stages"]!=progress["stages"][:-1]):
                    raise ValueError("Concurrent or incompatible staged checkpoint")
            elif len(progress["stages"])!=1:
                raise ValueError("First staged checkpoint must contain one stage")
            self.db.execute("INSERT OR IGNORE INTO snapshots VALUES (?,?,?,0)",(sid,baseline["source_commit"],encoded))
            for name,(digest,sha,raw) in records.items():
                self.db.execute("INSERT OR IGNORE INTO blobs VALUES (?,?,?)",(digest,sha,raw))
                self.db.execute("INSERT OR IGNORE INTO files VALUES (?,?,?)",(sid,name,digest))
            self.db.execute("INSERT INTO cycle_progress VALUES (?,?,?,?,?) ON CONFLICT(stream,slot) DO UPDATE SET snapshot_id=excluded.snapshot_id,progress=excluded.progress",
                            (stream,slot,parent,sid,canonical(progress)))
        return sid

    def record_cycle_failure(self,stream,slot,parent,stage,error):
        with self.transaction():
            self.db.execute("INSERT INTO cycle_failures(stream,slot,parent_id,stage,error) VALUES (?,?,?,?,?)",
                            (stream,slot,parent,stage,error))

    def commit_cycle(self,stream,slot,parent,data,mode,report):
        # Generated checkpoint bytes have Git-compatible blob hashes for integrity;
        # they are NOT a remote Git revision. Preserve parent provenance explicitly.
        from .cycle import STAGES
        baseline, records = self._checkpoint_records(parent, data, mode)
        manifest={"source_commit":baseline["source_commit"],"origin":"generated_paper_checkpoint",
                  "parent_snapshot":parent,"cycle_mode":mode,"stream":stream,"slot":slot,
                  "expected":{n:v[1] for n,v in records.items()},
                  "included":{n:v[0] for n,v in records.items()},"missing":[]}
        encoded=canonical(manifest)
        sid=hashlib.sha256(encoded).hexdigest()
        result={"stream":stream,"slot":slot,"parent_snapshot":parent,"snapshot":sid,
                "mode":mode,"status":"COMMITTED","report":report}
        with self.transaction():
            existing=self.cycle_result(stream,slot)
            if existing:
                if existing != result:
                    raise ValueError("Slot already committed with different evidence")
                return existing
            self.assert_cycle_head(stream,parent)
            staged = self.staged_progress(stream,slot)
            if (not staged or staged.get("parent_snapshot") != parent or staged.get("mode") != mode
                    or tuple(x.get("stage") for x in staged["stages"]) != STAGES
                    or report.get("stages") != staged["stages"]
                    or report.get("code_sha256") != staged.get("code_sha256")
                    or self.manifest(staged["snapshot"])["included"] != manifest["included"]):
                raise ValueError("Commit requires all validated stages and identical staged bytes")
            self.db.execute("INSERT OR IGNORE INTO snapshots VALUES (?,?,?,1)",(sid,baseline["source_commit"],encoded))
            for name,(digest,sha,raw) in records.items():
                self.db.execute("INSERT OR IGNORE INTO blobs VALUES (?,?,?)",(digest,sha,raw))
                self.db.execute("INSERT OR IGNORE INTO files VALUES (?,?,?)",(sid,name,digest))
            self.db.execute("INSERT INTO cycle_results VALUES (?,?,?,?,?)",
                            (stream,slot,parent,sid,canonical(result)))
            self.db.execute("INSERT INTO cycle_heads VALUES (?,?) ON CONFLICT(stream) DO UPDATE SET snapshot_id=excluded.snapshot_id",
                            (stream,sid))
            self.db.execute("DELETE FROM cycle_progress WHERE stream=? AND slot=?",(stream,slot))
        return result
