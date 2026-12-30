"""Extensible, observation-only A.T.L.A.S. learning adapters.

Feature adapters see only point-in-time inputs, never future markouts. Outcomes
are joined separately. New adapters do not alter the paper execution engine.
"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from copy import deepcopy
import math
from pathlib import Path

HORIZONS = (1, 4, 24)
VERSION = 1
MAX_MARKOUT_DELAY_HOURS = 2


def number(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError, OverflowError):
        return None


def epoch(value):
    if isinstance(value, str):
        try:
            t = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return t.timestamp() if t.tzinfo is not None else None
        except (ValueError, OverflowError, OSError):
            return None
    return number(value)


def markout_rejection(mark, entry, horizon, source=None):
    """Single timing/return validation shared by learning and diagnostics."""
    if not isinstance(mark,dict):
        return "missing_markout"
    if entry is None:
        return "missing_entry_time"
    value, exit_at = number(mark.get("net_return_pct")), epoch(mark.get("exit_time"))
    if value is None:
        return "invalid_return"
    if exit_at is None:
        return "missing_exit_time"
    if exit_at < entry + horizon * 3600:
        return "premature_exit"
    if exit_at > entry + (horizon + MAX_MARKOUT_DELAY_HOURS) * 3600:
        return "late_exit"
    if source is not None and exit_at > source:
        return "future_exit"
    return None

def timed_markout(mark, entry, horizon, source=None):
    """Reject missing timestamps, impossible and late outcomes; never repair history."""
    return number(mark.get("net_return_pct")) if markout_rejection(mark,entry,horizon,source) is None else None


def obj(value):
    return value if isinstance(value, dict) else {}


def read_context(path):
    try:
        return obj(json.loads(Path(path).read_text()))
    except (OSError, ValueError):
        return {}


def capture_context(pair, base, detected, news, discovery, *, ticker=None, ticker_as_of=None):
    """Freeze context at discovery, never attach today's news to old signals."""
    from atlas.learning.coordination import news_context
    result = {"version": VERSION}
    t = epoch(detected)
    if t is None:
        return result
    news = obj(news)
    nt = epoch(news.get("generated_utc"))
    if (nt is not None and 0 <= t - nt <= 36 * 3600 and
            news.get("feed_errors") == [] and isinstance(news.get("articles"), list) and isinstance(base, str) and base):
        # An incomplete/invalid published date cannot be evidence of no news.
        articles = news["articles"]
        valid = all(isinstance(a, dict) and isinstance(a.get("assets"), list)
                    and number(a.get("published_epoch")) is not None
                    and number(a.get("published_epoch")) <= nt for a in articles)
        link = news_context(news, base, t) if valid else {}
        if link.get("context_applies_to_signal") is True:
            result["news"] = {
                "as_of_epoch": nt,
                "asset_headlines": bool(link["matching_articles"]),
                "risk_headlines": link["risk_headline_count"],
            }
    # A failed feed does not erase timestamped positive evidence from healthy
    # sources. Keep partial observations distinct from full-feed features:
    # silence in an incomplete digest is never evidence of absence.
    errors = news.get("feed_errors")
    if ("news" not in result and nt is not None and 0 <= t - nt <= 36 * 3600
            and isinstance(errors, list) and errors
            and isinstance(news.get("articles"), list) and isinstance(base, str) and base):
        from atlas.intelligence.news import FEEDS
        allowed = {name for name, _ in FEEDS}
        failed = {e.split(":", 1)[0] for e in errors if isinstance(e, str)}
        # Unclassified errors may indicate an entirely broken news pipeline.
        if len(failed) and failed <= allowed | {"Kraken market snapshot"}:
            normalized_base = "BTC" if base.upper() in ("XBT", "XXBT") else base.upper()
            matched = []
            for article in news["articles"]:
                a = obj(article)
                published = number(a.get("published_epoch"))
                if (isinstance(a.get("source"), str) and a.get("source") in allowed - failed and published is not None
                        and t - 36 * 3600 <= published <= nt
                        and isinstance(a.get("assets"), list)
                        and normalized_base in [str(x).upper() for x in a["assets"]]
                        and isinstance(a.get("url"), str) and a["url"].startswith("https://")
                        and not a.get("sponsored_or_press_release_flag")):
                    matched.append(a)
            if matched:
                result["news_partial"] = {
                    "as_of_epoch": nt, "asset_headlines": True,
                    "risk_headline_present": any(a.get("risk_flag") is True for a in matched),
                    "sources": sorted({a["source"] for a in matched}),
                    "failed_sources": sorted(failed),
                }
    # A finite, dated subset of healthy publisher articles remains useful even
    # when another feed fails. "NOT_OBSERVED" describes this exact digest only,
    # never absence of an event or a neutral market. No retrospective joins.
    from atlas.intelligence.news import FEEDS
    allowed = {name for name, _ in FEEDS}
    if (nt is not None and 0 <= t - nt <= 36 * 3600
            and isinstance(errors, list) and all(isinstance(e, str) for e in errors)
            and isinstance(news.get("articles"), list) and isinstance(base, str) and base):
        failed = {e.split(":", 1)[0] for e in errors}
        if failed <= allowed | {"Kraken market snapshot"}:
            validated = [a for a in news["articles"] if isinstance(a, dict)
                         and isinstance(a.get("source"), str) and a.get("source") in allowed - failed
                         and number(a.get("published_epoch")) is not None
                         and t - 36 * 3600 <= number(a["published_epoch"]) <= nt
                         and isinstance(a.get("assets"), list)
                         and isinstance(a.get("url"), str) and a["url"].startswith("https://")
                         and a.get("sponsored_or_press_release_flag") is False
                         and isinstance(a.get("risk_flag"), bool)]
            if validated:
                normalized = "BTC" if base.upper() in ("XBT", "XXBT") else base.upper()
                matched = [a for a in validated if normalized in
                           [str(x).upper() for x in a["assets"]]]
                result["news_observed_digest"] = {
                    "as_of_epoch": nt, "article_count": len(validated),
                    "sources": sorted({a["source"] for a in validated}),
                    "failed_sources": sorted(failed),
                    "asset_match": bool(matched),
                    "digest_risk": any(a["risk_flag"] for a in validated),
                }
    # Record collection health on new signals, independently of whether
    # their markouts have matured. Never turn unobserved evidence into a feature.
    if "news" in result:
        status = "FULL_FEED"
    elif "news_observed_digest" in result or "news_partial" in result:
        status = "OBSERVED_HEALTHY_SUBSET"
    elif not news or nt is None:
        status = "MISSING_OR_INVALID_DIGEST"
    elif nt > t:
        status = "FUTURE_DIGEST"
    elif t - nt > 36 * 3600:
        status = "STALE_DIGEST"
    elif not isinstance(base, str) or not base:
        status = "MISSING_ASSET"
    else:
        status = "NO_VERIFIED_NEWS_EVIDENCE"
    result["news_capture_status"] = status
    # Reuse the scanner's already-fetched ticker (no extra requests). This
    # is not a substitute for the specialist's 15m event observations.
    ticker = obj(ticker)
    tv = number(ticker.get("quote_volume"))
    tt = epoch(ticker_as_of)
    if (ticker.get("pair") == pair and tv is not None and tv > 0
            and tt is not None and 0 <= t - tt <= 3600):
        result["market_ticker"] = {"as_of_epoch": tt, "quote_volume_24h_usd": tv,
            "liquidity": "HIGH" if tv >= 5_000_000 else "MEDIUM" if tv >= 500_000
            else "LOW" if tv >= 50_000 else "VERY_LOW"}
        change = number(ticker.get("change_pct"))
        if change is not None:
            result["market_ticker"]["change_24h_pct"] = change
    observations = obj(obj(discovery).get("markets")).get(pair, [])
    eligible = []
    for row in observations if isinstance(observations, list) else []:
        row = obj(row)
        at = epoch(row.get("observed_at_epoch"))
        candle = epoch(row.get("candle_time"))
        if (at is not None and candle is not None and candle + 900 <= at
                and 0 <= t - at <= 3600 and row.get("pair") == pair):
            eligible.append((at, row))
    if eligible:
        at, row = max(eligible, key=lambda x: x[0])
        events = row.get("events", [])
        result["market"] = {"as_of_epoch": at, "liquidity": row.get("liquidity_tier"),
                            "events": sorted(set(x for x in events if isinstance(x, str)))
                            if isinstance(events, list) else []}
    return result


