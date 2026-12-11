#!/usr/bin/env python3
"""Evidence-gated feedback loop across Kraken research specialists.

Reads completed, executable-quote markouts and the coordinator's signal-time
context. Writes descriptive feedback for the next coordination cycle. It never
changes strategy parameters, creates orders, or edits historical observations.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

RESEARCH = Path("live_research_state.json")
TEAM = Path("market_team_state.json")
OUT = Path("learning_feedback_state.json")
HORIZONS = ("1", "4", "24", "72", "168")
MIN_SAMPLE = 30
MAX_HISTORY = 500


def read_json(path):
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {"_read_error": "JSON root is not an object"}
    except (OSError, json.JSONDecodeError) as exc:
        return {"_read_error": f"{type(exc).__name__}: {exc}"}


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
    archive = team.get("signal_context_archive", {})
    archived_items = list(archive.values()) if isinstance(archive, dict) else []
    all_discoveries = archived_items + (discoveries if isinstance(discoveries, list) else [])
    result = {}
    for item in all_discoveries:
        if isinstance(item, dict) and item.get("id") is not None:
            market = item.get("market_discovery", {})
            market = market if isinstance(market, dict) else {}
            events = market.get("events", []) if market.get("available") else []
            events = events if isinstance(events, list) else []
            priority = ("BREAKOUT_UP", "BREAKOUT_DOWN", "ACCELERATION_UP",
                        "ACCELERATION_DOWN", "ACTIVE_MOVER", "WATCH")
            market_event = next((name for name in priority if name in events),
                                "OTHER" if events else "UNAVAILABLE")
            result[str(item["id"])] = {
                **item,
                "market_event": market_event,
                "liquidity_tier": market.get("liquidity_tier", "UNKNOWN")
                    if market.get("available") else "UNKNOWN",
            }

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
            readings = board.get("readings", {})
            readings = readings if isinstance(readings, dict) else {}
            def bias(name):
                row = readings.get(name, {})
                return row.get("bias", "NEUTRAL") if isinstance(row, dict) else "NEUTRAL"
            adx, trend, macd = bias("adx_trend_strength"), bias("ema_trend"), bias("macd_momentum")
            regime = ("TRENDING_UP" if trend == "LONG" else "TRENDING_DOWN") if adx == "TRENDING" and trend in ("LONG", "SHORT") else "RANGING" if adx == "RANGING" else "UNCLEAR" if adx == "UNKNOWN" or (trend == "NEUTRAL" and macd == "NEUTRAL") else "TRANSITIONAL"
            directional = [row.get("bias") for row in readings.values() if isinstance(row, dict) and row.get("bias") in ("LONG", "SHORT")]
            longs, shorts = directional.count("LONG"), directional.count("SHORT")
            board_bias = "LONG" if longs > shorts else "SHORT" if shorts > longs else None
            result[key] = {"regime": regime,
                           "board_agrees": board_bias == signal.get("direction") if board_bias else None,
                           "context_source": "same_candle_board_snapshot"}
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

    for signal in signals:
        if not isinstance(signal, dict):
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
            value = _number(mark.get("net_return_pct")) if isinstance(mark, dict) else None
            if value is None:
                excluded["missing_markout"] += 1
                continue
            valid_for_signal = True
            try:
                entry_day = datetime.fromtimestamp(float(signal["entry_time"]), timezone.utc).date().isoformat()
            except (TypeError, ValueError, OverflowError, OSError):
                entry_day = "UNKNOWN_DAY"
            cluster = f'{signal.get("pair") or "UNKNOWN_PAIR"}:{entry_day}'
            # Keep the strategy-level view separate from context-specific slices.
            market_event = context.get("market_event", "UNAVAILABLE")
            liquidity_tier = context.get("liquidity_tier", "UNKNOWN")
            keys = [
                (horizon, strategy, direction, "ALL", "ALL", version, "ALL", "ALL"),
                (horizon, strategy, direction, regime, agreement_key, version, "ALL", "ALL"),
            ]
            if market_event != "UNAVAILABLE":
                # Keep event/liquidity cohorts separate from baseline outcomes.
                keys.append((horizon, strategy, direction, "ALL", "ALL", version,
                             market_event, liquidity_tier))
            for key in keys:
                row = buckets[key]
                row["n"] += 1
                row["wins"] += int(value > 0)
                row["returns"].append(value)
                row["clusters"][cluster].append(value)
                if horizon == "24":
                    mfe, mae = _number(signal.get("mfe_pct")), _number(signal.get("mae_pct"))
                    if mfe is not None:
                        row["mfe"].append(mfe)
                    if mae is not None:
                        row["mae"].append(mae)
        if valid_for_signal:
            signals_with_outcomes += 1

    summaries = []
    for key, row in sorted(buckets.items()):
        horizon, strategy, direction, regime, agreement, version, market_event, liquidity_tier = key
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
            "market_event": market_event, "liquidity_tier": liquidity_tier,
            "completed_observations": n,
            "independent_pair_days": cluster_n,
            "raw_mean_net_return_pct": round(raw_mean, 6) if raw_mean is not None else None,
            "win_rate_pct": round(100 * row["wins"] / n, 2) if n else None,
            "mean_net_return_pct": round(mean, 6) if mean is not None else None,
            "ci95_lower_pct": round(lower, 6) if lower is not None else None,
            "ci95_upper_pct": round(upper, 6) if upper is not None else None,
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
            }
            for name, account in risk_tiers.items() if isinstance(account, dict)
        },
        "interpretation": "Parallel paper challenge outcomes are a risk comparison, not live performance or permission to change sizing.",
    }
    handoffs = {
        "strategy_lab": "Compare strategy and direction slices; retain independent variants.",
        "candle_analyst": "Compare outcomes across contemporaneous regimes and board agreement.",
        "market_intelligence": "News context is descriptive only; test dated event cohorts separately before attributing edge.",
        "risk_manager": "Review MAE, drawdown and execution costs alongside matched $35/$50/$100 challenge outcomes; never select sizing from a short sample.",
        "coordinator": "Resolve disagreement using completed evidence; UNKNOWN/UNRESOLVED context stays unknown.",
    }
    return {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "mode": "evidence_gated_feedback_observation_only",
        "source_updated_utc": research.get("updated_utc"),
        "minimum_sample_for_evidence_label": MIN_SAMPLE,
        "signals_with_completed_markouts": signals_with_outcomes,
        "excluded_or_missing": excluded,
        "handoffs": handoffs,
        "performance_slices": summaries,
        "challenge_risk_review": challenge_risk_review,
        "guardrails": [
            "Each horizon is evaluated as soon as its executable-quote markout is recorded; the parent signal may remain TRACKING for longer horizons.",
            "Legacy execution-model observations remain visibly versioned and are never silently blended with current fills.",
            "No strategy parameter, filter, signal, position, or paper-account balance is changed.",
            "Evidence intervals use pair-day clusters to reduce overlapping-signal dependence; they remain descriptive and are not proof of future profitability.",
            "Market/news context is joined only from the coordinator's signal-time record; missing context remains unresolved.",
            "Challenge risk-tier summaries are read-only evidence; the learning loop never changes risk sizing or challenge ledgers.",
        ],
    }


def run():
    result = build_feedback(read_json(RESEARCH), read_json(TEAM))
    old = read_json(OUT)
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
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, indent=2, sort_keys=True))
    tmp.replace(OUT)
    print("LEARNING LOOP:", json.dumps({
        "completed_signals_seen": result["signals_with_completed_markouts"],
        "performance_slices": len(result["performance_slices"]),
        "evidence_counts": result["history"][-1]["evidence_counts"],
        "mode": result["mode"],
    }, sort_keys=True))
    return result


if __name__ == "__main__":
    run()
