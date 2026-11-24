
import json
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://api.kraken.com/0/public/"
RISK_USD = 25.0  # Initial test setting; review before live trading
MAX_COINS = 10
EXCLUDED = {"USDT", "USDC", "DAI", "PYUSD", "EUR", "GBP"}

def api(endpoint, params=None):
    url = BASE + endpoint
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "PersonalSignalBot/1.0"})
    with urllib.request.urlopen(req, timeout=25) as response:
        data = json.loads(response.read().decode())
    if data.get("error"):
        raise RuntimeError(str(data["error"]))
    return data["result"]

def ema(values, period):
    if len(values) < period:
        return []
    alpha = 2 / (period + 1)
    current = sum(values[:period]) / period
    result = [None] * (period - 1) + [current]
    for value in values[period:]:
        current = value * alpha + current * (1 - alpha)
        result.append(current)
    return result

def rsi(values, period=14):
    changes = [values[i] - values[i-1] for i in range(1, len(values))]
    gains = [max(x, 0) for x in changes[-period:]]
    losses = [max(-x, 0) for x in changes[-period:]]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))

def atr(rows, period=14):
    ranges = []
    for i in range(1, len(rows)):
        high = float(rows[i][2])
        low = float(rows[i][3])
        previous_close = float(rows[i-1][4])
        ranges.append(max(high-low, abs(high-previous_close),
                          abs(low-previous_close)))
    return sum(ranges[-period:]) / period

def get_candles(pair, interval):
    result = api("OHLC", {"pair": pair, "interval": interval})
    key = next(k for k in result if k != "last")
    # Kraken's final candle may still be forming; exclude it.
    return result[key][:-1]

def top_pairs():
    pairs = api("AssetPairs")
    tickers = api("Ticker")
    candidates = []

    for key, info in pairs.items():
        name = info.get("wsname", "")
        if not name.endswith("/USD"):
            continue
        base = name.split("/")[0]
        if base in EXCLUDED or key not in tickers:
            continue
        ticker = tickers[key]
        price = float(ticker["c"][0])
        volume = float(ticker["v"][1])
        candidates.append((volume * price, info["altname"], name))

    candidates.sort(reverse=True)
    return candidates[:MAX_COINS]

def analyse(pair, name):
    h1 = get_candles(pair, 60)
    h4 = get_candles(pair, 240)

    if len(h1) < 60 or len(h4) < 60:
        return None

    closes1 = [float(row[4]) for row in h1]
    closes4 = [float(row[4]) for row in h4]
    e20_4, e50_4 = ema(closes4, 20), ema(closes4, 50)
    e20_1, e50_1 = ema(closes1, 20), ema(closes1, 50)

    if not all((e20_4, e50_4, e20_1, e50_1)):
        return None

    price = closes1[-1]
    previous = closes1[-2]
    momentum = rsi(closes1)
    volatility = atr(h1)

    long_trend = e20_4[-1] > e50_4[-1] and e20_4[-1] > e20_4[-2]
    short_trend = e20_4[-1] < e50_4[-1] and e20_4[-1] < e20_4[-2]
    long_cross = previous <= e20_1[-2] and price > e20_1[-1]
    short_cross = previous >= e20_1[-2] and price < e20_1[-1]

    direction = None
    if long_trend and long_cross and 45 <= momentum <= 68 and price > e50_1[-1]:
        direction = "LONG"
    elif short_trend and short_cross and 32 <= momentum <= 55 and price < e50_1[-1]:
        direction = "SHORT"

    if not direction or volatility <= 0:
        return None

    distance = 1.5 * volatility
    if direction == "LONG":
        stop = price - distance
        target1 = price + 2 * distance
        target2 = price + 3 * distance
    else:
        stop = price + distance
        target1 = price - 2 * distance
        target2 = price - 3 * distance

    notional = RISK_USD * price / distance
    candle_time = str(h1[-1][0])

    return {
        "pair": name, "direction": direction, "entry": price,
        "stop": stop, "target1": target1, "target2": target2,
        "notional": notional, "rsi": momentum, "candle": candle_time
    }

def send_telegram(message):
    token = os.environ["TG_TOKEN"]
    chat_id = os.environ["TG_CHAT_ID"]
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = urllib.parse.urlencode({
        "chat_id": chat_id, "text": message
    }).encode()
    req = urllib.request.Request(url, data=body)
    with urllib.request.urlopen(req, timeout=25) as response:
        result = json.loads(response.read().decode())
    if not result.get("ok"):
        raise RuntimeError("Telegram delivery failed")

def main():
    state_file = Path("state.json")
    try:
        state = json.loads(state_file.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        state = {}

    signals = []
    for _, pair, name in top_pairs():
        try:
            signal = analyse(pair, name)
            if signal:
                key = signal["pair"] + "_" + signal["direction"]
                if state.get(key) != signal["candle"]:
                    signals.append(signal)
                    state[key] = signal["candle"]
            time.sleep(1)
        except Exception as error:
            print(f"Skipped {name}: {error}")

    for s in signals:
        message = (
            f"CRYPTO SIGNAL — {s['direction']}\n"
            f"Pair: {s['pair']}\n"
            f"Entry reference: {s['entry']:.6g}\n"
            f"Stop-loss: {s['stop']:.6g}\n"
            f"Target 1: {s['target1']:.6g}\n"
            f"Target 2: {s['target2']:.6g}\n"
            f"Illustrative position notional: ${s['notional']:.2f}\n"
            f"RSI: {s['rsi']:.1f}\n"
            f"Risk assumption: ${RISK_USD:.2f}\n"
            "Check price and risk before any manual trade. Not an order."
        )
        send_telegram(message)
        print(message)

    state_file.write_text(json.dumps(state, indent=2))
    print(f"Scan complete. New signals: {len(signals)}")

if __name__ == "__main__":
    main()
