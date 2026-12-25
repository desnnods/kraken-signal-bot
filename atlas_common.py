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

def _rsi_averages(values, period):
    if len(values) <= period:
        return
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(x, 0.0) for x in changes]
    losses = [max(-x, 0.0) for x in changes]
    ag = sum(gains[:period]) / period
    al = sum(losses[:period]) / period
    yield ag, al
    for i in range(period, len(changes)):
        ag = (ag * (period - 1) + gains[i]) / period
        al = (al * (period - 1) + losses[i]) / period
        yield ag, al

def _rsi_value(ag, al, flat_value):
    if al == 0:
        return flat_value if ag == 0 else 100.0
    if ag == 0:
        return 0.0
    return 100.0 - 100.0 / (1.0 + ag / al)

def rsi(values, period=14):
    latest = None
    for latest in _rsi_averages(values, period):
        pass
    return None if latest is None else _rsi_value(*latest, 50.0)

def rsi_series(values, period=14, *, flat_value=50.0):
    """Causal Wilder RSI series; explicit legacy flat-price compatibility."""
    out = [None] * len(values)
    for i, (ag, al) in enumerate(_rsi_averages(values, period), period):
        out[i] = _rsi_value(ag, al, flat_value)
    return out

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
