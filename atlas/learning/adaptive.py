"""Fixed-rule adaptive paper challenger. Never modifies execution decisions.

Historical walk-forward and prospectively recorded forecasts are separate.
Only signal-time features and previously matured outcomes enter fitting.
A positive forecast is not an executable trade or a validated edge.
"""
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import statistics

from . import evolution as evo
from .adapters import epoch, number, timed_markout

VERSION="atlas-adaptive-v1"
HORIZON=4
MIN_TRAIN_DAYS=5
MIN_GROUP_ROWS=30
SHRINK_PAIR_DAYS=20
LOOKBACK_DAYS=30
MAX_FORECAST_DELAY=900

def group(strategy,direction,volume,momentum):
    # Fixed bins, not optimized on the validation period.
    aligned=None if momentum is None else momentum if direction=="LONG" else -momentum
    if volume is None or aligned is None:
        return None
    return "|".join((strategy,direction,"high_volume" if volume>=1.5 else "normal_volume",
                     "extended" if aligned>3 else "aligned" if aligned>0 else "against"))

def trusted_feature_ids(research):
    """Missing or impossible point-in-time provenance cannot train/select a model."""
    signals=[s for s in research.get("signals",[]) if isinstance(s,dict)]
    ids=Counter(str(s.get("id")) for s in signals)
    trusted=set()
    for s in signals:
        candle,detected,entry=(epoch(s.get(k)) for k in ("signal_time","detected_utc","entry_time"))
        if s.get("id") is not None and ids[str(s["id"])]==1 and candle is not None and detected is not None and entry is not None and candle+3600<=detected<=entry:
            trusted.add(str(s["id"]))
    return trusted

def fit(research,cutoff):
    """Fit on prior fully matured rows, with equal-weight pair/day clusters."""
    cutoff=evo.midnight(cutoff)
    evo.source_fresh(research,cutoff)
    rows=evo.extract(research,HORIZON,cutoff-LOOKBACK_DAYS*evo.DAY,cutoff)
    buckets=defaultdict(list)
    trusted=trusted_feature_ids(research)
    for r in rows:
        if r.key not in trusted:continue
        k=group(r.strategy,r.direction,r.volume,r.momentum)
        if k is not None:buckets[k].append(r)
    estimates={}
    for k,items in sorted(buckets.items()):
        valid=[r for r in items if r.stress is not None]
        cells=defaultdict(list)
        for r in valid:cells[(r.day,r.pair)].append(r.stress)
        daily=defaultdict(list)
        for (day,_),values in cells.items():daily[day].append(statistics.mean(values))
        n=len(cells);days=len(daily)
        coverage=len(valid)/len(items)
        mean=statistics.mean(statistics.mean(v) for v in daily.values()) if daily else None
        # Shrink toward zero, never use sparse positive estimates for a selection.
        score=mean*n/(n+SHRINK_PAIR_DAYS) if mean is not None else None
        eligible=len(valid)>=MIN_GROUP_ROWS and days>=MIN_TRAIN_DAYS and coverage>=evo.MIN_COVERAGE
        estimates[k]={"completed":len(valid),"eligible":len(items),"coverage":coverage,
                      "pair_days":n,"days":days,"mean_stress_pct":mean,"score_pct":score,
                      "qualified":eligible}
    model={"version":VERSION,"horizon_hours":HORIZON,"cutoff":cutoff,"training_rows":len(rows),"timestamp_verified_feature_rows":sum(r.key in trusted for r in rows),
           "groups":estimates}
    model["sha256"]=evo.digest(model)
    return model

def predict(model,strategy,direction,volume,momentum):
    k=group(strategy,direction,volume,momentum)
    row=model["groups"].get(k,{})
    score=row.get("score_pct")
    selected=bool(row.get("qualified") and score is not None and score>0)
    return {"group":k,"forecast_stress_pct":score,"selected":selected,
            "reason":"positive_matured_evidence" if selected else
                     "nonpositive_evidence" if row.get("qualified") else "insufficient_or_missing_training"}

