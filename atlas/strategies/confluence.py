"""Independent five-factor confluence research (closed hourly Kraken candles).

Inspired by the published MIT-licensed roan-maverick/Opus-5.6-Trader
specification, not a port or LLM predictor. Fixed rules, research only.
4h confirmation is built locally from complete UTC-aligned hourly groups.
"""
from collections import defaultdict
from math import isfinite
from atlas.indicators import ema, rsi, atr
from atlas.intelligence.candles import macd

STRATEGY = "confluence_v1"
THRESHOLD = 70
FACTORS = ("trend", "momentum", "strength", "volume", "higher_timeframe")


def valid_bars(bars):
    """Reject gaps, duplicate candles, malformed prices, or insufficient warmup."""
    if len(bars) < 201:
        return False
    try:
        for i, b in enumerate(bars):
            t = b["time"]
            o, h, l, c, v = (b[k] for k in ("open", "high", "low", "close", "volume"))
            if (not all(isfinite(x) for x in (t,o,h,l,c,v)) or t % 3600
                    or (i and t != bars[i-1]["time"] + 3600)
                    or not 0 < l <= min(o,c) <= max(o,c) <= h or v < 0):
                return False
        return True
    except (TypeError, KeyError, ValueError, OverflowError):
        return False


def higher_timeframe(bars):
    groups = defaultdict(list)
    for b in bars:
        groups[int(b["time"]) // 14400 * 14400].append(b)
    closed = [rows[-1]["close"] for start, rows in sorted(groups.items())
              if [b["time"] for b in rows] == [start+i*3600 for i in range(4)]]
    if len(closed) < 50:
        return None
    average = ema(closed, 50)[-1]
    return "UP" if closed[-1] > average else "DOWN" if closed[-1] < average else "FLAT"


def directional_strength(bars, period=14):
    """Wilder smoothing of true range, directional movement and DX."""
    tr, p, m = [], [], []
    for prev, b in zip(bars, bars[1:]):
        up, down = b["high"] - prev["high"], prev["low"] - b["low"]
        tr.append(max(b["high"]-b["low"], abs(b["high"]-prev["close"]), abs(b["low"]-prev["close"])))
        p.append(max(0, up) if up > down else 0)
        m.append(max(0, down) if down > up else 0)
    if len(tr) < 2*period:
        return None
    t, plus, minus = [sum(x[:period])/period for x in (tr,p,m)]
    dx, atr_series = [], []
    for i in range(period-1, len(tr)):
        if i >= period:
            t, plus, minus = [(old*(period-1)+seq[i])/period for old,seq in ((t,tr),(plus,p),(minus,m))]
        dp, dm = (100*plus/t,100*minus/t) if t else (0,0)
        dx.append(100*abs(dp-dm)/(dp+dm) if dp+dm else 0)
        atr_series.append(t)
    adx = sum(dx[:period])/period
    for value in dx[period:]:
        adx = (adx*(period-1)+value)/period
    recent = atr_series[-100:]
    percentile = 100*(sum(x < recent[-1] for x in recent) + .5*sum(x == recent[-1] for x in recent))/len(recent)
    return dp, dm, adx, percentile


def snapshot(bars):
    if not valid_bars(bars):
        return None
    htf = higher_timeframe(bars)
    if htf is None:
        return None
    closes = [b["close"] for b in bars]
    e20,e50,e200 = (ema(closes,n) for n in (20,50,200))
    if e200[-6] is None:
        return None
    r, mac, strength, volatility = rsi(closes), macd(closes), directional_strength(bars), atr(bars)
    if mac is None or strength is None or not volatility:
        return None
    dp,dm,adx,percentile = strength
    close = closes[-1]
    regime = ("HIGH_VOLATILITY" if percentile >= 90 else
              "TREND_UP" if close > e200[-1] > e200[-6] and adx >= 20 else
              "TREND_DOWN" if close < e200[-1] < e200[-6] and adx >= 20 else "RANGE")
    avg = sum(b["volume"] for b in bars[-20:])/20
    rel = bars[-1]["volume"]/avg if avg else 0
    out = {"regime":regime,"htf":htf,"atr":volatility,"atr_percentile":percentile}
    for side, sign in (("LONG",1),("SHORT",-1)):
        direction = lambda a,b: sign*(a-b)>0
        extreme = r >= 75 if sign == 1 else r <= 25
        di = direction(dp,dm)
        candle = direction(close,bars[-1]["open"])
        scores = {
            "trend": 7*direction(e20[-1],e50[-1])+7*direction(e50[-1],e200[-1])+6*direction(close,e20[-1]),
            "momentum": (4 if extreme else 10) * direction(r,50) + 5*direction(mac["histogram"],0) + 5*direction(mac["histogram"],mac["histogram_prev"]),
            "strength": 10*di + 10*(di and adx >= 20),
            "volume": (20 if rel >= 1.5 else 12 if rel >= 1 else 6) if candle and avg else 0,
            "higher_timeframe": 20 if htf == ("UP" if sign == 1 else "DOWN") else 10 if htf == "FLAT" else 0,
        }
        out[side] = {"score":sum(scores.values()),"factors":scores}
    return out


def evaluate(bars, observed_epoch):
    """Return one point-in-time evaluation; stale/unclosed inputs are rejected."""
    if not bars or not isfinite(observed_epoch):
        return None
    end = bars[-1]["time"] + 3600
    if not end <= observed_epoch < end + 3600:
        return None
    current, previous = snapshot(bars), snapshot(bars[:-1])
    if current is None or previous is None:
        return None
    candidates = [s for s, opposite in (("LONG","TREND_DOWN"),("SHORT","TREND_UP"))
                  if previous[s]["score"] < THRESHOLD <= current[s]["score"]
                  and current["regime"] not in (opposite,"HIGH_VOLATILITY")]
    return {"version":1,"candle_time":bars[-1]["time"],"regime":current["regime"],
            "htf":current["htf"], "atr_percentile":current["atr_percentile"],
            "LONG":current["LONG"],"SHORT":current["SHORT"],
            "previous_long":previous["LONG"]["score"],"previous_short":previous["SHORT"]["score"],
            "decision":candidates[0] if len(candidates)==1 else "WAIT"}
