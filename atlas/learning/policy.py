"""Causal multi-specialist paper challenger; never sends orders or alters baseline.

Frozen daily models are published by learning, then consumed before a later
scanner quote. One decision per original opportunity, no duplicate trades.
"""
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timezone
import statistics

from . import adaptive, adapters, evolution as evo

VERSION = "atlas-specialist-policy-v1"
HORIZON = 4
MAX_SOURCE_AGE = 3 * 3600
MAX_ENTRY_DELAY = 900
MIN_DEPARTMENTS = 2
# Execution spread is only available after a quote. Never leak it into a
# pre-quote decision. Execution costs are accounted for in the outcome instead.
DEPARTMENTS = tuple(k for k in adapters.ADAPTERS if k != "execution_risk.v1")


def sealed(body):
    return {**body, "sha256": evo.digest(body)}


def verify(record):
    if not isinstance(record, dict) or record.get("sha256") != evo.digest(
            {k: v for k, v in record.items() if k != "sha256"}):
        raise ValueError("Shadow policy evidence integrity failure")


def features(signal, board):
    """Only frozen, pre-quote information enters any specialist."""
    snapshot = {k: deepcopy(signal.get(k)) for k in ("pair", "strategy", "direction",
                "signal_time", "detected_utc", "features", "learning_context")}
    if adapters.epoch(board.get("candle_time")) != adapters.epoch(snapshot["signal_time"]):
        board = {}
    return {name: {k: v for k, v in adapters.ADAPTERS[name](deepcopy(snapshot), deepcopy(board)).items()
                   if isinstance(k, str) and isinstance(v, str) and v}
            for name in DEPARTMENTS}


def group_id(department, strategy, direction, feature, value):
    return evo.digest([department, strategy, direction, feature, value])


def fit(research, cutoff):
    """Train only prior fully matured, executable, timestamp-verified observations."""
    cutoff = evo.midnight(cutoff)
    evo.source_fresh(research, cutoff)
    rows = evo.extract(research, HORIZON, cutoff-adaptive.LOOKBACK_DAYS*evo.DAY, cutoff)
    trusted = adaptive.trusted_feature_ids(research)
    index = {s["id"]: s for s in research.get("signals", [])
             if isinstance(s, dict) and s.get("id") in trusted}
    boards = adapters.obj(research.get("candle_board"))
    groups = defaultdict(list)
    identities = {}
    for row in rows:
        s = index.get(row.key)
        if s is None:
            continue
        board = adapters.obj(boards.get(f"{row.pair}:{int(adapters.epoch(s['signal_time']))}"))
        for dept, values in features(s, board).items():
            for feature, value in values.items():
                key = group_id(dept, row.strategy, row.direction, feature, value)
                identities[key] = [dept, row.strategy, row.direction, feature, value]
                groups[key].append(row)
    result = {}
    for key, items in sorted(groups.items()):
        valid = [r for r in items if r.stress is not None]
        cells = defaultdict(list)
        for r in valid:
            cells[(r.day, r.pair)].append(r.stress)
        daily = defaultdict(list)
        for (day, _), vals in cells.items():
            daily[day].append(statistics.mean(vals))
        n, days = len(cells), len(daily)
        coverage = len(valid)/len(items)
        mean = statistics.mean(statistics.mean(v) for v in daily.values()) if daily else None
        result[key] = {"identity": identities[key], "eligible": len(items), "completed": len(valid),
            "coverage": coverage, "pair_days": n, "days": days,
            "score_pct": mean*n/(n+adaptive.SHRINK_PAIR_DAYS) if mean is not None else None,
            "qualified": len(valid)>=adaptive.MIN_GROUP_ROWS and days>=adaptive.MIN_TRAIN_DAYS
                         and coverage>=evo.MIN_COVERAGE}
    return sealed({"version": VERSION, "cutoff": cutoff, "horizon_hours": HORIZON,
                   "source_updated_utc": research["updated_utc"], "training_rows": len(rows),
                   "groups": result})


