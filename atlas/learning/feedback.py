#!/usr/bin/env python3
"""Evidence-gated feedback loop across Kraken research specialists.

Reads completed, executable-quote markouts and the coordinator's signal-time
context. Writes descriptive feedback for the next coordination cycle. It never
changes strategy parameters, creates orders, or edits historical observations.
"""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from atlas.legacy_storage import read_json_state, write_json_state
from atlas.learning.coordination import classify_regime, board_consensus
from atlas.learning.adapters import summarize as cross_department_learning, epoch as parse_epoch, timed_markout, markout_rejection
from atlas.learning.experiments import advance as advance_experiments
from atlas.learning.cost_report import cost_breakdown
from atlas.learning.adaptive import advance as advance_adaptive
from atlas.learning import policy as specialist_policy

RESEARCH = Path("live_research_state.json")
TEAM = Path("market_team_state.json")
OUT = Path("learning_feedback_state.json")
HORIZONS = ("1", "4", "24", "72", "168")
MIN_SAMPLE = 30
MAX_HISTORY = 500


def read_json(path):
    return read_json_state(path, research_path=RESEARCH,
                           root_error="JSON root is not an object")


def _number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _context_index(team, research):
    specialists = team.get("specialists", {})
    strategy = specialists.get("strategy_lab", {}) if isinstance(specialists, dict) else {}
    discoveries = strategy.get("recent_discoveries", []) if isinstance(strategy, dict) else []
    result = {}
    for item in discoveries if isinstance(discoveries, list) else []:
        if isinstance(item, dict) and item.get("id") is not None:
            result[str(item["id"])] = item

    # market_team retains only its 100 newest discovery cards. Recover older
    # context from the immutable board snapshot for the exact signal candle.
    boards = research.get("candle_board", {})
    if isinstance(boards, dict):
        for signal in research.get("signals", []):
            if not isinstance(signal, dict) or signal.get("id") is None:
                continue
            key = str(signal["id"])
            if key in result:
                continue
            try:
                board = boards.get(f'{signal.get("pair")}:{int(signal.get("signal_time"))}')
            except (TypeError, ValueError, OverflowError):
                board = None
            if not isinstance(board, dict):
                continue
            # Reuse the coordinator's exact regime and consensus definitions.
            regime = classify_regime(board.get("readings", {}))
            bias = board_consensus(board)["bias"]
            board_bias = bias if bias in ("LONG", "SHORT") else None
            result[key] = {"regime": regime,
                           "board_agrees": board_bias == signal.get("direction") if board_bias else None,
                           "context_source": "same_candle_board_snapshot"}
    return result


def overdue_diagnostics(research):
    """Classify overdue measurements without editing or inventing outcomes."""
    source = parse_epoch(research.get("updated_utc"))
    signals = [s for s in research.get("signals", []) if isinstance(s, dict)]
    identities = Counter(str(s["id"]) for s in signals if s.get("id") is not None)
    buckets = Counter()
    if source is None:
        return {"source_updated_utc":research.get("updated_utc"), "status":"missing_source_timestamp", "total":0, "breakdown":[]}
    for s in signals:
        if s.get("id") is None or identities[str(s["id"])] != 1 or s.get("entry_price") is None:
            continue
        entry = parse_epoch(s.get("entry_time"))
        if entry is None:
            continue
        marks = s.get("markouts") if isinstance(s.get("markouts"),dict) else {}
        for h in HORIZONS:
            if source <= entry + (int(h)+2)*3600:
                continue
            mark=marks.get(h)
            if timed_markout(mark,entry,int(h),source) is not None:
                continue
            if isinstance(mark,dict):
                reason=markout_rejection(mark,entry,int(h),source)
            elif h in (s.get("markout_gaps") or {}):
                reason="recorded_gap"
            else:
                reason="no_stored_markout"
            buckets[(str(s.get("execution_model_version","legacy")),str(s.get("status","UNKNOWN")),h,reason)]+=1
    return {"source_updated_utc":research.get("updated_utc"),"status":"observed",
            "total":sum(buckets.values()),
            "breakdown":[{"execution_version":v,"signal_status":st,"horizon_hours":int(h),
                          "reason":reason,"measurements":n}
                         for (v,st,h,reason),n in sorted(buckets.items())]}