def strategy_features(s, board):
    f = obj(s.get("features"))
    volume = number(f.get("relative_volume"))
    move = number(f.get("return_4h_pct"))
    direction = s.get("direction")
    out = {}
    if volume is not None and volume >= 0:
        out["relative_volume"] = "HIGH" if volume >= 1.5 else "NORMAL_OR_LOW"
    if move is not None and direction in ("LONG", "SHORT"):
        directional = move if direction == "LONG" else -move
        out["directional_extension"] = "EXTENDED" if directional >= 3 else "NOT_EXTENDED"
    return out


def indicator_features(s, board):
    out = {}
    for name, row in obj(board.get("readings")).items():
        bias = obj(row).get("bias")
        if bias in ("LONG", "SHORT"):
            out[name] = "AGREES" if bias == s["direction"] else "DISAGREES"
        elif bias in ("NEUTRAL", "TRENDING", "RANGING"):
            out[name] = bias
    return out


def frozen(s, key, max_age):
    c = obj(s.get("learning_context"))
    row = obj(c.get(key))
    t, at = epoch(s.get("detected_utc")), epoch(row.get("as_of_epoch"))
    if c.get("version") == VERSION and t is not None and at is not None and 0 <= t - at <= max_age:
        return row
    return {}


def news_features(s, board):
    row = frozen(s, "news", 36 * 3600)
    out = {}
    if isinstance(row.get("asset_headlines"), bool):
        out["asset_headlines"] = "PRESENT" if row["asset_headlines"] else "NONE_IN_FEED"
    partial = frozen(s, "news_partial", 36 * 3600)
    if not row and partial.get("asset_headlines") is True:
        out["partial_asset_headlines"] = "PRESENT"
        if partial.get("risk_headline_present") is True:
            out["partial_risk_headlines"] = "PRESENT"
    digest = frozen(s, "news_observed_digest", 36 * 3600)
    if number(digest.get("article_count")) and digest.get("sources"):
        for key in ("asset_match", "digest_risk"):
            if isinstance(digest.get(key), bool):
                out["observed_digest_" + key] = "PRESENT" if digest[key] else "NOT_OBSERVED"
    risk = number(row.get("risk_headlines"))
    if risk is not None and risk >= 0:
        out["risk_headlines"] = "PRESENT" if risk > 0 else "NONE_IN_FEED"
    return out


