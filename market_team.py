#!/usr/bin/env python3
"""Coordinator for the Kraken specialist research team.

Consumes independently-produced market context, candle-board readings and
unrestricted strategy observations. It never places orders or changes the
challenge account. Scores are descriptive agreement counts, not probabilities.
"""
from __future__ import annotations
import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

RESEARCH = Path("live_research_state.json")
CONTEXT = Path("market_context.json")
OUT = Path("market_team_state.json")
FEEDBACK = Path("learning_feedback_state.json")
DISCOVERY = Path("market_discovery_state.json")
CHALLENGE = Path("challenge_paper_state.json")
MAX_HISTORY = 500


def read_json(path):
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            return {"_read_error": "Expected a JSON object at the file root"}
        return data
    except (OSError, json.JSONDecodeError) as exc:
        return {"_read_error": f"{type(exc).__name__}: {exc}"}


def classify_regime(readings):
    readings = readings if isinstance(readings, dict) else {}
    adx_row = readings.get("adx_trend_strength") or {}
    trend_row = readings.get("ema_trend") or {}
    macd_row = readings.get("macd_momentum") or {}
    adx_row = adx_row if isinstance(adx_row, dict) else {}
    trend_row = trend_row if isinstance(trend_row, dict) else {}
    macd_row = macd_row if isinstance(macd_row, dict) else {}
    adx = adx_row.get("bias", "UNKNOWN")
    trend = trend_row.get("bias", "NEUTRAL")
    macd = macd_row.get("bias", "NEUTRAL")
    if adx == "UNKNOWN":
        return "UNCLEAR"
    if adx == "TRENDING" and trend in ("LONG", "SHORT"):
        return "TRENDING_UP" if trend == "LONG" else "TRENDING_DOWN"
    if adx == "RANGING":
        return "RANGING"
    if trend == "NEUTRAL" and macd == "NEUTRAL":
        return "UNCLEAR"
    return "TRANSITIONAL"


def board_consensus(snapshot):
    readings = snapshot.get("readings", {})
    directional = {}
    for name, row in (readings.items() if isinstance(readings, dict) else []):
        if not isinstance(row, dict):
            continue
        bias = row.get("bias")
        if bias in ("LONG", "SHORT"):
            directional[name] = bias
    longs = sum(x == "LONG" for x in directional.values())
    shorts = sum(x == "SHORT" for x in directional.values())
    total = longs + shorts
    # Deliberately do not force a direction when the board is split or silent.
    bias = "LONG" if longs > shorts else "SHORT" if shorts > longs else "MIXED/NEUTRAL"
    return {"bias": bias, "long_readings": longs, "short_readings": shorts,
            "directional_readings": total,
            "agreement_ratio": round(max(longs, shorts) / total, 4) if total else None,
            "readings": directional}


def strategy_statistics(signals):
    buckets = defaultdict(lambda: {"signals": 0, "completed_24h": 0,
        "positive_24h": 0, "net_returns_24h": [], "tracking": 0})
    for signal in signals:
        if not isinstance(signal, dict):
            continue
        key = "{}:{}:exec_v{}".format(signal.get("strategy", "unknown"), signal.get("direction", "unknown"), signal.get("execution_model_version", "legacy"))
        row = buckets[key]
        row["signals"] += 1
        markouts = signal.get("markouts") or {}
        mark = markouts.get("24") if isinstance(markouts, dict) else None
        if isinstance(mark, dict) and mark.get("net_return_pct") is not None:
            try:
                value = float(mark["net_return_pct"])
            except (TypeError, ValueError, OverflowError):
                value = None
            if value is not None and math.isfinite(value):
                row["completed_24h"] += 1
                row["net_returns_24h"].append(value)
                row["positive_24h"] += value > 0
        if signal.get("status") != "COMPLETE":
            row["tracking"] += 1
    result = {}
    for key, row in buckets.items():
        values = row.pop("net_returns_24h")
        n = len(values)
        row["win_rate_24h_pct"] = round(100 * row["positive_24h"] / n, 2) if n else None
        row["mean_net_24h_pct"] = round(sum(values) / n, 4) if n else None
        row["positive_24h"] = int(row["positive_24h"])
        result[key] = row
    return result