@dataclass(frozen=True)
class Scored:
    day:int
    pair:str
    net:float|None
    stress:float|None
    selected:bool
    direction:str
    strategy:str

@dataclass(frozen=True)
class Selection:
    id: str = VERSION
    def accepts(self,row):return row.selected

def compare(rows):
    report,series=evo.metrics(Selection(),rows)
    gate=evo.independent_screen(Selection(),rows,1)
    # This gate is a diagnostic only; historical and forward samples never mix.
    return {"metrics":report,"screen":gate["status"],"screen_reasons":gate["reasons"],
            "by_direction":{d:evo.metrics(Selection(),[r for r in rows if r.direction==d])[0]
                            for d in evo.DIRECTIONS},
            "by_strategy":{s:evo.metrics(Selection(),[r for r in rows if r.strategy==s])[0]
                            for s in evo.STRATEGIES},
            "daily":[{"utc_day":d,"selected_net_utility_pct":v[0],
                      "baseline_net_utility_pct":v[2],"selected_stress_utility_pct":v[1],
                      "baseline_stress_utility_pct":v[3],"stress_delta_pct":v[1]-v[3]}
                     for d,v in series.items()]}

def walk_forward(research,start,end):
    """Historical replay: train before each UTC day, score later marks separately."""
    start,end=map(evo.midnight,(start,end))
    evo.source_fresh(research,end)
    rows=evo.extract(research,HORIZON,start,end)
    groups=defaultdict(list)
    for r in rows:groups[r.day].append(r)
    scored=[];models=[];trusted=trusted_feature_ids(research)
    for day,items in sorted(groups.items()):
        model=fit(research,day*evo.DAY)
        models.append({"cutoff":model["cutoff"],"sha256":model["sha256"],
                       "training_rows":model["training_rows"],"qualified_groups":sum(x["qualified"] for x in model["groups"].values())})
        for r in items:
            p=predict(model,r.strategy,r.direction,r.volume,r.momentum) if r.key in trusted else {"selected":False}
            scored.append(Scored(r.day,r.pair,r.net,r.stress,p["selected"],r.direction,r.strategy))
    return {"mode":"retrospective_walk_forward_only","version":VERSION,
            "start":start,"end":end,"models":models,"comparison":compare(scored),
            "limitations":"Fixed rules; modelled markouts, not trades. No deployment or validated future edge."}

