#!/usr/bin/env python3
"""Coordinator for the Kraken specialist research team.

Consumes independently-produced market context, candle-board readings and
unrestricted strategy observations. It never places orders or changes the
challenge account. Scores are descriptive agreement counts, not probabilities.
"""
from __future__ import annotations
import json
from collections import Counter, defaultdict
from bisect import bisect_left
from datetime import datetime, timezone
from pathlib import Path
from atlas.legacy_storage import read_json_state, write_json_state

RESEARCH = Path("live_research_state.json")
CONTEXT = Path("market_context.json")
OUT = Path("market_team_state.json")
FEEDBACK = Path("learning_feedback_state.json")
DISCOVERY = Path("market_discovery_state.json")
CHALLENGE = Path("challenge_paper_state.json")
MAX_HISTORY = 500


def read_json(path):
    return read_json_state(path, research_path=RESEARCH,
                           root_error="Expected a JSON object at the file root")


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
            if value is not None:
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


def discovery_review(research, discovery):
    """Match recorded directional discovery events to timestamped research signals.

    No price reconstruction, claims of missed executable trades, or new fetches.
    A bounded sample of recent stored scans makes the audit cheap and explicit.
    """
    from atlas.learning.adapters import epoch
    source = epoch(research.get("updated_utc"))
    scans = discovery.get("scans")
    if source is None or not isinstance(scans, list):
        return {"status": "UNAVAILABLE", "counts": {}, "events": []}
    index = defaultdict(list)
    signals = research.get("signals")
    if not isinstance(signals, list):
        return {"status": "UNAVAILABLE", "counts": {}, "events": []}
    identities = Counter(s["id"] for s in signals if isinstance(s, dict) and isinstance(s.get("id"), str))
    for signal in signals:
        if not isinstance(signal, dict):
            continue
        t = epoch(signal.get("detected_utc"))
        candle = epoch(signal.get("signal_time"))
        pair, direction, sid = (signal.get(k) for k in ("pair", "direction", "id"))
        if (isinstance(pair, str) and direction in ("LONG", "SHORT")
                and isinstance(sid, str) and identities[sid] == 1
                and t is not None and candle is not None and candle + 3600 <= t <= source):
            index[pair, direction].append((t, sid))
    for rows in index.values():
        rows.sort()
    events = {}
    for scan in scans[-12:]:
        if not isinstance(scan, dict) or not isinstance(scan.get("observations"), list):
            continue
        scan_time = epoch(scan.get("generated_utc"))
        if scan_time is None or scan_time > source:
            continue
        for obs in scan["observations"]:
            if not isinstance(obs, dict) or not isinstance(obs.get("events"), list):
                continue
            t, candle = epoch(obs.get("observed_at_epoch")), epoch(obs.get("candle_time"))
            pair = obs.get("pair")
            if (not isinstance(pair, str) or not pair or t is None or candle is None
                    or not candle + 900 <= t <= scan_time or t > source):
                continue
            for direction, tags in (("LONG", ("BREAKOUT_UP", "ACCELERATION_UP")),
                                    ("SHORT", ("BREAKOUT_DOWN", "ACCELERATION_DOWN"))):
                matched = sorted(tag for tag in tags if tag in obs["events"])
                if not matched:
                    continue
                key = (pair, candle, direction)
                old = events.get(key)
                if old is None or t < old["observed_epoch"]:
                    events[key] = {"pair": pair, "candle_epoch": candle, "direction": direction,
                                   "observed_epoch": t, "event_tags": matched}
    counts = Counter()
    output = []
    for key, event in sorted(events.items(), key=lambda item: (item[1]["observed_epoch"], item[0])):
        t = event["observed_epoch"]
        rows = index[event["pair"], event["direction"]]
        before = bisect_left(rows, (t - 3600, ""))
        after = bisect_left(rows, (t, ""))
        match = None
        if before < after:
            state, match = "SIGNAL_BEFORE_EVENT", rows[after-1]
        elif after < len(rows) and rows[after][0] <= t + 7200:
            state, match = "SIGNAL_AFTER_EVENT", rows[after]
        elif source < t + 7200:
            state = "AWAITING_SCAN_WINDOW"
        else:
            state = "NO_RECORDED_MATCH"
        counts[state] += 1
        output.append({**event, "status": state, "matched_signal_id": match[1] if match else None,
                       "signal_delay_seconds": match[0] - t if match else None})
    return {"status": "OBSERVATION_ONLY", "source_updated_utc": research.get("updated_utc"),
            "scans_reviewed_max": 12, "counts": dict(counts), "events": output,
            "note": "Unmatched observations are review hypotheses, not missed profitable trades; scanner coverage, fills and subsequent results are unproven."}


