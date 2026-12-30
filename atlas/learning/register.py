"""Append-only versioned strategy register; testing is never paper permission."""
from copy import deepcopy
from dataclasses import asdict
from atlas.learning import evolution as evo

VERSION="atlas-register-v1"
def empty():
    return seal({"version":VERSION,"entries":{},"events":[]})

def seal(state):
    state["sha256"]=evo.digest({k:v for k,v in state.items() if k!="sha256"})
    return state

def verify(state):
    if (state.get("version")!=VERSION or
            state.get("sha256")!=evo.digest({k:v for k,v in state.items() if k!="sha256"})):
        raise ValueError("Invalid register checkpoint")
    reconstructed={}
    for event in state["events"]:
        key=event["key"]; action=event["action"]; at=event["epoch"]
        if action=="TESTING":
            if key in reconstructed: raise ValueError("duplicate registration")
            row=event["definition"]
            if key!=evo.digest(row) or row["registered_epoch"]!=at:
                raise ValueError("invalid strategy definition")
            evo.Policy(**row["policy"])
            reconstructed[key]={**row,"status":"TESTING","updated_epoch":at}
        else:
            row=reconstructed.get(key)
            if row is None or at<row["updated_epoch"] or row["status"]=="RETIRED":
                raise ValueError("invalid lifecycle transition")
            if action=="PAPER":
                if row["status"]!="TESTING" or not event.get("proof"):
                    raise ValueError("missing validation proof")
                row["proof"]=event["proof"]
            elif action=="RETIRED":
                if not event.get("reason"): raise ValueError("missing retirement reason")
                row["retired_reason"]=event["reason"]
            else: raise ValueError("unknown strategy action")
            row.update(status=action,updated_epoch=at)
    if reconstructed!=state["entries"]:
        raise ValueError("strategy register differs from append-only events")
    return state

def register(state,policy,version_label,at):
    verify(state)
    if not isinstance(version_label,str) or not version_label.strip() or evo.finite(at) is None:
        raise ValueError("strategy registration requires version and timestamp")
    policy=evo.Policy(**asdict(policy))
    if any(r["version_label"]==version_label and r["policy"]["strategy"]==policy.strategy
           for r in state["entries"].values()):
        raise ValueError("version already registered")
    row={"policy":asdict(policy),"version_label":version_label,"registered_epoch":at}
    key=evo.digest(row); out=deepcopy(state)
    out["entries"][key]={**row,"status":"TESTING","updated_epoch":at}
    out["events"].append({"key":key,"action":"TESTING","epoch":at,"definition":row})
    return seal(out),key

def promote(state,key,research,manifest,at):
    verify(state)
    row=state["entries"].get(key)
    if row is None or row["status"]!="TESTING" or at<row["updated_epoch"]:
        raise ValueError("strategy is not a testing version")
    body,policies=evo.load_frozen(manifest)
    policy=evo.Policy(**row["policy"])
    record=next((x for x in body["candidates"] if x["id"]==policy.id),None)
    if (policy not in policies or record is None or record["reasons"] or
            row["registered_epoch"]>body["validation_start"] or body["end"]>at or
            evo.utc_time(research["updated_utc"])>at):
        raise ValueError("not a pre-registered eligible forward finalist")
    result=evo.validate(research,manifest)
    r=next((r for r in result["results"] if r["id"]==policy.id),None)
    if not result["prospective_manifest_timestamp"] or not r or r["status"]!="PASSES_RESEARCH_SCREEN" or r["reasons"]:
        raise ValueError("forward validation did not pass")
    proof={"manifest_sha256":manifest["manifest_sha256"],"screen":r,
           "validation_start":body["validation_start"],"validation_end":body["end"],
           "validation_sha256":evo.digest(result)}
    out=deepcopy(state);out["entries"][key].update(status="PAPER",updated_epoch=at,proof=proof)
    out["events"].append({"key":key,"action":"PAPER","epoch":at,"proof":proof})
    return seal(out)

def retire(state,key,reason,at):
    verify(state)
    row=state["entries"].get(key)
    if row is None or row["status"]=="RETIRED" or at<row["updated_epoch"] or not isinstance(reason,str) or not reason.strip():
        raise ValueError("invalid retirement")
    out=deepcopy(state);out["entries"][key].update(status="RETIRED",updated_epoch=at,retired_reason=reason)
    out["events"].append({"key":key,"action":"RETIRED","epoch":at,"reason":reason})
    return seal(out)
