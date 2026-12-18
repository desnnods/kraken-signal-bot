"""Pure shared A.T.L.A.S. calculations; no strategy parameters or order logic."""
from __future__ import annotations

def ema(values, period):
    if len(values) < period:
        return []
    alpha = 2.0 / (period + 1.0)
    out = [None] * (period - 1)
    current = sum(values[:period]) / period
    out.append(current)
    for value in values[period:]:
        current = alpha * value + (1.0 - alpha) * current
        out.append(current)
    return out

def ema_padded(values, period):
    # Historical/challenge call sites intentionally expect a full padded array.
    return ema(values, period) if len(values) >= period else [None] * len(values)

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
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)

def atr(bars, period=14):
    if len(bars) <= period:
        return None
    ranges = []
    for i in range(1, len(bars)):
        cur, prev = bars[i], bars[i - 1]
        ranges.append(max(cur["high"] - cur["low"],
                          abs(cur["high"] - prev["close"]),
                          abs(cur["low"] - prev["close"])))
    value = sum(ranges[:period]) / period
    for item in ranges[period:]:
        value = (value * (period - 1) + item) / period
    return value

def stop_fill_price(direction, candle_open, stop):
    """Adverse stop gaps fill at the candle open, not the stop level."""
    if direction == "LONG" and candle_open < stop:
        return candle_open
    if direction == "SHORT" and candle_open > stop:
        return candle_open
    return stop
