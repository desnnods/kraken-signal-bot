#!/usr/bin/env python3
"""Independent, unrestricted Kraken live-signal discovery. Public data only; no orders."""
from __future__ import annotations
import json, math, time
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from atlas.execution import paper as bot
from atlas.legacy_storage import read_research, write_research
from atlas.intelligence.candles import candle_board
from atlas.strategies import confluence as confluence
from atlas.learning import policy as learned_policy
from atlas.learning.adapters import capture_context, read_context, MAX_MARKOUT_DELAY_HOURS

STATE_PATH = Path("live_research_state.json")
MAX_MARKETS = 40
MIN_QUOTE_VOLUME = 100_000.0
FEE_PER_SIDE = 0.0026
SLIPPAGE_PER_SIDE = 0.0005
HORIZONS = (1, 4, 24, 72, 168)
EXECUTION_MODEL_VERSION = 4
STRATEGIES = ("trend_continuation", "donchian20_breakout", "rsi_mean_reversion", "hourly_impulse", confluence.STRATEGY)


def now_utc():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def fresh_state():
    return {"version": 4, "created_utc": now_utc(), "updated_utc": None,
            "config": {"timeframe": "1h", "market_limit": MAX_MARKETS,
                       "minimum_quote_volume_usd": MIN_QUOTE_VOLUME,
                       "fee_per_side": FEE_PER_SIDE, "slippage_per_side": SLIPPAGE_PER_SIDE,
                       "markout_horizons_hours": list(HORIZONS),
                       "mode": "unrestricted_discovery_no_strength_gate_no_capacity_no_cooldown",
                       "execution_model_version": EXECUTION_MODEL_VERSION,
                       "entry_rule": "first_observed_executable_kraken_ticker_quote_after_detection",
                       "exit_spread_model": "half_entry_spread_adverse_adjustment_to_ohlc_close"},
            "signals": [], "seen": {}, "candle_board": {}, "diagnostics": {}}


def load_state():
    if not STATE_PATH.exists():
        return fresh_state()
    state = read_research(STATE_PATH)
    if not isinstance(state, dict):
        raise ValueError("Live research state root must be a JSON object; original file left untouched.")
    if not isinstance(state.get("signals"), list):
        state["invalid_signals_payload"] = state.get("signals")
        state["signals"] = []
    malformed_signals = [item for item in state["signals"] if not isinstance(item, dict)]
    if malformed_signals:
        invalid = state.get("invalid_signal_records")
        if not isinstance(invalid, list):
            invalid = []
        invalid.extend(malformed_signals)
        state["invalid_signal_records"] = invalid[-1000:]
        state["signals"] = [item for item in state["signals"] if isinstance(item, dict)]
    if not isinstance(state.get("seen"), dict):
        state["seen"] = {}
    # The persisted seen index may omit entries derivable from signal IDs.
    # Preserve unusual and orphaned entries: they may represent old discoveries
    # no longer in the ledger. Rebuild only missing entries.
    for signal in state["signals"]:
        sid = signal.get("id")
        if isinstance(sid, str) and sid:
            state["seen"].setdefault(sid, True)
    if not isinstance(state.get("candle_board"), dict):
        state["invalid_candle_board_payload"] = state.get("candle_board")
        state["candle_board"] = {}
    if not isinstance(state.get("config"), dict):
        state["config"] = fresh_state()["config"]
    if not isinstance(state.get("diagnostics"), dict):
        state["diagnostics"] = {}
    version = int(state.get("version", 1) or 1)
    if version < EXECUTION_MODEL_VERSION:
        # Preserve every old fill and markout for audit, but restart unfinished
        # observations under the executable-quote model. Never blend old fills
        # into the corrected sample.
        for signal in state["signals"]:
            if signal.get("status") != "COMPLETE":
                legacy = {
                    "entry_reference": signal.get("entry_reference"),
                    "entry_price": signal.get("entry_price"),
                    "entry_mid_price": signal.get("entry_mid_price"),
                    "entry_time": signal.get("entry_time"),
                    "entry_status": signal.get("entry_status"),
                    "entry_reference_source": signal.get("entry_reference_source"),
                    "entry_spread_pct": signal.get("entry_spread_pct"),
                    "markouts": signal.get("markouts", {}),
                    "execution_model_version": signal.get("execution_model_version", version),
                }
                if any(value not in (None, {}, "") for value in legacy.values()):
                    history = signal.get("legacy_execution_history")
                    if not isinstance(history, list):
                        history = []
                    history.append(legacy)
                    signal["legacy_execution_history"] = history
                signal["entry_reference"] = None
                signal["entry_mid_price"] = None
                signal["entry_price"] = None
                signal["entry_time"] = None
                signal["entry_status"] = "AWAITING_EXECUTABLE_QUOTE"
                signal["entry_reference_source"] = None
                signal["markouts"] = {}
                signal["mfe_pct"] = 0.0
                signal["mae_pct"] = 0.0
                signal["bars_observed"] = 0
                signal["execution_model_version"] = EXECUTION_MODEL_VERSION
            else:
                # Completed historical records remain immutable and visibly tagged.
                signal.setdefault("execution_model_version", version)
        state["version"] = EXECUTION_MODEL_VERSION
    state["config"].update({
        "execution_model_version": EXECUTION_MODEL_VERSION,
        "entry_rule": "first_observed_executable_kraken_ticker_quote_after_detection",
    })
    return state


