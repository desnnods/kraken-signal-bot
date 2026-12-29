"""Persistent paper-only experiment lifecycle for the specialist learning loop.

Reuse the strategy-evolution validator for strategy candidates and feature
cohorts. Never change scanner rules, position sizing or account state.
"""
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone

from atlas.learning import adapters as cross
from atlas.learning import evolution as evo
VERSION = 1
DAY = evo.DAY
DEVELOPMENT_DAYS = 30
VALIDATION_DAYS = 63
RETRY_DAYS = 7
MAX_CANDIDATES_PER_DEPARTMENT = 3


@dataclass(frozen=True)
class CohortPolicy:
    department: str
    feature: str
    value: str
    strategy: str
    direction: str
    horizon: int

    @property
    def id(self):
        return evo.digest(self.__dict__)[:20]

    def accepts(self, row):
        return row.feature == self.value


@dataclass(frozen=True)
class FeatureRow:
    day: int
    pair: str
    net: float | None
    stress: float | None
    feature: str | None


def strict_window(research, start, end):
    """Use only the original recorded outcomes that mature within each window."""
    eligible = {h: {r.key: r for r in evo.extract(research, h, start, end)}
                for h in evo.HORIZONS}
    signals = []
    for source in research["signals"]:
        if not isinstance(source, dict):
            continue
        key = str(source.get("id"))
        marks = {str(h): source["markouts"][str(h)] for h, rows in eligible.items()
                 if key in rows and rows[key].net is not None}
        if marks:
            # The feature adapters never receive these future outcome fields.
            signals.append({**source, "markouts": marks})
    return {"signals": signals, "candle_board": research.get("candle_board", {})}


def feature_rows(research, policy, start, end):
    base = [r for r in evo.extract(research, policy.horizon, start, end)
            if (r.strategy, r.direction) == (policy.strategy, policy.direction)]
    wanted = {r.key for r in base}
    sources = {str(s.get("id")): s for s in research["signals"]
               if isinstance(s, dict) and str(s.get("id")) in wanted}
    adapter = cross.ADAPTERS.get(policy.department)
    if adapter is None:
        raise ValueError("frozen feature adapter not available")
    boards = cross.obj(research.get("candle_board"))
    result = []
    for row in base:
        s = sources[row.key]
        signal_time = cross.epoch(s.get("signal_time"))
        entry = cross.epoch(s.get("entry_time"))
        feature = None
        if signal_time is not None and entry is not None and signal_time + 3600 <= entry:
            board = cross.obj(boards.get(f'{row.pair}:{int(signal_time)}'))
            if cross.epoch(board.get("candle_time")) != signal_time:
                board = {}
            snapshot = {k: deepcopy(s.get(k)) for k in ("pair", "strategy", "direction",
                        "signal_time", "detected_utc", "features", "learning_context", "entry_spread_pct")}
            try:
                value = cross.obj(adapter(snapshot, deepcopy(board))).get(policy.feature)
                feature = value if isinstance(value, str) and value else None
            except Exception:
                feature = None
        result.append(FeatureRow(row.day, row.pair, row.net, row.stress, feature))
    return result


def cohort_development(research, start, cutoff):
    """Select bounded feature hypotheses on development data, not the future.

    Small development samples are allowed as hypotheses, never as validation.
    Compare with the unchanged parent opportunity set using modeled cost stress.
    """
    summary = cross.summarize(strict_window(research, start, cutoff))
    pool = [r for r in summary["cohorts"]
            if r["observations"] >= 30 and r["paired_utc_days"] >= 3
            and (r["paired_difference_pct"] or 0) > 0
            and r["mean_modeled_net_pct"] > 0]
    # Give each registered specialist a bounded budget rather than letting
    # a failed first hypothesis or a global quota starve other departments.
    # Ranking is development-only; at most one finalist per department.
    pool.sort(key=lambda r: (-r["paired_difference_pct"], r["department"],
                            r["feature"], r["value"], r["strategy"], r["direction"], r["horizon_hours"]))
    evaluated, finalists = [], []
    departments = {}
    for department in sorted(cross.ADAPTERS):
        candidates = [r for r in pool if r["department"] == department]
        report = {"pool_size": len(candidates), "attempted": 0, "finalist": None,
                  "status": "NO_QUALIFYING_HYPOTHESES", "rejection_counts": {}}
        departments[department] = report
        for r in candidates[:MAX_CANDIDATES_PER_DEPARTMENT]:
            p = CohortPolicy(r["department"], r["feature"], r["value"], r["strategy"],
                             r["direction"], r["horizon_hours"])
            report["attempted"] += 1
            rows = feature_rows(research, p, start, cutoff)
            known = [row for row in rows if row.feature is not None]
            metrics, _ = evo.metrics(p, known)
            coverage = len(known) / len(rows) if rows else 0
            reasons = []
            if coverage < evo.MIN_COVERAGE:
                reasons.append("incomplete signal-time feature coverage")
            if min(metrics["coverage"], metrics["selected_coverage"]) < evo.MIN_COVERAGE:
                reasons.append("incomplete outcome coverage")
            if metrics["selected_completed"] < 30 or metrics["selected_days"] < 3:
                reasons.append("insufficient development observations")
            if (metrics["policy_stress_daily_utility_pct"] or 0) <= 0 or (metrics["stress_delta_pct"] or 0) <= 0:
                reasons.append("no stressed improvement against unchanged parent")
            evaluated.append({"policy": p.__dict__, "id": p.id, "development": metrics,
                              "feature_coverage": coverage, "reasons": reasons})
            for reason in reasons:
                report["rejection_counts"][reason] = report["rejection_counts"].get(reason, 0) + 1
            if not reasons:
                finalists.append(p.id)
                report["finalist"] = p.id
                break
        if report["finalist"]:
            report["status"] = "DEVELOPMENT_FINALIST"
        elif report["attempted"]:
            report["status"] = "ALL_ATTEMPTED_REJECTED"
    return {"candidate_pool_size": len(pool), "evaluated": evaluated, "finalists": finalists,
            "coverage": summary["coverage"], "department_research": departments,
            "attempt_budget_per_department": MAX_CANDIDATES_PER_DEPARTMENT}


