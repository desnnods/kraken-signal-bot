"""Independent, read-only paper scanner watchdog. No order interfaces."""
import argparse
import json
from pathlib import Path
import time
from atlas.learning.adapters import epoch
from atlas.legacy_storage import read_research
from atlas.execution.paper import send_telegram

# Operational freshness limits, not trading or validation thresholds.
SOURCES = {"paper":("paper_state.json","last_scan_utc",2*3600),
           "discovery":("market_discovery_state.json","last_scan_utc",2*3600),
           "research":("live_research_state.json","updated_utc",2*3600),
           "news":("market_context.json","generated_utc",36*3600),
           "learning":("learning_feedback_state.json","source_updated_utc",2*3600)}
REPEAT_SECONDS=6*3600

def read_inputs(root):
    root=Path(root); states={}
    for name,(path,_,_) in SOURCES.items():
        try:
            item=read_research(root/path) if name=="research" else json.loads((root/path).read_text())
            states[name]=item if isinstance(item,dict) else None
        except (OSError,ValueError,TypeError,KeyError,EOFError):
            states[name]=None
    return states

def inspect(states, now, *, expected_slot=None, department_report=None):
    """Expected slot is an explicit scheduled scan deadline; manual pauses aren't misses."""
    issues={}
    def add(source,kind):
        issues[f"{source}:{kind}"]={"source":source,"kind":kind}
    for name,(_,field,age) in SOURCES.items():
        s=states.get(name)
        if not isinstance(s,dict) or not s:
            add(name,"MISSING_OR_INVALID_INPUT"); continue
        stamp=epoch(s.get(field))
        if stamp is None or stamp>now:
            add(name,"INVALID_TIMESTAMP")
        elif now-stamp>age:
            add(name,"STALE_DATA")
        if name=="research":
            d=s.get("diagnostics",{})
            if not isinstance(s.get("signals"),list) or not isinstance(d,dict) or not d.get("markets_observed"):
                add(name,"EMPTY_INPUT")
            elif d.get("error_count",0):
                add(name,"PARTIAL_SCAN")
        elif name=="discovery":
            scans=s.get("scans")
            if not isinstance(scans,list) or not scans or not isinstance(scans[-1],dict) or not scans[-1].get("observations"):
                add(name,"EMPTY_INPUT")
        elif name=="news":
            if not s.get("articles"):
                add(name,"EMPTY_NEWS_EVIDENCE")
            if s.get("feed_errors"):
                add(name,"PARTIAL_FEEDS")
        elif name=="learning" and any(s.get(k) for k in ("experiment_error","adaptive_error","specialist_policy_error")):
            add(name,"LEARNING_FAILURE")
    if expected_slot is not None:
        slot=epoch(expected_slot)
        if slot is None or slot>now:
            raise ValueError("expected slot must be a past UTC deadline")
        t=epoch((states.get("research") or {}).get("updated_utc"))
        if t is None or t<slot:
            add("research","MISSED_SCAN")
    # Diagnostic status is separate from production health: a diagnostic
    # success cannot clear a missed or stale production source.
    if department_report is not None:
        report = department_report
        stamp = epoch(report.get("completed_epoch")) if isinstance(report,dict) else None
        if (not isinstance(report,dict) or report.get("mode") != "isolated_paper_department_diagnostics"
                or report.get("source_mode") != "public-shadow" or report.get("can_publish_account_state") is not False
                or stamp is None or stamp > now):
            add("diagnostic", "INVALID_INPUT")
        elif now-stamp > 2*3600:
            add("diagnostic", "STALE_DATA")
        else:
            from atlas.cycle import STAGES
            departments = report.get("departments")
            if not isinstance(departments,dict) or set(departments)!=set(STAGES):
                add("diagnostic","EMPTY_INPUT")
            else:
                for stage in STAGES:
                    row = departments[stage]
                    status = row.get("status") if isinstance(row,dict) else None
                    if status != "OBSERVED":
                        add("diagnostic_"+stage, "DEPENDENCY_BLOCKED" if status=="BLOCKED" else "DEPARTMENT_FAILED")
    return issues

def check(states, now, *, expected_slot=None, previous=None, deliver=None, department_report=None):
    issues=inspect(states,now,expected_slot=expected_slot,department_report=department_report)
    old=(previous or {}).get("notified",{})
    sent={}; events=[]
    # Only a successfully delivered alert can be recovered. Retry unsuccessful alerts.
    def notify(key,message):
        if deliver is None:
            result="DRY_RUN"
        else:
            try: result="SENT" if deliver(message) else "FAILED"
            except Exception: result="FAILED"
        events.append({"key":key,"status":result})
        return result=="SENT"
    for key in sorted(issues):
        at=old.get(key)
        if isinstance(at,(int,float)) and 0<=now-at<REPEAT_SECONDS:
            sent[key]=at; continue
        if notify(key,f"A.T.L.A.S. PAPER HEALTH: {key}"):
            sent[key]=now
        elif at is not None:
            sent[key]=at
    for key in sorted(set(old)-set(issues)):
        if not notify(key,f"A.T.L.A.S. PAPER HEALTH RECOVERED: {key}"):
            sent[key]=old[key]
    return {"version":1,"mode":"paper_health_only","checked_epoch":now,
            "expected_slot":expected_slot,"issues":issues,"notified":sent,"events":events}

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=Path("."))
    parser.add_argument("--expected-slot",help="UTC expected scan deadline; omit for manual mode")
    parser.add_argument("--previous",type=Path)
    parser.add_argument("--department-report",type=Path,help="Optional current isolated diagnostic report")
    parser.add_argument("--out",required=True,type=Path)
    parser.add_argument("--deliver",action="store_true",help="Explicit Telegram delivery opt-in")
    a=parser.parse_args(argv)
    if a.out.exists(): raise FileExistsError(a.out)
    prior=json.loads(a.previous.read_text()) if a.previous else None
    if prior and (prior.get("version")!=1 or prior.get("mode")!="paper_health_only"):
        raise ValueError("Invalid health checkpoint")
    report=check(read_inputs(a.root),time.time(),expected_slot=a.expected_slot,
                 previous=prior,deliver=send_telegram if a.deliver else None,
                 department_report=json.loads(a.department_report.read_text()) if a.department_report else None)
    with a.out.open("x") as f: json.dump(report,f,indent=2,allow_nan=False)
    print(json.dumps(report,indent=2))

if __name__=="__main__":
    main()
