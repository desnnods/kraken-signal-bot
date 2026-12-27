"""One isolated paper cycle; no private Kraken calls or Telegram delivery.

The seven canonical stages work in a disposable checkout of an archived
checkpoint. Only a fully validated cycle can advance a SQLite stream head.
"""
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from contextlib import ExitStack
import hashlib
import json
import os
import subprocess
import sys
import time

from .contracts import canonical
from .storage import git_blob
from .learning.adapters import epoch
from .legacy_storage import read_research

STAGES = ("paper", "discovery", "news", "independent", "challenge", "coordination", "learning")
FILES = dict(zip(STAGES, ("paper_state.json", "market_discovery_state.json", "market_context.json",
    "live_research_state.json", "challenge_paper_state.json", "market_team_state.json",
    "learning_feedback_state.json")))
MARKET_STAGES = {"paper", "discovery", "independent", "challenge"}

def code_fingerprint():
    package=Path(__file__).resolve().parent
    digest=hashlib.sha256()
    for path in sorted(package.rglob("*.py")):
        digest.update(str(path.relative_to(package)).encode()+b"\0"+path.read_bytes()+b"\0")
    return digest.hexdigest()

def json_read(path):
    value=json.loads(Path(path).read_bytes())
    if not isinstance(value,dict):
        raise ValueError(f"Invalid state root: {path.name}")
    return value

def ledger(root, stage):
    path=root/FILES[stage]
    return read_research(path) if stage=="independent" else json_read(path)

def source_time(stage, state):
    field={"paper":"last_scan_utc","discovery":"last_scan_utc","news":"generated_utc",
           "independent":"updated_utc","challenge":"updated_utc",
           "coordination":"generated_utc","learning":"generated_utc"}[stage]
    return epoch(state.get(field))

def assert_prefix(old,new,label):
    if not isinstance(old,list) or not isinstance(new,list) or new[:len(old)]!=old:
        raise ValueError(f"Historical rows changed or missing: {label}")

def validate_transition(stage, before, after):
    t0,t1=source_time(stage,before),source_time(stage,after)
    if t1 is None or (t0 is not None and (t1<t0 or (t1==t0 and stage!="news"))):
        raise ValueError(f"{stage} did not advance its source timestamp")
    if t1>time.time()+120:
        raise ValueError(f"{stage} timestamp is in the future")
    if stage=="paper":
        assert_prefix(before["closed"],after["closed"],"main closed")
    elif stage=="challenge":
        assert_prefix(before["momentum"]["closed"],after["momentum"]["closed"],"momentum")
        assert_prefix(before["daily_rs"]["transactions"],after["daily_rs"]["transactions"],"daily")
        accounts=after["momentum_risk_scenarios"]
        if set(accounts)!=set(before["momentum_risk_scenarios"]) or not {"risk_35","risk_50","risk_100"}<=set(accounts):
            raise ValueError("Challenge tiers changed")
        for key,row in before["momentum_risk_scenarios"].items():
            assert_prefix(row["closed"],accounts[key]["closed"],key)
            if row["risk_usd"]!=accounts[key]["risk_usd"]:
                raise ValueError("Risk amount changed")
    elif stage=="independent":
        old=before["signals"]; new=after["signals"]
        if len(new)<len(old) or [s.get("id") for s in new[:len(old)]]!=[s.get("id") for s in old]:
            raise ValueError("Research signal history lost or reordered")
        for a,b in zip(old,new):
            for field in ("shadow_decision", "shadow_entry"):
                if field in a and a[field]!=b.get(field):
                    raise ValueError(f"Frozen shadow policy {field} changed")
            for h,mark in a.get("markouts",{}).items():
                if b.get("markouts",{}).get(h)!=mark:
                    raise ValueError("Existing research markout edited")
        if after.get("diagnostics",{}).get("specialist_policy_error"):
            raise ValueError("Specialist policy failed during discovery")
        if not set(before["candle_board"])<=set(after["candle_board"]):
            raise ValueError("Candle-board history lost")
    elif stage=="learning":
        old=(before.get("experiments") or {}).get("rounds",[])
        new=(after.get("experiments") or {}).get("rounds",[])
        # Round status can advance; the original immutable manifest cannot.
        if len(new)<len(old) or any(x.get("manifest")!=y.get("manifest") for x,y in zip(old,new)):
            raise ValueError("Immutable experiment manifests changed")
        if after.get("experiment_error") or after.get("adaptive_error") or after.get("specialist_policy_error"):
            raise ValueError("Experiment or adaptive engine reported an error")
        prior=before.get("adaptive_shadow") or {}
        current=after.get("adaptive_shadow") or {}
        for field in ("models","predictions","outcomes"):
            if any(current.get(field,{}).get(k)!=v for k,v in prior.get(field,{}).items()):
                raise ValueError("Frozen adaptive evidence changed")
        old_policy=before.get("specialist_policy") or {}
        new_policy=after.get("specialist_policy") or {}
        for field in ("models","publications"):
            if any(new_policy.get(field,{}).get(k)!=v for k,v in old_policy.get(field,{}).items()):
                raise ValueError("Frozen specialist policy evidence changed")
    return t1

