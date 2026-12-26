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
            from research_storage import verify_research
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