def serialize_state(state):
    """Serialize the full audit state compactly without dropping any history."""
    return json.dumps(state, separators=(",", ":"), sort_keys=True)


def storage_snapshot(state):
    """Omit only reconstructable index entries; never remove a trade or board."""
    seen = state.get("seen", {})
    ids = {s["id"] for s in state.get("signals", [])
           if isinstance(s, dict) and isinstance(s.get("id"), str) and s["id"]}
    # A non-boolean or false value, or an orphaned ID, is not provably redundant.
    keep = {key: value for key, value in seen.items()
            if key not in ids or value is not True}
    snapshot = dict(state)
    snapshot["seen"] = keep
    # Marker for external readers; loaders rebuild the same membership.
    snapshot["seen_storage"] = "derived_from_signals_plus_exceptions_v1"
    return snapshot, len(seen) - len(keep)


def save_state(state):
    state["updated_utc"] = now_utc()
    snapshot, removed = storage_snapshot(state)
    state["diagnostics"]["storage_hygiene"] = {
        "policy": "lossless_derived_index_v1",
        "redundant_index_entries_omitted": removed,
        "retained_index_exceptions": len(snapshot["seen"]),
        "signal_records_preserved": len(state["signals"]),
        "candle_board_records_preserved": len(state["candle_board"]),
    }
    return write_research(STATE_PATH, snapshot)


FEATURE_BARS = 220
RECOVERY_BARS = 719  # Kraken returns at most 720, including the forming candle.

def hourly_bars(pair, count=RECOVERY_BARS):
    return bot.closed_ohlc(pair, 60, count)


def calc_features(bars):
    if len(bars) < 55:
        return None
    closes = [b["close"] for b in bars]
    e20, e50 = bot.ema(closes, 20), bot.ema(closes, 50)
    rsi = bot.rsi(closes)
    atr = bot.atr(bars)
    prior = bars[-21:-1]
    avg_volume = sum(b["volume"] for b in bars[-21:-1]) / 20
    if not e20 or not e50 or rsi is None or not atr:
        return None
    return {"close": closes[-1], "ema20": e20[-1], "ema50": e50[-1],
            "ema20_3bars_ago": e20[-4], "rsi14": rsi, "atr14": atr,
            "atr_pct": atr / closes[-1] * 100 if closes[-1] else None,
            "relative_volume": bars[-1]["volume"] / avg_volume if avg_volume else None,
            "prior20_high": max(x["high"] for x in prior),
            "prior20_low": min(x["low"] for x in prior),
            "return_4h_pct": (closes[-1] / closes[-5] - 1) * 100,
            "return_24h_pct": (closes[-1] / closes[-25] - 1) * 100}