def challenge_trade_index(account):
    """Deduplicate actual paper closures; invalid rows cannot count as wins/losses."""
    from atlas.learning.adapters import epoch, number
    raw = account.get("closed", []) if isinstance(account, dict) else []
    if not isinstance(raw, list):
        return {}, 0
    candidates = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        pair, direction = row.get("pair"), row.get("direction")
        signal, entry, exit_at = (epoch(row.get(k)) for k in ("signal_time", "entry_time", "exit_time"))
        pnl = number(row.get("net_pnl"))
        if (isinstance(pair, str) and pair and direction in ("LONG", "SHORT")
                and signal is not None and entry is not None and exit_at is not None
                and signal + 3600 <= entry <= exit_at and pnl is not None):
            candidates.append(((pair, direction, signal), row))
    counts = Counter(k for k, _ in candidates)
    index = {k: row for k, row in candidates if counts[k] == 1}
    return index, len(raw) - len(index)


def challenge_loss_review(account):
    """Directional trade-quality diagnostics, separate from opportunity markouts."""
    from atlas.learning.adapters import number, epoch
    index, excluded = challenge_trade_index(account)
    def metrics(rows):
        pnls = [number(r["net_pnl"]) for r in rows]
        wins = [v for v in pnls if v > 0]
        losses = [-v for v in pnls if v < 0]
        avgwin = sum(wins)/len(wins) if wins else None
        avgloss = sum(losses)/len(losses) if losses else None
        n = len(rows)
        streak = longest = 0
        for row in sorted(rows, key=lambda x: (epoch(x["exit_time"]), str(x["pair"]))):
            streak = streak + 1 if number(row["net_pnl"]) < 0 else 0
            longest = max(longest, streak)
        return {"completed_trades": n, "wins": len(wins), "losses": len(losses),
                "flat": n-len(wins)-len(losses), "win_rate_pct": 100*len(wins)/n if n else None,
                "realized_pnl_usd": sum(pnls), "expectancy_usd": sum(pnls)/n if n else None,
                "average_win_usd": avgwin, "average_loss_usd": avgloss,
                "break_even_win_rate_pct_before_unmodeled_costs":
                    100*avgloss/(avgwin+avgloss) if avgwin is not None and avgloss is not None else None,
                "profit_factor": sum(wins)/sum(losses) if losses else None,
                "longest_losing_streak": longest,
                "exit_reasons": dict(Counter(str(r.get("exit_reason", "UNKNOWN")) for r in rows)),
                "execution_cost_models": dict(Counter(str(r.get("execution_cost_model", "UNKNOWN")) for r in rows))}
    rows = list(index.values())
    recent_losses = sorted((r for r in rows if number(r["net_pnl"]) < 0),
                           key=lambda r: (epoch(r["exit_time"]), r["pair"]))[-10:]
    return {"mode": "DESCRIPTIVE_PAPER_CLOSURES_ONLY", "excluded_or_duplicate_rows": excluded,
            "recent_losses_for_review": [
                {"pair": r["pair"], "direction": r["direction"],
                 "signal_time": r["signal_time"], "exit_time": r["exit_time"],
                 "net_pnl": number(r["net_pnl"]), "exit_reason": r.get("exit_reason"),
                 "execution_cost_model": r.get("execution_cost_model"),
                 "initial_stop_risk_usd": number(r.get("initial_stop_risk_usd"))}
                for r in recent_losses],
            "all": metrics(rows), "by_direction": {d: metrics([r for r in rows if r["direction"] == d])
                                                   for d in ("LONG", "SHORT")},
            "note": "Recorded P&L may exclude fees/funding; break-even is conditional on observed payoff ratio. No automatic rule or sizing changes."}


