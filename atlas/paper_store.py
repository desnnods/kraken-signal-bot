"""Lossless SQLite checkpoint + queryable projection for isolated paper work."""
from collections import Counter
import argparse
import json
from pathlib import Path
import hashlib
from atlas.storage import Archive,git_blob,safe_path
from atlas.contracts import canonical
from atlas.identity import verify as verify_signal,digest
from atlas.legacy_storage import read_research
from atlas.learning.decision import Session

SCHEMA="""
CREATE TABLE IF NOT EXISTS paper_checkpoints (
 id TEXT PRIMARY KEY, stream TEXT NOT NULL, parent TEXT REFERENCES paper_checkpoints(id), manifest BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_heads (
 stream TEXT PRIMARY KEY, checkpoint_id TEXT NOT NULL REFERENCES paper_checkpoints(id)
);
CREATE TABLE IF NOT EXISTS paper_files (
 checkpoint_id TEXT NOT NULL REFERENCES paper_checkpoints(id), path TEXT NOT NULL,
 sha256 TEXT NOT NULL REFERENCES blobs(sha256), PRIMARY KEY(checkpoint_id,path)
);
CREATE TABLE IF NOT EXISTS paper_signals (
 checkpoint_id TEXT NOT NULL REFERENCES paper_checkpoints(id), ordinal INTEGER NOT NULL,
 signal_id TEXT, verified INTEGER NOT NULL, payload BLOB NOT NULL, PRIMARY KEY(checkpoint_id,ordinal)
);
CREATE UNIQUE INDEX IF NOT EXISTS paper_verified_signal ON paper_signals(checkpoint_id,signal_id) WHERE verified=1;
CREATE TABLE IF NOT EXISTS paper_decisions (
 checkpoint_id TEXT NOT NULL REFERENCES paper_checkpoints(id), signal_ordinal INTEGER NOT NULL,
 signal_id TEXT NOT NULL, payload BLOB NOT NULL, PRIMARY KEY(checkpoint_id,signal_id),
 FOREIGN KEY(checkpoint_id,signal_ordinal) REFERENCES paper_signals(checkpoint_id,ordinal)
);
CREATE TABLE IF NOT EXISTS paper_execution_results (
 checkpoint_id TEXT NOT NULL, signal_id TEXT NOT NULL, payload BLOB NOT NULL,
 PRIMARY KEY(checkpoint_id,signal_id), FOREIGN KEY(checkpoint_id,signal_id) REFERENCES paper_decisions(checkpoint_id,signal_id)
);
CREATE TABLE IF NOT EXISTS paper_outcomes (
 checkpoint_id TEXT NOT NULL, signal_id TEXT NOT NULL, payload BLOB NOT NULL,
 PRIMARY KEY(checkpoint_id,signal_id), FOREIGN KEY(checkpoint_id,signal_id) REFERENCES paper_decisions(checkpoint_id,signal_id)
);
CREATE TABLE IF NOT EXISTS paper_strategy_versions (
 checkpoint_id TEXT NOT NULL REFERENCES paper_checkpoints(id), strategy_key TEXT NOT NULL,
 payload BLOB NOT NULL, PRIMARY KEY(checkpoint_id,strategy_key)
);
CREATE TABLE IF NOT EXISTS paper_account_events (
 checkpoint_id TEXT NOT NULL REFERENCES paper_checkpoints(id), ordinal INTEGER NOT NULL, payload BLOB NOT NULL,
 PRIMARY KEY(checkpoint_id,ordinal)
);
"""