def discover(bars, f):
    """Deliberately broad hypotheses: no BTC gate, RSI confirmation, volume gate or scoring."""
    b = bars[-1]
    hits = []
    if f["close"] > f["ema20"] and f["ema20"] > f["ema20_3bars_ago"]:
        hits.append(("trend_continuation", "LONG", "close above rising EMA20"))
    if f["close"] < f["ema20"] and f["ema20"] < f["ema20_3bars_ago"]:
        hits.append(("trend_continuation", "SHORT", "close below falling EMA20"))
    if f["close"] > f["prior20_high"]:
        hits.append(("donchian20_breakout", "LONG", "close above prior 20-bar high"))
    if f["close"] < f["prior20_low"]:
        hits.append(("donchian20_breakout", "SHORT", "close below prior 20-bar low"))
    if f["rsi14"] <= 30:
        hits.append(("rsi_mean_reversion", "LONG", "RSI14 <= 30"))
    if f["rsi14"] >= 70:
        hits.append(("rsi_mean_reversion", "SHORT", "RSI14 >= 70"))
    if b["close"] > b["open"] and b["close"] > bars[-2]["close"]:
        hits.append(("hourly_impulse", "LONG", "positive candle and higher close"))
    if b["close"] < b["open"] and b["close"] < bars[-2]["close"]:
        hits.append(("hourly_impulse", "SHORT", "negative candle and lower close"))
    return hits


def signed_return(entry, price, direction):
    r = price / entry - 1.0
    return r if direction == "LONG" else -r


def fill_price(price, direction, side):
    adverse = (direction == "LONG" and side == "entry") or (direction == "SHORT" and side == "exit")
    return price * (1 + SLIPPAGE_PER_SIDE if adverse else 1 - SLIPPAGE_PER_SIDE)


def ticker_quote(pair):
    """Return Kraken's executable top-of-book bid/ask; never substitute an old candle open."""
    result = bot.kraken("Ticker", {"pair": pair})
    key = next((name for name in result if name != "last"), None)
    if not key:
        raise ValueError(f"No Kraken ticker result for {pair}")
    row = result[key]
    bid, ask = float(row["b"][0]), float(row["a"][0])
    if bid <= 0 or ask <= 0 or ask < bid:
        raise ValueError(f"Invalid Kraken bid/ask for {pair}: {bid}/{ask}")
    return {"bid": bid, "ask": ask, "last": float(row["c"][0])}


def enter_at_quote(signal, quote, observed_epoch=None):
    """Paper-enter at the first observed executable quote after the signal was detected."""
    if signal.get("entry_price") is not None:
        return False
    if not quote:
        return False
    observed_epoch = float(observed_epoch if observed_epoch is not None else time.time())
    direction = signal["direction"]
    reference = quote["ask"] if direction == "LONG" else quote["bid"]
    signal["entry_reference"] = reference
    signal["entry_mid_price"] = (quote["bid"] + quote["ask"]) / 2.0
    signal["entry_price"] = fill_price(reference, direction, "entry")
    signal["entry_time"] = observed_epoch
    signal["entry_status"] = "ENTERED"
    signal["entry_reference_source"] = "kraken_ticker_ask" if direction == "LONG" else "kraken_ticker_bid"
    signal["entry_spread_pct"] = round((quote["ask"] / quote["bid"] - 1) * 100, 6)
    signal["execution_model_version"] = EXECUTION_MODEL_VERSION
    return True


