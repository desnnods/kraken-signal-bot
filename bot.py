#!/usr/bin/env python3
"""
Kraken Dynamic Paper Signal Bot
Public market data only. It never places orders and never needs Kraken API keys.

Run once per hour. It dynamically scans liquid USD spot markets, includes
positive momentum leaders, and paper-tests LONG setups using the next closed
1-hour candle's open as the entry reference.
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

# Tunable research settings; do not treat these as proven profitable.
MAX_CANDIDATES = 15
MAX_NEW_SIGNALS_PER_SCAN = 2
MIN_24H_QUOTE_VOLUME_USD = 2_000_000
MIN_24H_CHANGE_PCT = 0.5
RISK_USD = 25.0
MAX_POSITION_NOTIONAL_USD = 1_000.0
STOP_ATR_MULTIPLIER = 1.5
REWARD_RISK = 2.0
MAX_OPEN_AND_PENDING = 5
PAIR_COOLDOWN_HOURS = 8
PENDING_EXPIRY_HOURS = 3
FEE_PER_SIDE = 0.0026       # illustrative only; replace with your actual fee tier
SLIPPAGE_PER_SIDE = 0.0005  # illustrative paper assumption
EXCLUDED_BASES = {"USDT", "USDC", "DAI", "TUSD", "USDP", "EUR", "GBP",
                  "CAD", "AUD", "CHF", "JPY", "XBT", "BTC"}

def kraken(endpoint, params=None):
    url = API + endpoint
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "DynamicPaperBot/1.0"})
    with urllib.request.urlopen(req, timeout=25) as response:
        payload = json.loads(response.read().decode("utf-8"))
    errors = payload.get("error") or []
    if errors:
        raise RuntimeError("; ".join(errors))
    return payload["result"]

def clean_asset_code(code):
    # Prefer Kraken's human-readable wsname elsewhere; this is a fallback.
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
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)

def atr(candles, period=14):
    if len(candles) <= period:
        return None
    true_ranges = []
    for i in range(1, len(candles)):
        cur, prev = candles[i], candles[i - 1]
        true_ranges.append(max(cur["high"] - cur["low"],
                               abs(cur["high"] - prev["close"]),
                               abs(cur["low"] - prev["close"])))
    value = sum(true_ranges[:period]) / period
    for tr in true_ranges[period:]:
        value = (value * (period - 1) + tr) / period
    return value

def load_state():
    if not STATE_PATH.exists():
        return {"pending": [], "open": [], "closed": [],
                "last_signal": {}, "last_scan_utc": None}
    state = json.loads(STATE_PATH.read_text())
    for key, default in (("pending", []), ("open", []), ("closed", []),
                         ("last_signal", {}), ("last_scan_utc", None)):
        state.setdefault(key, default)
    return state

def save_state(state):
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
    tmp.replace(STATE_PATH)

def get_universe():
    """Rebuild the candidate list every scan; no fixed coin watchlist."""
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
            base_code = clean_asset_code(info.get("base", ""))
            quote_code = clean_asset_code(info.get("quote", ""))
            base_name, quote_name = base_code, quote_code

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
            change_pct = (last / open_24h - 1.0) * 100.0 if open_24h else 0.0
        except (KeyError, TypeError, ValueError, IndexError, ZeroDivisionError):
            continue

        if last <= 0 or quote_volume < MIN_24H_QUOTE_VOLUME_USD:
            continue

        # Liquidity is the base filter; momentum and activity rotate leaders upward.
        try:
            high_24h = float(ticker["h"][1])
            low_24h = float(ticker["l"][1])
            range_pct = (high_24h / low_24h - 1.0) * 100.0 if low_24h > 0 else 0.0
        except (KeyError, TypeError, ValueError, IndexError):
            range_pct = 0.0

        score = (math.log10(max(quote_volume, 1.0))
                 + max(-10.0, min(20.0, change_pct)) * 0.20
                 + min(10.0, range_pct) * 0.15)
        ranked.append({"pair": pair_key, "altname": altname, "base": base_name,
                       "last": last, "quote_volume": quote_volume,
                       "change_pct": change_pct, "score": score})

    ranked.sort(key=lambda x: (x["score"], x["quote_volume"]), reverse=True)
    return ranked[:MAX_CANDIDATES]

def closed_ohlc(pair, interval, count=120):
    result = kraken("OHLC", {"pair": pair, "interval": interval})
    key = next((k for k in result if k != "last"), None)
    if not key:
        return []
    rows = result[key][:-1]  # exclude the still-forming candle
    candles = []
    for row in rows[-count:]:
        candles.append({"time": int(row[0]), "open": float(row[1]),
                        "high": float(row[2]), "low": float(row[3]),
                        "close": float(row[4]), "volume": float(row[6])})
    return candles

def find_setup(candidate, h1):
    h4 = closed_ohlc(candidate["pair"], 240, 100)
    if len(h1) < 60 or len(h4) < 50:
        return None

    close1 = [c["close"] for c in h1]
    close4 = [c["close"] for c in h4]
    e20_1, e50_1 = ema(close1, 20), ema(close1, 50)
    e20_4, e50_4 = ema(close4, 20), ema(close4, 50)
    current_rsi = rsi(close1)
    current_atr = atr(h1)
    if not all((e20_1, e50_1, e20_4, e50_4)) or current_rsi is None or not current_atr:
        return None

    previous, latest = h1[-2], h1[-1]
    higher_timeframe_uptrend = e20_4[-1] > e50_4[-1] and close4[-1] > e20_4[-1]
    hourly_reclaim = previous["close"] <= e20_1[-2] and latest["close"] > e20_1[-1]
    momentum_confirmed = 48 <= current_rsi <= 68
    not_overextended = (latest["close"] - e20_1[-1]) / e20_1[-1] <= 0.025
    market_momentum = candidate["change_pct"] >= MIN_24H_CHANGE_PCT

    if not (higher_timeframe_uptrend and hourly_reclaim and momentum_confirmed
            and not_overextended and market_momentum):
        return None

    reference = latest["close"]
    stop = reference - STOP_ATR_MULTIPLIER * current_atr
    if stop <= 0 or stop >= reference:
        return None
    target = reference + REWARD_RISK * (reference - stop)
    return {"pair": candidate["pair"], "altname": candidate["altname"],
            "signal_time": latest["time"], "signal_close": reference,
            "stop": stop, "target_reference": target, "rsi": current_rsi,
            "change_pct": candidate["change_pct"],
            "quote_volume": candidate["quote_volume"],
            "reason": "4h uptrend + 1h EMA20 reclaim + RSI + positive 24h momentum"}

def send_telegram(message):
    token = os.getenv("TG_TOKEN", "").strip()
    chat_id = os.getenv("TG_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("Telegram not configured; message:\n" + message)
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = urllib.parse.urlencode({"chat_id": chat_id, "text": message}).encode()
    request = urllib.request.Request(url, data=body)
    with urllib.request.urlopen(request, timeout=20) as response:
        result = json.loads(response.read().decode())
    if not result.get("ok"):
        raise RuntimeError("Telegram did not confirm message delivery.")

def activate_pending(state, candles_by_pair):
    """Use the first subsequent closed 1h candle's OPEN as paper entry."""
    remaining = []
    now = int(time.time())
    for signal in state["pending"]:
        candles = candles_by_pair.get(signal["pair"], [])
        next_candle = next((c for c in candles if c["time"] > signal["signal_time"]), None)
        if next_candle is None:
            if now - signal["created_at"] <= PENDING_EXPIRY_HOURS * 3600:
                remaining.append(signal)
            else:
                print("Pending setup expired:", signal["altname"])
            continue

        entry = next_candle["open"] * (1.0 + SLIPPAGE_PER_SIDE)
        stop = signal["stop"]
        if entry <= stop:
            print("Skipped paper entry; gap opened at/below stop:", signal["altname"])
            continue
        unit_risk = entry - stop
        quantity = min(RISK_USD / unit_risk, MAX_POSITION_NOTIONAL_USD / entry)
        if quantity <= 0:
            continue
        state["open"].append({
            "pair": signal["pair"], "altname": signal["altname"],
            "entry_time": next_candle["time"], "entry": entry, "stop": stop,
            "target": entry + REWARD_RISK * unit_risk, "quantity": quantity,
            "entry_fee": entry * quantity * FEE_PER_SIDE,
            "last_checked_time": next_candle["time"]
        })
        print(f"PAPER ENTRY {signal['altname']} at {entry:.8g}")
    state["pending"] = remaining