def market_features(s, board):
    row = frozen(s, "market", 3600)
    out = {}
    if row.get("liquidity") in ("HIGH", "MEDIUM", "LOW", "VERY_LOW"):
        out["liquidity"] = row["liquidity"]
    ticker = frozen(s, "market_ticker", 3600)
    if ticker.get("liquidity") in ("HIGH", "MEDIUM", "LOW", "VERY_LOW"):
        out["ticker_liquidity"] = ticker["liquidity"]
    change = number(ticker.get("change_24h_pct"))
    if change is not None:
        out["ticker_move_24h"] = "UP_3_PLUS" if change >= 3 else (
            "DOWN_3_PLUS" if change <= -3 else "WITHIN_3")
    events = row.get("events")
    if isinstance(events, list) and events:
        aligned = ("BREAKOUT_UP", "ACCELERATION_UP") if s["direction"] == "LONG" else ("BREAKOUT_DOWN", "ACCELERATION_DOWN")
        out["aligned_event"] = "PRESENT" if any(x in events for x in aligned) else "ABSENT"
    return out


def execution_features(s, board):
    spread = number(s.get("entry_spread_pct"))
    return {"entry_spread": "WIDE" if spread >= 0.3 else "NARROWER"} if spread is not None and spread >= 0 else {}


def confluence_features(s, board):
    """Categorize frozen factor strength; missing data is never neutral."""
    own_strategy = s.get("strategy") == "confluence_v1"
    key = "confluence_v1" if own_strategy else "confluence_context_v1"
    card = obj(obj(s.get("features")).get(key))
    direction = s.get("direction")
    if (card.get("version") != 1 or card.get("candle_time") != s.get("signal_time")
            or direction not in ("LONG", "SHORT")
            or (own_strategy and card.get("decision") != direction)):
        return {}
    side = obj(card.get(direction))
    score = number(side.get("score"))
    factors = obj(side.get("factors"))
    names = ("trend", "momentum", "strength", "volume", "higher_timeframe")
    scores = {name: number(factors.get(name)) for name in names}
    if any(v is None or not 0 <= v <= 20 for v in scores.values()) or score != sum(scores.values()):
        return {}
    if not own_strategy:
        return {"context_score_band": "80_PLUS" if score >= 80 else
                "70_TO_79" if score >= 70 else "BELOW_70",
                **{"context_" + name: "STRONG" if v >= 15 else "WEAK_OR_PARTIAL"
                   for name, v in scores.items()}}
    return {"score_band": "80_PLUS" if score >= 80 else "70_TO_79",
            **{name: "STRONG" if v >= 15 else "WEAK_OR_PARTIAL" for name,v in scores.items()}}


# Stable names and explicitly versioned features; register future specialists
# (e.g. Quant Tree predictions, order-book data) without changing aggregation.
ADAPTERS = {
    "strategy.v1": strategy_features,
    "indicators.v1": indicator_features,
    "market_news.v1": news_features,
    "market_discovery.v1": market_features,
    "execution_risk.v1": execution_features,
    "confluence.v1": confluence_features,
}


class Stats:
    def __init__(self):
        self.n = self.wins = self.losses = 0
        self.clusters = defaultdict(lambda: [0.0, 0])

    def add(self, cluster, value):
        self.n += 1
        self.wins += value > 0
        self.losses += value < 0
        row = self.clusters[cluster]
        row[0] += value
        row[1] += 1

    def mean(self):
        return sum(a / n for a, n in self.clusters.values()) / len(self.clusters)


