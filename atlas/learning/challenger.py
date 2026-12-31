"""Gated, isolated paper-shadow accounts. No broker or order interfaces.

Start only following recomputed prospective v5 validation; advance with
strictly newer research snapshots. Each checkpoint is an exclusive new file.
"""
from __future__ import annotations
import argparse
from copy import deepcopy
import json
from pathlib import Path
import time
from atlas.learning import evolution as evo
from atlas.learning.adapters import epoch, number, markout_rejection
from atlas.learning.cost_report import liquidity_group
from atlas.legacy_storage import read_research

VERSION = "atlas-challenger-v1"
LIMITS = {"starting_equity_usd":10000.0,"notional_per_signal_usd":100.0,
          "max_open_notional_usd":1000.0,"max_challenger_realized_drawdown_pct":3.0,
          "max_relative_lag_pct_of_start":2.0,"min_baseline_settlements_for_lag":30}

def seal(account):
    account["sha256"]=evo.digest({k:v for k,v in account.items() if k!="sha256"})
    return account

def source_time(research, now):
    t=epoch(research.get("updated_utc"))
    if t is None or t>now:
        raise ValueError("missing or future research timestamp")
    return t

class ReviewRequired(ValueError):
    """A forward pass is not an account admission for the weakest horizon."""
    def __init__(self, report):
        super().__init__("168h forward screen passed; review required before paper admission")
        self.report = report


def start(research, manifest, policy_id, *, now=None, development_sources=None):
    """Do not trust a precomputed report; recompute the independent screen."""
    now=time.time() if now is None else now
    as_of=source_time(research,now)
    body, policies=evo.load_frozen(manifest,development_sources=development_sources)
    if body["version"]!=evo.EXTENDED_VERSION:
        raise ValueError("challenger requires v5 frozen policy")
    candidate=next((p for p in policies if p.id==policy_id),None)
    record=next((r for r in body["candidates"] if r["id"]==policy_id),None)
    if (candidate is None or record is None or record["reasons"]
            or body["end"]>as_of or body["end"]>now):
        raise ValueError("no eligible forward-validated finalist")
    result=evo.validate(research,manifest,development_sources=development_sources)
    screen=next((r for r in result["results"] if r["id"]==policy_id),None)
    if (not result["prospective_manifest_timestamp"] or screen is None
            or screen["status"]!="PASSES_RESEARCH_SCREEN" or screen["reasons"]):
        raise ValueError("forward validation did not pass")
    if candidate.horizon == 168:
        # Keep the actual screen result visible, but do not instantiate either
        # virtual account. Apply to every 168h pass, not just the first.
        overlap = screen["validation"]["overlap_adjusted"]
        raise ReviewRequired({"version": VERSION, "mode": "paper_research_only",
            "status": "REVIEW_REQUIRED_168H", "policy": evo.asdict(candidate),
            "manifest_sha256": manifest["manifest_sha256"],
            "flagged_epoch": now, "source_epoch": as_of,
            "reason": "168h overlapping outcomes are the weakest evidence; manual review required",
            "overlap_adjusted": deepcopy(overlap),
            "validation_proof": result})
    initial=LIMITS["starting_equity_usd"]
    return seal({"version":VERSION,"mode":"isolated_paper_shadow_only",
        "manifest_sha256":manifest["manifest_sha256"],"policy":evo.asdict(candidate),
        "validation_proof":result,"activated_epoch":now,"last_source_epoch":as_of,
        "limits":dict(LIMITS),"status":"ACTIVE","retired_reason":None,
        "accounts":{"baseline":{"equity_usd":initial,"peak_usd":initial,"settlements":0},
                    "challenger":{"equity_usd":initial,"peak_usd":initial,"settlements":0}},
        "open":{},"events":[],"seen":[]})