def update_outcome(signal, bars, *, as_of=None):
    # Exclude the candle already in progress at entry: its high/low may predate
    # the simulated fill. Measure markouts against completed candles after entry.
    if signal.get("entry_price") is None or signal.get("entry_time") is None:
        return
    entry = float(signal["entry_price"])
    entry_time = float(signal["entry_time"])
    first_full_hour = math.ceil(entry_time / 3600.0) * 3600
    future = [b for b in bars if b["time"] >= first_full_hour
              and (as_of is None or b["time"] + 3600 <= as_of)]
    future.sort(key=lambda b: b["time"])
    if not future:
        return
    horizon_bars = {}
    # Precompute path extrema once; a gap means no defensible full-path MFE/MAE.
    running_mfe, running_mae = 0.0, 0.0
    expected = first_full_hour
    contiguous = True
    path_extrema = {}
    for b in future:
        contiguous = contiguous and b["time"] == expected
        expected = b["time"] + 3600
        high, low = (b["high"], b["low"]) if signal["direction"] == "LONG" else (b["low"], b["high"])
        running_mfe = max(running_mfe, signed_return(entry, high, signal["direction"]) * 100)
        running_mae = min(running_mae, signed_return(entry, low, signal["direction"]) * 100)
        if contiguous:
            path_extrema[b["time"]] = (round(running_mfe, 6), round(running_mae, 6))
    for h in HORIZONS:
        target_close = entry_time + h * 3600
        bar = next((b for b in future if b["time"] + 3600 >= target_close), None)
        if bar is not None:
            horizon_bars[h] = bar
            if str(h) not in signal.setdefault("markouts", {}):
                if bar["time"] + 3600 > target_close + MAX_MARKOUT_DELAY_HOURS * 3600:
                    signal.setdefault("markout_gaps", {}).setdefault(str(h), {
                        "reason": "first_available_close_too_late",
                        "observed_close_time": bar["time"] + 3600})
                    continue
                spread_fraction = max(0.0, float(signal.get("entry_spread_pct", 0.0))) / 100.0
                half_spread = spread_fraction / 2.0
                # OHLC close is not a historical bid/ask quote. Apply the observed
                # entry half-spread adversely as an explicit conservative exit proxy.
                exit_reference = bar["close"] * (
                    1.0 - half_spread if signal["direction"] == "LONG" else 1.0 + half_spread
                )
                exit_fill = fill_price(exit_reference, signal["direction"], "exit")
                gross_reference = float(signal.get("entry_mid_price", signal.get("entry_reference", entry)))
                gross = signed_return(gross_reference, bar["close"], signal["direction"])
                net = signed_return(entry, exit_fill, signal["direction"]) - 2 * FEE_PER_SIDE
                signal["markouts"][str(h)] = {
                    "exit_time": bar["time"] + 3600,
                    "target_horizon_hours": h,
                    "actual_elapsed_hours": round((bar["time"] + 3600 - entry_time) / 3600, 4),
                    "gross_return_pct": round(gross * 100, 6),
                    "net_return_pct": round(net * 100, 6),
                    "path_coverage": "CONTIGUOUS_FULL_CANDLES" if bar["time"] in path_extrema else "INCOMPLETE",
                    "mfe_pct": path_extrema[bar["time"]][0] if bar["time"] in path_extrema else None,
                    "mae_pct": path_extrema[bar["time"]][1] if bar["time"] in path_extrema else None,
                }
    longest_bar = horizon_bars.get(max(HORIZONS))
    measured = [b for b in future if b["time"] <= longest_bar["time"]] if longest_bar else future
    fav, adv = [], []
    for b in measured:
        if signal["direction"] == "LONG":
            fav.append(signed_return(entry, b["high"], "LONG") * 100)
            adv.append(signed_return(entry, b["low"], "LONG") * 100)
        else:
            fav.append(signed_return(entry, b["low"], "SHORT") * 100)
            adv.append(signed_return(entry, b["high"], "SHORT") * 100)
    signal["mfe_pct"] = round(max([0.0] + fav), 6)
    signal["mae_pct"] = round(min([0.0] + adv), 6)
    signal["bars_observed"] = len(measured)
    signal["status"] = "COMPLETE" if max(HORIZONS) in horizon_bars else "TRACKING"


def extend_universe_with_active_pairs(universe, signals):
    """Keep unfinished research observations alive even after a pair leaves the top-volume universe."""
    candidates = list(universe)
    included = {str(item.get("pair")) for item in candidates if isinstance(item, dict) and item.get("pair")}
    extras = {}
    for signal in signals:
        if not isinstance(signal, dict) or signal.get("status") == "COMPLETE":
            continue
        pair = signal.get("pair")
        if not pair:
            continue
        pair = str(pair)
        if pair not in included:
            extras.setdefault(pair, {
                "pair": pair,
                "altname": signal.get("altname") or pair,
                "base": signal.get("base") or "",
                "pending_research_pair": True,
            })
            if signal.get("research_universe") == "isolated_discovery_expansion_v1":
                extras[pair]["shadow_discovery_pair"] = True
    candidates.extend(extras.values())
    return candidates, len(extras)


