"""Candle-board observations from established, transparent technical methods.

These are independent strategy readings, not trade alerts or a blended score.
All calculations use completed OHLCV candles only.
"""
from __future__ import annotations
from math import sqrt


def ema(values, period):
    if len(values) < period:
        return []
    alpha = 2.0 / (period + 1.0)
    out = [None] * (period - 1)
    current = sum(values[:period]) / period
    out.append(current)
    for value in values[period:]:
        current = alpha * value + (1 - alpha) * current
        out.append(current)
    return out


def rsi(values, period=14):
    if len(values) <= period:
        return None
    changes = [values[i] - values[i-1] for i in range(1, len(values))]
    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]
    ag, al = sum(gains[:period])/period, sum(losses[:period])/period
    for i in range(period, len(changes)):
        ag = (ag*(period-1)+gains[i])/period
        al = (al*(period-1)+losses[i])/period
    if al == 0 and ag == 0:
        return 50.0
    if al == 0:
        return 100.0
    if ag == 0:
        return 0.0
    return 100 - 100/(1 + ag/al)


def macd(values):
    fast, slow = ema(values, 12), ema(values, 26)
    if not fast or not slow:
        return None
    line = [None if a is None or b is None else a-b for a,b in zip(fast,slow)]
    valid = [x for x in line if x is not None]
    sig = ema(valid, 9)
    if len(valid) < 10 or not sig:
        return None
    return {"line": valid[-1], "signal": sig[-1],
            "histogram": valid[-1]-sig[-1],
            "histogram_prev": valid[-2]-sig[-2]}


def bollinger(values, period=20, deviations=2.0):
    if len(values) < period:
        return None
    window = values[-period:]
    mid = sum(window)/period
    sd = sqrt(sum((x-mid)**2 for x in window)/period)
    return {"lower": mid-deviations*sd, "middle": mid,
            "upper": mid+deviations*sd, "stddev": sd}


def rolling_vwap(bars, period=24):
    if len(bars) < period:
        return None
    window = bars[-period:]
    volume = sum(x["volume"] for x in window)
    if volume <= 0:
        return None
    return sum(((x["high"]+x["low"]+x["close"])/3)*x["volume"]
               for x in window)/volume


def adx(bars, period=14):
    if len(bars) < period*2+1:
        return None
    tr, plus, minus = [], [], []
    for i in range(1,len(bars)):
        cur, prev = bars[i], bars[i-1]
        up, down = cur["high"]-prev["high"], prev["low"]-cur["low"]
        plus.append(max(up,0) if up>down else 0)
        minus.append(max(down,0) if down>up else 0)
        tr.append(max(cur["high"]-cur["low"],abs(cur["high"]-prev["close"]),
                      abs(cur["low"]-prev["close"])))
    dx=[]
    for end in range(period-1,len(tr)):
        t=sum(tr[end-period+1:end+1])
        if t<=0:
            dx.append(0.0); continue
        p=100*sum(plus[end-period+1:end+1])/t
        m=100*sum(minus[end-period+1:end+1])/t
        dx.append(100*abs(p-m)/(p+m) if p+m else 0.0)
    if len(dx)<period:
        return None
    value=sum(dx[:period])/period
    for x in dx[period:]:
        value=(value*(period-1)+x)/period
    return value


def candle_pattern(previous, current):
    p_body=abs(previous["close"]-previous["open"])
    c_body=abs(current["close"]-current["open"])
    bullish = current["close"]>current["open"]
    bearish = current["close"]<current["open"]
    prev_bear=previous["close"]<previous["open"]
    prev_bull=previous["close"]>previous["open"]
    if bullish and prev_bear and current["open"]<=previous["close"] and current["close"]>=previous["open"]:
        return "bullish_engulfing"
    if bearish and prev_bull and current["open"]>=previous["close"] and current["close"]<=previous["open"]:
        return "bearish_engulfing"
    rng=current["high"]-current["low"]
    if rng>0:
        upper=current["high"]-max(current["open"],current["close"])
        lower=min(current["open"],current["close"])-current["low"]
        if lower>=2*max(c_body,1e-12) and upper<=rng*0.2:
            return "bullish_pin_bar"
        if upper>=2*max(c_body,1e-12) and lower<=rng*0.2:
            return "bearish_pin_bar"
    return "none"


def candle_board(bars):
    """Return separate strategy readings for the latest fully closed candle."""
    if len(bars)<55:
        return None
    closes=[b["close"] for b in bars]
    last, prev=bars[-1],bars[-2]
    e20,e50=ema(closes,20),ema(closes,50)
    r=rsi(closes)
    m=macd(closes)
    bb=bollinger(closes)
    vw=rolling_vwap(bars)
    strength=adx(bars)
    prior=bars[-21:-1]
    high=max(x["high"] for x in prior)
    low=min(x["low"] for x in prior)
    close=last["close"]
    readings={}
    readings["ema_trend"]={"bias":"LONG" if close>e20[-1] and e20[-1]>e50[-1] else "SHORT" if close<e20[-1] and e20[-1]<e50[-1] else "NEUTRAL",
        "detail":"EMA20/EMA50 alignment"}
    readings["macd_momentum"]={"bias":"LONG" if m and m["histogram"]>0 and m["histogram"]>m["histogram_prev"] else "SHORT" if m and m["histogram"]<0 and m["histogram"]<m["histogram_prev"] else "NEUTRAL",
        "detail":"MACD histogram direction and acceleration"}
    readings["bollinger_reversion"]={"bias":"LONG" if bb and close<bb["lower"] else "SHORT" if bb and close>bb["upper"] else "NEUTRAL",
        "detail":"Close outside 20-period, 2-standard-deviation band"}
    readings["donchian_breakout"]={"bias":"LONG" if close>high else "SHORT" if close<low else "NEUTRAL",
        "detail":"Close outside previous 20-candle range"}
    readings["vwap_location"]={"bias":"LONG" if vw and close>vw else "SHORT" if vw and close<vw else "NEUTRAL",
        "detail":"Close relative to rolling 24-candle VWAP"}
    readings["rsi_extremes"]={"bias":"LONG" if r is not None and r<30 else "SHORT" if r is not None and r>70 else "NEUTRAL",
        "detail":"RSI14 extreme; contrarian interpretation"}
    readings["adx_trend_strength"]={"bias":"UNKNOWN" if strength is None else "TRENDING" if strength>=25 else "RANGING",
        "detail":"ADX14 regime reading; direction supplied by EMA trend"}
    readings["candlestick_pattern"]={"bias":"LONG" if candle_pattern(prev,last) in ("bullish_engulfing","bullish_pin_bar") else "SHORT" if candle_pattern(prev,last) in ("bearish_engulfing","bearish_pin_bar") else "NEUTRAL",
        "detail":candle_pattern(prev,last)}
    return {"candle_time":last["time"],"close":close,"rsi14":r,
        "adx14":strength,"macd":m,"bollinger":bb,"rolling_vwap24":vw,
        "readings":readings}
