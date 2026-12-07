#!/usr/bin/env python3
"""
Kraken Dynamic Paper Signal Bot V2
Public Kraken market data only. Never places orders and never needs Kraken API keys.

Scans liquid USD spot markets every run and paper-tests LONG and SHORT signals.
SHORT signals are research-only: Kraken spot markets do not automatically provide
a way to execute a short. Use an eligible margin/derivatives product for live trading.
"""

import json
import math
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path

from signal_quality import score_signal

API = "https://api.kraken.com/0/public/"
STATE_PATH = Path("paper_state.json")

# Research settings. These are starting parameters, not proven profitable.
MAX_CANDIDATES = 50
MAX_NEW_SIGNALS_PER_SCAN = 5
MIN_24H_QUOTE_VOLUME_USD = 750_000
RISK_USD = 25.0
MAX_POSITION_NOTIONAL_USD = 1_000.0
STOP_ATR_MULTIPLIER = 1.4
REWARD_RISK = 2.0
MAX_OPEN_AND_PENDING = 5
PAIR_COOLDOWN_HOURS = 3
PENDING_EXPIRY_HOURS = 1
FEE_PER_SIDE = 0.0026       # illustrative; replace with your actual fee tier
SLIPPAGE_PER_SIDE = 0.0005  # illustrative paper assumption
REQUEST_PAUSE_SECONDS = 0.25

STABLECOIN_BASES = {
    # Kraken-supported stablecoins; these are not directional momentum markets.
    "DAI", "EURC", "EURQ", "USDE", "USDG", "PYUSD", "QCAD",
    "BRL1", "RLUSD", "EUROP", "EURR", "USDR", "USDT", "EURT",
    "TGBP", "TUSD", "USDC", "USDD", "USDQ", "USDS", "UST", "USDP"
}

EXCLUDED_BASES = STABLECOIN_BASES | {
    "EUR", "GBP", "CAD", "AUD", "CHF", "JPY", "XBT", "BTC"
}


def kraken(endpoint, params=None):
    url = API + endpoint
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url, headers={"User-Agent": "KrakenDynamicPaperBot/2.0"}
    )
    with urllib.request.urlopen(req, timeout=25) as response:
        payload = json.loads(response.read().decode("utf-8"))
    errors = payload.get("error") or []
    if errors:
        raise RuntimeError("; ".join(errors))
    return payload["result"]


def clean_asset_code(code):
    if len(code) > 3 and code[0] in ("X", "Z"):
        return code[1:]
    return code


def ema(values, period):
    if len(values) < period:
        return []
    alpha = 2.0 / (period + 1.0)
    result = [None] * (period - 1)
    current = sum(values[:period]) / period
    result.append(current)
    for value in values[period:]:
        current = alpha * value + (1.0 - alpha) * current
        result.append(current)
    return result