def department_research(cross, team):
    """Independent research inboxes using one shared evidence snapshot.

    Ranking is descriptive; promotion remains the frozen experiment engine's job.
    Missing evidence is a collection task, not a negative result.
    """
    from atlas.learning.adapters import ADAPTERS, obj
    coverage = cross.get("coverage", {})
    cohorts = cross.get("cohorts", [])
    result = {}
    for department in sorted(ADAPTERS):
        observed = coverage.get(department, {})
        rows = [r for r in cohorts if r["department"] == department]
        positive = sorted((r for r in rows if r["observations"] >= 30
                           and r["paired_utc_days"] >= 3
                           and (r["paired_difference_pct"] or 0) > 0
                           and r["mean_modeled_net_pct"] > 0),
                          key=lambda r: (-r["paired_difference_pct"], r["feature"], r["value"]))
        negative = sorted((r for r in rows if r["observations"] >= 30
                           and r["paired_utc_days"] >= 3
                           and (r["paired_difference_pct"] or 0) < 0
                           and r["mean_modeled_net_pct"] < 0),
                          key=lambda r: (r["paired_difference_pct"], r["feature"], r["value"]))
        result[department] = {
            "status": "HYPOTHESES_TO_TEST" if positive else
                      "INVESTIGATE_LOSSES" if negative else
                      "COLLECT_EVIDENCE",
            "coverage": observed, "positive_hypothesis_count": len(positive),
            "loss_hypothesis_count": len(negative),
            "positive_hypotheses": positive[:3], "loss_hypotheses": negative[:3],
        }
    review = obj(obj(obj(team.get("specialists")).get("market_discovery")).get("opportunity_review"))
    events = review.get("events", [])
    unmatched = [r for r in events if isinstance(r, dict) and r.get("status") == "NO_RECORDED_MATCH"] if isinstance(events, list) else []
    result["market_discovery.v1"]["opportunity_review"] = {
        "status": review.get("status", "UNAVAILABLE"),
        "counts": review.get("counts", {}),
        "unmatched_review_examples": unmatched[-10:],
        "note": "Recorded event without matching research signal; not evidence of profitable fills."}
    return result


