"""Research-only ranked copy of the already-qualified alert queue.

A prospective version-5 screen is recomputed from independent pinned development
sources before any uplift. No Telegram, trade execution or state mutation here.
"""
from atlas.learning import evolution as evo
from atlas.learning.cost_report import liquidity_group
from atlas.strategies.discovery import MAX_ALERT_AGE_SECONDS, MIN_OPPORTUNITY_ALERT_SCORE

VERSION = "atlas-shadow-alert-priority-v1"
UPLIFT = 0.25


def rank(research, manifest=None, *, development_sources=None, now):
    """Return all fresh qualified IDs in baseline and shadow order, never suppress."""
    now = evo.utc_time(now)
    as_of = evo.utc_time(research["updated_utc"])
    if as_of > now:
        raise ValueError("future research snapshot")
    eligible = []
    seen = set()
    for signal in research.get("signals", []):
        if not isinstance(signal, dict) or signal.get("alert_status") != "PENDING":
            continue
        score = evo.finite(signal.get("alert_score"))
        price = evo.finite(signal.get("entry_price"))
        try:
            detected = evo.utc_time(signal.get("detected_utc"))
        except (ValueError, TypeError, OverflowError):
            continue
        if (score is None or score < MIN_OPPORTUNITY_ALERT_SCORE or price is None
                or price <= 0 or detected > as_of or not 0 <= now-detected <= MAX_ALERT_AGE_SECONDS
                or signal.get("alert_attempts", 0) >= 5):
            continue
        sid = signal.get("id")
        if not isinstance(sid, str) or not sid or sid in seen:
            raise ValueError("missing or duplicate alert identity")
        seen.add(sid)
        eligible.append((signal, score, detected))
    baseline = sorted(eligible, key=lambda x: (x[1], str(x[0].get("detected_utc") or "")), reverse=True)
    passing = []
    status = "NO_VALIDATED_EVIDENCE"
    screen_end = None
    if manifest is not None:
        try:
            if manifest.get("version") != evo.EXTENDED_VERSION:
                raise ValueError("requires independent v5 family")
            result = evo.validate(research, manifest, development_sources=development_sources)
            if not result["prospective_manifest_timestamp"] or result["end"] > as_of:
                raise ValueError("validation is not prospective and complete")
            screen_end = result["end"]
            for row in result["results"]:
                p = evo.Policy(**row["policy"])
                # Only the predeclared 24h alert experiment; longer horizons and
                # negative/insufficient evidence never alter queue ordering.
                if (p.horizon == 24 and row["id"] == p.id
                    and row["status"] == "PASSES_RESEARCH_SCREEN" and not row["reasons"]
                    and row["validation"]["overlap_adjusted"]["effective_weekly_blocks"] >= evo.MIN_VALIDATION_WEEKS):
                    passing.append(p)
            status = "VALIDATED_24H_RULES" if passing else "NO_VALIDATED_24H_RULE"
        except (ValueError, TypeError, KeyError, OverflowError):
            passing = []
            status = "REJECTED_EVIDENCE"
    rows = []
    for signal, score, detected in baseline:
        matched = []
        entry = evo.finite(signal.get("entry_time"))
        if (passing and detected >= screen_end and str(signal.get("execution_model_version")) == evo.EXECUTION_VERSION
                and entry is not None and detected <= entry <= as_of):
            f = signal.get("features") or {}
            obs = evo.Observation(signal["id"], signal.get("pair", ""), int(entry//evo.DAY),
                   signal.get("strategy"), signal.get("direction"), evo.finite(f.get("relative_volume")),
                   evo.finite(f.get("return_4h_pct")), None, None, liquidity_group(signal), entry)
            matched = sorted(p.id for p in passing if p.accepts(obs))
        rows.append({"signal_id":signal["id"],"base_score":score,
                      "shadow_score":score+(UPLIFT if matched else 0.0),
                      "reason":"FORWARD_VALIDATED_24H" if matched else "UNCHANGED",
                      "policy_ids":matched})
    return {"version":VERSION, "mode":"paper_research_only", "status":status,
            "source_updated_utc":research["updated_utc"],
            "baseline_order":[r["signal_id"] for r in rows],
            "shadow_order":[r["signal_id"] for r in sorted(rows,key=lambda r:r["shadow_score"],reverse=True)],
            "alerts":rows}
