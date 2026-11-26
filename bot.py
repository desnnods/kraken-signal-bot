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

EXCLUDED_BASES = {
    "USDT", "USDC", "DAI", "TUSD", "USDP", "EUR", "GBP",
    "CAD", "AUD", "CHF", "JPY", "XBT", "BTC"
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
            "last_signal": {}, "last_scan_utc": None, "recent_signals": []
        }
    state = json.loads(STATE_PATH.read_text())
    for key, default in (
        ("pending", []), ("open", []), ("closed", []),
        ("last_signal", {}), ("last_scan_utc", None), ("recent_signals", [])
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

    return {
        "pair": candidate["pair"], "altname": candidate["altname"],
        "direction": direction, "signal_time": latest["time"],
        "signal_close": reference, "stop": stop, "target_reference": target,
        "rsi": current_rsi, "change_pct": candidate["change_pct"],
        "quote_volume": candidate["quote_volume"], "reason": reason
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


def analyze_signal_with_openai(signal):
    """Return a concise, evidence-limited AI review for a new paper signal."""
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        return "AI REVIEW: Not configured yet — add the OPENAI_API_KEY GitHub Actions secret."

    risk_pct = abs(signal["signal_close"] - signal["stop"]) / signal["signal_close"] * 100.0
    facts = {
        "market": signal["altname"],
        "direction": signal["direction"],
        "signal_time_utc_epoch": signal["signal_time"],
        "reference_close": signal["signal_close"],
        "stop_reference": signal["stop"],
        "target_reference": signal["target_reference"],
        "risk_distance_percent": round(risk_pct, 3),
        "rsi_15m": round(signal["rsi"], 1),
        "24h_change_percent": round(signal["change_pct"], 2),
        "24h_quote_volume_usd": round(signal["quote_volume"], 0),
        "scanner_reason": signal["reason"],
        "entry_rule": "Paper entry only at the next closed 15m candle open; not yet confirmed."
    }
    instructions = (
        "You are a cautious crypto paper-trading signal reviewer, not an execution bot. "
        "Review only the supplied facts; do not invent current prices, chart patterns, "
        "news, support/resistance, or indicators that are not provided. "
        "Classify as STRONG, WATCH, or REJECT. Be conservative: a trend filter and RSI "
        "alone are not enough to call a setup strong. Mention missing evidence and "
        "whether the setup is already pending rather than an executable entry. "
        "Briefly assess direction/trend evidence, RSI, liquidity, stop distance, "
        "2R target logic, and key risks. End with 'PAPER ONLY — no live order'. "
        "Do not promise profit or tell the user to place a live trade. "
        "Keep the Telegram response under 160 words."
    )
    payload = {
        "model": os.getenv("OPENAI_MODEL", "gpt-6-luna"),
        "reasoning": {"effort": "low"},
        "instructions": instructions,
        "input": "Review this paper signal using only these facts:\n" + json.dumps(facts),
        "max_output_tokens": 350
    }
    request = urllib.request.Request(
        "https://api.openai.com/v1/responses",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json"
        },
        method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            result = json.loads(response.read().decode("utf-8"))
        parts = []
        for item in result.get("output", []):
            if item.get("type") == "message":
                for part in item.get("content", []):
                    if part.get("type") == "output_text" and part.get("text"):
                        parts.append(part["text"])
        answer = "\n".join(parts).strip()
        if not answer:
            raise RuntimeError("OpenAI returned no text.")
        return "AI PAPER REVIEW\n" + answer
    except Exception as exc:
        print("OpenAI review failed:", str(exc)[:240])
        return "AI REVIEW: Temporarily unavailable; original paper signal is shown above."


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
            "last_checked_time": next_candle["time"]
        })
        update_signal_log(state, signal, {
            "status": "OPEN", "entry": entry, "entry_time": next_candle["time"]
        })
        print(f"PAPER ENTRY {direction} {signal['altname']} at {entry:.8g}")
    state["pending"] = remaining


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
                exit_info = ("STOP", trade["stop"], candle["time"])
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
        if len(state["open"]) + len(state["pending"]) >= MAX_OPEN_AND_PENDING:
            break

        pending_signal = {**setup, "created_at": now}
        state["pending"].append(pending_signal)
        state.setdefault("recent_signals", []).append({
            **setup, "created_at": now, "status": "PENDING"
        })
        state["recent_signals"] = state["recent_signals"][-200:]
        state["last_signal"][pair] = now
        risk_pct = abs(
            setup["signal_close"] - setup["stop"]
        ) / setup["signal_close"] * 100.0
        message = (
            "PAPER SIGNAL — NOT A LIVE ORDER\n"
            f"Market: {setup['altname']}\n"
            f"Direction: {setup['direction']}\n"
            f"Signal close reference: {setup['signal_close']:.8g}\n"
            f"Stop reference: {setup['stop']:.8g}\n"
            f"Target reference: {setup['target_reference']:.8g}\n"
            f"Risk distance: {risk_pct:.2f}%\n"
            f"24h change: {setup['change_pct']:.2f}%\n"
            f"24h quote volume: ${setup['quote_volume']:,.0f}\n"
            f"RSI: {setup['rsi']:.1f}\n"
            f"Reason: {setup['reason']}\n"
            "Paper entry is recorded at the next closed 15m candle OPEN."
        )
        ai_review = analyze_signal_with_openai(setup)
        send_telegram(message + "\\n\\n" + ai_review)
        sent += 1
        new_signal_names.append(f"{setup['direction']} {setup['altname']}")
        if sent >= MAX_NEW_SIGNALS_PER_SCAN:
            break

    state["last_scan_utc"] = time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime()
    )
    save_state(state)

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
        f"New signals sent: {sent}\n"
        f"Pending: {len(state['pending'])} | Open: {len(state['open'])}\n"
        f"Closed trades: {len(state['closed'])} | W/L: {wins}/{losses}\n"
        f"Estimated paper net P&L: ${net:.2f}\n"
        + (
            "Signals this scan: " + ", ".join(new_signal_names)
            if new_signal_names else "No new qualifying signal this scan."
        )
    )
    send_telegram(heartbeat)


if __name__ == "__main__":
    main()