def build_feedback(research, team=None):
    """Summarise only completed markouts, joined to contemporaneous team context."""
    research = research if isinstance(research, dict) else {}
    team = team if isinstance(team, dict) else {}
    signals = research.get("signals", [])
    signals = signals if isinstance(signals, list) else []
    context_by_id = _context_index(team, research)
    buckets = defaultdict(lambda: {"n": 0, "wins": 0, "returns": [], "clusters": defaultdict(list), "mfe": [], "mae": []})
    excluded = {"no_executable_entry": 0, "missing_markout": 0, "legacy_execution": 0}
    signals_with_outcomes = 0
    ids = Counter(str(s["id"]) for s in signals if isinstance(s, dict) and s.get("id") is not None)
    excluded["duplicate_or_missing_signal_id"] = 0
    excluded["invalid_markout_timing"] = 0
    source_time = parse_epoch(research.get("updated_utc"))
    completeness = {"pending": 0, "processing_grace": 0, "overdue": 0,
                    "unknown_timing": 0, "completed": 0}

    for signal in signals:
        if not isinstance(signal, dict):
            continue
        if signal.get("id") is None or ids[str(signal["id"])] != 1:
            excluded["duplicate_or_missing_signal_id"] += 1
            continue
        markouts = signal.get("markouts")
        markouts = markouts if isinstance(markouts, dict) else {}
        # A markout is a completed, horizon-specific observation even while the
        # parent signal remains TRACKING for longer horizons. Requiring the
        # whole signal to become COMPLETE discarded every valid 1h/4h/24h result.
        if signal.get("entry_price") is None or signal.get("entry_time") is None:
            excluded["no_executable_entry"] += 1
            continue
        valid_for_signal = False
        context = context_by_id.get(str(signal.get("id")), {})
        regime = context.get("regime", "UNKNOWN")
        agreement = context.get("board_agrees")
        agreement_key = "AGREES" if agreement is True else "DISAGREES" if agreement is False else "UNRESOLVED"
        strategy = str(signal.get("strategy") or "unknown")
        direction = str(signal.get("direction") or "unknown")
        version = str(signal.get("execution_model_version", "legacy"))
        if version == "legacy":
            excluded["legacy_execution"] += 1

        for horizon in HORIZONS:
            mark = markouts.get(horizon)
            raw_value = _number(mark.get("net_return_pct")) if isinstance(mark, dict) else None
            value = timed_markout(mark, parse_epoch(signal.get("entry_time")), int(horizon), source_time)
            if raw_value is not None and value is None:
                excluded["invalid_markout_timing"] += 1
            if value is None:
                excluded["missing_markout"] += 1
                entry_time = parse_epoch(signal.get("entry_time"))
                if source_time is None or entry_time is None or source_time < entry_time:
                    completeness["unknown_timing"] += 1
                elif source_time < entry_time + int(horizon) * 3600:
                    completeness["pending"] += 1
                elif source_time <= entry_time + (int(horizon) + 2) * 3600:
                    completeness["processing_grace"] += 1
                else:
                    completeness["overdue"] += 1
                continue
            completeness["completed"] += 1
            valid_for_signal = True
            try:
                entry_day = datetime.fromtimestamp(float(signal["entry_time"]), timezone.utc).date().isoformat()
            except (TypeError, ValueError, OverflowError, OSError):
                entry_day = "UNKNOWN_DAY"
            cluster = f'{signal.get("pair") or "UNKNOWN_PAIR"}:{entry_day}'
            # Keep the strategy-level view separate from context-specific slices.
            keys = [
                (horizon, strategy, direction, "ALL", "ALL", version),
                (horizon, strategy, direction, regime, agreement_key, version),
            ]
            for key in keys:
                row = buckets[key]
                row["n"] += 1
                row["wins"] += int(value > 0)
                row["returns"].append(value)
                row["clusters"][cluster].append(value)
                if horizon == "24":
                    # Whole-signal excursions can include days after the 24h outcome.
                    # Never backfill horizon-specific risk from a later path.
                    mfe = _number(mark.get("mfe_pct")) if mark.get("path_coverage") == "CONTIGUOUS_FULL_CANDLES" else None
                    mae = _number(mark.get("mae_pct")) if mark.get("path_coverage") == "CONTIGUOUS_FULL_CANDLES" else None
                    if mfe is not None:
                        row["mfe"].append(mfe)
                    if mae is not None:
                        row["mae"].append(mae)
        if valid_for_signal:
            signals_with_outcomes += 1

    summaries = []
    for key, row in sorted(buckets.items()):
        horizon, strategy, direction, regime, agreement, version = key
        values = row["returns"]
        n = len(values)
        cluster_means = [sum(items) / len(items) for items in row["clusters"].values() if items]
        cluster_n = len(cluster_means)
        raw_mean = sum(values) / n if n else None
        # Hourly signals on the same pair/day are strongly dependent. Use
        # pair-day cluster means for the evidence interval, not every signal
        # as if it were an independent observation.
        mean = sum(cluster_means) / cluster_n if cluster_n else None
        variance = sum((x - mean) ** 2 for x in cluster_means) / (cluster_n - 1) if cluster_n > 1 else None
        se = math.sqrt(variance / cluster_n) if variance is not None and cluster_n else None
        # Approximate 95% interval; deliberately used only as a conservative
        # evidence label, not as a probability or forecast.
        lower = mean - 1.96 * se if mean is not None and se is not None else None
        upper = mean + 1.96 * se if mean is not None and se is not None else None
        if cluster_n < MIN_SAMPLE:
            verdict = "INSUFFICIENT_SAMPLE"
        elif lower is not None and lower > 0:
            verdict = "POSITIVE_HISTORICAL_EVIDENCE"
        elif upper is not None and upper < 0:
            verdict = "NEGATIVE_HISTORICAL_EVIDENCE"
        else:
            verdict = "INCONCLUSIVE"
        summaries.append({
            "horizon_hours": int(horizon), "strategy": strategy,
            "direction": direction, "regime": regime,
            "candle_board_relation": agreement, "execution_model_version": version,
            "completed_observations": n,
            "independent_pair_days": cluster_n,
            "raw_mean_net_return_pct": round(raw_mean, 6) if raw_mean is not None else None,
            "win_rate_pct": round(100 * row["wins"] / n, 2) if n else None,
            "mean_net_return_pct": round(mean, 6) if mean is not None else None,
            "ci95_lower_pct": round(lower, 6) if lower is not None else None,
            "ci95_upper_pct": round(upper, 6) if upper is not None else None,
            "mfe_observations": len(row["mfe"]),
            "mae_observations": len(row["mae"]),
            "mean_mfe_pct": round(sum(row["mfe"]) / len(row["mfe"]), 6) if row["mfe"] else None,
            "mean_mae_pct": round(sum(row["mae"]) / len(row["mae"]), 6) if row["mae"] else None,
            "evidence": verdict,
            "action": "OBSERVE_ONLY",
        })

    # Department-level handoffs are deliberately recommendations for further
    # testing, never automatic parameter changes or signal suppression.
    specialists = team.get("specialists", {})
    specialists = specialists if isinstance(specialists, dict) else {}
    risk_manager = specialists.get("risk_manager", {})
    risk_manager = risk_manager if isinstance(risk_manager, dict) else {}
    risk_tiers = risk_manager.get("risk_tiers", {})
    risk_tiers = risk_tiers if isinstance(risk_tiers, dict) else {}
    challenge_risk_review = {
        "available": bool(risk_manager.get("available")),
        "updated_utc": risk_manager.get("updated_utc"),
        "risk_tiers": {
            name: {
                "risk_usd_per_trade": account.get("risk_usd_per_trade"),
                "status": account.get("status"),
                "equity_usd": account.get("equity_usd"),
                "max_drawdown_pct": account.get("max_drawdown_pct"),
                "open_positions": account.get("open_positions"),
                "pending_entries": account.get("pending_entries"),
                "closed_trades": account.get("closed_trades"),
                "loss_review": account.get("loss_review", {}),
            }
            for name, account in risk_tiers.items() if isinstance(account, dict)
        },
        "matched_opportunity_review": risk_manager.get("matched_opportunity_review", {}),
        "interpretation": "Parallel paper challenge outcomes are a risk comparison, not live performance or permission to change sizing.",
    }
    handoffs = {
        "strategy_lab": "Compare strategy and direction slices; retain independent variants.",
        "candle_analyst": "Compare outcomes across contemporaneous regimes and board agreement.",
        "market_intelligence": "News context is descriptive only; test dated event cohorts separately before attributing edge.",
        "risk_manager": "Review MAE, drawdown and execution costs alongside matched $35/$50/$100 challenge outcomes; never select sizing from a short sample.",
        "coordinator": "Resolve disagreement using completed evidence; UNKNOWN/UNRESOLVED context stays unknown.",
    }
    cross = cross_department_learning(research)
    department = department_research(cross, team)
    review_directions = {}
    for direction in ("LONG", "SHORT"):
        affected = []
        for name, account in challenge_risk_review["risk_tiers"].items():
            stats = ((account.get("loss_review") or {}).get("by_direction") or {}).get(direction, {})
            expectancy = _number(stats.get("expectancy_usd"))
            if expectancy is not None and expectancy < 0:
                affected.append(name)
        if affected:
            review_directions[direction] = affected
    department["execution_risk.v1"]["challenge_loss_handoff"] = {
        "negative_recorded_expectancy_by_direction": review_directions,
        "review_source": "challenge_risk_review",
        "action": "DIAGNOSE_AND_TEST_INDEPENDENT_PAPER_VARIANTS" if review_directions else "OBSERVE_ONLY",
        "note": "Descriptive small-sample diagnosis, not a directional gate."}
    return {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "mode": "evidence_gated_feedback_observation_only",
        "source_updated_utc": research.get("updated_utc"),
        "minimum_sample_for_evidence_label": MIN_SAMPLE,
        "signals_with_completed_markouts": signals_with_outcomes,
        "excluded_or_missing": excluded,
        "outcome_completeness": completeness,
        "handoffs": handoffs,
        "performance_slices": summaries,
        "return_cost_breakdown": cost_breakdown(research),
        "cross_department_learning": cross,
        "department_research": department,
        "challenge_risk_review": challenge_risk_review,
        "guardrails": [
            "Each horizon is evaluated as soon as its executable-quote markout is recorded; the parent signal may remain TRACKING for longer horizons.",
            "Legacy execution-model observations remain visibly versioned and are never silently blended with current fills.",
            "No strategy parameter, filter, signal, position, or paper-account balance is changed.",
            "Duplicate IDs and absent, future, premature or too-late markout timestamps are excluded from learning; the original research ledger is preserved.",
            "24h MFE/MAE is measured only from a contiguous full-candle path through its own exit; older lifetime excursions are not reused.",
            "Evidence intervals use pair-day clusters to reduce overlapping-signal dependence; they remain descriptive and are not proof of future profitability.",
            "Market/news context is joined only from the coordinator's signal-time record; missing context remains unresolved.",
            "Challenge risk-tier summaries are read-only evidence; the learning loop never changes risk sizing or challenge ledgers.",
        ],
    }