def news_context(context, base, signal_time=None):
    base = (base or "").upper()
    base = "BTC" if base in ("XBT", "XXBT") else base
    context = context if isinstance(context, dict) else {"_read_error": "Invalid context root"}
    available = bool(context) and "_read_error" not in context
    generated = context.get("generated_utc") if available else None
    if signal_time is not None and generated:
        try:
            context_time = datetime.fromisoformat(generated.replace("Z", "+00:00")).timestamp()
            signal_time = float(signal_time)
            # A context snapshot more than one candle after the signal is
            # look-ahead data. Also reject snapshots older than the 36h window.
            if context_time > signal_time or context_time < signal_time - 36 * 3600:
                return {"matching_articles": [], "risk_headline_count": 0,
                        "context_available": True, "context_applies_to_signal": False,
                        "note": "News snapshot falls outside the signal-time evidence window."}
        except (TypeError, ValueError, OverflowError):
            return {"matching_articles": [], "risk_headline_count": 0,
                    "context_available": available, "context_applies_to_signal": False,
                    "note": "News snapshot timestamp is invalid; no historical linkage made."}
    articles = []
    for item in (context.get("articles") or []):
        if not isinstance(item, dict):
            continue
        assets = [str(x).upper() for x in (item.get("assets") or [])]
        published = item.get("published_epoch")
        if signal_time is not None:
            # Never attach undated or post-signal headlines to a historical setup.
            if published is None:
                continue
            try:
                published = float(published)
            except (TypeError, ValueError, OverflowError):
                continue
            if published > float(signal_time) or published < float(signal_time) - 36 * 3600:
                continue
        if base and base in assets:
            articles.append({
                "title": item.get("title", ""),
                "source": item.get("source", ""),
                "url": item.get("url", ""),
                "age_hours": item.get("age_hours"),
                "published_epoch": published,
                "topics": item.get("topics", []),
                "risk_flag": bool(item.get("risk_flag")),
                "keyword_context": item.get("keyword_context", "MIXED/UNCLEAR"),
            })
    def article_sort_key(item):
        age = item.get("age_hours")
        try:
            age = float(age) if age is not None else 99999.0
        except (TypeError, ValueError, OverflowError):
            age = 99999.0
        return (not item["risk_flag"], age)
    articles.sort(key=article_sort_key)
    return {"matching_articles": articles[:5],
            "risk_headline_count": sum(x["risk_flag"] for x in articles),
            "context_available": available,
            "context_applies_to_signal": True if signal_time is not None else None,
            "context_as_of_utc": generated}



def market_discovery_context(discovery, pair, detected_time):
    """Attach only completed discovery observations available by signal detection."""
    if not pair or detected_time is None or not isinstance(discovery, dict):
        return {"available": False, "events": [], "market_event": "UNAVAILABLE",
                "liquidity_tier": "UNKNOWN"}
    try:
        detected_epoch = float(detected_time)
    except (TypeError, ValueError, OverflowError):
        return {"available": False, "events": [], "market_event": "UNAVAILABLE",
                "liquidity_tier": "UNKNOWN"}
    markets = discovery.get("markets", {})
    history = markets.get(str(pair), []) if isinstance(markets, dict) else []
    if not isinstance(history, list):
        history = []
    eligible = []
    for item in history:
        if not isinstance(item, dict):
            continue
        try:
            observed = float(item.get("observed_at_epoch"))
            candle_end = float(item.get("candle_time")) + 15 * 60
        except (TypeError, ValueError, OverflowError):
            continue
        age = detected_epoch - observed
        if age < -60 or age > 2 * 3600 or candle_end > detected_epoch:
            continue
        eligible.append((observed, item))
    if not eligible:
        return {"available": False, "events": [], "market_event": "UNAVAILABLE",
                "liquidity_tier": "UNKNOWN"}
    eligible.sort(key=lambda row: row[0], reverse=True)
    observed, item = eligible[0]
    events = item.get("events", [])
    events = [str(x) for x in events] if isinstance(events, list) else []
    priority = ("BREAKOUT_UP", "BREAKOUT_DOWN", "ACCELERATION_UP",
                "ACCELERATION_DOWN", "ACTIVE_MOVER", "WATCH")
    market_event = next((name for name in priority if name in events), "OTHER")
    return {
        "available": True, "events": events, "market_event": market_event,
        "liquidity_tier": item.get("liquidity_tier", "UNKNOWN"),
        "observed_at_epoch": observed, "candle_time": item.get("candle_time"),
        "change_24h_pct": item.get("change_24h_pct"),
        "quote_volume_24h_usd": item.get("quote_volume_24h_usd"),
    }