def summarize(research, adapters=None):
    """Descriptive cohorts and candidate backlog; no parameter or sizing changes."""
    adapters = ADAPTERS if adapters is None else adapters
    signals = obj(research).get("signals", [])
    signals = [s for s in signals if isinstance(s, dict)] if isinstance(signals, list) else []
    ids = Counter(s["id"] for s in signals if isinstance(s.get("id"), str))
    boards = obj(obj(research).get("candle_board"))
    groups = defaultdict(lambda: defaultdict(Stats))
    coverage = {name: {"eligible_signals": 0, "observed_signals": 0,
                       "adapter_errors": 0} for name in adapters}
    completed = 0
    source_time = epoch(obj(research).get("updated_utc"))
    for s in signals:
        entry, signal_time = epoch(s.get("entry_time")), epoch(s.get("signal_time"))
        price = number(s.get("entry_price"))
        if (not isinstance(s.get("id"), str) or ids[s["id"]] != 1
                or str(s.get("execution_model_version")) != "4"
                or s.get("direction") not in ("LONG", "SHORT")
                or not isinstance(s.get("pair"), str) or not s["pair"]
                or not isinstance(s.get("strategy"), str) or not s["strategy"]
                or entry is None or signal_time is None or signal_time + 3600 > entry
                or price is None or price <= 0):
            continue
        outcomes = {}
        for h in HORIZONS:
            mark = obj(obj(s.get("markouts")).get(str(h)))
            value = timed_markout(mark, entry, h, source_time)
            if value is not None:
                outcomes[h] = value
        if not outcomes:
            continue
        try:
            day = datetime.fromtimestamp(entry, timezone.utc).date().isoformat()
        except (ValueError, OverflowError, OSError):
            continue
        completed += 1
        cluster = (s["pair"], day)
        board = obj(boards.get(f'{s["pair"]}:{int(signal_time)}'))
        if epoch(board.get("candle_time")) != signal_time:
            board = {}
        # Pass an allowlisted snapshot, not the signal's future outcome fields.
        snapshot = {k: s.get(k) for k in ("pair", "strategy", "direction", "signal_time",
                    "detected_utc", "features", "learning_context", "entry_spread_pct")}
        for name, adapter in adapters.items():
            c = coverage[name]
            c["eligible_signals"] += 1
            try:
                features = {k: v for k, v in obj(adapter(deepcopy(snapshot), deepcopy(board))).items()
                            if isinstance(k, str) and isinstance(v, str) and v}
            except Exception:
                c["adapter_errors"] += 1
                continue
            if features:
                c["observed_signals"] += 1
            for key, value in features.items():
                for h, outcome in outcomes.items():
                    groups[(name, key, s["strategy"], s["direction"], h)][value].add(cluster, outcome)
    rows = []
    for (name, feature, strategy, direction, h), values in sorted(groups.items()):
        for value, stats in sorted(values.items()):
            # Compare only pair-days with observations on both sides. Average
            # pair-day differences within UTC days, then across UTC days.
            others = defaultdict(lambda: [0.0, 0])
            for other, comparison in values.items():
                if other != value:
                    for cluster, (total, n) in comparison.clusters.items():
                        others[cluster][0] += total
                        others[cluster][1] += n
            by_day = defaultdict(list)
            for cluster, (total, n) in stats.clusters.items():
                if cluster in others:
                    t, count = others[cluster]
                    by_day[cluster[1]].append(total / n - t / count)
            differences = [sum(v)/len(v) for v in by_day.values()]
            diff = sum(differences)/len(differences) if differences else None
            enough = stats.n >= 100 and len(differences) >= 30
            rows.append({"department": name, "feature": feature, "value": value,
                         "strategy": strategy, "direction": direction, "horizon_hours": h,
                         "observations": stats.n, "wins": stats.wins, "losses": stats.losses,
                         "pair_days": len(stats.clusters),
                         "mean_modeled_net_pct": round(stats.mean(), 6),
                         "paired_utc_days": len(differences),
                         "paired_difference_pct": round(diff, 6) if diff is not None else None,
                         "action": "PROPOSE_FRESH_PAPER_TEST" if enough and diff > 0 and stats.mean() > 0
                                   else "INVESTIGATE_LOSSES" if enough and diff < 0 and stats.mean() < 0
                                   else "OBSERVE_ONLY"})
    return {"schema_version": VERSION, "mode": "descriptive_experiment_backlog_only",
            "execution_model_version": 4, "completed_signals": completed,
            "coverage": coverage, "cohorts": rows,
            "limitations": "Matched historical markouts, not portfolio trades or independent trials. "
                           "Missing context excluded. No automatic promotion; freeze and independently validate candidates."}