def rsi(values, period=14):
    if len(values) <= period:
        return None
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(x, 0.0) for x in changes]
    losses = [max(-x, 0.0) for x in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(changes)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0 and avg_gain == 0:
        return 50.0
    if avg_loss == 0:
        return 100.0
    if avg_gain == 0:
        return 0.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def atr(candles, period=14):
    if len(candles) <= period:
        return None
    ranges = []
    for i in range(1, len(candles)):
        cur, prev = candles[i], candles[i - 1]
        ranges.append(max(
            cur["high"] - cur["low"],
            abs(cur["high"] - prev["close"]),
            abs(cur["low"] - prev["close"])
        ))
    value = sum(ranges[:period]) / period
    for item in ranges[period:]:
        value = (value * (period - 1) + item) / period
    return value


def load_state():
    if not STATE_PATH.exists():
        return {
            "pending": [], "open": [], "closed": [],
            "last_signal": {}, "last_scan_utc": None, "recent_signals": [],
            "alert_outbox": []
        }
    state = json.loads(STATE_PATH.read_text())
    for key, default in (
        ("pending", []), ("open", []), ("closed", []),
        ("last_signal", {}), ("last_scan_utc", None), ("recent_signals", []),
        ("alert_outbox", [])
    ):
        state.setdefault(key, default)
    # Keep older paper_state.json files compatible.
    for trade in state["open"]:
        trade.setdefault("direction", "LONG")
    for signal in state["pending"]:
        signal.setdefault("direction", "LONG")
    return state


def save_state(state):
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
    tmp.replace(STATE_PATH)


def get_universe():
    """Rebuild a rotating list of liquid USD markets on every scan."""
    pairs = kraken("AssetPairs")
    tickers = kraken("Ticker")
    ranked = []

    for pair_key, info in pairs.items():
        if info.get("status") != "online":
            continue
        wsname = info.get("wsname", "")
        altname = info.get("altname", pair_key)
        if "/" in wsname:
            base_name, quote_name = wsname.split("/", 1)
        else:
            base_name = clean_asset_code(info.get("base", ""))
            quote_name = clean_asset_code(info.get("quote", ""))

        if quote_name not in ("USD", "ZUSD"):
            continue
        if base_name.upper() in EXCLUDED_BASES:
            continue

        ticker = tickers.get(pair_key) or tickers.get(altname)
        if not ticker:
            continue
        try:
            last = float(ticker["c"][0])
            volume_24h = float(ticker["v"][1])
            open_24h = float(ticker["o"])
            quote_volume = last * volume_24h
            change_pct = (
                (last / open_24h - 1.0) * 100.0 if open_24h else 0.0
            )
            high_24h = float(ticker["h"][1])
            low_24h = float(ticker["l"][1])
            range_pct = (
                (high_24h / low_24h - 1.0) * 100.0 if low_24h > 0 else 0.0
            )
        except (KeyError, TypeError, ValueError, IndexError, ZeroDivisionError):
            continue

        if last <= 0 or quote_volume < MIN_24H_QUOTE_VOLUME_USD:
            continue

        # Liquidity first; both positive and negative movers can rank highly.
        score = (
            math.log10(max(quote_volume, 1.0))
            + min(20.0, abs(change_pct)) * 0.18
            + min(15.0, range_pct) * 0.10
        )
        ranked.append({
            "pair": pair_key, "altname": altname, "base": base_name,
            "last": last, "quote_volume": quote_volume,
            "change_pct": change_pct, "score": score
        })

    ranked.sort(key=lambda x: (x["score"], x["quote_volume"]), reverse=True)
    return ranked[:MAX_CANDIDATES]


def closed_ohlc(pair, interval, count=120):
    result = kraken("OHLC", {"pair": pair, "interval": interval})
    key = next((k for k in result if k != "last"), None)
    if not key:
        return []
    rows = result[key][:-1]  # ignore the still-forming candle
    candles = []
    for row in rows[-count:]:
        candles.append({
            "time": int(row[0]), "open": float(row[1]),
            "high": float(row[2]), "low": float(row[3]),
            "close": float(row[4]), "volume": float(row[6])
        })
    return candles


def find_setup(candidate, h1, h4):
    """15m entry setup aligned with the 4h trend, either direction."""
    if len(h1) < 60 or len(h4) < 50:
        return None

    close1 = [c["close"] for c in h1]
    close4 = [c["close"] for c in h4]
    e20_1, e50_1 = ema(close1, 20), ema(close1, 50)
    e20_4, e50_4 = ema(close4, 20), ema(close4, 50)
    current_rsi = rsi(close1)
    current_atr = atr(h1)
    if not all((e20_1, e50_1, e20_4, e50_4)):
        return None
    if current_rsi is None or not current_atr:
        return None

    previous, latest = h1[-2], h1[-1]
    uptrend = e20_4[-1] > e50_4[-1] and close4[-1] > e50_4[-1]
    downtrend = e20_4[-1] < e50_4[-1] and close4[-1] < e50_4[-1]

    # Avoid chasing a move that is already far from its 15m average.
    distance_pct = (latest["close"] - e20_1[-1]) / e20_1[-1] * 100.0
    rising_hour = latest["close"] > previous["close"]
    falling_hour = latest["close"] < previous["close"]

    direction = None
    reason = ""
    if (
        uptrend
        and latest["close"] > e20_1[-1]
        and e20_1[-1] >= e20_1[-3]
        and 36 <= current_rsi <= 78
        and rising_hour
        and distance_pct <= 4.5
    ):
        direction = "LONG"
        reason = "4h uptrend + 15m price above rising EMA20 + positive 15m candle"
    elif (
        downtrend
        and latest["close"] < e20_1[-1]
        and e20_1[-1] <= e20_1[-3]
        and 22 <= current_rsi <= 64
        and falling_hour
        and distance_pct >= -4.5
    ):
        direction = "SHORT"
        reason = "4h downtrend + 15m price below falling EMA20 + negative 15m candle"

    if direction is None:
        return None

    reference = latest["close"]
    stop_distance = STOP_ATR_MULTIPLIER * current_atr
    if stop_distance <= 0 or stop_distance >= reference * 0.10:
        return None

    if direction == "LONG":
        stop = reference - stop_distance
        target = reference + REWARD_RISK * stop_distance
    else:
        stop = reference + stop_distance
        target = reference - REWARD_RISK * stop_distance
        if target <= 0:
            return None

    prior_volumes = [c["volume"] for c in h1[-21:-1]]
    average_volume = sum(prior_volumes) / len(prior_volumes) if prior_volumes else 0.0
    volume_ratio = latest["volume"] / average_volume if average_volume > 0 else 0.0
    quality = score_signal(
        direction=direction, rsi_value=current_rsi, distance_pct=distance_pct,
        volume_ratio=volume_ratio, quote_volume=candidate["quote_volume"],
        trend_aligned=(uptrend if direction == "LONG" else downtrend),
        price_aligned=(latest["close"] > e20_1[-1] if direction == "LONG"
                       else latest["close"] < e20_1[-1]),
        ema_slope_aligned=(e20_1[-1] > e20_1[-3] if direction == "LONG"
                           else e20_1[-1] < e20_1[-3]),
        candle_confirmed=(latest["close"] > latest["open"] if direction == "LONG"
                          else latest["close"] < latest["open"]),
    )
    return {
        "pair": candidate["pair"], "altname": candidate["altname"],
        "base": candidate.get("base", ""),
        "direction": direction, "signal_time": latest["time"],
        "signal_close": reference, "stop": stop, "target_reference": target,
        "rsi": current_rsi, "change_pct": candidate["change_pct"],
        "quote_volume": candidate["quote_volume"], "reason": reason,
        "strength": quality["strength"], "quality_score": quality["score"],
        "quality_reasons": quality["reasons"], "volume_ratio": volume_ratio,
        "distance_pct": distance_pct
    }


def send_telegram(message):
    token = os.getenv("TG_TOKEN", "").strip()
    chat_id = os.getenv("TG_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("Telegram not configured; message follows:\n" + message)
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = urllib.parse.urlencode({"chat_id": chat_id, "text": message}).encode()
    request = urllib.request.Request(url, data=body)
    with urllib.request.urlopen(request, timeout=20) as response:
        result = json.loads(response.read().decode())
    if not result.get("ok"):
        raise RuntimeError("Telegram did not confirm message delivery.")
    return True


ALERT_OUTBOX_MAX_PER_RUN = 5
ALERT_RETRY_BASE_SECONDS = 15 * 60
ALERT_RETRY_MAX_SECONDS = 6 * 60 * 60


def dispatch_alert_outbox(state):
    """Retry a bounded number of due alerts with exponential backoff.

    A Telegram outage must not cause every queued alert to be retried on every
    scanner run. Unsent alerts remain persisted and are retried oldest-first.
    """
    delivered = 0
    attempted = 0
    now = int(time.time())
    outbox = state.setdefault("alert_outbox", [])
    for item in outbox:
        if item.get("status") == "DELIVERED":
            continue
        if attempted >= ALERT_OUTBOX_MAX_PER_RUN:
            break
        if int(item.get("next_attempt_epoch", 0) or 0) > now:
            continue
        attempted += 1
        item["attempts"] = int(item.get("attempts", 0)) + 1
        try:
            confirmed = send_telegram(item["message"])
            if confirmed:
                item["status"] = "DELIVERED"
                item["delivered_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                item.pop("last_error", None)
                item.pop("next_attempt_epoch", None)
                delivered += 1
            else:
                item["last_error"] = "Telegram is not configured; alert remains queued."
        except Exception as exc:
            item["last_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
            print(f"WARNING: signal alert {item.get('alert_id')} remains queued: {item['last_error']}")
        if item.get("status") != "DELIVERED":
            exponent = max(0, item["attempts"] - 1)
            delay = min(ALERT_RETRY_BASE_SECONDS * (2 ** min(exponent, 10)),
                        ALERT_RETRY_MAX_SECONDS)
            item["next_attempt_epoch"] = now + delay
        save_state(state)
    delivered_items = [x for x in outbox if x.get("status") == "DELIVERED"]
    pending_items = [x for x in outbox if x.get("status") != "DELIVERED"]
    state["alert_outbox"] = pending_items + delivered_items[-200:]
    save_state(state)
    return delivered

def daily_context_note(base):
    """Attach fresh, source-linked news context without altering signal decisions."""
    path = Path("market_context.json")
    if not path.exists():
        return "Daily context: not yet available; news is not used to approve or reject this setup."
    try:
        context = json.loads(path.read_text())
        generated = context.get("generated_utc", "")
        from datetime import datetime, timezone
        stamp = datetime.fromisoformat(generated.replace("Z", "+00:00"))
        age_hours = (datetime.now(timezone.utc) - stamp).total_seconds() / 3600.0
        if age_hours > 36 or age_hours < -1:
            return f"Daily context: stale ({age_hours:.1f}h); no news adjustment applied."
        market = context.get("market", {})
        fear = context.get("fear_greed", {})
        btc = next((v for k, v in market.items() if "XBT" in k.upper() or "BTC" in k.upper()), None)
        parts = []
        if btc and btc.get("change_24h_pct") is not None:
            parts.append(f"BTC 24h {btc['change_24h_pct']:+.2f}%")
        if fear.get("value") is not None:
            parts.append(f"Fear & Greed {fear['value']}/100 ({fear.get('classification', 'unknown')})")
        normalized_base = "BTC" if base.upper() in ("XBT", "XXBT") else base.upper()
        now_epoch = datetime.now(timezone.utc).timestamp()
        matching = []
        for article in context.get("articles", []):
            assets = [x.upper() for x in article.get("assets", [])]
            if not normalized_base or normalized_base not in assets:
                continue
            published_epoch = article.get("published_epoch")
            if published_epoch is not None:
                article_age_hours = (now_epoch - float(published_epoch)) / 3600.0
            elif article.get("age_hours") is not None:
                # Older context files may not have publisher timestamps. Age their
                # cached article age by the time elapsed since the briefing.
                article_age_hours = float(article["age_hours"]) + age_hours
            else:
                continue
            if article_age_hours < -1 or article_age_hours > 36:
                continue
            matching.append((article_age_hours, article))
        matching.sort(key=lambda row: (
            not row[1].get("risk_flag", False), row[0]
        ))
        if matching:
            for article_age_hours, article in matching[:2]:
                risk = " [RISK REVIEW]" if article.get("risk_flag") else ""
                parts.append(
                    f"{article.get('source', 'News')}: {article.get('title', '')}"
                    f"{risk} ({article_age_hours:.0f}h old; {article.get('url', '')})"
                )
        else:
            parts.append("No fresh coin-specific headline matched in the news feeds")
        return "DAILY CONTEXT (not a trading signal): " + "; ".join(parts)
    except Exception as exc:
        return f"Daily context unavailable ({type(exc).__name__}); no news adjustment applied."


def update_signal_log(state, signal, updates):
    """Update the stored signal record matching its market and source candle."""
    for item in reversed(state.get("recent_signals", [])):
        if (
            item.get("pair") == signal.get("pair")
            and item.get("signal_time") == signal.get("signal_time")
        ):
            item.update(updates)
            break


def activate_pending(state, candles_by_pair):
    """Use the next closed 15m candle OPEN as the paper entry reference."""
    remaining = []
    now = int(time.time())
    for signal in state["pending"]:
        direction = signal.get("direction", "LONG")
        candles = candles_by_pair.get(signal["pair"], [])
        next_candle = next(
            (c for c in candles if c["time"] > signal["signal_time"]), None
        )
        if next_candle is None:
            if now - signal["created_at"] <= PENDING_EXPIRY_HOURS * 3600:
                remaining.append(signal)
            else:
                print("Pending setup expired:", signal["altname"])
                update_signal_log(state, signal, {"status": "EXPIRED"})
            continue

        raw_entry = next_candle["open"]
        entry = (
            raw_entry * (1.0 + SLIPPAGE_PER_SIDE)
            if direction == "LONG"
            else raw_entry * (1.0 - SLIPPAGE_PER_SIDE)
        )
        stop = signal["stop"]
        if (direction == "LONG" and entry <= stop) or (
            direction == "SHORT" and entry >= stop
        ):
            print("Skipped paper entry; gap crossed stop:", signal["altname"])
            update_signal_log(state, signal, {"status": "SKIPPED_GAP"})
            continue

        unit_risk = abs(entry - stop)
        quantity = min(
            RISK_USD / unit_risk,
            MAX_POSITION_NOTIONAL_USD / entry
        )
        if quantity <= 0:
            continue

        target = (
            entry + REWARD_RISK * unit_risk
            if direction == "LONG"
            else entry - REWARD_RISK * unit_risk
        )
        if target <= 0:
            continue
        state["open"].append({
            "pair": signal["pair"], "altname": signal["altname"],
            "signal_time": signal["signal_time"],
            "direction": direction, "entry_time": next_candle["time"],
            "entry": entry, "stop": stop, "target": target,
            "quantity": quantity,
            "entry_fee": entry * quantity * FEE_PER_SIDE,
            # Keep signal-quality metadata with the fill so closed-trade
            # analysis can compare STRONG and VALID setups without joining logs.
            "strength": signal.get("strength", "VALID"),
            "quality_score": signal.get("quality_score"),
            "quality_reasons": signal.get("quality_reasons", []),
            "volume_ratio": signal.get("volume_ratio"),
            "quote_volume": signal.get("quote_volume"),
            "signal_reason": signal.get("reason", ""),
            # The entry candle starts after the fill at its OPEN, so evaluate
            # its remaining range immediately rather than skipping it.
            "last_checked_time": next_candle["time"] - 1
        })
        update_signal_log(state, signal, {
            "status": "OPEN", "entry": entry, "entry_time": next_candle["time"]
        })
        print(f"PAPER ENTRY {direction} {signal['altname']} at {entry:.8g}")
    state["pending"] = remaining


def stop_fill_price(direction, candle_open, stop):
    """Use the adverse candle open when a stop is gapped through."""
    if direction == "LONG" and candle_open < stop:
        return candle_open
    if direction == "SHORT" and candle_open > stop:
        return candle_open
    return stop


def manage_open(state, candles_by_pair):
    still_open = []
    for trade in state["open"]:
        direction = trade.get("direction", "LONG")
        new_candles = [
            c for c in candles_by_pair.get(trade["pair"], [])
            if c["time"] > trade["last_checked_time"]
        ]
        exit_info = None
        for candle in new_candles:
            if direction == "LONG":
                stop_hit = candle["low"] <= trade["stop"]
                target_hit = candle["high"] >= trade["target"]
            else:
                stop_hit = candle["high"] >= trade["stop"]
                target_hit = candle["low"] <= trade["target"]

            # Conservative assumption if both levels trade in one candle.
            if stop_hit:
                fill = stop_fill_price(
                    direction, candle["open"], trade["stop"]
                )
                exit_info = ("STOP", fill, candle["time"])
                break
            if target_hit:
                exit_info = ("TARGET", trade["target"], candle["time"])
                break
            trade["last_checked_time"] = candle["time"]

        if not exit_info:
            still_open.append(trade)
            continue

        reason, raw_exit, exit_time = exit_info
        exit_price = (
            raw_exit * (1.0 - SLIPPAGE_PER_SIDE)
            if direction == "LONG"
            else raw_exit * (1.0 + SLIPPAGE_PER_SIDE)
        )
        sign = 1.0 if direction == "LONG" else -1.0
        gross = (exit_price - trade["entry"]) * trade["quantity"] * sign
        exit_fee = exit_price * trade["quantity"] * FEE_PER_SIDE
        fees = trade["entry_fee"] + exit_fee
        net = gross - fees
        state["closed"].append({
            **trade, "exit_time": exit_time, "exit": exit_price,
            "exit_reason": reason, "gross_pnl_est": gross,
            "fees_est": fees, "net_pnl_est": net
        })
        update_signal_log(state, trade, {
            "status": "CLOSED", "exit": exit_price,
            "exit_time": exit_time, "exit_reason": reason, "net_pnl_est": net
        })
        print(
            f"PAPER EXIT {direction} {trade['altname']} {reason}; "
            f"estimated net ${net:.2f}"
        )
    state["open"] = still_open


def main():
    state = load_state()
    print("Refreshing Kraken market universe...")
    universe = get_universe()
    print("Eligible rotating markets:", len(universe))

    pairs_to_fetch = {x["pair"] for x in universe}
    pairs_to_fetch.update(x["pair"] for x in state["pending"])
    pairs_to_fetch.update(x["pair"] for x in state["open"])

    candles_by_pair = {}
    four_hour_by_pair = {}
    for pair in sorted(pairs_to_fetch):
        try:
            candles_by_pair[pair] = closed_ohlc(pair, 15, 300)
        except Exception as exc:
            print("15m data error for", pair, str(exc)[:160])
        time.sleep(REQUEST_PAUSE_SECONDS)

    for candidate in universe:
        pair = candidate["pair"]
        try:
            four_hour_by_pair[pair] = closed_ohlc(pair, 240, 100)
        except Exception as exc:
            print("4h data error for", candidate["altname"], str(exc)[:160])
        time.sleep(REQUEST_PAUSE_SECONDS)

    setups = []
    analysed = 0
    for candidate in universe:
        pair = candidate["pair"]
        try:
            h1 = candles_by_pair.get(pair, [])
            h4 = four_hour_by_pair.get(pair, [])
            if h1 and h4:
                analysed += 1
            setup = find_setup(candidate, h1, h4)
            if setup:
                setups.append(setup)
        except Exception as exc:
            print("Analysis skipped for", candidate["altname"], str(exc)[:160])

    activate_pending(state, candles_by_pair)
    manage_open(state, candles_by_pair)

    open_pairs = {x["pair"] for x in state["open"]}
    pending_pairs = {x["pair"] for x in state["pending"]}
    now = int(time.time())
    setups.sort(
        key=lambda x: (abs(x["change_pct"]), x["quote_volume"]),
        reverse=True
    )
    sent = 0
    new_signal_names = []

    for setup in setups:
        pair = setup["pair"]
        last_time = int(state["last_signal"].get(pair, 0))
        if pair in open_pairs or pair in pending_pairs:
            continue
        if now - last_time < PAIR_COOLDOWN_HOURS * 3600:
            continue
        has_paper_capacity = len(state["open"]) + len(state["pending"]) < MAX_OPEN_AND_PENDING
        pending_signal = {**setup, "created_at": now}
        if has_paper_capacity:
            state["pending"].append(pending_signal)
        state.setdefault("recent_signals", []).append({
            **setup, "created_at": now,
            "status": "PENDING" if has_paper_capacity else "ALERT_ONLY_CAPACITY"
        })
        state["recent_signals"] = state["recent_signals"][-200:]
        state["last_signal"][pair] = now
        risk_pct = abs(
            setup["signal_close"] - setup["stop"]
        ) / setup["signal_close"] * 100.0
        priority = "STRONG SIGNAL" if setup.get("strength") == "STRONG" else "VALID SIGNAL"
        paper_note = (
            "Paper entry queued for the next closed 15m candle OPEN."
            if has_paper_capacity
            else "Alert only: paper capacity is full; no paper entry was queued."
        )
        message = (
            f"{priority} — PAPER ONLY, NOT A LIVE ORDER\n"
            f"Market: {setup['altname']}\n"
            f"Direction: {setup['direction']}\n"
            f"Strength: {setup.get('strength', 'VALID')} ({setup.get('quality_score', 0):.1f}/9; quality score, not win probability)\n"
            f"Entry reference: {setup['signal_close']:.8g}\n"
            f"Stop reference: {setup['stop']:.8g}\n"
            f"Target reference: {setup['target_reference']:.8g}\n"
            f"Risk distance: {risk_pct:.2f}%\n"
            f"24h change: {setup['change_pct']:.2f}%\n"
            f"24h quote volume: ${setup['quote_volume']:,.0f}\n"
            f"RSI: {setup['rsi']:.1f} | Relative volume: {setup.get('volume_ratio', 0):.2f}x\n"
            f"Why: {setup['reason']}\n"
            f"Quality checks: {', '.join(setup.get('quality_reasons', []))}\n"
            f"{daily_context_note(setup.get('base', ''))}\n"
            f"{paper_note}"
        )
        alert_id = f"{pair}:{setup['signal_time']}:{setup['direction']}"
        message += f"\nAlert ID: {alert_id}"
        if not any(item.get("alert_id") == alert_id for item in state["alert_outbox"]):
            state["alert_outbox"].append({
                "alert_id": alert_id, "message": message,
                "status": "PENDING", "attempts": 0, "created_at": now
            })
        sent += 1
        new_signal_names.append(f"{setup.get('strength', 'VALID')} {setup['direction']} {setup['altname']}")

    state["last_scan_utc"] = time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime()
    )
    # Persist signals and paper-state transitions before any external notification.
    save_state(state)
    alerts_delivered = dispatch_alert_outbox(state)

    shadow_note = "SHADOW CHALLENGE: not run"
    try:
        from challenge_paper import run_shadow
        shadow = run_shadow()
        shadow_note = shadow["summary"]
        print(shadow_note)
    except Exception as exc:
        shadow_note = f"SHADOW CHALLENGE ERROR: {type(exc).__name__}: {str(exc)[:160]}"
        print(shadow_note)

    wins = sum(1 for t in state["closed"] if t["net_pnl_est"] > 0)
    losses = len(state["closed"]) - wins
    net = sum(t["net_pnl_est"] for t in state["closed"])
    print(
        f"Done. Markets: {len(universe)}; analysed: {analysed}; "
        f"setups found: {len(setups)}; new signals: {sent}; "
        f"pending: {len(state['pending'])}; open: {len(state['open'])}; "
        f"closed: {len(state['closed'])}; W/L: {wins}/{losses}; "
        f"estimated net P&L: ${net:.2f}"
    )

    # One concise Telegram heartbeat on every successful scan.
    heartbeat = (
        "KRAKEN PAPER SCAN COMPLETE\n"
        f"Time (UTC): {state['last_scan_utc']}\n"
        f"Liquid markets scanned: {len(universe)}\n"
        f"Markets analysed: {analysed}\n"
        f"Qualifying setups: {len(setups)}\n"
        f"New signals queued: {sent}\n"
        f"Signal alerts delivered this scan: {alerts_delivered}\n"
        f"Pending: {len(state['pending'])} | Open: {len(state['open'])}\n"
        f"Closed trades: {len(state['closed'])} | W/L: {wins}/{losses}\n"
        f"Estimated paper net P&L: ${net:.2f}\n"
        + (
            "Signals this scan: " + ", ".join(new_signal_names)
            if new_signal_names else "No new qualifying signal this scan."
        )
        + "\n" + shadow_note
    )
    try:
        send_telegram(heartbeat)
    except Exception as exc:
        # A heartbeat delivery problem must not mark a completed market scan as failed.
        # Paper state has already been persisted above; the workflow log retains the error.
        print(f"WARNING: scan completed and state saved, but Telegram heartbeat failed: {type(exc).__name__}: {str(exc)[:160]}")


if __name__ == "__main__":
    main()