def build_department_handoffs(feedback):
    """Route evidence-gated learning slices to specialists as read-only packets."""
    feedback = feedback if isinstance(feedback, dict) else {}
    rows = feedback.get("performance_slices", [])
    rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    try:
        minimum = max(1, int(feedback.get("minimum_sample_for_evidence_label", 30)))
    except (TypeError, ValueError, OverflowError):
        minimum = 30

    def compact(row):
        fields = (
            "horizon_hours", "strategy", "direction", "regime",
            "candle_board_relation", "execution_model_version",
            "market_event", "liquidity_tier", "completed_observations",
            "independent_pair_days", "win_rate_pct", "mean_net_return_pct",
            "ci95_lower_pct", "ci95_upper_pct", "mean_mfe_pct",
            "mean_mae_pct", "evidence", "action",
        )
        return {key: row.get(key) for key in fields if key in row}

    def independent_days(row):
        try:
            return int(row.get("independent_pair_days") or 0)
        except (TypeError, ValueError, OverflowError):
            return 0

    ranked = sorted(rows, key=lambda row: (
        independent_days(row),
        int(row.get("completed_observations") or 0)
        if str(row.get("completed_observations") or "0").isdigit() else 0,
    ), reverse=True)
    robust = [
        row for row in ranked
        if row.get("evidence") in (
            "POSITIVE_HISTORICAL_EVIDENCE", "NEGATIVE_HISTORICAL_EVIDENCE"
        ) and independent_days(row) >= minimum
    ]
    watch = [row for row in ranked if row not in robust]
    all_rows = [compact(row) for row in ranked[:20]]
    robust_rows = [compact(row) for row in robust[:20]]
    watch_rows = [compact(row) for row in watch[:20]]
    return {
        "strategy_lab": {
            "purpose": "Compare strategy and LONG/SHORT evidence without merging strategy identities.",
            "validated_slices": robust_rows, "watchlist": watch_rows,
        },
        "candle_analyst": {
            "purpose": "Compare outcomes by contemporaneous regime and candle-board agreement.",
            "validated_slices": [compact(row) for row in robust
                if row.get("regime") not in (None, "ALL")][:20],
            "watchlist": [compact(row) for row in watch
                if row.get("regime") not in (None, "ALL")][:20],
        },
        "market_intelligence": {
            "purpose": "Test dated event cohorts separately; do not infer news causality.",
            "context_available": None,
        },
        "market_discovery": {
            "purpose": "Keep untraded movers visible beside executed-signal outcomes.",
            "instruction": "A missing markout is not a losing trade and must not hide a discovery.",
            "signal_outcome_slices": all_rows,
        },
        "risk_manager": {
            "purpose": "Review downside, MAE, drawdown and execution costs, not win rate alone.",
            "validated_negative_slices": [compact(row) for row in robust
                if row.get("evidence") == "NEGATIVE_HISTORICAL_EVIDENCE"][:20],
            "watchlist": watch_rows,
            "instruction": "No sizing or challenge rule changes from this observational handoff.",
        },
        "coordinator": {
            "purpose": "Preserve agreement, disagreement and evidence uncertainty across specialist views.",
            "validated_slice_count": len(robust),
            "watchlist_slice_count": len(watch),
            "minimum_independent_pair_days": minimum,
            "validated_slices": robust_rows,
            "watchlist": watch_rows,
        },
    }