def archive(previous):
    if previous is None:
        return {"version": VERSION, "models": {}, "publications": {}, "latest": None}
    if not isinstance(previous, dict) or previous.get("version") != VERSION:
        raise ValueError("Unknown shadow policy archive")
    for field in ("models", "publications"):
        if not isinstance(previous.get(field), dict):
            raise ValueError("Invalid shadow policy archive")
        for key, item in previous[field].items():
            verify(item)
            if key != item["sha256"]:
                raise ValueError("Shadow policy archive key mismatch")
    for p in previous["publications"].values():
        if p.get("model_sha256") not in previous["models"]:
            raise ValueError("Unknown model in publication")
    if previous.get("latest") is not None and previous["latest"] not in previous["publications"]:
        raise ValueError("Unknown latest publication")
    return deepcopy(previous)


def publish(research, previous=None, now=None):
    """Publish after learning. A frozen daily model never changes intra-day."""
    now = datetime.now(timezone.utc).timestamp() if now is None else float(now)
    state = archive(previous)
    asof = adapters.epoch(research.get("updated_utc"))
    if asof is None or not 0 <= now-asof <= MAX_SOURCE_AGE:
        state["status"] = "WAITING_FOR_FRESH_SOURCE"
        return state
    cutoff = int(asof//evo.DAY)*evo.DAY
    models = [m for m in state["models"].values() if m["cutoff"] == cutoff]
    if len(models) > 1:
        raise ValueError("Multiple frozen models for one day")
    model = models[0] if models else fit(research, cutoff)
    state["models"][model["sha256"]] = model
    prior = state["publications"].get(state["latest"])
    if prior and adapters.epoch(prior["source_updated_utc"]) > asof:
        raise ValueError("Policy source timestamp moved backwards")
    if not prior or adapters.epoch(prior["source_updated_utc"]) < asof:
        p = sealed({"version": VERSION, "model_sha256": model["sha256"],
                    "published_epoch": now, "source_updated_utc": research["updated_utc"]})
        state["publications"][p["sha256"]] = p
        state["latest"] = p["sha256"]
    state["status"] = "AVAILABLE_FOR_NEXT_PAPER_SCAN"
    return state


def current(feedback):
    """Read the previous cycle's published model once; integrity errors fail closed."""
    raw = feedback.get("specialist_policy")
    if raw is None or feedback.get("specialist_policy_error"):
        return None
    state = archive(raw)
    if state["status"] != "AVAILABLE_FOR_NEXT_PAPER_SCAN" or not state["latest"]:
        return None
    p = state["publications"][state["latest"]]
    return p, state["models"][p["model_sha256"]]


def decide(signal, board, policy, now):
    """Commit SELECT/ABSTAIN before the quote. Missing evidence is UNAVAILABLE."""
    base = {"version": VERSION, "signal_id": signal["id"], "pair": signal["pair"],
            "strategy": signal["strategy"], "direction": signal["direction"],
            "decision_epoch": now, "action": "UNAVAILABLE", "reason": "no_fresh_model"}
    if policy is None:
        return sealed(base)
    publication, model = policy
    # Verified once on load. Also reject a future or stale publication at use.
    source = adapters.epoch(publication["source_updated_utc"])
    published = adapters.epoch(publication["published_epoch"])
    candle = adapters.epoch(signal.get("signal_time"))
    if (source is None or published is None or candle is None
            or not source <= published <= now or now-source > MAX_SOURCE_AGE
            or model["cutoff"] > source or not 0 <= now-(candle+3600) < 3600):
        return sealed(base)
    observed = features(signal, board)
    votes, matches = {}, {}
    for dept, values in observed.items():
        scores = []
        for feature, value in values.items():
            key = group_id(dept, signal["strategy"], signal["direction"], feature, value)
            cell = model["groups"].get(key, {})
            if cell.get("qualified") and cell.get("score_pct") is not None:
                scores.append(cell["score_pct"])
                matches[key] = cell["score_pct"]
        if scores:
            votes[dept] = statistics.mean(scores)
    score = statistics.mean(votes.values()) if votes else None
    supported = len(votes) >= MIN_DEPARTMENTS
    action = "SELECT" if supported and score > 0 else "ABSTAIN"
    return sealed({**base, "action": action,
        "reason": "positive_matured_specialist_evidence" if action=="SELECT" else
                  "nonpositive_matured_evidence" if supported else "insufficient_specialist_support",
        "model_sha256": model["sha256"], "publication_sha256": publication["sha256"],
        "forecast_stress_pct": score, "specialist_scores": votes, "matched_groups": matches})


def record_fill(signal):
    """Create the independent shadow entry only for a prior SELECT. No extra quote."""
    d = signal.get("shadow_decision")
    if d is None or d["action"] != "SELECT" or signal.get("shadow_entry") is not None:
        return
    verify(d)
    entry, price = adapters.epoch(signal.get("entry_time")), adapters.number(signal.get("entry_price"))
    if entry is None or price is None or price <= 0:
        return
    if not 0 <= entry-d["decision_epoch"] <= MAX_ENTRY_DELAY:
        signal["shadow_entry"] = sealed({"status": "EXPIRED_OR_INVALID", "decision_sha256": d["sha256"]})
        return
    link = {}
    if "identity" in signal:
        from atlas import identity
        sid=identity.verify(signal)
        link={"signal_id":sid,"execution_id":identity.execution_id("specialist-shadow",sid,d.get("model_sha256",VERSION))}
    signal["shadow_entry"] = sealed({**link,"status": "ENTERED_PAPER", "decision_sha256": d["sha256"],
                                     "entry_epoch": entry, "entry_price": price})


def evaluate(research, state):
    """Score only prospectively routed signals on identical baseline quotes/markouts."""
    rows, counts = [], Counter(dict.fromkeys(("SELECT","ABSTAIN","UNAVAILABLE",
        "awaiting_baseline_quote","expired_without_baseline_quote","selected_no_valid_fill",
        "paper_entries","matched_outcomes","selected_completed","missing_or_invalid_outcomes",
        "pending_outcomes"),0))
    asof = adapters.epoch(research.get("updated_utc"))
    if asof is None:
        raise ValueError("Missing source timestamp for shadow evaluation")
    seen = set()
    for s in research.get("signals", []):
        d = s.get("shadow_decision") if isinstance(s, dict) else None
        if d is None:
            continue
        verify(d)
        sid = s.get("id")
        if sid in seen or any(d.get(k)!=s.get(v) for k,v in
            (("signal_id","id"),("pair","pair"),("strategy","strategy"),("direction","direction"))):
            raise ValueError("Shadow decision identity changed or duplicated")
        seen.add(sid)
        counts[d["action"]] += 1
        if d["action"] == "UNAVAILABLE":
            continue
        p = state["publications"].get(d.get("publication_sha256"))
        if p is None or p["model_sha256"] != d.get("model_sha256") or p["published_epoch"] > d["decision_epoch"]:
            raise ValueError("Shadow decision has no prior published model")
        entry = adapters.epoch(s.get("entry_time"))
        fill = s.get("shadow_entry")
        if fill is not None:
            verify(fill)
            if (d["action"] != "SELECT" or fill["decision_sha256"] != d["sha256"]
                    or fill.get("status") not in {"ENTERED_PAPER", "EXPIRED_OR_INVALID"}):
                raise ValueError("Invalid shadow fill")
        if entry is None:
            counts["expired_without_baseline_quote" if asof > d["decision_epoch"]+MAX_ENTRY_DELAY
                   else "awaiting_baseline_quote"] += 1
            continue
        if entry < d["decision_epoch"]:
            raise ValueError("Decision made after baseline entry")
        selected = d["action"]=="SELECT" and bool(fill and fill["status"]=="ENTERED_PAPER")
        if selected and (fill["entry_epoch"] != entry or fill["entry_price"] != s.get("entry_price")
                         or entry-d["decision_epoch"] > MAX_ENTRY_DELAY):
            raise ValueError("Shadow fill does not match causal baseline quote")
        if d["action"]=="SELECT" and not selected:
            counts["selected_no_valid_fill"] += 1
            if fill is None:
                raise ValueError("Missing selected shadow fill")
        if selected:
            counts["paper_entries"] += 1
        mark = adapters.obj(adapters.obj(s.get("markouts")).get(str(HORIZON)))
        net = adapters.timed_markout(mark, entry, HORIZON, asof)
        gross = adapters.number(mark.get("gross_return_pct"))
        if net is not None and gross is not None:
            stress = net-max(0,gross-net)
            counts["matched_outcomes"] += 1
            counts["selected_completed"] += int(selected)
        elif asof is not None and asof > entry+(HORIZON+evo.MAX_DELAY_HOURS)*3600:
            net=stress=None
            counts["missing_or_invalid_outcomes"] += 1
        else:
            counts["pending_outcomes"] += 1
            continue
        rows.append(adaptive.Scored(int(entry//evo.DAY), s["pair"], net, stress, selected,
                                    s["direction"], s["strategy"]))
    return {"mode": "pre_quote_paper_challenger_only", "counts": dict(counts),
            "comparison": adaptive.compare(rows),
            "limitations": "Matched opportunity markouts, not portfolio returns or additional independent trades. No promotion."}


def score_frozen_smoke(record, *, now=None, feed=None):
    """Measure a sealed prospective public-data smoke cohort without changing it."""
    import math
    import time
    from atlas.intelligence import market_data
    from atlas.strategies.discovery import update_outcome
    verify(record)
    if record.get("mode")!="bounded_real_public_shadow_prospective_decisions_only":
        raise ValueError("Unsupported frozen prospective cohort")
    now=time.time() if now is None else float(now)
    state=archive(record["policy_archive"])
    signals=deepcopy(record["signal_records"])
    if not signals or len({s["id"] for s in signals})!=len(signals):
        raise ValueError("Missing or duplicate smoke observations")
    for s in signals:
        d=s.get("shadow_decision")
        verify(d)
        entry=adapters.epoch(s.get("entry_time"))
        if entry is None or entry<d["decision_epoch"] or str(HORIZON) in s.get("markouts",{}):
            raise ValueError("Cohort must contain original pre-outcome executable entries")
    # Earliest full candle close that meets the frozen entry + horizon.
    due=max(math.ceil((s["entry_time"]+HORIZON*3600)/3600)*3600 for s in signals)
    base={"mode":"bounded_prospective_smoke_outcome_only","record_sha256":record["sha256"],
          "source_commit":record["source_commit"],"due_epoch":due,"evaluated_utc":evo.iso(now)}
    if now<due:
        return {**base,"status":"NOT_DUE"}
    feed=feed or market_data.public_market
    bars_by_pair={}
    failures={}
    for pair in sorted({s["pair"] for s in signals}):
        try:
            raw=feed("OHLC",{"pair":pair,"interval":60})
            if not market_data._current_forming_bar(raw,3600,now):
                raise ValueError("Stale public OHLC")
            bars=market_data.closed_candles(raw,720)
            if not bars or not 0<=now-bars[-1]["time"]-3600<3600:
                raise ValueError("No current completed candle")
            bars_by_pair[pair]=bars
        except Exception as exc:
            failures[pair]=type(exc).__name__+": "+str(exc)[:160]
    for s in signals:
        if s["pair"] in bars_by_pair:
            update_outcome(s,bars_by_pair[s["pair"]])
    report=evaluate({"updated_utc":now,"signals":signals},state)
    return {**base,"status":"INCOMPLETE_SOURCE" if failures else
            "PENDING" if report["counts"]["pending_outcomes"] else
            "INCOMPLETE_OUTCOMES" if report["counts"]["missing_or_invalid_outcomes"] else "OUTCOMES_EVALUATED",
            "failed_pairs":failures,"evaluation":report,
            "outcomes":[{"signal_id":s["id"],"decision_sha256":s["shadow_decision"]["sha256"],
                         "entry_time":s["entry_time"],"markout_4h":s.get("markouts",{}).get(str(HORIZON)),
                         "markout_gap":s.get("markout_gaps",{}).get(str(HORIZON))} for s in signals],
            "limitations":"Bounded matched opportunity markouts, not portfolio returns or additional independent trades. No promotion."}
