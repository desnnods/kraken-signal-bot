#!/usr/bin/env python3
"""Broad Kraken market discovery. Public data only; observations are not trade signals."""
import json
import math
import time
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.kraken.com/0/public/"
STATE_PATH = Path("market_discovery_state.json")
MAX_OHLC_MARKETS = 60
OHLC_INTERVAL = 15
HISTORY_LIMIT = 1000
REQUEST_PAUSE_SECONDS = 0.25
STABLECOIN_BASES = {
    "DAI", "EURC", "EURQ", "USDE", "USDG", "PYUSD", "QCAD", "BRL1",
    "RLUSD", "EUROP", "EURR", "USDR", "USDT", "EURT", "TGBP", "TUSD",
    "USDC", "USDD", "USDQ", "USDS", "UST", "USDP", "EUR", "GBP",
    "CAD", "AUD", "CHF", "JPY",
}


def kraken(endpoint, params=None):
    url = API + endpoint
    if params:
        url += "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={"User-Agent": "AtlasMarketDiscovery/1.0"})
    with urllib.request.urlopen(request, timeout=25) as response:
        payload = json.loads(response.read().decode("utf-8"))
    errors = payload.get("error") or []
    if errors:
        raise RuntimeError("; ".join(errors))
    return payload["result"]


def load_state():
    if not STATE_PATH.exists():
        return {"schema_version": 1, "scans": [], "markets": {}, "last_scan_utc": None}
    state = json.loads(STATE_PATH.read_text())
    state.setdefault("schema_version", 1)
    state.setdefault("scans", [])
    state.setdefault("markets", {})
    state.setdefault("last_scan_utc", None)
    state.setdefault("ohlc_cursor", 0)
    return state


def save_state(state):
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
    tmp.replace(STATE_PATH)


def discover_universe(pairs, tickers):
    """Include every online USD-quoted non-stablecoin market with usable ticker data.

    Market size is metadata, not a discovery gate. Liquidity is assessed later
    as execution context and never silently removes an observed market here.
    """
    rows = []
    for pair_key, info in pairs.items():
        if info.get("status") != "online":
            continue
        wsname = info.get("wsname", "")
        altname = info.get("altname", pair_key)
        if "/" in wsname:
            base, quote = wsname.split("/", 1)
        else:
            base = info.get("base", "").lstrip("XZ")
            quote = info.get("quote", "").lstrip("XZ")
        if quote not in ("USD", "ZUSD") or base.upper() in STABLECOIN_BASES:
            continue
        ticker = tickers.get(pair_key) or tickers.get(altname)
        if not ticker:
            continue
        try:
            last = float(ticker["c"][0])
            volume = float(ticker["v"][1])
            open_24h = float(ticker["o"])
            high = float(ticker["h"][1])
            low = float(ticker["l"][1])
            quote_volume = last * volume
            change = (last / open_24h - 1.0) * 100.0 if open_24h > 0 else 0.0
            range_pct = (high / low - 1.0) * 100.0 if low > 0 else 0.0
        except (KeyError, TypeError, ValueError, IndexError, ZeroDivisionError):
            continue
        if last <= 0 or quote_volume <= 0:
            continue
        # Activity score intentionally rewards relative movement, not only size.
        activity_score = (
            min(abs(change), 30.0) * 0.55
            + min(range_pct, 40.0) * 0.25
            + min(math.log10(max(quote_volume, 1.0)), 9.0) * 0.20
        )
        liquidity_tier = (
            "HIGH" if quote_volume >= 5_000_000 else
            "MEDIUM" if quote_volume >= 500_000 else
            "LOW" if quote_volume >= 50_000 else "VERY_LOW"
        )
        rows.append({
            "pair": pair_key, "altname": altname, "base": base,
            "last": last, "quote_volume_24h_usd": quote_volume,
            "change_24h_pct": change, "range_24h_pct": range_pct,
            "liquidity_tier": liquidity_tier, "activity_score": activity_score,
        })
    return sorted(rows, key=lambda x: (x["activity_score"], x["quote_volume_24h_usd"]), reverse=True)


def parse_closed_ohlc(result, count=80):
    key = next((name for name in result if name != "last"), None)
    if not key:
        return []
    candles = []
    for row in result[key][:-1][-count:]:
        try:
            candles.append({
                "time": int(row[0]), "open": float(row[1]),
                "high": float(row[2]), "low": float(row[3]),
                "close": float(row[4]), "volume": float(row[6]),
            })
        except (TypeError, ValueError, IndexError):
            continue
    return candles