class PaperStore:
    """Reuse the existing WAL/FULL, content-addressed archive and backup API."""
    def __init__(self,path):
        self.archive=Archive(path);self.db=self.archive.db;self.db.executescript(SCHEMA)
    def close(self):self.archive.close()
    def head(self,stream):
        row=self.db.execute("SELECT checkpoint_id FROM paper_heads WHERE stream=?",(stream,)).fetchone()
        return row[0] if row else None
    def import_checkpoint(self,root,stream,*,parent=None):
        root=Path(root)
        if not isinstance(stream,str) or not stream.startswith("isolated-"):
            raise ValueError("Only separate paper streams are allowed")
        names=["live_research_state.json","isolated_decision_checkpoint.json"]
        manifest=json.loads((root/names[0]).read_bytes())
        if "_atlas_storage" in manifest:
            # Hash-validation occurs when the logical research record is read.
            names.extend(f"live_research_state.json.chunks/{row['sha256']}.gz" for row in manifest["chunks"])
        # Preserve optional source context, supervised report, and health input if present.
        names.extend(n for n in ("market_context.json","market_discovery_state.json","supervised_report.json","health.json") if (root/n).is_file())
        raw={n:safe_path(root,n).read_bytes() for n in sorted(set(names))}
        research=read_research(root/names[0]);session=json.loads(raw[names[1]])
        # Reject a tampered checkpoint rather than normalize away errors.
        Session(session["account"],session["registry"],previous=session)
        if session["account"]["account_id"]!=stream:raise ValueError("Paper stream/account mismatch")
        if any(safe_path(root,n).read_bytes()!=b for n,b in raw.items()):
            raise ValueError("Source changed during migration")
        signals=research["signals"]
        ids=Counter(s["id"] for s in signals if isinstance(s,dict) and isinstance(s.get("id"),str))
        signal_rows=[];verified={}
        for i,s in enumerate(signals):
            sid=s.get("id") if isinstance(s,dict) else None
            valid=isinstance(s,dict) and "identity" in s
            if valid:
                verify_signal(s)
                if ids[sid]!=1:raise ValueError("Duplicate verified signal identity")
                verified[sid]=i
            signal_rows.append((i,sid if isinstance(sid,str) else None,int(valid),canonical(s)))
        for sid,d in session["decisions"].items():
            if (sid not in verified or d.get("signal_id")!=sid or
                    d.get("sha256")!=digest({k:v for k,v in d.items() if k!="sha256"}) or
                    d.get("identity_sha256")!=signals[verified[sid]]["identity"]["sha256"]):
                raise ValueError("Invalid or orphaned decision")
        for group in ("execution_results","outcomes"):
            if not set(session[group])<=set(session["decisions"]):
                raise ValueError("Orphaned execution/outcome")
            for sid,row in session[group].items():
                if row.get("signal_id")!=sid:raise ValueError("Outcome identity mismatch")
                if group=="outcomes" and row.get("markout")!=signals[verified[sid]].get("markouts",{}).get(str(row.get("horizon"))):
                    raise ValueError("Outcome does not match preserved signal markout")
        files={n:hashlib.sha256(b).hexdigest() for n,b in raw.items()}
        body={"stream":stream,"parent":parent,"files":files,
              "counts":{"signals":len(signal_rows),"verified_signals":len(verified),
              "decisions":len(session["decisions"]),"execution_results":len(session["execution_results"]),
              "outcomes":len(session["outcomes"]),"strategy_versions":len(session["registry"]["entries"]),
              "account_events":len(session["account"]["events"])}}
        key=digest(body)
        with self.archive.transaction():
            existing=self.db.execute("SELECT id FROM paper_checkpoints WHERE id=?",(key,)).fetchone()
            if existing:return key,body
            if self.head(stream)!=parent:raise ValueError("Paper stream changed; no overwrite")
            if parent:
                # The prior raw checkpoint remains available; decisions, outcomes
                # and events cannot regress in new snapshots.
                old=json.loads(self._read(parent,"isolated_decision_checkpoint.json"))
                for field in ("decisions","execution_results","outcomes"):
                    if any(session[field].get(k)!=v for k,v in old[field].items()):
                        raise ValueError("Historical decision evidence changed")
                for old_rows,new_rows in ((old["registry"]["events"],session["registry"]["events"]),
                                          (old["account"]["events"],session["account"]["events"])):
                    if new_rows[:len(old_rows)]!=old_rows:raise ValueError("History changed")
                old_signals=self.db.execute("SELECT ordinal,signal_id,verified,payload FROM paper_signals WHERE checkpoint_id=? ORDER BY ordinal",(parent,)).fetchall()
                if len(signal_rows)<len(old_signals):raise ValueError("Research history lost")
                for i,sid,valid,payload in old_signals:
                    current=signal_rows[i];a=json.loads(payload);b=json.loads(current[3])
                    if current[:3]!=(i,sid,valid) or any(b.get(k)!=a[k] for k in ("identity","learning_context","shadow_decision") if isinstance(a,dict) and k in a):
                        raise ValueError("Historical signal identity/context changed")
                    if isinstance(a,dict) and any(b.get("markouts",{}).get(k)!=v for k,v in a.get("markouts",{}).items()):
                        raise ValueError("Historical markout changed")
            self.db.execute("INSERT INTO paper_checkpoints VALUES (?,?,?,?)",(key,stream,parent,canonical(body)))
            for n,b in raw.items():
                self.db.execute("INSERT OR IGNORE INTO blobs VALUES (?,?,?)",(files[n],git_blob(b),b))
                self.db.execute("INSERT INTO paper_files VALUES (?,?,?)",(key,n,files[n]))
            self.db.executemany("INSERT INTO paper_signals VALUES (?,?,?,?,?)",[(key,*r) for r in signal_rows])
            self.db.executemany("INSERT INTO paper_decisions VALUES (?,?,?,?)",[(key,verified[sid],sid,canonical(d)) for sid,d in session["decisions"].items()])
            for table,field in (("paper_execution_results","execution_results"),("paper_outcomes","outcomes")):
                self.db.executemany(f"INSERT INTO {table} VALUES (?,?,?)",[(key,sid,canonical(row)) for sid,row in session[field].items()])
            self.db.executemany("INSERT INTO paper_strategy_versions VALUES (?,?,?)",[(key,k,canonical(v)) for k,v in session["registry"]["entries"].items()])
            self.db.executemany("INSERT INTO paper_account_events VALUES (?,?,?)",[(key,i,canonical(v)) for i,v in enumerate(session["account"]["events"])])
            self.db.execute("INSERT INTO paper_heads VALUES (?,?) ON CONFLICT(stream) DO UPDATE SET checkpoint_id=excluded.checkpoint_id",(stream,key))
        return key,body
    def _read(self,key,name):
        row=self.db.execute("SELECT b.payload,b.sha256,b.git_sha FROM paper_files f JOIN blobs b ON b.sha256=f.sha256 WHERE f.checkpoint_id=? AND f.path=?",(key,name)).fetchone()
        if row is None:raise KeyError(name)
        raw,sha,git=row
        if hashlib.sha256(raw).hexdigest()!=sha or git_blob(raw)!=git:raise ValueError("Paper checkpoint integrity failure")
        return raw
    def export(self,key,destination):
        row=self.db.execute("SELECT manifest FROM paper_checkpoints WHERE id=?",(key,)).fetchone()
        if row is None:raise KeyError(key)
        body=json.loads(row[0])
        if digest(body)!=key:raise ValueError("Checkpoint manifest integrity failure")
        raw={name:self._read(key,name) for name in body["files"]}
        if any(hashlib.sha256(value).hexdigest()!=body["files"][name] for name,value in raw.items()):
            raise ValueError("Checkpoint file manifest mismatch")
        destination=Path(destination);destination.mkdir(parents=True,exist_ok=False)
        for name,value in raw.items():
            path=safe_path(destination,name);path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(value)
        return body

def main(argv=None):
    """Manual migration/restore only; no scanner, private API or order calls."""
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("database", type=Path)
    sub=p.add_subparsers(dest="action",required=True)
    imp=sub.add_parser("import");imp.add_argument("stream");imp.add_argument("root",type=Path)
    imp.add_argument("--parent",help="Expected current checkpoint hash; omit for a new stream")
    exp=sub.add_parser("export");exp.add_argument("checkpoint");exp.add_argument("destination",type=Path)
    bak=sub.add_parser("backup");bak.add_argument("destination",type=Path)
    args=p.parse_args(argv);store=PaperStore(args.database)
    try:
        if args.action=="import":
            key,body=store.import_checkpoint(args.root,args.stream,parent=args.parent)
            print(json.dumps({"checkpoint":key,**body},indent=2))
        elif args.action=="export":print(json.dumps(store.export(args.checkpoint,args.destination),indent=2))
        else:store.archive.backup(args.destination)
    finally:store.close()

if __name__=="__main__":main()