def matched_challenge_review(accounts):
    tiers = {name: challenge_trade_index(account)[0] for name, account in accounts.items()
             if isinstance(account, dict) and isinstance(account.get("closed"), list)}
    sets = [set(index) for index in tiers.values()]
    shared = set.intersection(*sets) if sets else set()
    union = set.union(*sets) if sets else set()
    return {"tiers_with_closed_ledger": sorted(tiers), "distinct_opportunities": len(union),
            "matched_across_available_tiers": len(shared),
            "by_direction": {d: sum(key[1] == d for key in shared) for d in ("LONG", "SHORT")},
            "note": "Parallel tiers do not multiply independent observations."}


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
            "loss_review": challenge_loss_review(account),
        }
    risk_scenarios = challenge.get("momentum_risk_scenarios", {})
    risk_scenarios = risk_scenarios if isinstance(risk_scenarios, dict) else {}
    challenge_view = {
        "available": bool(challenge) and "_read_error" not in challenge,
        "updated_utc": challenge.get("updated_utc"),
        "risk_tiers": {name: account_view(account) for name, account in risk_scenarios.items()},
        "matched_opportunity_review": matched_challenge_review(risk_scenarios),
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
            "_news_base": signal.get("base", ""),
            "_news_time": detected_time,
        })
    def discovery_sort_time(item):
        try:
            return float(item.get("signal_time") or 0)
        except (TypeError, ValueError, OverflowError):
            return 0.0
    discoveries.sort(key=discovery_sort_time, reverse=True)
    recent_discoveries = discoveries[:100]
    for item in recent_discoveries:
        item["news"] = news_context(context, item.pop("_news_base"), item.pop("_news_time"))
    stats = strategy_statistics(signals)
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
                "feed_errors": context.get("feed_errors", [])},
            "candle_analyst": {"markets_with_board": len(by_pair),
                "regime_counts": dict(regime_counts), "markets": by_pair},
            "strategy_lab": {"signals": len(signals), "strategy_direction_stats": stats,
                "recent_discoveries": recent_discoveries},
            "market_discovery": {
                "available": bool(discovery) and "_read_error" not in discovery,
                "last_scan_utc": discovery.get("last_scan_utc"),
                "universe_summary": discovery.get("universe_summary", {}),
                "latest_observations": ((discovery.get("scans") or [{}])[-1].get("observations", [])[:100] if discovery.get("scans") else []),
                "opportunity_review": discovery_review(research, discovery),
                "note": "Broad all-size observations are evidence for specialist review, not trade approvals."
            },
            "risk_manager": {"status": "OBSERVATION_ONLY", **challenge_view,
                "note": "Risk checks are not used to suppress discovery. Compare all independent challenge tiers, equity and drawdown; never infer safety from win rate or automatically change sizing."},
            "learning_loop": {"available": bool(feedback) and "_read_error" not in feedback,
                "mode": feedback.get("mode", "NO_FEEDBACK_YET"),
                "minimum_sample": feedback.get("minimum_sample_for_evidence_label"),
                "performance_slices": feedback.get("performance_slices", []),
                "handoffs": feedback.get("handoffs", {}),
                "cross_department_learning": feedback.get("cross_department_learning", {}),
                "experiment_status": (feedback.get("experiments") or {}).get("status"),
                "experiment_error": feedback.get("experiment_error"),
                "department_research": feedback.get("department_research", {}),
                "specialist_policy_status": (feedback.get("specialist_policy") or {}).get("status"),
                "specialist_policy_evaluation": (feedback.get("specialist_policy") or {}).get("evaluation"),
                "specialist_policy_error": feedback.get("specialist_policy_error"),
                "guardrails": feedback.get("guardrails", [])},
        },
        "coordination": {
            "linked_discoveries": len(discoveries),
            "board_agreements": sum(x["board_agrees"] is True for x in discoveries),
            "board_disagreements": sum(x["board_agrees"] is False for x in discoveries),
            "unresolved": sum(x["board_agrees"] is None for x in discoveries),
            "interpretation": "Agreement is descriptive context, not a probability or trade approval.",
        },
    }


def run():
    research, context, feedback = read_json(RESEARCH), read_json(CONTEXT), read_json(FEEDBACK)
    discovery, challenge = read_json(DISCOVERY), read_json(CHALLENGE)
    result = coordinate(research, context, feedback, discovery, challenge)
    old = read_json(OUT)
    history = old.get("history", []) if isinstance(old, dict) else []
    history = history if isinstance(history, list) else []
    history.append({"generated_utc": result["generated_utc"],
                    "coordination": result["coordination"],
                    "specialists": {
                        "markets_with_board": result["specialists"]["candle_analyst"]["markets_with_board"],
                        "regime_counts": result["specialists"]["candle_analyst"]["regime_counts"],
                        "strategy_direction_stats": result["specialists"]["strategy_lab"]["strategy_direction_stats"],
                        "news_available": result["specialists"]["market_intelligence"]["available"],
                        "learning_available": result["specialists"]["learning_loop"]["available"],
                        "challenge_available": result["specialists"]["risk_manager"]["available"],
                        "challenge_risk_tiers": result["specialists"]["risk_manager"]["risk_tiers"],
                        "market_discovery_available": result["specialists"]["market_discovery"]["available"],
                        "discovery_observations": len(result["specialists"]["market_discovery"]["latest_observations"]),
                    }})
    result["history"] = history[-MAX_HISTORY:]
    write_json_state(OUT, result)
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