def analyze_market(candidate, candles):
    """Identify observable acceleration/breakout events without issuing orders."""
    if len(candles) < 25:
        return None
    prior = candles[-21:-1]
    latest = candles[-1]
    prior_high = max(c["high"] for c in prior)
    prior_low = min(c["low"] for c in prior)
    average_volume = sum(c["volume"] for c in prior) / len(prior)
    volume_ratio = latest["volume"] / average_volume if average_volume > 0 else 0.0
    close = latest["close"]
    return_1h = (close / candles[-5]["close"] - 1.0) * 100.0 if candles[-5]["close"] else 0.0
    return_4h = (close / candles[-17]["close"] - 1.0) * 100.0 if candles[-17]["close"] else 0.0
    breakout_up = close > prior_high
    breakout_down = close < prior_low
    accelerating_up = return_1h >= 1.5 and volume_ratio >= 1.5
    accelerating_down = return_1h <= -1.5 and volume_ratio >= 1.5
    events = []
    if breakout_up:
        events.append("BREAKOUT_UP")
    if breakout_down:
        events.append("BREAKOUT_DOWN")
    if accelerating_up:
        events.append("ACCELERATION_UP")
    if accelerating_down:
        events.append("ACCELERATION_DOWN")
    if not events and abs(candidate["change_24h_pct"]) >= 3.0:
        events.append("ACTIVE_MOVER")
    if not events:
        events.append("WATCH")
    return {
        **candidate, "observed_at_epoch": int(time.time()),
        "candle_time": latest["time"], "close": close,
        "return_1h_pct": return_1h, "return_4h_pct": return_4h,
        "volume_ratio_15m": volume_ratio, "prior_20_candle_high": prior_high,
        "prior_20_candle_low": prior_low, "events": events,
        "execution_note": (
            "LOW_LIQUIDITY_REVIEW" if candidate["liquidity_tier"] in ("LOW", "VERY_LOW")
            else "CHECK_SPREAD_AND_SLIPPAGE"
        ),
        "is_trade_signal": False,
    }


def select_ohlc_markets(universe, state, limit=MAX_OHLC_MARKETS, priority_count=20):
    """Mix top activity markets with a rotating sample to prevent coverage starvation."""
    if len(universe) <= limit:
        state["ohlc_cursor"] = 0
        return universe[:]
    priority_count = min(priority_count, limit)
    priority = universe[:priority_count]
    rotating_pool = universe[priority_count:]
    sample_size = limit - priority_count
    cursor = int(state.get("ohlc_cursor", 0)) % len(rotating_pool)
    rotating = [
        rotating_pool[(cursor + offset) % len(rotating_pool)]
        for offset in range(min(sample_size, len(rotating_pool)))
    ]
    state["ohlc_cursor"] = (cursor + sample_size) % len(rotating_pool)
    priority_pairs = {item["pair"] for item in priority}
    return priority + [item for item in rotating if item["pair"] not in priority_pairs]


def run_discovery():
    state = load_state()
    pairs = kraken("AssetPairs")
    tickers = kraken("Ticker")
    universe = discover_universe(pairs, tickers)
    observations = []
    selected = select_ohlc_markets(universe, state)
    for candidate in selected:
        try:
            result = kraken("OHLC", {"pair": candidate["pair"], "interval": OHLC_INTERVAL})
            observation = analyze_market(candidate, parse_closed_ohlc(result))
            if observation:
                observations.append(observation)
                history = state["markets"].setdefault(candidate["pair"], [])
                history.append(observation)
                state["markets"][candidate["pair"]] = history[-50:]
        except Exception as exc:
            print("Discovery OHLC error", candidate["altname"], str(exc)[:160])
        time.sleep(REQUEST_PAUSE_SECONDS)

    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    scan = {
        "generated_utc": now, "online_usd_markets": len(universe),
        "ohlc_markets_checked": len(selected), "observations": observations,
    }
    state["scans"].append(scan)
    state["scans"] = state["scans"][-HISTORY_LIMIT:]
    state["last_scan_utc"] = now
    state["universe_summary"] = {
        "online_usd_markets": len(universe),
        "high_liquidity": sum(x["liquidity_tier"] == "HIGH" for x in universe),
        "medium_liquidity": sum(x["liquidity_tier"] == "MEDIUM" for x in universe),
        "low_liquidity": sum(x["liquidity_tier"] == "LOW" for x in universe),
        "very_low_liquidity": sum(x["liquidity_tier"] == "VERY_LOW" for x in universe),
    }
    save_state(state)
    event_count = sum(len(x["events"]) for x in observations)
    print(
        f"MARKET DISCOVERY COMPLETE: {len(universe)} online USD markets; "
        f"{len(selected)} OHLC checks; {event_count} event tags. "
        "Observations only; no trade decisions or orders."
    )
    return state


if __name__ == "__main__":
    run_discovery()