def coordinate(research, context, feedback=None, discovery=None, challenge=None):
    research = research if isinstance(research, dict) else {"_read_error": "Invalid research root"}
    boards = research.get("candle_board", {})
    signals = research.get("signals", [])
    boards = boards if isinstance(boards, dict) else {}
    signals = signals if isinstance(signals, list) else []
    context = context if isinstance(context, dict) else {"_read_error": "Invalid context root"}
    feedback = feedback if isinstance(feedback, dict) else {}
    discovery = discovery if isinstance(discovery, dict) else {}
    challenge = challenge if isinstance(challenge, dict) else {}
    def account_view(account):
        if not isinstance(account, dict):
            return {"available": False}
        equity = account.get("equity", account.get("balance", account.get("cash")))
        try:
            equity = round(float(equity), 2) if equity is not None else None
        except (TypeError, ValueError, OverflowError):
            equity = None
        def safe_count(value):
            return len(value) if isinstance(value, (list, dict, tuple, set)) else 0
        return {
            "available": True,
            "status": account.get("status", "UNKNOWN"),
            "equity_usd": equity,
            "max_drawdown_pct": account.get("max_drawdown_pct"),
            "open_positions": safe_count(account.get("open", account.get("positions", {}))),
            "pending_entries": safe_count(account.get("pending", [])),
            "closed_trades": safe_count(account.get("closed", [])),
            "risk_usd_per_trade": account.get("risk_usd"),
        }
    risk_scenarios = challenge.get("momentum_risk_scenarios", {})
    risk_scenarios = risk_scenarios if isinstance(risk_scenarios, dict) else {}
    challenge_view = {
        "available": bool(challenge) and "_read_error" not in challenge,
        "updated_utc": challenge.get("updated_utc"),
        "risk_tiers": {name: account_view(account) for name, account in risk_scenarios.items()},
        "legacy_momentum": account_view(challenge.get("momentum")),
        "daily_relative_strength": account_view(challenge.get("daily_rs")),
        "note": "Independent paper challenge ledgers only; not live account performance or a trade command.",
    }
    by_pair = {}
    by_pair_time = {}
    for item in boards.values():
        if not isinstance(item, dict):
            continue
        pair = item.get("pair")
        candle_time = item.get("candle_time")
        if not pair or candle_time is None:
            continue
        consensus = board_consensus(item)
        view = {
            "pair": pair, "altname": item.get("altname", pair),
            "candle_time": candle_time,
            "close": item.get("close"),
            "regime": classify_regime(item.get("readings", {})),
            "consensus": consensus,
            "indicators": {
                "rsi14": item.get("rsi14"), "adx14": item.get("adx14"),
                "macd_histogram": (item.get("macd") or {}).get("histogram"),
                "vwap24": item.get("rolling_vwap24"),
            },
        }
        try:
            candle_epoch = int(candle_time)
        except (TypeError, ValueError, OverflowError):
            continue
        by_pair_time[(pair, candle_epoch)] = view
        current = by_pair.get(pair)
        if current is None or candle_epoch > int(current["candle_time"]):
            by_pair[pair] = view
    # Link the independent research discoveries to the latest candle-board view.
    discoveries = []
    for signal in signals:
        if not isinstance(signal, dict):
            continue
        pair = signal.get("pair")
        signal_time = signal.get("signal_time")
        detected_time = signal.get("detected_utc")
        if detected_time:
            try:
                detected_time = datetime.fromisoformat(detected_time.replace("Z", "+00:00")).timestamp()
            except (TypeError, ValueError, OverflowError):
                detected_time = None
        if detected_time is None and signal_time is not None:
            # Legacy signals lack detection timestamps; approximate signal availability
            # at the close of their one-hour candle, not its opening timestamp.
            try:
                detected_time = float(signal_time) + 3600
            except (TypeError, ValueError, OverflowError):
                detected_time = None
        # Compare a discovery only with the board snapshot from the same candle.
        # A newer board must never be used to grade an older signal.
        try:
            board = by_pair_time.get((pair, int(signal_time))) if pair and signal_time is not None else None
        except (TypeError, ValueError, OverflowError):
            board = None
        direction = signal.get("direction")
        agreement = None
        if board:
            b = board["consensus"]["bias"]
            agreement = (b == direction) if b in ("LONG", "SHORT") else None
        discoveries.append({
            "id": signal.get("id"), "strategy": signal.get("strategy"),
            "pair": pair, "altname": signal.get("altname", pair),
            "direction": direction, "signal_time": signal.get("signal_time"),
            "status": signal.get("status"),
            "board_agrees": agreement,
            "regime": board.get("regime") if board else "NO_BOARD",
            "news": news_context(context, signal.get("base", ""), detected_time),
            "market_discovery": market_discovery_context(discovery, pair, detected_time),
        })
    def discovery_sort_time(item):
        try:
            return float(item.get("signal_time") or 0)
        except (TypeError, ValueError, OverflowError):
            return 0.0
    discoveries.sort(key=discovery_sort_time, reverse=True)
    stats = strategy_statistics(signals)
    department_handoffs = build_department_handoffs(feedback)
    department_handoffs["market_intelligence"]["context_available"] = (
        bool(context) and "_read_error" not in context
    )
    department_handoffs["market_intelligence"]["context_as_of_utc"] = context.get("generated_utc")
    scans = discovery.get("scans", []) if isinstance(discovery.get("scans"), list) else []
    latest_observations = (
        scans[-1].get("observations", [])
        if scans and isinstance(scans[-1], dict) else []
    )
    department_handoffs["market_discovery"]["latest_observation_count"] = (
        len(latest_observations) if isinstance(latest_observations, list) else 0
    )
    department_handoffs["market_discovery"]["latest_observations"] = (
        latest_observations[:20] if isinstance(latest_observations, list) else []
    )
    regime_counts = defaultdict(int)
    for board in by_pair.values():
        regime_counts[board["regime"]] += 1
    return {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "mode": "paper_research_only",
        "specialists": {
            "market_intelligence": {"available": bool(context) and "_read_error" not in context,
                "articles": len(context.get("articles", [])),
                "fear_greed": context.get("fear_greed", {}),
                "macro_events": context.get("macro_calendar", []),
                "feed_errors": context.get("feed_errors", []),
                "learning_handoff": department_handoffs["market_intelligence"]},
            "candle_analyst": {"markets_with_board": len(by_pair),
                "regime_counts": dict(regime_counts), "markets": by_pair,
                "learning_handoff": department_handoffs["candle_analyst"]},
            "strategy_lab": {"signals": len(signals), "strategy_direction_stats": stats,
                "recent_discoveries": discoveries[:100],
                "learning_handoff": department_handoffs["strategy_lab"]},
            "market_discovery": {
                "available": bool(discovery) and "_read_error" not in discovery,
                "last_scan_utc": discovery.get("last_scan_utc"),
                "universe_summary": discovery.get("universe_summary", {}),
                "latest_observations": ((discovery.get("scans") or [{}])[-1].get("observations", [])[:100] if discovery.get("scans") else []),
                "note": "Broad all-size observations are evidence for specialist review, not trade approvals.",
                "learning_handoff": department_handoffs["market_discovery"]
            },
            "risk_manager": {"status": "OBSERVATION_ONLY", **challenge_view,
                "note": "Risk checks are not used to suppress discovery. Compare all independent challenge tiers, equity and drawdown; never infer safety from win rate or automatically change sizing.",
                "learning_handoff": department_handoffs["risk_manager"]},
            "learning_loop": {"available": bool(feedback) and "_read_error" not in feedback,
                "mode": feedback.get("mode", "NO_FEEDBACK_YET"),
                "minimum_sample": feedback.get("minimum_sample_for_evidence_label"),
                "performance_slices": feedback.get("performance_slices", []),
                "handoffs": feedback.get("handoffs", {}),
                "guardrails": feedback.get("guardrails", [])},
        },
        "coordination": {
            "linked_discoveries": len(discoveries),
            "board_agreements": sum(x["board_agrees"] is True for x in discoveries),
            "board_disagreements": sum(x["board_agrees"] is False for x in discoveries),
            "unresolved": sum(x["board_agrees"] is None for x in discoveries),
            "learning_review": {
                "validated_slices": department_handoffs["coordinator"]["validated_slice_count"],
                "watchlist_slices": department_handoffs["coordinator"]["watchlist_slice_count"],
                "feedback_source_utc": feedback.get("generated_utc"),
            },
            "interpretation": "Agreement and historical learning evidence are descriptive, not probabilities or trade approvals.",
        },
    }