def validate_cohorts(research, frozen):
    start, end = frozen["validation_start"], frozen["validation_end"]
    evo.source_fresh(research, end)
    if frozen["created_epoch"] >= start:
        raise ValueError("cohort window not prospectively frozen")
    results = []
    dev = frozen["cohorts"]
    for entry in dev["evaluated"]:
        if entry["id"] not in dev["finalists"]:
            continue
        p = CohortPolicy(**entry["policy"])
        if p.id != entry["id"]:
            raise ValueError("cohort policy integrity mismatch")
        rows = feature_rows(research, p, start, end)
        known = [r for r in rows if r.feature is not None]
        result = evo.independent_screen(p, known, max(1, dev["candidate_pool_size"]))
        result["feature_coverage"] = len(known) / len(rows) if rows else 0
        if result["feature_coverage"] < evo.MIN_COVERAGE:
            result["reasons"].append("insufficient signal-time feature coverage")
            result["status"] = "REJECTED_OR_INSUFFICIENT"
        results.append(result)
    return results


def validate_round(research, frozen):
    expected = frozen.get("sha256")
    body = {k: v for k, v in frozen.items() if k != "sha256"}
    if evo.digest(body) != expected:
        raise ValueError("experiment manifest integrity mismatch")
    return {"source_updated_utc": research["updated_utc"],
            "strategy": evo.validate(research, frozen["strategy"]),
            "cohorts": validate_cohorts(research, frozen),
            "status": "SCREEN_COMPLETE_NOT_DEPLOYED"}


def advance(research, previous=None, now=None):
    """Idempotent hourly polling with a weekly proposal attempt.

    Store all manifests and reports in the existing atomically persisted
    learning feedback. An active round never changes its own frozen rules.
    """
    now = datetime.now(timezone.utc).timestamp() if now is None else float(now)
    if previous is not None and (not isinstance(previous, dict) or previous.get("version") != VERSION
                                 or not isinstance(previous.get("rounds"), list)):
        raise ValueError("unknown experiment archive; refusing to overwrite")
    rounds = deepcopy(previous["rounds"]) if previous else []
    result = {"version": VERSION, "mode": "paper_challenger_research_only", "rounds": rounds,
              "status": "WAITING_FOR_FRESH_SOURCE"}
    try:
        updated = evo.utc_time(research.get("updated_utc"))
    except (ValueError, TypeError, OverflowError):
        return result
    if not -300 <= now - updated <= 3 * 3600:
        return result
    # Mature a frozen test only after its fixed untouched window has closed.
    if rounds and rounds[-1].get("validation") is None:
        active = rounds[-1]
        frozen = active["manifest"]
        if not frozen["strategy"]["finalists"] and not frozen["cohorts"]["finalists"]:
            if now < frozen["created_epoch"] + RETRY_DAYS * DAY:
                result["status"] = "NO_FINALISTS_RETRY_NEXT_WEEK"
                return result
            active["validation"] = {"status": "NO_FINALISTS"}
        elif updated < frozen["validation_end"] or now < frozen["validation_end"]:
            result["status"] = "COLLECTING_FORWARD_EVIDENCE"
            result["validation_end"] = evo.iso(frozen["validation_end"])
            return result
        else:
            active["validation"] = validate_round(research, frozen)
            result["status"] = "SCREEN_COMPLETE_NOT_DEPLOYED"
            return result
    # Do not train on a previous validation window; use a new disjoint
    # development period following the last actual forward screen.
    cutoff = int(min(now, updated) // DAY) * DAY
    start = cutoff - DEVELOPMENT_DAYS * DAY
    if rounds and rounds[-1]["validation"].get("status") != "NO_FINALISTS":
        start = max(start, rounds[-1]["manifest"]["validation_end"])
    if cutoff - start < evo.MIN_DEVELOPMENT_DAYS * DAY:
        result["status"] = "WAITING_FOR_NEW_DEVELOPMENT_PERIOD"
        return result
    validation_start = (int(max(now, updated) // DAY) + 1) * DAY
    end = validation_start + VALIDATION_DAYS * DAY
    strategy = evo.propose(research, start, cutoff, validation_start, end)
    cohorts = cohort_development(research, start, cutoff)
    body = {"created_epoch": now, "source_updated_utc": research["updated_utc"],
            "development_start": start, "development_cutoff": cutoff,
            "validation_start": validation_start, "validation_end": end,
            "strategy": strategy, "cohorts": cohorts}
    body["sha256"] = evo.digest(body)
    rounds.append({"manifest": body, "validation": None})
    result["status"] = "FROZEN_AWAITING_FORWARD_WINDOW" if strategy["finalists"] or cohorts["finalists"] else "NO_FINALISTS_RETRY_NEXT_WEEK"
    result["validation_end"] = evo.iso(end)
    return result
