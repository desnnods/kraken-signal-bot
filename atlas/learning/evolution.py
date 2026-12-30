#!/usr/bin/env python3
"""ATLAS isolated strategy-policy evolution; read-only paper markouts, no orders.

Propose on a closed development period, freeze the selected policy definitions,
then independently screen on a disjoint, fixed forward period. The output is an
opportunity comparison, NOT a portfolio backtest or a trade instruction.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import statistics
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from atlas.legacy_storage import read_research
from atlas.learning.cost_report import liquidity_group

VERSION = "atlas-evolution-v4"
EXTENDED_VERSION = "atlas-evolution-v5"
CONFLUENCE_VERSION = "atlas-evolution-v3"
PARENT_VERSION = "atlas-evolution-v2"
LEGACY_VERSION = "atlas-evolution-v1"
EXECUTION_VERSION = "4"
HORIZONS = (1, 4, 24)  # v1-v4 and existing specialist experiments
EXTENDED_HORIZONS = (*HORIZONS, 72, 168)
LIQUID_RULE = "liquid_markets_only"
# Preserve 30/63-day research windows plus >= 7d maturity allowance.
EXTENDED_DEVELOPMENT_DAYS = 38
EXTENDED_VALIDATION_DAYS = 71
MIN_EXTENDED_DEVELOPMENT_OBSERVED_DAYS = 30
DEVELOPMENT_PROOF_VERSION = "atlas-independent-family-v1"
LEGACY_STRATEGIES = ("trend_continuation", "donchian20_breakout",
              "rsi_mean_reversion", "hourly_impulse")
STRATEGIES = (*LEGACY_STRATEGIES, "confluence_v1")
DIRECTIONS = ("LONG", "SHORT")
DAY = 86400
MAX_DELAY_HOURS = 2
MIN_DEVELOPMENT_DAYS = 5
MIN_DEVELOPMENT_SIGNALS = 30
MIN_VALIDATION_DAYS = 30
MIN_VALIDATION_WEEKS = 8
MIN_VALIDATION_SIGNALS = 100
MIN_COVERAGE = 0.95
MAX_FINALISTS = 6
COMPOUND_RULES = ("volume_and_directional_4h_positive", "volume_and_directional_4h_not_extended")

def finite(value):
    if isinstance(value, bool):
        return None
    try:
        x = float(value)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError, OverflowError):
        return None

def utc_time(value):
    """Require a timezone-aware timestamp or numeric Unix seconds."""
    number = finite(value)
    if number is not None:
        return number
    if isinstance(value, str):
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError("timezone required")
        return stamp.timestamp()
    raise ValueError("invalid timestamp")

def midnight(value):
    ts = utc_time(value)
    if ts % DAY:
        raise ValueError("period boundaries must be UTC midnight")
    return int(ts)

def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()

def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()

@dataclass(frozen=True)
class Policy:
    strategy: str
    direction: str
    horizon: int
    rule: str = "all"
    def __post_init__(self):
        if (self.strategy not in STRATEGIES or self.direction not in DIRECTIONS
                or self.horizon not in EXTENDED_HORIZONS or self.rule not in
                ("all", "volume_ge_1_25", "directional_4h_positive",
                 "directional_4h_not_extended", LIQUID_RULE, *COMPOUND_RULES)):
            raise ValueError("unrecognized policy")
    @property
    def id(self):
        return digest(asdict(self))[:20]
    def accepts(self, row):
        if (row.strategy, row.direction) != (self.strategy, self.direction):
            return False
        if self.rule == "all":
            return True
        if self.rule == LIQUID_RULE:
            return row.liquidity in ("HIGH", "MEDIUM")
        if self.rule == "volume_ge_1_25":
            return row.volume is not None and row.volume >= 1.25
        if row.momentum is None:
            return False
        aligned = row.momentum if row.direction == "LONG" else -row.momentum
        if self.rule == "directional_4h_positive":
            return aligned > 0
        if self.rule in COMPOUND_RULES:
            if row.volume is None or row.volume < 1.25:
                return False
            return aligned > 0 if self.rule == COMPOUND_RULES[0] else 0 < aligned <= 2
        return 0 < aligned <= 2

@dataclass(frozen=True)
class Observation:
    key: str
    pair: str
    day: int
    strategy: str
    direction: str
    volume: float | None
    momentum: float | None
    net: float | None
    stress: float | None
    liquidity: str = "UNKNOWN"
    entry_epoch: float | None = None
    exit_epoch: float | None = None

def extract(state, horizon, start, end, *, strategies=STRATEGIES):
    """Purge entries whose full completion window crosses the period end.

    Retain missing/late marks as missing, rather than inventing zero returns.
    Duplicate signal IDs or malformed timing fail closed for the whole report.
    """
    if horizon not in EXTENDED_HORIZONS or start >= end:
        raise ValueError("invalid observation window")
    signals = state.get("signals")
    if not isinstance(signals, list):
        raise ValueError("signals must be a list")
    last_entry = end - (horizon + MAX_DELAY_HOURS) * 3600
    rows = []
    seen = set()
    for signal in signals:
        if not isinstance(signal, dict):
            continue
        if str(signal.get("execution_model_version")) != EXECUTION_VERSION:
            continue
        entry = finite(signal.get("entry_time"))
        if entry is None or not start <= entry < last_entry:
            continue
        strategy, direction = signal.get("strategy"), signal.get("direction")
        if strategy not in strategies or direction not in DIRECTIONS:
            continue
        pair, key = signal.get("pair"), signal.get("id")
        price = finite(signal.get("entry_price"))
        if not isinstance(pair, str) or not pair or key is None or price is None or price <= 0:
            raise ValueError("malformed eligible version-4 signal")
        key = str(key)
        if key in seen:
            raise ValueError(f"duplicate eligible signal ID: {key}")
        seen.add(key)
        features = signal.get("features") or {}
        marks = signal.get("markouts") or {}
        if not isinstance(features, dict) or not isinstance(marks, dict):
            raise ValueError("malformed features or markouts")
        mark = marks.get(str(horizon))
        net = stress = None
        if isinstance(mark, dict):
            exit_time = finite(mark.get("exit_time"))
            gross, net_value = finite(mark.get("gross_return_pct")), finite(mark.get("net_return_pct"))
            if (exit_time is not None and entry + horizon * 3600 <= exit_time
                    <= entry + (horizon + MAX_DELAY_HOURS) * 3600
                    and exit_time < end and gross is not None and net_value is not None):
                net = net_value
                # Additional observed/modelled drag, never credit a negative cost.
                stress = net - max(0.0, gross - net)
        try:
            detected = utc_time(signal.get("detected_utc"))
        except (ValueError, TypeError, OverflowError):
            detected = None
        liquidity = liquidity_group(signal) if detected is not None and detected <= entry else "UNKNOWN"
        rows.append(Observation(key, pair, int(entry // DAY), strategy, direction,
                                finite(features.get("relative_volume")),
                                finite(features.get("return_4h_pct")), net, stress, liquidity,
                                entry, exit_time if net is not None else None))
    return rows

def metrics(policy, rows):
    """Matched opportunity utility: unselected observed opportunities earn zero.

    Equal weight across signals within pair-day, then pairs within UTC day.
    This is not a capital-weighted return. Keep both utility and per-selection
    outcomes to expose the coverage/quality tradeoff.
    """
    selected = [r for r in rows if policy.accepts(r)]
    valid = [r for r in rows if r.net is not None]
    chosen = [r for r in selected if r.net is not None]
    grouped = defaultdict(list)
    for r in valid:
        include = policy.accepts(r)
        grouped[(r.day, r.pair)].append((r.net if include else 0.0,
                                        r.stress if include else 0.0,
                                        r.net, r.stress))
    daily = defaultdict(list)
    for (day, _), cells in grouped.items():
        daily[day].append(tuple(statistics.mean(c[i] for c in cells) for i in range(4)))
    series = {d: tuple(statistics.mean(c[i] for c in cells) for i in range(4))
              for d, cells in sorted(daily.items())}
    def avg(values):
        return statistics.mean(values) if values else None
    report = {
        "eligible": len(rows), "completed": len(valid),
        "coverage": len(valid) / len(rows) if rows else 0.0,
        "selected": len(selected), "selected_completed": len(chosen),
        "selected_coverage": len(chosen) / len(selected) if selected else 0.0,
        "days": len(series), "selected_days": len({r.day for r in chosen}),
        "selected_mean_net_pct": avg([r.net for r in chosen]),
        "selected_mean_stress_pct": avg([r.stress for r in chosen]),
        "selected_win_rate": avg([int(r.net > 0) for r in chosen]),
        "policy_daily_utility_pct": avg([v[0] for v in series.values()]),
        "policy_stress_daily_utility_pct": avg([v[1] for v in series.values()]),
        "baseline_daily_utility_pct": avg([v[2] for v in series.values()]),
        "baseline_stress_daily_utility_pct": avg([v[3] for v in series.values()]),
        "stress_delta_pct": avg([v[1] - v[3] for v in series.values()]),
    }
    return report, series

def overlap_sample(rows):
    """Geometric shared-clock ESS, with the actual pair/day metric weights.

    Model correlation of two returns as the fraction of overlapping holding
    intervals (normalized by geometric mean of durations), even across pairs.
    The integral of the squared aggregate weighted exposure equals w'Rw.
    This is a conservative overlap diagnostic, not estimated market correlation
    or a proof of independence; cap it at the observed UTC-day count.
    Event sweep is O(n log n), not a quadratic correlation matrix.
    """
    valid = [r for r in rows if r.net is not None]
    counts = defaultdict(int)
    pairs = defaultdict(set)
    for r in valid:
        counts[r.day, r.pair] += 1
        pairs[r.day].add(r.pair)
    days = len(pairs)
    if not valid:
        return {"completed_markouts": 0, "observed_days": 0, "effective_n": 0.0}
    events = defaultdict(float)
    for r in valid:
        a, b = finite(r.entry_epoch), finite(r.exit_epoch)
        if a is None or b is None or b <= a:
            return {"completed_markouts": len(valid), "observed_days": days,
                    "effective_n": 0.0, "invalid_interval": True}
        w = 1 / (days * len(pairs[r.day]) * counts[r.day, r.pair])
        amplitude = w / math.sqrt(b-a)
        events[a] += amplitude
        events[b] -= amplitude
    active = variance = 0.0
    previous = min(events)
    for t, change in sorted(events.items()):
        variance += active * active * (t-previous)
        active += change
        previous = t
    n = min(float(days), 1 / variance) if variance > 0 else 0.0
    return {"completed_markouts": len(valid), "observed_days": days, "effective_n": n}


def overlap_report(policy, rows):
    return {"method": "shared_clock_interval_overlap_pair_day_weights_v1",
            "horizon_hours": policy.horizon,
            "evidence_strength": "WEAKEST_168H" if policy.horizon == 168 else
            "WEAKER_72H" if policy.horizon == 72 else "SHORTER_HORIZON",
            "matched": overlap_sample(rows),
            "selected": overlap_sample([r for r in rows if policy.accepts(r)])}


def rebuild_code_fingerprint():
    """Pin actual search implementation, feature interpretation and runtime."""
    atlas = Path(__file__).resolve().parents[1]
    files = ("learning/evolution.py", "learning/cost_report.py",
             "learning/adapters.py", "legacy_storage.py")
    return {"strategy_version": EXTENDED_VERSION,
            "proof_version": DEVELOPMENT_PROOF_VERSION,
            "python_implementation": platform.python_implementation(),
            "python_version": platform.python_version(),
            "files_sha256": {name: hashlib.sha256((atlas/name).read_bytes()).hexdigest()
                             for name in files}}


def rebuild_code_sha256():
    return digest(rebuild_code_fingerprint())


@dataclass(frozen=True)
class DevelopmentSources:
    """Two explicitly supplied, independently pinned development-only ledgers.

    Pins are canonical-JSON SHA-256 values obtained from a trusted source
    inventory before validation, not copied from the candidate manifest.
    The ledgers must represent different observations. Never supply the
    validation ledger as either input.
    """
    fit: dict
    rebuild: dict
    fit_sha256: str
    rebuild_sha256: str
    code_sha256: str

    def checked(self, start, cutoff, validation_start):
        code = rebuild_code_fingerprint()
        if digest(code) != self.code_sha256:
            raise ValueError("development rebuild code version pin mismatch")
        def inspect(state, expected):
            if not isinstance(state, dict) or digest(state) != expected:
                raise ValueError("development source pin mismatch")
            as_of = utc_time(state.get("updated_utc"))
            if not cutoff <= as_of <= validation_start:
                raise ValueError("development source is not frozen before validation")
            rows = state.get("signals")
            if not isinstance(rows, list) or not rows:
                raise ValueError("explicit nonempty development-only snapshot required")
            ids, market_hours = set(), set()
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError("invalid development source row")
                sid, pair = row.get("id"), row.get("pair")
                entry = finite(row.get("entry_time"))
                if (not isinstance(sid, str) or not sid or sid in ids
                        or not isinstance(pair, str) or not pair.strip()
                        or entry is None or not start <= entry < cutoff):
                    raise ValueError("development source contains duplicate or out-of-period observation")
                ids.add(sid)
                pair = pair.strip().upper()
                market_hours.add((pair, int(entry // 3600)))
                if row.get("signal_time") is not None:
                    candle = utc_time(row["signal_time"])
                    if candle > entry:
                        raise ValueError("development source has future signal candle")
                    market_hours.add((pair, int(candle // 3600)))
                marks = row.get("markouts") or {}
                if not isinstance(marks, dict):
                    raise ValueError("invalid development source markouts")
                for mark in marks.values():
                    if isinstance(mark, dict) and mark.get("exit_time") is not None:
                        if utc_time(mark["exit_time"]) >= cutoff:
                            raise ValueError("development source contains post-cutoff outcome")
            return ids, market_hours
        if self.fit is self.rebuild or self.fit_sha256 == self.rebuild_sha256:
            raise ValueError("fit and rebuild must be distinct source snapshots")
        fit_ids, fit_hours = inspect(self.fit, self.fit_sha256)
        rebuild_ids, rebuild_hours = inspect(self.rebuild, self.rebuild_sha256)
        if fit_ids & rebuild_ids or fit_hours & rebuild_hours:
            raise ValueError("fit and independent rebuild observations overlap")
        return {"proof_version": DEVELOPMENT_PROOF_VERSION,
                "fit_sha256": self.fit_sha256, "rebuild_sha256": self.rebuild_sha256,
                "code_sha256": self.code_sha256, "code_fingerprint": code,
                "fit_observations": len(fit_ids), "rebuild_observations": len(rebuild_ids)}


def _family(manifest):
    """Ordered complete candidate identities, definitions, lineage and finalists."""
    return {"candidates": [{k: r[k] for k in ("id", "policy", "generation", "parent")}
                           for r in manifest["candidates"]],
            "trials": manifest["trials"], "finalists": manifest["finalists"],
            "status": manifest["status"]}


def _horizon_family(manifest, horizon):
    family = _family(manifest)
    trials = [r for r in family["candidates"] if r["policy"]["horizon"] == horizon]
    ids = {r["id"] for r in trials}
    return {"horizon": horizon, "candidates": trials, "trials": len(trials),
            "finalists": [i for i in family["finalists"] if i in ids]}


def _rebuild_proof(sources, start, cutoff, validation_start, end):
    if not isinstance(sources, DevelopmentSources):
        raise ValueError("v5 requires explicit independently pinned fit and rebuild snapshots")
    proof = sources.checked(start, cutoff, validation_start)
    # Both candidate families are derived afresh from raw, disjoint snapshots,
    # never from manifest-supplied scores or the forward-validation ledger.
    fit = _propose_unverified(sources.fit, start, cutoff, validation_start, end,
                              version=EXTENDED_VERSION)
    rebuilt = _propose_unverified(sources.rebuild, start, cutoff, validation_start, end,
                                  version=EXTENDED_VERSION)
    if _family(fit) != _family(rebuilt):
        raise ValueError("independent development family mismatch (missing, extra, changed trial or finalist)")
    proof.update(family_sha256=digest(_family(rebuilt)),
                 fit_family_sha256=digest(_family(fit)),
                 rebuild_family_sha256=digest(_family(rebuilt)),
                 mismatch_policy="REJECT_NO_WINNER_NO_AUTOMATIC_REFIT",
                 horizon_families={str(h): {
                     "fit_sha256": digest(_horizon_family(fit,h)),
                     "rebuild_sha256": digest(_horizon_family(rebuilt,h)),
                     "trials": _horizon_family(rebuilt,h)["trials"]}
                     for h in EXTENDED_HORIZONS},
                 fit_candidates_sha256=digest(fit["candidates"]),
                 rebuild_candidates_sha256=digest(rebuilt["candidates"]))
    return fit, proof


def source_fresh(state, end):
    updated = utc_time(state.get("updated_utc"))
    if updated < end:
        raise ValueError("research snapshot predates fixed period end")

def _propose_unverified(state, start, cutoff, validation_start, end, *, version=VERSION):
    """Bounded three-generation research; consult development rows ONLY."""
    start, cutoff, validation_start, end = map(midnight, (start, cutoff, validation_start, end))
    if not start < cutoff <= validation_start < end:
        raise ValueError("require development_start < cutoff <= validation_start < validation_end")
    if version not in (VERSION, EXTENDED_VERSION):
        raise ValueError("unrecognized proposal version")
    if version == EXTENDED_VERSION:
        if cutoff-start < EXTENDED_DEVELOPMENT_DAYS*DAY or end-validation_start < EXTENDED_VALIDATION_DAYS*DAY:
            raise ValueError("v5 requires at least 38 development days and 71 validation days")
    horizons = EXTENDED_HORIZONS if version == EXTENDED_VERSION else HORIZONS
    source_fresh(state, cutoff)
    data = {h: extract(state, h, start, cutoff) for h in horizons}
    records = {}
    def evaluate(p, generation, parent=None):
        report, _ = metrics(p, data[p.horizon])
        if version == EXTENDED_VERSION:
            report["overlap_adjusted"] = overlap_report(p, data[p.horizon])
        reasons = []
        if version == EXTENDED_VERSION and report["days"] < MIN_EXTENDED_DEVELOPMENT_OBSERVED_DAYS:
            reasons.append("insufficient development days for v5 window")
        if p.rule == LIQUID_RULE:
            matching = [r for r in data[p.horizon] if (r.strategy,r.direction)==(p.strategy,p.direction)]
            known = sum(r.liquidity != "UNKNOWN" for r in matching)
            report["liquidity_observation_coverage"] = known/len(matching) if matching else 0.0
            if report["liquidity_observation_coverage"] < MIN_COVERAGE:
                reasons.append("insufficient observed liquidity coverage")
        if report["selected_completed"] < MIN_DEVELOPMENT_SIGNALS or report["selected_days"] < MIN_DEVELOPMENT_DAYS:
            reasons.append("insufficient development observations")
        if min(report["coverage"], report["selected_coverage"]) < MIN_COVERAGE:
            reasons.append("incomplete development outcomes")
        if (report["policy_stress_daily_utility_pct"] or 0) <= 0:
            reasons.append("nonpositive stressed utility")
        if (report["stress_delta_pct"] or 0) <= 0:
            reasons.append("does not improve matched baseline")
        parent_report = None
        if parent is not None:
            # A broad benchmark can flatter a mutation just because another
            # strategy loses. Also require improvement over its actual parent.
            matched = [r for r in data[p.horizon] if (r.strategy, r.direction) == (p.strategy, p.direction)]
            parent_report, _ = metrics(p, matched)
            if (parent_report["stress_delta_pct"] or 0) <= 0:
                reasons.append("does not improve unchanged parent")
        entry = {"id": p.id, "policy": asdict(p), "generation": generation,
                 "parent": parent, "development": report, "parent_development": parent_report,
                 "reasons": reasons}
        if generation == 3:
            ancestor = Policy(**records[parent]["policy"])
            immediate_rows = [r for r in data[p.horizon] if ancestor.accepts(r)]
            immediate, _ = metrics(p, immediate_rows)
            entry["immediate_parent_development"] = immediate
            if (immediate["stress_delta_pct"] or 0) <= 0:
                reasons.append("does not improve immediate parent")
            if (report["selected_mean_stress_pct"] or 0) <= 0:
                reasons.append("nonpositive selected stressed return")
        records[p.id] = entry
    def ranked():
        return sorted((r for r in records.values() if not r["reasons"]),
                      key=lambda r: (-r["development"]["stress_delta_pct"], r["id"]))
    for h in horizons:
        for s in STRATEGIES:
            for d in DIRECTIONS:
                p = Policy(s, d, h)
                evaluate(p, 1)
                if version == EXTENDED_VERSION:
                    evaluate(Policy(s, d, h, LIQUID_RULE), 2, p.id)
    # Explore mutations of the strongest six adequately observed parent policies,
    # even if they failed the development edge screen, including weaker
    # volume and momentum evidence. Every generated candidate is archived.
    parents = sorted((r for r in records.values()
                      if r["generation"] == 1 and r["development"]["selected_completed"] >= MIN_DEVELOPMENT_SIGNALS
                      and r["development"]["selected_days"] >= MIN_DEVELOPMENT_DAYS
                      and min(r["development"]["coverage"], r["development"]["selected_coverage"]) >= MIN_COVERAGE),
                     key=lambda r: (-r["development"]["stress_delta_pct"], r["id"]))
    for parent in parents[:MAX_FINALISTS]:
        p = Policy(**parent["policy"])
        for rule in ("volume_ge_1_25", "directional_4h_positive", "directional_4h_not_extended"):
            evaluate(Policy(p.strategy, p.direction, p.horizon, rule), 2, parent["id"])
    # Combine two previously evaluated simple rules. Even a failed parent
    # can lead to a hypothesis; do not promote it without matched improvement.
    mutations = sorted((r for r in records.values() if r["generation"] == 2 and r["policy"]["rule"] != LIQUID_RULE
                        and r["development"]["selected_completed"] >= MIN_DEVELOPMENT_SIGNALS
                        and r["development"]["selected_days"] >= MIN_DEVELOPMENT_DAYS
                        and min(r["development"]["coverage"], r["development"]["selected_coverage"]) >= MIN_COVERAGE),
                       key=lambda r: (-r["development"]["stress_delta_pct"], r["id"]))
    generated = 0
    for parent in mutations:
        p = Policy(**parent["policy"])
        rules = COMPOUND_RULES if p.rule == "volume_ge_1_25" else (
            (COMPOUND_RULES[0],) if p.rule == "directional_4h_positive" else (COMPOUND_RULES[1],))
        for rule in rules:
            candidate = Policy(p.strategy, p.direction, p.horizon, rule)
            if candidate.id in records:
                continue
            evaluate(candidate, 3, parent["id"])
            generated += 1
            if generated >= MAX_FINALISTS:
                break
        if generated >= MAX_FINALISTS:
            break
    finalists = [r["id"] for r in ranked()[:MAX_FINALISTS]]
    manifest = {"version": version, "mode": "paper_research_only",
                "start": start, "cutoff": cutoff, "validation_start": validation_start, "end": end,
                "created_utc": datetime.now(timezone.utc).isoformat(),
                "source_updated_utc": state.get("updated_utc"),
                "trials": len(records), "candidates": list(records.values()),
                "finalists": finalists, "status": "FROZEN" if finalists else "INSUFFICIENT_OR_NO_EDGE"}
    manifest["manifest_sha256"] = digest(manifest)
    return manifest

def propose(state, start, cutoff, validation_start, end, *, version=VERSION,
            development_sources=None):
    if version != EXTENDED_VERSION:
        return _propose_unverified(state, start, cutoff, validation_start, end, version=version)
    start, cutoff, validation_start, end = map(midnight, (start, cutoff, validation_start, end))
    if cutoff-start < EXTENDED_DEVELOPMENT_DAYS*DAY or end-validation_start < EXTENDED_VALIDATION_DAYS*DAY:
        raise ValueError("v5 requires at least 38 development days and 71 validation days")
    if not isinstance(development_sources, DevelopmentSources) or digest(state) != development_sources.fit_sha256:
        raise ValueError("v5 proposal requires explicit pinned fit and independent rebuild snapshots")
    manifest, proof = _rebuild_proof(development_sources, start, cutoff, validation_start, end)
    manifest["development_proof"] = proof
    manifest["manifest_sha256"] = digest({k:v for k,v in manifest.items() if k != "manifest_sha256"})
    return manifest


def load_frozen(manifest, *, development_sources=None):
    body = dict(manifest)
    key = body.pop("manifest_sha256", None)
    if key != digest(body) or body.get("version") not in (EXTENDED_VERSION, VERSION, CONFLUENCE_VERSION, PARENT_VERSION, LEGACY_VERSION):
        raise ValueError("manifest hash or version mismatch")
    if not body["start"] < body["cutoff"] <= body["validation_start"] < body["end"]:
        raise ValueError("invalid manifest period")
    records = {}
    for record in body["candidates"]:
        p = Policy(**record["policy"])
        if (p.id != record["id"] or p.id in records
                or (body["version"] not in (EXTENDED_VERSION, VERSION, CONFLUENCE_VERSION) and p.strategy not in LEGACY_STRATEGIES)
                or (body["version"] not in (EXTENDED_VERSION, VERSION) and p.rule in COMPOUND_RULES)
                or (body["version"] != EXTENDED_VERSION and (p.horizon not in HORIZONS or p.rule == LIQUID_RULE))):
            raise ValueError("invalid or duplicate policy")
        records[p.id] = p
    if body["version"] in (VERSION, EXTENDED_VERSION):
        for record in body["candidates"]:
            p = records[record["id"]]
            if p.rule not in COMPOUND_RULES:
                continue
            parent = records.get(record.get("parent"))
            expected = {"volume_ge_1_25", "directional_4h_positive" if p.rule == COMPOUND_RULES[0]
                        else "directional_4h_not_extended"}
            if (record.get("generation") != 3 or parent is None or parent.rule not in expected
                    or (parent.strategy, parent.direction, parent.horizon) != (p.strategy,p.direction,p.horizon)):
                raise ValueError("invalid compound parent")
    if body["version"] == EXTENDED_VERSION:
        if (body["cutoff"]-body["start"] < EXTENDED_DEVELOPMENT_DAYS*DAY
                or body["end"]-body["validation_start"] < EXTENDED_VALIDATION_DAYS*DAY):
            raise ValueError("invalid v5 window")
        by_id = {r["id"]:r for r in body["candidates"]}
        for h in EXTENDED_HORIZONS:
            for strategy in STRATEGIES:
                for direction in DIRECTIONS:
                    parent = Policy(strategy,direction,h)
                    child = Policy(strategy,direction,h,LIQUID_RULE)
                    if (parent.id not in records or child.id not in records
                            or by_id[parent.id]["generation"] != 1
                            or by_id[child.id]["generation"] != 2
                            or by_id[child.id]["parent"] != parent.id):
                        raise ValueError("missing v5 base or liquid trial")
    if body["trials"] != len(records) or len(set(body["finalists"])) != len(body["finalists"]) or len(body["finalists"]) > MAX_FINALISTS:
        raise ValueError("invalid trial or finalist count")
    if body["version"] == EXTENDED_VERSION:
        fit, proof = _rebuild_proof(development_sources, body["start"], body["cutoff"],
                                    body["validation_start"], body["end"])
        # Exact ordered identity, policy, lineage, finalist set AND original
        # fit metrics/reasons; no subset/superset or resealed score changes.
        if (_family(body) != _family(fit) or body["candidates"] != fit["candidates"]
                or body.get("source_updated_utc") != fit["source_updated_utc"]
                or body.get("development_proof") != proof):
            raise ValueError("v5 manifest differs from exact independently rebuilt family or proof")
    return body, [records[key] for key in body["finalists"]]

def independent_screen(policy, rows, trial_count, *, overlap_adjusted=False):
    report, series = metrics(policy, rows)
    reasons = []
    if getattr(policy, "rule", None) == LIQUID_RULE:
        matching = [r for r in rows if (r.strategy,r.direction)==(policy.strategy,policy.direction)]
        known = sum(r.liquidity != "UNKNOWN" for r in matching)
        report["liquidity_observation_coverage"] = known/len(matching) if matching else 0.0
        if report["liquidity_observation_coverage"] < MIN_COVERAGE:
            reasons.append("insufficient observed liquidity coverage")
    if report["selected_completed"] < MIN_VALIDATION_SIGNALS or report["selected_days"] < MIN_VALIDATION_DAYS:
        reasons.append("insufficient selected validation data")
    if min(report["coverage"], report["selected_coverage"]) < MIN_COVERAGE:
        reasons.append("missing validation outcomes")
    # Weekly blocks reduce overlap across repeated hourly signals and correlated
    # markets. The interval is an approximate diagnostic, not a significance
    # guarantee: weeks can also be serially dependent.
    weeks = defaultdict(list)
    for d, v in series.items():
        weeks[(d + 3) // 7].append(v[1] - v[3])
    values = [statistics.mean(v) for _, v in sorted(weeks.items())]
    lower = None
    effective_blocks = float(len(values))
    if overlap_adjusted:
        overlap = overlap_report(policy, rows)
        effective_blocks = min(effective_blocks, overlap["matched"]["effective_n"],
                               overlap["selected"]["effective_n"])
        overlap["effective_weekly_blocks"] = effective_blocks
        report["overlap_adjusted"] = overlap
        if effective_blocks < MIN_VALIDATION_WEEKS:
            reasons.append("insufficient overlap-adjusted effective validation blocks")
    if len(values) < MIN_VALIDATION_WEEKS:
        reasons.append("insufficient weekly blocks")
    elif effective_blocks >= MIN_VALIDATION_WEEKS:
        z = statistics.NormalDist().inv_cdf(1 - 0.05 / max(1, trial_count))
        lower = statistics.mean(values) - z * statistics.stdev(values) / effective_blocks ** 0.5
        if lower <= 0:
            reasons.append("multiplicity-adjusted weekly improvement diagnostic nonpositive")
    ordered = list(series.values())
    folds = []
    for i in range(3):
        part = ordered[len(ordered)*i//3:len(ordered)*(i+1)//3]
        folds.append({"days": len(part),
                      "stress_utility_pct": statistics.mean(v[1] for v in part) if part else None,
                      "stress_delta_pct": statistics.mean(v[1]-v[3] for v in part) if part else None})
    if any((f["stress_utility_pct"] or 0) <= 0 or (f["stress_delta_pct"] or 0) <= 0 for f in folds):
        reasons.append("not positive and improved across all three time blocks")
    if (report["policy_stress_daily_utility_pct"] or 0) <= 0 or (report["selected_mean_stress_pct"] or 0) <= 0:
        reasons.append("nonpositive stressed return")
    return {"id": policy.id, "policy": asdict(policy), "validation": report,
            "weeks": len(values), "weekly_delta_lower_diagnostic_pct": lower,
            "chronological_blocks": folds, "reasons": reasons,
            "status": "REJECTED_OR_INSUFFICIENT" if reasons else "PASSES_RESEARCH_SCREEN"}

def validate(state, manifest, *, development_sources=None):
    """No mutation, no new candidate, no access to development rows."""
    body, policies = load_frozen(manifest, development_sources=development_sources)
    source_fresh(state, body["end"])
    universe = STRATEGIES if body["version"] in (EXTENDED_VERSION, VERSION, CONFLUENCE_VERSION) else LEGACY_STRATEGIES
    data = {h: extract(state, h, body["validation_start"], body["end"], strategies=universe) for h in {p.horizon for p in policies}}
    screen_options = {"overlap_adjusted": True} if body["version"] == EXTENDED_VERSION else {}
    results = [independent_screen(p, data[p.horizon], body["trials"], **screen_options) for p in policies]
    if body["version"] in (EXTENDED_VERSION, VERSION, CONFLUENCE_VERSION, PARENT_VERSION):
        for p, result in zip(policies, results):
            if p.rule == "all":
                continue
            parent_rows = [r for r in data[p.horizon]
                           if (r.strategy, r.direction) == (p.strategy, p.direction)]
            parent = independent_screen(p, parent_rows, body["trials"], **screen_options)
            result["unchanged_parent_screen"] = parent
            if parent["status"] != "PASSES_RESEARCH_SCREEN":
                result["reasons"].append("did not pass unchanged-parent screen")
                result["status"] = "REJECTED_OR_INSUFFICIENT"
    if body["version"] in (VERSION, EXTENDED_VERSION):
        records = {r["id"]:r for r in body["candidates"]}
        for p, result in zip(policies, results):
            if p.rule not in COMPOUND_RULES:
                continue
            parent = Policy(**records[records[p.id]["parent"]]["policy"])
            immediate = independent_screen(p, [r for r in data[p.horizon] if parent.accepts(r)], body["trials"], **screen_options)
            result["immediate_parent_screen"] = immediate
            if immediate["status"] != "PASSES_RESEARCH_SCREEN":
                result["reasons"].append("did not pass immediate-parent screen")
                result["status"] = "REJECTED_OR_INSUFFICIENT"
    prospective = (utc_time(body["created_utc"]) <= body["validation_start"]
                   and utc_time(body["source_updated_utc"]) <= body["validation_start"])
    if not prospective:
        for result in results:
            result["reasons"].append("manifest not frozen before validation window")
            result["status"] = "REJECTED_OR_INSUFFICIENT"
    return {"version": body["version"], "mode": "paper_research_only",
            "manifest_sha256": manifest["manifest_sha256"],
            "start": body["validation_start"], "end": body["end"],
            "source_updated_utc": state.get("updated_utc"),
            "created_utc": datetime.now(timezone.utc).isoformat(),
            "prospective_manifest_timestamp": prospective,
            "results": results, "status": "SCREEN_COMPLETE" if results else "NO_FINALISTS",
            **({"development_proof": body["development_proof"]} if body["version"] == EXTENDED_VERSION else {}),
            "limitations": ["Opportunity utility, not portfolio return or challenge pass probability.",
                            "Modelled spreads, fees and slippage, not actual fills; financing excluded.",
                            "Timestamp/hash aid auditing but are not proof that data were unseen.",
                            "No live or paper execution decisions are modified."]}

def write_new(path, value):
    """Exclusive creation: preserve frozen manifests and prior results."""
    # Do not silently overwrite an existing report or original state.
    with Path(path).open("x", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, sort_keys=True, allow_nan=False)
        handle.write("\n")

def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--state", default="live_research_state.json")
    sub = cli.add_subparsers(dest="command", required=True)
    p = sub.add_parser("propose")
    p.add_argument("--start", required=True)
    p.add_argument("--cutoff", required=True)
    p.add_argument("--validation-start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--version", choices=(VERSION, EXTENDED_VERSION), default=EXTENDED_VERSION)
    v = sub.add_parser("validate")
    v.add_argument("--manifest", required=True)
    v.add_argument("--out", required=True)
    for command in (p, v):
        command.add_argument("--fit-source")
        command.add_argument("--fit-sha256")
        command.add_argument("--rebuild-source")
        command.add_argument("--rebuild-sha256")
        command.add_argument("--code-sha256")
    args = cli.parse_args(argv)
    sources = None
    if any((args.fit_source, args.fit_sha256, args.rebuild_source, args.rebuild_sha256, args.code_sha256)):
        if not all((args.fit_source, args.fit_sha256, args.rebuild_source, args.rebuild_sha256, args.code_sha256)):
            cli.error("both development source paths, independently pinned digests and code pin are required")
        sources = DevelopmentSources(read_research(Path(args.fit_source)),
                                    read_research(Path(args.rebuild_source)),
                                    args.fit_sha256, args.rebuild_sha256, args.code_sha256)
    state = sources.fit if args.command == "propose" and sources else read_research(Path(args.state))
    if args.command == "propose":
        report = propose(state, args.start, args.cutoff, args.validation_start, args.end, version=args.version, development_sources=sources)
    else:
        report = validate(state, json.loads(Path(args.manifest).read_text(encoding="utf-8")), development_sources=sources)
    write_new(args.out, report)
    print(report["status"], args.out)

if __name__ == "__main__":
    main()