def run():
    research, context, feedback = read_json(RESEARCH), read_json(CONTEXT), read_json(FEEDBACK)
    discovery, challenge = read_json(DISCOVERY), read_json(CHALLENGE)
    # Build same-cycle evidence from current completed markouts, then route
    # the resulting read-only handoffs into every specialist's coordinator view.
    preliminary = coordinate(research, context, feedback, discovery, challenge)
    try:
        from learning_loop import build_feedback
        current_feedback = build_feedback(research, preliminary)
    except (ImportError, TypeError, ValueError) as exc:
        current_feedback = dict(feedback) if isinstance(feedback, dict) else {}
        current_feedback["same_cycle_feedback_error"] = f"{type(exc).__name__}: {exc}"
    result = coordinate(research, context, current_feedback, discovery, challenge)
    old = read_json(OUT)
    # Keep signal-time discovery context beyond the short recent-card window so
    # later markouts can be attributed without look-ahead or history loss.
    archive = old.get("signal_context_archive", {}) if isinstance(old, dict) else {}
    archive = archive if isinstance(archive, dict) else {}
    for item in result["specialists"]["strategy_lab"]["recent_discoveries"]:
        signal_id = item.get("id")
        if signal_id is not None:
            archive[str(signal_id)] = item
    if len(archive) > 25000:
        def archive_time(entry):
            try:
                value = float(entry[1].get("signal_time") or 0) if isinstance(entry[1], dict) else 0.0
                return value if math.isfinite(value) else 0.0
            except (TypeError, ValueError, OverflowError):
                return 0.0
        ordered = sorted(archive.items(), key=archive_time)
        archive = dict(ordered[-25000:])
    result["signal_context_archive"] = archive
    history = old.get("history", []) if isinstance(old, dict) else []
    history = history if isinstance(history, list) else []
    history.append({"generated_utc": result["generated_utc"],
                    "coordination": result["coordination"],
                    "specialists": {
                        "markets_with_board": result["specialists"]["candle_analyst"]["markets_with_board"],
                        "regime_counts": result["specialists"]["candle_analyst"]["regime_counts"],
                        "strategy_direction_stats": result["specialists"]["strategy_lab"]["strategy_direction_stats"],
                        "news_available": result["specialists"]["market_intelligence"]["available"],
                        "market_discovery_available": result["specialists"]["market_discovery"]["available"],
                        "discovery_observations": len(result["specialists"]["market_discovery"]["latest_observations"]),
                        "learning_available": result["specialists"]["learning_loop"]["available"],
                        "challenge_available": result["specialists"]["risk_manager"]["available"],
                        "challenge_risk_tiers": result["specialists"]["risk_manager"]["risk_tiers"],
                    }})
    result["history"] = history[-MAX_HISTORY:]
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, indent=2, sort_keys=True))
    tmp.replace(OUT)
    print("MARKET TEAM:", json.dumps({
        "markets_with_board": result["specialists"]["candle_analyst"]["markets_with_board"],
        "regimes": result["specialists"]["candle_analyst"]["regime_counts"],
        "strategy_direction_stats": result["specialists"]["strategy_lab"]["strategy_direction_stats"],
        "coordination": result["coordination"],
        "news_available": result["specialists"]["market_intelligence"]["available"],
    }, sort_keys=True))
    return result


if __name__ == "__main__":
    run()