def advance(research,previous=None,now=None):
    """Freeze forecast before its outcome exists; score only previously saved forecasts."""
    now=datetime.now(timezone.utc).timestamp() if now is None else float(now)
    if previous is not None and (not isinstance(previous,dict) or previous.get("version")!=VERSION
             or any(not isinstance(previous.get(k),dict) for k in ("models","predictions","outcomes"))):
        raise ValueError("Unknown adaptive archive; refusing overwrite")
    state=deepcopy(previous) if previous is not None else {"version":VERSION,"mode":"prospective_forecast_only",
              "models":{},"predictions":{},"outcomes":{}}
    models,predictions,outcomes=(state[k] for k in ("models","predictions","outcomes"))
    # Check all archived forecast model hashes and immutable prediction hashes.
    for key,model in models.items():
        body={k:v for k,v in model.items() if k!="sha256"}
        if key!=model.get("sha256") or key!=evo.digest(body):raise ValueError("Adaptive model integrity failure")
    for key,p in predictions.items():
        if p["model_sha256"] not in models or p.get("sha256")!=evo.digest({k:v for k,v in p.items() if k!="sha256"}) or key!=p["signal_id"]:
            raise ValueError("Adaptive prediction integrity failure")
    asof=epoch(research.get("updated_utc"))
    state["status"]="WAITING_FOR_FRESH_SOURCE"
    if asof is None or not 0<=now-asof<=MAX_FORECAST_DELAY:return state
    signals=[s for s in research.get("signals",[]) if isinstance(s,dict) and isinstance(s.get("id"),str)]
    count=Counter(s["id"] for s in signals)
    index={s["id"]:s for s in signals if count[s["id"]]==1}
    for key,p in predictions.items():
        if key in outcomes:continue
        row=index.get(key)
        entry=p["entry_epoch"]
        # The source must retain the exact original entry identity.
        if row and (epoch(row.get("entry_time"))!=entry or row.get("pair")!=p["pair"] or
                    row.get("direction")!=p["direction"] or row.get("strategy")!=p["strategy"]):
            raise ValueError("Frozen signal entry identity changed")
        mark=(row.get("markouts") or {}).get(str(HORIZON)) if row else None
        value=timed_markout(mark,entry,HORIZON,asof)
        gross=number(mark.get("gross_return_pct")) if isinstance(mark,dict) else None
        if value is not None and gross is not None and epoch(mark.get("exit_time"))>p["forecast_epoch"]:
            outcomes[key]={"status":"COMPLETED","net_pct":value,"stress_pct":value-max(0,gross-value),
                           "exit_epoch":epoch(mark["exit_time"]),"source_updated_utc":research["updated_utc"]}
        elif asof>entry+(HORIZON+evo.MAX_DELAY_HOURS)*3600:
            outcomes[key]={"status":"MISSING_OR_INVALID","net_pct":None,"stress_pct":None,
                           "source_updated_utc":research["updated_utc"]}
    # Fit once per fixed UTC cutoff, then freeze before the outcome is known.
    candidates=[]
    for key,s in index.items():
        if key in predictions or str(s.get("execution_model_version"))!=evo.EXECUTION_VERSION:continue
        entry=epoch(s.get("entry_time")); candle=epoch(s.get("signal_time"))
        detected=epoch(s.get("detected_utc"))
        if (entry is None or candle is None or detected is None or not candle+3600<=detected<=entry
                or not 0<=now-entry<=MAX_FORECAST_DELAY or entry>asof
                or not s.get("pair") or s.get("strategy") not in evo.STRATEGIES
                or s.get("direction") not in evo.DIRECTIONS or (number(s.get("entry_price")) or 0)<=0
                or (s.get("markouts") or {})):continue
        candidates.append((key,s,entry))
    cutoffs={int(entry//evo.DAY)*evo.DAY for _,_,entry in candidates}
    by_cutoff={}
    for cutoff in sorted(cutoffs):
        frozen=[m for m in models.values() if m["cutoff"]==cutoff]
        if len(frozen)>1:raise ValueError("Multiple models for one fixed cutoff")
        model=frozen[0] if frozen else fit(research,cutoff)
        models[model["sha256"]]=model;by_cutoff[cutoff]=model
    for key,s,entry in candidates:
        model=by_cutoff[int(entry//evo.DAY)*evo.DAY];f=s.get("features") or {}
        p=predict(model,s["strategy"],s["direction"],number(f.get("relative_volume")),number(f.get("return_4h_pct")))
        body={"signal_id":key,"pair":s["pair"],"strategy":s["strategy"],"direction":s["direction"],
              "entry_epoch":entry,"forecast_epoch":now,"model_sha256":model["sha256"],
              "source_updated_utc":research["updated_utc"],**p}
        body["sha256"]=evo.digest(body);predictions[key]=body
    rows=[Scored(int(p["entry_epoch"]//evo.DAY),p["pair"],outcomes[k].get("net_pct"),
                 outcomes[k].get("stress_pct"),p["selected"],p["direction"],p["strategy"]) for k,p in predictions.items() if k in outcomes]
    state["comparison"]=compare(rows)
    state["counts"]={"forecasts":len(predictions),"pending":len(predictions)-len(outcomes),
                     "completed":sum(v["status"]=="COMPLETED" for v in outcomes.values()),
                     "missing":sum(v["status"]!="COMPLETED" for v in outcomes.values())}
    state["source_updated_utc"]=research["updated_utc"]
    state["status"]="COLLECTING_FORWARD_FORECASTS"
    return state
