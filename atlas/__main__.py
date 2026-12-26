"""Offline developer CLI. Separate DB only; never runs network/order workflows."""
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
    args = parser.parse_args()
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