def extend_shadow_discovery(universe, discovery, now):
    """Research-only fresh closed 15m observations, no stale ticker-as-now."""
    from atlas.learning.adapters import epoch, number
    from atlas.intelligence.discovery import STABLECOIN_BASES
    candidates = list(universe)
    included = {x.get("pair") for x in candidates if isinstance(x,dict)}
    if not isinstance(discovery,dict):
        return candidates, 0
    scan_at = epoch(discovery.get("last_scan_utc"))
    markets = discovery.get("markets")
    if scan_at is None or not 0 <= now-scan_at <= 3600 or not isinstance(markets,dict):
        return candidates, 0
    extras = []
    for pair, history in markets.items():
        if not isinstance(pair,str) or not pair or pair in included or not isinstance(history,list):
            continue
        valid = []
        for row in history:
            if not isinstance(row,dict) or row.get("pair") != pair or row.get("is_trade_signal") is not False:
                continue
            at,candle=epoch(row.get("observed_at_epoch")),epoch(row.get("candle_time"))
            volume=number(row.get("quote_volume_24h_usd"))
            base=row.get("base")
            if (at is None or candle is None or not candle+900<=at<=scan_at<=now
                    or now-at>3600 or at-candle>3600 or volume is None or volume<=0
                    or row.get("liquidity_tier") not in ("HIGH","MEDIUM","LOW","VERY_LOW")
                    or not isinstance(base,str) or not base or base.upper() in STABLECOIN_BASES):
                continue
            valid.append((at,row))
        if valid:
            at,row=max(valid,key=lambda x:x[0])
            extras.append({"pair":pair,"altname":row.get("altname") or pair,"base":row["base"],
                           "shadow_discovery_pair":True,"discovery_observed_epoch":at})
    # Deterministic order, keep base and pending pairs unchanged. No new
    # liquidity minimum, and no alert/challenge eligibility change.
    candidates.extend(sorted(extras,key=lambda r:r["pair"]))
    return candidates,len(extras)


MAX_ALERTS_PER_RUN = 5
MIN_OPPORTUNITY_ALERT_SCORE = 2.0
MAX_ALERT_AGE_SECONDS = 2 * 3600


def opportunity_alert_score(signal):
    """Rank actionable research discoveries without filtering the research ledger."""
    features = signal.get("features") or {}
    direction_sign = 1.0 if signal.get("direction") == "LONG" else -1.0
    score = 0.0
    strategy = signal.get("strategy")
    if strategy == "donchian20_breakout":
        score += 1.5
    elif strategy == "trend_continuation":
        score += 1.0
    elif strategy == "hourly_impulse":
        score += 0.5
    directional_4h = direction_sign * float(features.get("return_4h_pct") or 0.0)
    directional_24h = direction_sign * float(features.get("return_24h_pct") or 0.0)
    relative_volume = float(features.get("relative_volume") or 0.0)
    if directional_4h >= 1.0:
        score += 1.0
    if directional_24h >= 3.0:
        score += 1.0
    if relative_volume >= 1.25:
        score += 1.0
    return round(score, 2)


def research_alert_message(signal):
    features = signal.get("features") or {}
    entry = float(signal["entry_price"])
    spread = float(signal.get("entry_spread_pct") or 0.0)
    return (
        "A.T.L.A.S. RESEARCH OPPORTUNITY — PAPER ONLY, NOT A LIVE ORDER\n"
        f"Market: {signal.get('altname', signal.get('pair'))}\n"
        f"Direction: {signal.get('direction')}\n"
        f"Strategy: {signal.get('strategy')}\n"
        f"Observed executable entry incl. model slippage: {entry:.8g}\n"
        f"Observed spread: {spread:.3f}%\n"
        f"4h move: {float(features.get('return_4h_pct') or 0.0):+.2f}%; "
        f"24h move: {float(features.get('return_24h_pct') or 0.0):+.2f}%\n"
        f"Relative volume: {float(features.get('relative_volume') or 0.0):.2f}x\n"
        f"Reason: {signal.get('reason', 'strategy condition met')}\n"
        "Research markouts are tracked after costs. No challenge position or live order was opened."
    )


def prepare_research_alerts(state, now_epoch=None):
    """Queue only fresh, directionally supported discoveries; retain all raw research."""
    now_epoch = float(time.time() if now_epoch is None else now_epoch)
    queued = 0
    for signal in state.get("signals", []):
        if not isinstance(signal, dict) or signal.get("alert_status") is not None:
            continue
        if signal.get("status") == "COMPLETE" or signal.get("entry_price") is None:
            continue
        detected = signal.get("detected_utc")
        try:
            from datetime import datetime
            detected_epoch = datetime.fromisoformat(
                str(detected).replace("Z", "+00:00")
            ).timestamp()
        except (TypeError, ValueError, OverflowError):
            continue
        age = now_epoch - detected_epoch
        if age < -300 or age > MAX_ALERT_AGE_SECONDS:
            signal["alert_status"] = "STALE_NOT_ALERTED"
            continue
        score = opportunity_alert_score(signal)
        signal["alert_score"] = score
        if score >= MIN_OPPORTUNITY_ALERT_SCORE:
            signal["alert_status"] = "PENDING"
            queued += 1
        else:
            signal["alert_status"] = "OBSERVATION_ONLY"
    return queued


