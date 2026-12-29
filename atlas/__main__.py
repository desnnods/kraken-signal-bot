"""Paper-only developer CLI; explicit public-data research, never orders."""
import argparse
import json
import subprocess
from pathlib import Path
from .storage import Archive
from .core import Controller

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    inventory = sub.add_parser("inventory")
    inventory.add_argument("commit")
    migrate = sub.add_parser("migrate")
    migrate.add_argument("--root", required=True, type=Path)
    migrate.add_argument("--inventory", required=True, type=Path)
    migrate.add_argument("--allow-partial", action="store_true")
    for verb in ("audit","replay"):
        sub.add_parser(verb).add_argument("snapshot")
    sub.add_parser("backup").add_argument("destination",type=Path)
    export = sub.add_parser("export")
    export.add_argument("snapshot")
    export.add_argument("destination",type=Path)
    head = sub.add_parser("head")
    head.add_argument("--stream",default="public-shadow")
    progress = sub.add_parser("progress")
    progress.add_argument("--stream",default="public-shadow")
    progress.add_argument("--slot",required=True)
    cycle = sub.add_parser("cycle")
    cycle.add_argument("snapshot")
    cycle.add_argument("--slot",required=True,help="UTC hourly slot, e.g. 2026-12-27T00:00Z")
    cycle.add_argument("--stream",default="public-shadow")
    score = sub.add_parser("score-frozen-smoke")
    score.add_argument("record",type=Path)
    tree = sub.add_parser("quant-tree", help="Isolated historical boosted-tree challenger")
    tree.add_argument("research", type=Path)
    tree.add_argument("--start", required=True, help="UTC midnight")
    tree.add_argument("--end", required=True, help="UTC midnight")
    args = parser.parse_args()
    if args.command=="quant-tree":
        from .legacy_storage import read_research
        from .learning.quant_tree import walk_forward
        print(json.dumps(walk_forward(read_research(args.research),args.start,args.end),indent=2))
        return

    if args.command=="score-frozen-smoke":
        from .learning.policy import score_frozen_smoke
        print(json.dumps(score_frozen_smoke(json.loads(args.record.read_text())),indent=2))
        return
    if args.command == "inventory":
        commit = subprocess.check_output(["git","rev-parse","--verify",args.commit+"^{commit}"],text=True).strip()
        tree = subprocess.check_output(["git","ls-tree","-r","-z",commit])
        files = {}
        for record in tree.split(b"\0"):
            if not record:
                continue
            meta, name = record.split(b"\t",1)
            _, kind, sha = meta.decode().split()
            path = name.decode()
            if kind == "blob" and (path.endswith(".json") or path.endswith(".gz")):
                files[path] = sha
        print(json.dumps({"source_commit":commit,"files":files},indent=2))
        return
    if args.db is None:
        parser.error("--db required for this command")
    archive = Archive(args.db)
    try:
        if args.command=="migrate":
            inventory=json.loads(args.inventory.read_text())
            snapshot=archive.ingest(args.root,inventory,allow_partial=args.allow_partial)
            print(json.dumps({"snapshot":snapshot, **archive.manifest(snapshot)},indent=2))
        elif args.command=="cycle":
            from datetime import datetime, timezone
            from .cycle import PaperCycle
            slot=datetime.strptime(args.slot,"%Y-%m-%dT%H:00Z").replace(tzinfo=timezone.utc)
            if abs((datetime.now(timezone.utc)-slot).total_seconds())>3600:
                parser.error("Public shadow cycle requires current UTC slot")
            print(json.dumps(PaperCycle(archive).run(args.snapshot,args.slot,stream=args.stream),indent=2))
        elif args.command=="progress":
            print(json.dumps(archive.staged_progress(args.stream,args.slot),indent=2))
        elif args.command=="head":
            row=archive.db.execute("SELECT snapshot_id FROM cycle_heads WHERE stream=?",(args.stream,)).fetchone()
            print(json.dumps({"stream":args.stream,"snapshot":row[0] if row else None}))
        elif args.command=="export":
            if archive.manifest(args.snapshot).get("origin")=="staged_paper_checkpoint":
                parser.error("Incomplete staged checkpoints cannot be exported through production-facing CLI")
            if archive.manifest(args.snapshot).get("cycle_mode")=="synthetic-fixture":
                parser.error("Synthetic checkpoints cannot be exported through production-facing CLI")
            archive.export(args.snapshot,args.destination)
        elif args.command=="backup":
            archive.backup(args.destination)
        else:
            controller=Controller(archive,args.snapshot)
            results=(controller.run() if args.command=="audit" else controller.replay())
            print(json.dumps([{"department":r.department,"status":r.status,
                "source_commit":r.source_commit,"payload":r.payload} for r in results],indent=2))
    finally:
        archive.close()
if __name__=="__main__":
    main()