def check(state):
    if (state.get("version")!=VERSION or state.get("mode")!="isolated_paper_shadow_only"
            or state.get("limits")!=LIMITS or state.get("sha256")!=evo.digest({k:v for k,v in state.items() if k!="sha256"})):
        raise ValueError("invalid or modified challenger checkpoint")
    policy=evo.Policy(**state["policy"])
    proof=state["validation_proof"]
    if (proof.get("manifest_sha256")!=state["manifest_sha256"] or not proof.get("prospective_manifest_timestamp")
            or proof.get("development_proof",{}).get("proof_version") != evo.DEVELOPMENT_PROOF_VERSION
            or proof.get("development_proof",{}).get("code_sha256") != evo.rebuild_code_sha256()
            or not any(r.get("id")==policy.id and r.get("status")=="PASSES_RESEARCH_SCREEN"
                       and not r.get("reasons") and
                       r.get("validation",{}).get("overlap_adjusted",{}).get("effective_weekly_blocks",0)>=evo.MIN_VALIDATION_WEEKS
                       for r in proof.get("results",[]))):
        raise ValueError("checkpoint lacks passing screen")
    return policy

def retire(state, reason, at):
    if state["status"]=="ACTIVE":
        state["status"]="RETIRED"
        state["retired_reason"]=reason
        state["events"].append({"type":"RETIRED","at":at,"reason":reason})

def risk_check(state, at):
    baseline,challenger=(state["accounts"][k] for k in ("baseline","challenger"))
    dd=100*(challenger["peak_usd"]-challenger["equity_usd"])/challenger["peak_usd"]
    lag=100*(baseline["equity_usd"]-challenger["equity_usd"])/LIMITS["starting_equity_usd"]
    if dd>=LIMITS["max_challenger_realized_drawdown_pct"]:
        retire(state,"challenger_realized_drawdown_limit",at)
    elif baseline["settlements"]>=LIMITS["min_baseline_settlements_for_lag"] and lag>=LIMITS["max_relative_lag_pct_of_start"]:
        retire(state,"challenger_relative_lag_limit",at)