def public_preflight(feed=None):
    from .intelligence.market_data import public_market, _current_forming_bar, closed_candles
    feed=feed or public_market
    result=feed("OHLC",{"pair":"XBTUSD","interval":60})
    now=time.time()
    if not _current_forming_bar(result,3600,now):
        raise ValueError("Kraken preflight returned stale/forming interval mismatch")
    closed=closed_candles(result,1)
    if len(closed)!=1 or not 0<= now-(closed[0]["time"]+3600)<3600:
        raise ValueError("No current completed Kraken candle")
    return {"observed_utc":datetime.now(timezone.utc).isoformat(),"closed_candle_time":closed[0]["time"]}

def run_stage(name, feed=None):
    """Actual specialist implementation. Test feed is injected only in Python tests."""
    from .execution import paper,challenge
    from .intelligence import discovery,news,market_data
    from .strategies import discovery as independent
    from .learning import coordination,feedback
    feed=feed or market_data.public_market
    counts=Counter()
    def observed(endpoint,params=None):
        counts["requested_"+endpoint]+=1
        try:
            data=feed(endpoint,params)
            if not isinstance(data,dict) or not data:
                raise ValueError("Empty Kraken response")
            if endpoint=="OHLC":
                interval=int(params["interval"])*60
                if not market_data._current_forming_bar(data,interval,time.time()):
                    raise ValueError("Stale OHLC response")
                bars=market_data.closed_candles(data,1)
                if not bars or not 0<=time.time()-bars[0]["time"]-interval<interval:
                    raise ValueError("No fresh closed candle")
                counts["fresh_ohlc"]+=1
            counts[endpoint]+=1
            return data
        except Exception:
            counts["failed_"+endpoint]+=1
            raise
    with ExitStack() as stack:
        for module in (paper,challenge,discovery):
            stack.enter_context(patch.object(module,"public_market",observed))
        # Never dispatch or mutate delivery attempt counters; preserve queued alerts.
        stack.enter_context(patch.object(paper,"send_telegram",return_value=False))
        stack.enter_context(patch.object(paper,"dispatch_alert_outbox",return_value=0))
        stack.enter_context(patch.object(independent,"dispatch_research_alerts",return_value={"sent":0,"attempted":0,"suppressed":True}))
        stack.enter_context(patch.object(news,"telegram_notifications_enabled",return_value=False))
        stack.enter_context(patch.object(news,"telegram",return_value=False))
        result={"paper":paper.main,"discovery":discovery.run_discovery,"news":news.main,
                "independent":independent.run,"challenge":challenge.run_shadow,
                "coordination":coordination.run,"learning":feedback.run}[name]()
    if name in MARKET_STAGES and not counts["fresh_ohlc"]:
        raise ValueError(f"{name}: no verified fresh closed-candle requests")
    observed_markets={"paper":lambda:result["analysed"],
                      "discovery":lambda:len(result["scans"][-1]["observations"]),
                      "independent":lambda:result["markets_observed"],
                      "challenge":lambda:result["markets"]}
    usable=observed_markets[name]() if name in observed_markets else None
    if name in MARKET_STAGES and not usable:
        raise ValueError(f"{name}: no usable analysed/observed markets")
    degraded=any(n for k,n in counts.items() if k.startswith("failed_"))
    return {"stage":name,"requests":dict(counts),"usable_markets":usable,
            "coverage_status":"DEGRADED" if degraded else "OBSERVED"}

def worker(root,name,timeout=900):
    # Only public feeds. No inherited exchange or Telegram credentials.
    env={k:v for k,v in os.environ.items() if k in {"PATH","HOME","LANG","LC_ALL","SSL_CERT_FILE","SSL_CERT_DIR","HTTPS_PROXY","HTTP_PROXY","NO_PROXY"}}
    env["PYTHONPATH"]=str(Path(__file__).resolve().parents[1])
    env["ATLAS_MARKET_CACHE_DIR"]=str(root/".public-cache")
    env["ATLAS_INTEL_TELEGRAM"]="0"
    report=root/".stage-report.json"
    report.unlink(missing_ok=True)
    with (root/".stage.log").open("w") as log:
        proc=subprocess.run([sys.executable,"-m","atlas.cycle",name],cwd=root,env=env,
                            stdout=log,stderr=subprocess.STDOUT,timeout=timeout)
    if proc.returncode or not report.is_file():
        raise RuntimeError(f"{name} worker failed (exit {proc.returncode})")
    return json_read(report)