def dispatch_research_alerts(state, now_epoch=None):
    """Send fresh alerts only; age out stale backlog without deleting research."""
    now_epoch = float(time.time() if now_epoch is None else now_epoch)
    pending = []
    stale = 0
    exhausted = 0
    from datetime import datetime
    for item in state.get("signals", []):
        if (not isinstance(item, dict) or item.get("alert_status") != "PENDING"
                or item.get("entry_price") is None):
            continue
        detected = item.get("detected_utc")
        try:
            detected_epoch = datetime.fromisoformat(
                str(detected).replace("Z", "+00:00")
            ).timestamp()
        except (TypeError, ValueError, OverflowError):
            detected_epoch = None
        if detected_epoch is not None and now_epoch - detected_epoch > MAX_ALERT_AGE_SECONDS:
            item["alert_status"] = "STALE_PENDING"
            stale += 1
            continue
        if int(item.get("alert_attempts", 0)) >= 5:
            item["alert_status"] = "DELIVERY_FAILED"
            exhausted += 1
            continue
        pending.append(item)
    pending.sort(
        key=lambda item: (
            float(item.get("alert_score") or 0.0),
            str(item.get("detected_utc") or ""),
        ),
        reverse=True,
    )
    sent = 0
    attempted = 0
    for signal in pending[:MAX_ALERTS_PER_RUN]:
        signal["alert_attempts"] = int(signal.get("alert_attempts", 0)) + 1
        attempted += 1
        try:
            delivered = bot.send_telegram(research_alert_message(signal))
            if delivered:
                signal["alert_status"] = "SENT"
                signal["alert_sent_utc"] = now_utc()
                signal.pop("alert_last_error", None)
                sent += 1
            else:
                signal["alert_last_error"] = "Telegram not configured; retained for retry."
        except Exception as exc:
            signal["alert_last_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    return {
        "queued": len(pending) + stale + exhausted,
        "attempted": attempted,
        "sent": sent,
        "stale": stale,
        "exhausted": exhausted,
        "still_pending": sum(
            item.get("alert_status") == "PENDING"
            for item in state.get("signals", []) if isinstance(item, dict)
        ),
    }


def hourly_lookahead(universe, workers=1):
    """Bounded OHLC lookahead in original market order; never fetch quotes."""
    if workers == 1:
        for candidate in universe:
            yield candidate, None
        return
    if not 2 <= workers <= 3:
        raise ValueError("Only two or three isolated OHLC workers supported")
    remaining=iter(universe)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending=deque()
        def add_next():
            candidate=next(remaining,None)
            if candidate is not None:
                pending.append((candidate,pool.submit(hourly_bars,candidate["pair"])))
        for _ in range(workers):
            add_next()
        while pending:
            candidate,future=pending.popleft()
            add_next()
            yield candidate,future