def manage_open(state, candles_by_pair):
    still_open = []
    for trade in state["open"]:
        new_candles = [c for c in candles_by_pair.get(trade["pair"], [])
                       if c["time"] > trade["last_checked_time"]]
        exit_info = None
        for candle in new_candles:
            stop_hit = candle["low"] <= trade["stop"]
            target_hit = candle["high"] >= trade["target"]
            # Conservative assumption if both levels trade within one candle.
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
        exit_price = raw_exit * (1.0 - SLIPPAGE_PER_SIDE)
        gross = (exit_price - trade["entry"]) * trade["quantity"]
        exit_fee = exit_price * trade["quantity"] * FEE_PER_SIDE
        fees = trade["entry_fee"] + exit_fee
        net = gross - fees
        state["closed"].append({
            **trade, "exit_time": exit_time, "exit": exit_price,
            "exit_reason": reason, "gross_pnl_est": gross,
            "fees_est": fees, "net_pnl_est": net
        })
        print(f"PAPER EXIT {trade['altname']} {reason}; estimated net ${net:.2f}")
    state["open"] = still_open

def main():
    state = load_state()
    print("Refreshing Kraken market universe...")
    universe = get_universe()
    print("Eligible rotating markets:", len(universe))

    # Fetch candles for both current candidates and any existing paper positions.
    pairs_to_fetch = {x["pair"] for x in universe}
    pairs_to_fetch.update(x["pair"] for x in state["pending"])
    pairs_to_fetch.update(x["pair"] for x in state["open"])
    candles_by_pair = {}
    for pair in sorted(pairs_to_fetch):
        try:
            candles_by_pair[pair] = closed_ohlc(pair, 60, 120)
        except Exception as exc:
            print("Hourly data error for", pair, str(exc)[:160])
        time.sleep(0.35)

    setups = []
    for candidate in universe:
        try:
            h1 = candles_by_pair.get(candidate["pair"], [])
            setup = find_setup(candidate, h1)
            if setup:
                setups.append(setup)
        except Exception as exc:
            print("Analysis skipped for", candidate["altname"], str(exc)[:160])
        time.sleep(0.35)

    activate_pending(state, candles_by_pair)
    manage_open(state, candles_by_pair)

    open_pairs = {x["pair"] for x in state["open"]}
    pending_pairs = {x["pair"] for x in state["pending"]}
    now = int(time.time())
    setups.sort(key=lambda x: (x["change_pct"], x["quote_volume"]), reverse=True)
    sent = 0

    for setup in setups:
        pair = setup["pair"]
        last_time = int(state["last_signal"].get(pair, 0))
        if pair in open_pairs or pair in pending_pairs:
            continue
        if now - last_time < PAIR_COOLDOWN_HOURS * 3600:
            continue
        if len(state["open"]) + len(state["pending"]) >= MAX_OPEN_AND_PENDING:
            break

        state["pending"].append({**setup, "created_at": now})
        state["last_signal"][pair] = now
        risk_pct = (setup["signal_close"] - setup["stop"]) / setup["signal_close"] * 100
        message = (
            "PAPER SETUP — NOT A LIVE ORDER\n"
            f"Market: {setup['altname']}\n"
            "Direction: LONG (paper only)\n"
            f"Signal close reference: {setup['signal_close']:.8g}\n"
            f"Stop reference: {setup['stop']:.8g}\n"
            f"Target reference: {setup['target_reference']:.8g}\n"
            f"Risk distance: {risk_pct:.2f}%\n"
            f"24h change: {setup['change_pct']:.2f}%\n"
            f"24h quote volume: ${setup['quote_volume']:,.0f}\n"
            f"RSI: {setup['rsi']:.1f}\n"
            f"Reason: {setup['reason']}\n"
            "Paper entry is recorded at the next closed 1h candle OPEN, not this signal price."
        )
        send_telegram(message)
        sent += 1
        if sent >= MAX_NEW_SIGNALS_PER_SCAN:
            break

    state["last_scan_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    save_state(state)
    wins = sum(1 for t in state["closed"] if t["net_pnl_est"] > 0)
    losses = len(state["closed"]) - wins
    net = sum(t["net_pnl_est"] for t in state["closed"])
    print(f"Done. New setups: {sent}; pending: {len(state['pending'])}; "
          f"open: {len(state['open'])}; closed: {len(state['closed'])}; "
          f"W/L: {wins}/{losses}; estimated net P&L: ${net:.2f}")

if __name__ == "__main__":
    main()