def run():
    try:
        research = read_json(RESEARCH)
    except (OSError, ValueError, KeyError, TypeError, EOFError) as exc:
        raise ValueError("Research input missing or invalid; previous learning feedback preserved") from exc
    if ("_read_error" in research or not isinstance(research.get("signals"), list)
            or parse_epoch(research.get("updated_utc")) is None):
        raise ValueError("Research input missing or invalid; previous learning feedback preserved")
    result = build_feedback(research, read_json(TEAM))
    old = read_json(OUT)
    if "_read_error" in old:
        raise ValueError("Existing learning feedback is unreadable; refusing to overwrite archive")
    try:
        result["experiments"] = advance_experiments(research, old.get("experiments"))
    except Exception as exc:
        # Keep scanning/feedback operational and retain existing immutable rounds.
        result["experiments"] = old.get("experiments")
        result["experiment_error"] = f"{type(exc).__name__}: {str(exc)[:240]}"
    try:
        result["adaptive_shadow"] = advance_adaptive(research, old.get("adaptive_shadow"))
    except Exception as exc:
        result["adaptive_shadow"] = old.get("adaptive_shadow")
        result["adaptive_error"] = f"{type(exc).__name__}: {str(exc)[:240]}"
    try:
        published = specialist_policy.publish(research, old.get("specialist_policy"))
        published["evaluation"] = specialist_policy.evaluate(research, published)
        result["specialist_policy"] = published
    except Exception as exc:
        result["specialist_policy"] = old.get("specialist_policy")
        result["specialist_policy_error"] = f"{type(exc).__name__}: {str(exc)[:240]}"
    # Existing immutable experiment rounds stay authoritative. Surface failures
    # rather than making a no-finalist status a black box.
    active = ((result.get("experiments") or {}).get("rounds") or [{}])[-1].get("manifest", {})
    for name, row in result["department_research"].items():
        frozen = active.get("cohorts", {}).get("department_research", {}).get(name)
        if frozen is not None:
            row["frozen_experiment"] = frozen
    reasons = Counter(reason for candidate in
        active.get("strategy", {}).get("candidates", []) + active.get("cohorts", {}).get("evaluated", [])
        for reason in candidate.get("reasons", []))
    result["experiment_diagnostics"] = {"rejection_counts":dict(reasons),
       "strategy_trials":active.get("strategy", {}).get("trials",0),
       "strategy_finalists":len(active.get("strategy", {}).get("finalists",[])),
       "cohort_finalists":len(active.get("cohorts", {}).get("finalists",[]))}
    history = old.get("history", []) if isinstance(old, dict) else []
    if not isinstance(history, list):
        history = []
    history.append({
        "generated_utc": result["generated_utc"],
        "completed_signals_seen": result["signals_with_completed_markouts"],
        "slice_count": len(result["performance_slices"]),
        "evidence_counts": {
            label: sum(x["evidence"] == label for x in result["performance_slices"])
            for label in ("POSITIVE_HISTORICAL_EVIDENCE", "NEGATIVE_HISTORICAL_EVIDENCE",
                          "INCONCLUSIVE", "INSUFFICIENT_SAMPLE")
        },
    })
    result["history"] = history[-MAX_HISTORY:]
    write_json_state(OUT, result)
    print("LEARNING LOOP:", json.dumps({
        "completed_signals_seen": result["signals_with_completed_markouts"],
        "performance_slices": len(result["performance_slices"]),
        "evidence_counts": result["history"][-1]["evidence_counts"],
        "mode": result["mode"],
        "experiment_status": (result.get("experiments") or {}).get("status"),
        "experiment_error": result.get("experiment_error"),
    }, sort_keys=True))
    return result


if __name__ == "__main__":
    run()