def current_hourly_bars(pair,future):
    if future is None:
        return hourly_bars(pair)
    bars=future.result()
    # A result prefetched just before a boundary must not be used after it.
    if bars and bars[-1]["time"]!=int(time.time()//3600)*3600-3600:
        return hourly_bars(pair)
    return bars


def run(*,prefetch_workers=1, include_discovery_candidates=False):
    state = load_state()
    news_snapshot = read_context("market_context.json")
    discovery_snapshot = read_context("market_discovery_state.json")
    policy_error = None
    try:
        prior_policy = learned_policy.current(read_context("learning_feedback_state.json"))
    except (ValueError, KeyError, TypeError) as exc:
        prior_policy = None
        policy_error = f"{type(exc).__name__}: {str(exc)[:160]}"
    ticker_as_of = time.time()
    base_universe = bot.get_universe(max_candidates=MAX_MARKETS, min_quote_volume=MIN_QUOTE_VOLUME)
    universe, pending_pairs_added = extend_universe_with_active_pairs(base_universe, state["signals"])
    discovery_pairs_added = 0
    if include_discovery_candidates:
        universe, discovery_pairs_added = extend_shadow_discovery(universe, discovery_snapshot, time.time())
    # Index active observations once rather than searching the entire, growing
    # historical ledger twice for every market.
    active_by_pair = defaultdict(list)
    for signal in state["signals"]:
        if signal.get("status") != "COMPLETE":
            active_by_pair[signal.get("pair")].append(signal)

    observed, added, errors = 0, 0, []
    confluence_coverage = {"evaluated": 0, "unavailable": 0, "new_candidates": 0}
    news_capture_counts = Counter()
    for candidate,prefetched in hourly_lookahead(universe,prefetch_workers):
        pair = candidate["pair"]
        try:
            bars = current_hourly_bars(pair,prefetched)
            # Outcome recovery must not depend on indicator availability.
            # Use the long history only for already-entered observations; keep
            # the feature/strategy lookback identical to the existing scanner.
            active = active_by_pair.get(pair, [])
            as_of = time.time()
            for old in active:
                if old.get("entry_price") is not None:
                    update_outcome(old, bars, as_of=as_of)
            bars = [b for b in bars if b["time"] + 3600 <= as_of][-FEATURE_BARS:]
            if len(bars) < 55:
                continue
            observed += 1
            f = calc_features(bars)
            if not f:
                continue
            # Independent established-strategy readings on the same closed candle.
            board = candle_board(bars, shared_features=f)
            if board:
                state["candle_board"][f"{pair}:{bars[-1]['time']}"] = {
                    "pair": pair, "altname": candidate.get("altname", pair),
                    **board
                }
            # New candidate remains isolated; failure must not affect old strategies.
            extra = None
            try:
                extra = confluence.evaluate(bars, time.time())
            except Exception as exc:
                errors.append(f"{pair} confluence: {type(exc).__name__}")
            confluence_coverage["evaluated" if extra else "unavailable"] += 1
            discoveries = discover(bars, f)
            if extra and extra["decision"] in ("LONG", "SHORT"):
                side = extra["decision"]
                discoveries.append((confluence.STRATEGY, side,
                                    "closed-candle five-factor threshold crossing"))
            hits = [(strategy, direction, reason, f"{strategy}:{pair}:{bars[-1]['time']}:{direction}")
                    for strategy, direction, reason in discoveries]
            hits = [hit for hit in hits if hit[3] not in state["seen"]]
            active = active_by_pair.get(pair, [])
            pending = [old for old in active if old.get("entry_price") is None]
            # Freeze every new candidate BEFORE fetching the executable quote.
            # The unchanged discovery baseline still receives all candidates.
            new_signals = []
            for strategy, direction, reason, sid in hits:
                if sid in state["seen"]:
                    continue
                detected_epoch = time.time()
                signal = {"id": sid, "strategy": strategy, "pair": pair,
                    "altname": candidate.get("altname", pair), "base": candidate.get("base", ""),
                    "direction": direction, "signal_time": bars[-1]["time"],
                    "detected_utc": datetime.fromtimestamp(detected_epoch, timezone.utc).isoformat(),
                    "signal_close": bars[-1]["close"], "reason": reason,
                    "features": f, "entry_reference": None, "entry_mid_price": None, "entry_price": None,
                    "entry_time": None, "entry_status": "AWAITING_EXECUTABLE_QUOTE",
                    "entry_error": None, "entry_reference_source": None,
                    "execution_model_version": EXECUTION_MODEL_VERSION,
                    "markouts": {}, "mfe_pct": 0.0, "mae_pct": 0.0,
                    "bars_observed": 0, "status": "TRACKING"}
                if candidate.get("shadow_discovery_pair"):
                    signal["research_universe"] = "isolated_discovery_expansion_v1"
                    signal["alert_status"] = "OBSERVATION_ONLY"
                if strategy == confluence.STRATEGY:
                    signal["features"] = {**f, "confluence_v1": extra}
                    signal["alert_status"] = "OBSERVATION_ONLY"
                    confluence_coverage["new_candidates"] += 1
                elif extra:
                    signal["features"] = {**f, "confluence_context_v1": extra}
                try:
                    signal["learning_context"] = capture_context(
                        pair, signal["base"], detected_epoch, news_snapshot, discovery_snapshot,
                        ticker=None if candidate.get("shadow_discovery_pair") else candidate,
                        ticker_as_of=None if candidate.get("shadow_discovery_pair") else ticker_as_of)
                except Exception as exc:
                    signal["learning_context"] = {"capture_error": type(exc).__name__}
                news_capture_counts[signal["learning_context"].get("news_capture_status", "CAPTURE_ERROR")] += 1
                try:
                    signal["shadow_decision"] = learned_policy.decide(
                        signal, board or {}, prior_policy, time.time())
                except Exception as exc:
                    # Model errors cannot suppress baseline observations.
                    policy_error = f"{type(exc).__name__}: {str(exc)[:160]}"
                    signal["shadow_decision"] = learned_policy.decide(signal, {}, None, time.time())
                new_signals.append(signal)
            quote, quote_error = None, None
            if pending or new_signals:
                try:
                    quote = ticker_quote(pair)
                except Exception as exc:
                    quote_error = f"{candidate.get('altname', pair)} ticker: {type(exc).__name__}: {str(exc)[:120]}"
                    errors.append(quote_error)
            observed_epoch = time.time()
            for old in active:
                if old.get("entry_price") is None and quote:
                    enter_at_quote(old, quote, observed_epoch)
                    try:
                        learned_policy.record_fill(old)
                    except Exception as exc:
                        policy_error = f"{type(exc).__name__}: {str(exc)[:160]}"
            for signal in new_signals:
                sid = signal["id"]
                if sid in state["seen"]:
                    continue
                signal["entry_error"] = quote_error
                if quote:
                    enter_at_quote(signal, quote, observed_epoch)
                    try:
                        learned_policy.record_fill(signal)
                    except Exception as exc:
                        policy_error = f"{type(exc).__name__}: {str(exc)[:160]}"
                    update_outcome(signal, bars, as_of=observed_epoch)
                state["signals"].append(signal)
                state["seen"][sid] = True
                added += 1
        except Exception as exc:
            errors.append(f"{candidate.get('altname', pair)}: {type(exc).__name__}: {str(exc)[:120]}")
        time.sleep(0.20)

    # Preserve the full research record; no silent truncation of completed
    # observations or matching candle-board snapshots. A separate verified
    # archive migration is needed before the repository file size ceiling.
    counts = {}
    for x in state["signals"]:
        key = f'{x["strategy"]}_{x["direction"]}'
        counts[key] = counts.get(key, 0) + 1
    queued_alerts = prepare_research_alerts(state)
    state["diagnostics"] = {"last_run_utc": now_utc(), "markets_available": len(base_universe), "markets_included": len(universe),
        "pending_pairs_added": pending_pairs_added,
        **({"shadow_discovery_pairs_added":discovery_pairs_added} if include_discovery_candidates else {}),
        "markets_observed": observed, "new_signals": added, "candle_board_snapshots": len(state["candle_board"]), "signal_counts": counts,
        "research_alerts_queued": queued_alerts, "confluence_research": confluence_coverage,
        "specialist_policy_error": policy_error,
        "new_signal_news_capture": dict(sorted(news_capture_counts.items())),
        "errors": errors[:20], "error_count": len(errors),
        "execution_model_version": EXECUTION_MODEL_VERSION,
        "awaiting_entry_count": sum(x.get("entry_price") is None for x in state["signals"] if x.get("status") != "COMPLETE"),
        "quote_entry_count": sum((x.get("entry_reference_source") or "").startswith("kraken_ticker_") for x in state["signals"]),
        "legacy_completed_count": sum(x.get("execution_model_version") == 1 for x in state["signals"])}
    # Persist observations and queued alerts before contacting Telegram.
    state_bytes = save_state(state)
    alert_summary = dispatch_research_alerts(state)
    state["diagnostics"]["telegram_alerts"] = alert_summary
    state["diagnostics"]["history_retention"] = "append_preserving"
    print(f"A.T.L.A.S. research snapshot: {state_bytes:,} logical bytes; bounded lossless storage.")
    save_state(state)
    print("LIVE RESEARCH:", json.dumps(state["diagnostics"], sort_keys=True))
    return state["diagnostics"]


if __name__ == "__main__":
    run()