def observed_row(s, policy):
    entry=number(s.get("entry_time")); detected=epoch(s.get("detected_utc"))
    candle=epoch(s.get("signal_time")); price=number(s.get("entry_price"))
    if (str(s.get("execution_model_version"))!="4" or (s.get("strategy"),s.get("direction"))!=(policy.strategy,policy.direction)
            or entry is None or detected is None or candle is None or candle+3600>detected or detected>entry
            or price is None or price<=0 or not isinstance(s.get("pair"),str) or not s["pair"]):
        return None
    f=s.get("features") or {}
    if not isinstance(f,dict):
        return None
    return evo.Observation(s["id"],s["pair"],int(entry//evo.DAY),policy.strategy,policy.direction,
        number(f.get("relative_volume")),number(f.get("return_4h_pct")),None,None,liquidity_group(s))

def advance(previous,research,*,now=None):
    """Process only post-activation signals; never rewrite source or checkpoint.

    Existing timely cost-adjusted research marks settle recorded shadow
    allocations. Missing/late markouts halt new allocations; open positions
    remain unresolved rather than assigning a fictitious return.
    """
    now=time.time() if now is None else now
    policy=check(previous)
    as_of=source_time(research,now)
    if as_of<=previous["last_source_epoch"] or as_of<previous["activated_epoch"]:
        raise ValueError("snapshot is not newer than checkpoint/activation")
    state=deepcopy(previous)
    signals={}
    for s in research.get("signals",[]):
        if not isinstance(s,dict) or not isinstance(s.get("id"),str):
            continue
        if s["id"] in signals:
            raise ValueError("duplicate signal ID; challenger not advanced")
        signals[s["id"]]=s

    # Process existing settlements on this observed snapshot, not by using
    # future markouts to decide entry/selection. Retired positions may settle.
    settled=[]
    for sid,pos in state["open"].items():
        s=signals.get(sid,{})
        marks=s.get("markouts") if isinstance(s.get("markouts"),dict) else {}
        mark=marks.get(str(policy.horizon))
        reason=markout_rejection(mark,pos["entry_time"],policy.horizon,as_of)
        if reason is None:
            settled.append((epoch(mark["exit_time"]),sid,pos,mark))
        elif as_of>=pos["entry_time"]+(policy.horizon+evo.MAX_DELAY_HOURS)*3600:
            retire(state,"missing_or_invalid_due_outcome",as_of)
    for exit_time,sid,pos,mark in sorted(settled):
        pnl=pos["notional_usd"]*number(mark["net_return_pct"])/100
        for label in ("baseline","challenger"):
            if label=="challenger" and not pos["selected"]:
                continue
            account=state["accounts"][label]
            account["equity_usd"]+=pnl
            account["peak_usd"]=max(account["peak_usd"],account["equity_usd"])
            account["settlements"]+=1
        state["events"].append({"type":"SETTLED","id":sid,"observed_at":as_of,"exit_time":exit_time,
                                "baseline_pnl_usd":pnl,"challenger_pnl_usd":pnl if pos["selected"] else 0.0})
        del state["open"][sid]
        risk_check(state,as_of)

    # Common parent opportunity stream, equal notional, shared capacity gate.
    # An already mature signal was not observed in time and cannot be opened.
    seen=set(state["seen"])
    candidates=[]
    for sid,s in signals.items():
        entry=number(s.get("entry_time")); detected=epoch(s.get("detected_utc"))
        if (sid in seen or entry is None or detected is None
                or detected<state["activated_epoch"] or not previous["last_source_epoch"]<entry<=as_of):
            continue
        row=observed_row(s,policy)
        if row is not None:
            candidates.append((entry,sid,s,row))
    for entry,sid,s,row in sorted(candidates):
        seen.add(sid)
        reason=None
        if state["status"]!="ACTIVE":
            reason="RETIRED"
        elif as_of>=entry+policy.horizon*3600 or (s.get("markouts") or {}).get(str(policy.horizon)) is not None:
            reason="MISSED_OBSERVATION"
        elif policy.rule==evo.LIQUID_RULE and row.liquidity=="UNKNOWN":
            # Never mistake missing context for a liquid rule rejection.
            retire(state,"missing_liquidity_context",as_of)
            reason="UNKNOWN_LIQUIDITY"
        elif (len(state["open"])*LIMITS["notional_per_signal_usd"]+LIMITS["notional_per_signal_usd"]
              > min(LIMITS["max_open_notional_usd"],state["accounts"]["baseline"]["equity_usd"],state["accounts"]["challenger"]["equity_usd"])):
            reason="CAPACITY"
        if reason:
            state["events"].append({"type":"SKIPPED","id":sid,"observed_at":as_of,"reason":reason})
            continue
        pos={"entry_time":entry,"selected":policy.accepts(row),"notional_usd":LIMITS["notional_per_signal_usd"]}
        state["open"][sid]=pos
        state["events"].append({"type":"OPENED_SHADOW","id":sid,"observed_at":as_of,**pos})
    state["seen"]=sorted(seen)
    state["last_source_epoch"]=as_of
    return seal(state)

def main(argv=None):
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--research",default="live_research_state.json")
    sub=cli.add_subparsers(dest="command",required=True)
    start_cli=sub.add_parser("start")
    start_cli.add_argument("--manifest",required=True); start_cli.add_argument("--policy-id",required=True)
    start_cli.add_argument("--out",required=True)
    for name in ("fit-source","fit-sha256","rebuild-source","rebuild-sha256","code-sha256"):
        start_cli.add_argument("--"+name,required=True)
    advance_cli=sub.add_parser("advance")
    advance_cli.add_argument("--checkpoint",required=True); advance_cli.add_argument("--out",required=True)
    args=cli.parse_args(argv)
    research=read_research(Path(args.research))
    if args.command=="start":
        development_sources=evo.DevelopmentSources(
            read_research(Path(args.fit_source)),read_research(Path(args.rebuild_source)),
            args.fit_sha256,args.rebuild_sha256,args.code_sha256)
        try:
            state=start(research,json.loads(Path(args.manifest).read_text()),args.policy_id,
                        development_sources=development_sources)
        except ReviewRequired as exc:
            # Write an exclusive review artifact, not a challenger account.
            evo.write_new(args.out,exc.report)
            print(exc.report["status"],args.out)
            return 2
    else:
        state=advance(json.loads(Path(args.checkpoint).read_text()),research)
    # Exclusive new checkpoint; never write a user/account ledger in place.
    evo.write_new(args.out,state)
    print(state["status"],args.out)

if __name__=="__main__":
    raise SystemExit(main())
