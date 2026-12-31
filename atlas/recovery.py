"""Isolated department diagnostics; never advance the paper account stream.

Independent successful outputs are retained exclusively for audit. Failed
scratch writes are discarded, and dependent stages are blocked rather than
reading an old producer output. This is not a resumable execution checkpoint.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import shutil
import time

from atlas.contracts import canonical
from atlas.cycle import (STAGES, FILES, worker, public_preflight, ledger,
                         validate_transition, handoff_evidence, code_fingerprint)
from atlas.legacy_storage import verify_research

DEPENDENCIES = {"paper": (), "discovery": (), "news": (), "challenge": (),
                "independent": ("discovery", "news"),
                "coordination": ("discovery", "news", "independent", "challenge"),
                "learning": ("independent", "coordination")}


def diagnose(archive, snapshot, output, *, runner=worker, preflight=public_preflight,
             mode="public-shadow"):
    manifest = archive.manifest(snapshot)
    if (manifest.get("missing") or manifest.get("origin") == "staged_paper_checkpoint"
            or mode not in ("public-shadow", "synthetic-fixture")
            or manifest.get("cycle_mode") not in (None, mode)):
        raise ValueError("Complete compatible audit source required")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    started = time.time()
    code = code_fingerprint()
    rows = {}
    report = {"version":1,"mode":"isolated_paper_department_diagnostics",
              "source_mode":mode,"source_snapshot":snapshot,"source_commit":manifest["source_commit"],
              "code_sha256":code,"started_epoch":started,"departments":rows,
              "can_publish_account_state":False}
    try:
        report["preflight"] = preflight()
    except Exception as exc:
        report["preflight_error"] = type(exc).__name__+": "+str(exc)[:160]
    with TemporaryDirectory(prefix="atlas-diagnostic-") as temp:
        active = Path(temp)/"prior"
        archive.export(snapshot, active)
        for stage in STAGES:
            blocked = [dep for dep in DEPENDENCIES[stage]
                       if rows.get(dep,{}).get("status") != "OBSERVED"]
            if report.get("preflight_error") or blocked:
                rows[stage]={"status":"BLOCKED","dependencies":blocked,
                             "reason":"PREFLIGHT_FAILED" if report.get("preflight_error") else "FAILED_DEPENDENCY"}
                continue
            scratch = Path(temp)/stage
            shutil.copytree(active,scratch)
            try:
                before = ledger(scratch,stage)
                result = runner(scratch,stage)
                after = ledger(scratch,stage)
                stamp = validate_transition(stage,before,after)
                if result.get("coverage_status") != "OBSERVED":
                    raise ValueError("Department data incomplete")
                if code_fingerprint() != code:
                    raise ValueError("Diagnostic code changed")
                if stage == "independent":
                    verify_research(scratch/FILES[stage])
                if stage == "learning" and after.get("source_updated_utc") != ledger(scratch,"independent").get("updated_utc"):
                    raise ValueError("Learning handoff has stale source")
                # Preserve only owned output; never copy unexpected modifications
                # by a failed stage or other department into the next input.
                owned = [Path(FILES[stage])]
                if stage == "independent":
                    owned.extend(p.relative_to(scratch) for p in
                                 (scratch/"live_research_state.json.chunks").glob("*.gz"))
                handoff = handoff_evidence(stage,before,after)
                if stage == "news" and handoff.get("context_status") == "UNAVAILABLE":
                    raise ValueError("No healthy news producer context")
                artifact = {}
                stage_dir = output/stage
                stage_dir.mkdir()
                for path in owned:
                    raw=(scratch/path).read_bytes()
                    dest=stage_dir/path;dest.parent.mkdir(parents=True,exist_ok=True)
                    with dest.open("xb") as h:
                        h.write(raw)
                    artifact[str(path)]=hashlib.sha256(raw).hexdigest()
                # For research, replace the scratch shard directory only; the
                # archived parent and previously preserved diagnostic bytes remain.
                if stage == "independent":
                    shutil.rmtree(active/"live_research_state.json.chunks",ignore_errors=True)
                for path in owned:
                    dest=active/path;dest.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(scratch/path,dest)
                rows[stage]={"status":"OBSERVED","source_time":stamp,
                             "result":result,"handoff":handoff,"outputs_sha256":artifact}
            except Exception as exc:
                rows[stage]={"status":"FAILED","error":type(exc).__name__+": "+str(exc)[:160]}
                # A partially written stage artifact is not usable. It has no
                # OBSERVED record and never becomes a dependency source.
            finally:
                shutil.rmtree(scratch)
    report["completed_epoch"]=time.time()
    report["status"]="ALL_OBSERVED" if all(r["status"]=="OBSERVED" for r in rows.values()) else "DEGRADED"
    with (output/"department-report.json").open("xb") as handle:
        handle.write(canonical(report))
    return report


def main(argv=None):
    """Explicit, on-demand public paper diagnostic; never a scheduled job."""
    import argparse
    import json
    from atlas.storage import Archive
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--db",required=True,type=Path)
    cli.add_argument("--snapshot",required=True)
    cli.add_argument("--out",required=True,type=Path)
    args=cli.parse_args(argv)
    if not args.db.is_file():
        cli.error("existing paper archive required")
    archive=Archive(args.db)
    try:
        report=diagnose(archive,args.snapshot,args.out)
        print(json.dumps(report,indent=2))
        return 0 if report["status"]=="ALL_OBSERVED" else 2
    finally:
        archive.close()


if __name__=="__main__":
    raise SystemExit(main())