def bootstrap_policy(root):
    """First shadow checkpoint learns from its imported prior data, never this scan."""
    from .learning import policy
    feedback_path=root/FILES["learning"]
    feedback=json_read(feedback_path)
    if feedback.get("specialist_policy") is not None:
        return {"status":"RESUMED_PRIOR_POLICY"}
    prior=ledger(root,"independent")
    published=policy.publish(prior)
    if published["status"]!="AVAILABLE_FOR_NEXT_PAPER_SCAN":
        return {"status":published["status"]}
    feedback["specialist_policy"]=published
    tmp=feedback_path.with_suffix(".policy.tmp")
    tmp.write_bytes(canonical(feedback))
    tmp.replace(feedback_path)
    return {"status":"BOOTSTRAPPED_FROM_PARENT_RESEARCH",
            "publication_sha256":published["latest"],
            "source_updated_utc":prior["updated_utc"]}

class PaperCycle:
    def __init__(self,archive):
        self.archive=archive
    def run(self,snapshot_id,slot,*,stream="public-shadow",runner=worker,preflight=public_preflight,mode="public-shadow"):
        if mode not in {"public-shadow","synthetic-fixture"} or stream.startswith("fixture-")!=(mode=="synthetic-fixture"):
            raise ValueError("Fixture and public shadow streams must be separate")
        existing=self.archive.cycle_result(stream,slot)
        if existing:
            if existing["parent_snapshot"]!=snapshot_id:
                raise ValueError("Slot already committed with another parent")
            return existing
        manifest=self.archive.manifest(snapshot_id)
        if manifest["missing"]:
            raise ValueError("Complete checkpoint required")
        if manifest.get("cycle_mode") not in (None,mode):
            raise ValueError("Cross-mode checkpoint is forbidden")
        self.archive.assert_cycle_head(stream,snapshot_id)
        stages=[]
        code=code_fingerprint()
        stage="preflight"
        try:
            pre=preflight()
            with TemporaryDirectory(prefix="atlas-cycle-") as tmp:
                root=Path(tmp)/"checkpoint"
                self.archive.export(snapshot_id,root)
                stage="bootstrap_policy"
                bootstrap=bootstrap_policy(root)
                for stage in STAGES:
                    before=ledger(root,stage)
                    report=runner(root,stage)
                    after=ledger(root,stage)
                    t=validate_transition(stage,before,after)
                    if stage=="learning":
                        source=ledger(root,"independent").get("updated_utc")
                        if after.get("source_updated_utc")!=source:
                            raise ValueError("Learning handoff has stale source")
                    stages.append({"stage":stage,"result":report,"source_time":t})
                    if report.get("coverage_status")=="DEGRADED":
                        raise ValueError(f"{stage} has failed data requests; complete checkpoint deferred")
                # Preserve all dated research files. New chunks may supersede
                # only derived chunk layouts; every previous snapshot stays archived.
                data={}
                for name in manifest["included"]:
                    if not name.startswith("live_research_state.json.chunks/"):
                        data[name]=(root/name).read_bytes()
                chunk_dir=root/"live_research_state.json.chunks"
                if chunk_dir.exists():
                    for p in chunk_dir.glob("*.gz"):
                        data[str(p.relative_to(root))]=p.read_bytes()
                from .legacy_storage import verify_research
                verify_research(root/FILES["independent"])
                for name in manifest["included"]:
                    if name.startswith("research_records/") and data[name]!=self.archive.read(snapshot_id,name):
                        raise ValueError("Historical research record modified")
                if code_fingerprint()!=code:
                    raise ValueError("Controller or specialist code changed during cycle")
                return self.archive.commit_cycle(stream,slot,snapshot_id,data,mode,
                    {"preflight":pre,"policy_bootstrap":bootstrap,"stages":stages,"code_sha256":code})
        except Exception as exc:
            self.archive.record_cycle_failure(stream,slot,snapshot_id,stage,type(exc).__name__+": "+str(exc)[:240])
            raise

if __name__=="__main__":
    # Private worker entry; parent sets an isolated work directory and validates output.
    if len(sys.argv)!=2 or sys.argv[1] not in STAGES:
        raise SystemExit(2)
    Path(".stage-report.json").write_bytes(canonical(run_stage(sys.argv[1])))
