#!/usr/bin/env python3
"""Offline Kraken Funded research. Public historical data only; no order execution."""
from __future__ import annotations
import argparse, csv, json, statistics, sys
from collections import defaultdict, deque
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

# Conservative paper execution model: 4 bps spread + 2 bps slippage per side.
# No separate commission is assumed in this funded-style research model.
SPREAD_PER_SIDE = 0.0004
SLIPPAGE_PER_SIDE = 0.0002
EXECUTION_COST_PER_SIDE = SPREAD_PER_SIDE + SLIPPAGE_PER_SIDE
RISK_USD = 10.0
MAX_NOTIONAL_USD = 1000.0
INITIAL_EQUITY = 10000.0
MAX_PORTFOLIO_POSITIONS = 3
BAR_SECONDS = 900
COMMISSION_SENSITIVITY_BPS = (0, 5, 10, 26)
MOMENTUM_VARIANTS = {
    # Stricter research candidate retained as a separate benchmark.
    "momentum_volume": {
        "breakout_lookback": 55,
        "adx_min": 25.0,
        "relative_volume_min": 1.20,
        "max_holding_bars": 96,
    },
    # Exact entry/exit thresholds used by challenge_paper.py at this revision.
    "momentum_volume_live": {
        "breakout_lookback": 20,
        "adx_min": 18.0,
        "relative_volume_min": 1.05,
        "max_holding_bars": 96,
    },
}


def holding_window_end(strategy: str, entry_index: int, bar_count: int) -> int:
    """Return the exclusive exit-window end; None means hold until sample end."""
    params = MOMENTUM_VARIANTS.get(strategy)
    max_bars = params.get("max_holding_bars") if params else 96
    # The entry candle is index entry_index; the live 96h timer expires
    # on the candle whose timestamp is entry_time + 96 hours. Include it.
    return bar_count if max_bars is None else min(bar_count, entry_index + max_bars + 1)


def execution_price(price: float, direction: str, side: str) -> float:
    """Apply adverse spread and slippage to a long/short entry or exit."""
    if price <= 0:
        raise ValueError("execution price must be positive")
    if direction not in ("LONG", "SHORT"):
        raise ValueError("direction must be LONG or SHORT")
    if side == "entry":
        factor = 1 + EXECUTION_COST_PER_SIDE if direction == "LONG" else 1 - EXECUTION_COST_PER_SIDE
    elif side == "exit":
        factor = 1 - EXECUTION_COST_PER_SIDE if direction == "LONG" else 1 + EXECUTION_COST_PER_SIDE
    else:
        raise ValueError("side must be entry or exit")
    return price * factor


def stop_fill_price(direction: str, candle_open: float, stop: float) -> float:
    """Model adverse gaps through stops at the candle open, not the stop level."""
    if direction == "LONG" and candle_open < stop:
        return candle_open
    if direction == "SHORT" and candle_open > stop:
        return candle_open
    return stop


@dataclass
class Candle:
    time:int; open:float; high:float; low:float; close:float; volume:float; trades:float=0.0
@dataclass
class Trade:
    strategy:str; pair:str; direction:str; entry_time:int; exit_time:int
    entry:float; exit:float; stop:float; target:float; quantity:float
    gross_pnl:float; fees:float; net_pnl:float; exit_reason:str; split:str

def walk_forward_windows(start_time: int, end_time: int, folds: int = 4,
                          warmup_fraction: float = 0.5) -> list[tuple[int, int]]:
    """Create chronological fixed-parameter forward folds after an initial warm-up."""
    if folds < 1 or end_time <= start_time or not 0 < warmup_fraction < 1:
        raise ValueError("invalid walk-forward window configuration")
    warmup_end = start_time + int((end_time - start_time) * warmup_fraction)
    test_span = end_time - warmup_end
    if test_span < folds:
        raise ValueError("test period is too short for the requested fold count")
    return [
        (warmup_end + (test_span * i) // folds,
         warmup_end + (test_span * (i + 1)) // folds)
        for i in range(folds)
    ]


def walk_forward_metrics(
    trades: Iterable[Trade],
    windows: list[tuple[int, int]],
    commission_bps_per_side: float = 0.0,
) -> list[dict]:
    """Score fixed-parameter forward slices with optional per-side commission."""
    trades = list(trades)
    return [
        {"fold": i + 1, "start_time": start, "end_time": end,
         **metrics(
             (t for t in trades if start <= t.entry_time < end),
             commission_bps_per_side=commission_bps_per_side,
         )}
        for i, (start, end) in enumerate(windows)
    ]


def load_ohlcvt(path:Path)->list[Candle]:
    rows={}
    with path.open("r",newline="") as h:
        for row in csv.reader(h):
            if not row or len(row)<6: continue
            try:
                t=int(float(row[0])); c=Candle(t,*(float(x) for x in row[1:6]),float(row[6]) if len(row)>6 else 0.0)
            except (ValueError,TypeError): continue
            if min(c.open,c.high,c.low,c.close)<=0 or c.high<max(c.open,c.close,c.low) or c.low>min(c.open,c.close,c.high): continue
            rows[t]=c
    return [rows[t] for t in sorted(rows)]

def resample(candles:list[Candle],width:int)->list[Candle]:
    buckets=defaultdict(list)
    for c in candles: buckets[(c.time//width)*width].append(c)
    out=[]; expected=width//BAR_SECONDS
    for start,g in sorted(buckets.items()):
        g.sort(key=lambda x:x.time)
        if len(g)!=expected or any(g[i].time-g[i-1].time!=BAR_SECONDS for i in range(1,len(g))): continue
        if g[0].time!=start or g[-1].time!=start+width-BAR_SECONDS: continue
        out.append(Candle(start,g[0].open,max(x.high for x in g),min(x.low for x in g),g[-1].close,sum(x.volume for x in g),sum(x.trades for x in g)))
    return out

def ema(v:list[float],p:int):
    o=[None]*len(v)
    if len(v)<p:return o
    x=sum(v[:p])/p;o[p-1]=x;a=2/(p+1)
    for i in range(p,len(v)): x=v[i]*a+x*(1-a);o[i]=x
    return o

def rsi(v:list[float],p:int=14):
    o=[None]*len(v)
    if len(v)<=p:return o
    d=[v[i]-v[i-1] for i in range(1,len(v))]
    gains=[max(x,0) for x in d]; losses=[max(-x,0) for x in d]
    ag=sum(gains[:p])/p;al=sum(losses[:p])/p
    o[p]=100.0 if al==0 else 100-100/(1+ag/al)
    for i in range(p+1,len(v)):
        ag=(ag*(p-1)+gains[i-1])/p;al=(al*(p-1)+losses[i-1])/p
        o[i]=100.0 if al==0 else 0.0 if ag==0 else 100-100/(1+ag/al)
    return o

def atr(cs:list[Candle],p:int=14):
    o=[None]*len(cs)
    if len(cs)<=p:return o
    tr=[cs[0].high-cs[0].low]
    for i in range(1,len(cs)):
        prev=cs[i-1].close;c=cs[i]
        tr.append(max(c.high-c.low,abs(c.high-prev),abs(c.low-prev)))
    x=sum(tr[1:p+1])/p;o[p]=x
    for i in range(p+1,len(cs)):x=(x*(p-1)+tr[i])/p;o[i]=x
    return o

def adx(cs:list[Candle],p:int=14):
    n=len(cs);o=[None]*n
    if n<p*2+2:return o
    tr=[0.0]*n;plus=[0.0]*n;minus=[0.0]*n
    for i in range(1,n):
        up=cs[i].high-cs[i-1].high;dn=cs[i-1].low-cs[i].low
        plus[i]=up if up>dn and up>0 else 0.0;minus[i]=dn if dn>up and dn>0 else 0.0
        tr[i]=max(cs[i].high-cs[i].low,abs(cs[i].high-cs[i-1].close),abs(cs[i].low-cs[i-1].close))
    st=sum(tr[1:p+1]);sp=sum(plus[1:p+1]);sm=sum(minus[1:p+1]);dx=[None]*n
    for i in range(p,n):
        if i>p:st=st-st/p+tr[i];sp=sp-sp/p+plus[i];sm=sm-sm/p+minus[i]
        pi=100*sp/st if st else 0;mi=100*sm/st if st else 0
        dx[i]=100*abs(pi-mi)/(pi+mi) if pi+mi else 0
    first=2*p-1
    if first<n:
        vals=[x for x in dx[p:first+1] if x is not None]
        if len(vals)==p:
            o[first]=sum(vals)/p
            for i in range(first+1,n):o[i]=(o[i-1]*(p-1)+(dx[i] or 0))/p
    return o

def align_last(bars,vals,timestamp):
    target=timestamp-4*3600;lo=0;hi=len(bars)
    while lo<hi:
        mid=(lo+hi)//2
        if bars[mid].time<=target:lo=mid+1
        else:hi=mid
    idx=lo-1
    while idx>=0 and vals[idx] is None:idx-=1
    return (vals[idx],idx) if idx>=0 else (None,None)

def rolling_high(cs,end,n):return max(c.high for c in cs[end-n:end])
def rolling_low(cs,end,n):return min(c.low for c in cs[end-n:end])

def signal_for(strategy,i,h1,h4,e20,e50,e200_4,e50_4,rs,ats,adxv):
    c=h1[i]
    if ats[i] is None or ats[i]<=0 or rs[i] is None:return None
    e200,idx=align_last(h4,e200_4,c.time+3600);e50h4,_=align_last(h4,e50_4,c.time+3600)
    if e200 is None or e50h4 is None or idx is None:return None
    close=c.close;a=ats[i];side=None;stop_dist=1.8*a;target_dist=2.7*a
    up=h4[idx].close>e200 and e50h4>e200;dn=h4[idx].close<e200 and e50h4<e200
    if strategy=="breakout":
        if i<21 or e50[i] is None:return None
        hi=rolling_high(h1,i,20);lo=rolling_low(h1,i,20)
        if up and close>hi and adxv[i] is not None and adxv[i]>=20:side="LONG"
        elif dn and close<lo and adxv[i] is not None and adxv[i]>=20:side="SHORT"
    elif strategy=="pullback":
        if i<3 or e20[i] is None or e50[i] is None or e20[i-1] is None:return None
        if up and close>e20[i] and e20[i]>e50[i] and rs[i]>48 and rs[i-1]<=48:side="LONG"
        elif dn and close<e20[i] and e20[i]<e50[i] and rs[i]<52 and rs[i-1]>=52:side="SHORT"
    elif strategy=="mean_reversion":
        if i<20 or adxv[i] is None or adxv[i]>=22:return None
        w=[x.close for x in h1[i-19:i+1]];mid=sum(w)/20;sd=statistics.pstdev(w)
        if sd==0:return None
        if close<mid-2*sd and rs[i]<=28:side="LONG"
        elif close>mid+2*sd and rs[i]>=72:side="SHORT"
        if side:stop_dist=1.5*a;target_dist=max(abs(mid-close),0.8*a)
    elif strategy in MOMENTUM_VARIANTS:
        # Keep the stricter benchmark and the live shadow parameters separate.
        params = MOMENTUM_VARIANTS[strategy]
        lookback = params["breakout_lookback"]
        if i < lookback + 1 or adxv[i] is None or adxv[i] < params["adx_min"]:
            return None
        hi = rolling_high(h1, i, lookback)
        lo = rolling_low(h1, i, lookback)
        avgvol = statistics.mean(x.volume for x in h1[i-20:i])
        vol_ok = avgvol > 0 and c.volume >= params["relative_volume_min"] * avgvol
        if up and close > hi and vol_ok:
            side = "LONG"
        elif dn and close < lo and vol_ok:
            side = "SHORT"
        stop_dist = 2.0 * a
        target_dist = 5.0 * a
    if not side or stop_dist<=0 or stop_dist>=close*0.12:return None
    stop=close-stop_dist if side=="LONG" else close+stop_dist
    target=close+target_dist if side=="LONG" else close-target_dist
    return side,stop,target,close

def run_pair(pair,m15,strategy,split_time):
    h1=resample(m15,3600);h4=resample(m15,14400)
    if len(h1)<500 or len(h4)<210:return []
    closes=[c.close for c in h1];e20=ema(closes,20);e50=ema(closes,50)
    rs=rsi(closes);ats=atr(h1);adxv=adx(h1);c4=[c.close for c in h4]
    e50_4=ema(c4,50);e200_4=ema(c4,200);trades=[];i=250
    while i<len(h1)-2:
        sig=signal_for(strategy,i,h1,h4,e20,e50,e200_4,e50_4,rs,ats,adxv)
        if not sig:i+=1;continue
        direction,signal_stop,signal_target,_=sig;entrybar=h1[i+1]
        entry=execution_price(entrybar.open,direction,"entry")
        unitrisk=abs(entry-signal_stop)
        if unitrisk<=0 or (direction=="LONG" and entry<=signal_stop) or (direction=="SHORT" and entry>=signal_stop):i+=1;continue
        qty=min(RISK_USD/unitrisk,MAX_NOTIONAL_USD/entry)
        stop=entry-unitrisk if direction=="LONG" else entry+unitrisk
        reward=abs(signal_target-h1[i].close);target=entry+reward if direction=="LONG" else entry-reward
        result = None
        entry_index = i + 1
        last = holding_window_end(strategy, entry_index, len(h1))
        for j in range(entry_index, last):
            b = h1[j]
            sh, th = ((b.low <= stop, b.high >= target) if direction == "LONG"
                      else (b.high >= stop, b.low <= target))
            if sh:
                result = (stop_fill_price(direction, b.open, stop), b.time, "STOP")
                break
            if th:
                result = (target, b.time, "TARGET")
                break
        if result is None:
            j = last - 1
            exit_reason = "END_OF_DATA" if (
                strategy in MOMENTUM_VARIANTS
                and MOMENTUM_VARIANTS[strategy]["max_holding_bars"] is None
            ) else "TIME"
            result = (h1[j].close, h1[j].time, exit_reason)
        raw,xt,reason=result
        exitp=execution_price(raw,direction,"exit")
        sign=1 if direction=="LONG" else -1;gross=(exitp-entry)*qty*sign
        # Spread and slippage are embedded in entry/exit prices; no commission charged.
        label="OOS" if split_time and entrybar.time>=split_time else "IS"
        trades.append(Trade(strategy,pair,direction,entrybar.time,xt,entry,exitp,stop,target,qty,gross,0.0,gross,reason,label))
        while i<len(h1) and h1[i].time<=xt:i+=1
    return trades

def metrics(
    trades: Iterable[Trade],
    commission_bps_per_side: float = 0.0,
) -> dict:
    """Calculate trade metrics after optional commission on entry and exit notional."""
    if commission_bps_per_side < 0:
        raise ValueError("commission_bps_per_side cannot be negative")
    ts = list(trades)
    if not ts:
        return {
            "trades": 0, "wins": 0, "win_rate_pct": 0.0,
            "net_pnl_usd": 0.0, "profit_factor": None,
            "expectancy_usd": 0.0, "max_drawdown_pct": 0.0,
        }

    commission_rate = commission_bps_per_side / 10_000.0
    pnl_by_trade = {
        id(t): t.net_pnl - commission_rate * (
            t.entry * t.quantity + t.exit * t.quantity
        )
        for t in ts
    }
    p = [pnl_by_trade[id(t)] for t in ts]
    wins = [x for x in p if x > 0]
    losses = [x for x in p if x <= 0]
    gross_wins = sum(wins)
    gross_losses = -sum(losses)
    equity = INITIAL_EQUITY
    peak = equity
    drawdown = 0.0
    for trade in sorted(ts, key=lambda x: (x.exit_time, x.pair)):
        equity += pnl_by_trade[id(trade)]
        peak = max(peak, equity)
        drawdown = max(
            drawdown,
            (peak - equity) / peak * 100 if peak > 0 else 0.0,
        )
    return {
        "trades": len(ts),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(100 * len(wins) / len(ts), 2),
        "net_pnl_usd": round(sum(p), 2),
        "profit_factor": round(gross_wins / gross_losses, 3) if gross_losses else None,
        "expectancy_usd": round(statistics.mean(p), 3),
        "avg_win_usd": round(statistics.mean(wins), 3) if wins else 0.0,
        "avg_loss_usd": round(statistics.mean(losses), 3) if losses else 0.0,
        "max_drawdown_pct": round(drawdown, 2),
    }

def portfolio_filter(trades):
    # Shared account simulation: at most 3 simultaneous positions, each sized to $10 stop-risk.
    accepted=[];active=[]
    for t in sorted(trades,key=lambda x:(x.entry_time,x.pair)):
        active=[x for x in active if x.exit_time>t.entry_time]
        if len(active)>=MAX_PORTFOLIO_POSITIONS:continue
        accepted.append(t);active.append(t)
    return accepted

def discover_files(d):
    return sorted(p for p in d.rglob("*.csv") if p.stem.endswith(("_15","-15")) or p.stem.endswith("15"))



def daily_rs_donchian(closes: list[float], lookbacks=(5, 10, 20, 30, 60, 90)) -> float:
    """Match the live daily multi-lookback Donchian state score."""
    active_count = 0
    for lookback in lookbacks:
        active = False
        stop = None
        for i in range(lookback, len(closes)):
            previous = closes[i-lookback:i]
            upper, lower = max(previous), min(previous)
            midpoint = (upper + lower) / 2.0
            if active:
                stop = max(stop, midpoint)
                if closes[i] <= stop:
                    active, stop = False, None
            if not active and closes[i] >= upper:
                active, stop = True, midpoint
        active_count += int(active)
    return active_count / len(lookbacks)


def daily_rs_donchian_series(
    closes: list[float],
    lookbacks: tuple[int, ...] = (5, 10, 20, 30, 60, 90),
) -> list[float]:
    """Compute the live multi-lookback Donchian state score at every close in O(n*k).

    Monotonic deques keep the prior-window high and low without rescanning each
    lookback window. The state transition is identical to daily_rs_donchian().
    """
    if not lookbacks or any(period < 1 for period in lookbacks):
        raise ValueError("lookbacks must contain positive periods")
    active_counts = [0] * len(closes)
    for lookback in lookbacks:
        max_queue: deque[int] = deque()
        min_queue: deque[int] = deque()
        active = False
        stop = None
        for i, close in enumerate(closes):
            added = i - 1
            if added >= 0:
                while max_queue and closes[max_queue[-1]] <= closes[added]:
                    max_queue.pop()
                max_queue.append(added)
                while min_queue and closes[min_queue[-1]] >= closes[added]:
                    min_queue.pop()
                min_queue.append(added)
            left = i - lookback
            while max_queue and max_queue[0] < left:
                max_queue.popleft()
            while min_queue and min_queue[0] < left:
                min_queue.popleft()
            if i < lookback:
                continue
            upper = closes[max_queue[0]]
            lower = closes[min_queue[0]]
            midpoint = (upper + lower) / 2.0
            if active:
                stop = max(stop, midpoint)
                if close <= stop:
                    active, stop = False, None
            if not active and close >= upper:
                active, stop = True, midpoint
            active_counts[i] += int(active)
    divisor = float(len(lookbacks))
    return [count / divisor for count in active_counts]


def daily_rs_features(bars: list[Candle]) -> dict | None:
    """Historical counterpart of challenge_paper.daily_features."""
    if len(bars) < 91:
        return None
    closes = [b.close for b in bars]
    returns = [closes[i] / closes[i-1] - 1 for i in range(len(closes)-90, len(closes))]
    sigma = statistics.pstdev(returns) * (365 ** 0.5)
    median_dollar_volume = statistics.median(
        b.volume * b.close for b in bars[-31:-1]
    )
    momentum = closes[-1] / closes[-31] - 1
    return {
        "signal": daily_rs_donchian(closes),
        "sigma": sigma,
        "median_volume": median_dollar_volume,
        "momentum": momentum,
    }


def daily_rs_feature_series(bars: list[Candle]) -> list[dict | None]:
    """Precompute live-matched daily features once per market and completed bar."""
    if not bars:
        return []
    closes = [b.close for b in bars]
    signal_series = daily_rs_donchian_series(closes)
    features: list[dict | None] = [None] * len(bars)
    for i in range(90, len(bars)):
        returns = [
            closes[k] / closes[k-1] - 1
            for k in range(i-89, i+1)
        ]
        sigma = statistics.pstdev(returns) * (365 ** 0.5)
        median_dollar_volume = statistics.median(
            b.volume * b.close for b in bars[i-30:i]
        )
        features[i] = {
            "signal": signal_series[i],
            "sigma": sigma,
            "median_volume": median_dollar_volume,
            "momentum": closes[i] / closes[i-30] - 1,
        }
    return features


def daily_rs_performance(history: list[dict], start: int | None = None,
                         end: int | None = None) -> dict:
    rows = [x for x in history
            if (start is None or x["time"] >= start)
            and (end is None or x["time"] < end)]
    if len(rows) < 2:
        return {"days": len(rows), "net_pnl_usd": 0.0, "return_pct": 0.0,
                "max_drawdown_pct": 0.0, "sharpe_daily_annualized": 0.0,
                "avg_exposure_pct": 0.0, "avg_positions": 0.0}
    initial = rows[0]["equity"]
    final = rows[-1]["equity"]
    peak = initial
    drawdown = 0.0
    returns = []
    previous = initial
    for row in rows[1:]:
        equity = row["equity"]
        if previous > 0:
            returns.append(equity / previous - 1)
        peak = max(peak, equity)
        if peak > 0:
            drawdown = max(drawdown, (peak-equity)/peak*100)
        previous = equity
    volatility = statistics.pstdev(returns) if len(returns) > 1 else 0.0
    sharpe = (statistics.mean(returns)/volatility*(365**0.5)
              if volatility > 0 else 0.0)
    return {
        "days": len(rows),
        "net_pnl_usd": round(final-initial, 2),
        "return_pct": round((final/initial-1)*100, 3) if initial else 0.0,
        "max_drawdown_pct": round(drawdown, 3),
        "sharpe_daily_annualized": round(sharpe, 3),
        "avg_exposure_pct": round(statistics.mean(x["exposure_pct"] for x in rows), 2),
        "avg_positions": round(statistics.mean(x["positions"] for x in rows), 2),
    }


def rank_daily_rs_candidates(features: list[tuple], mode: str) -> list[tuple]:
    """Keep the legacy momentum ranking isolated from the relative-strength variant."""
    if mode == "independent_strength":
        return sorted(
            features,
            key=lambda x: (
                x[1]["relative_strength"],
                x[1]["momentum"],
                x[1]["median_volume"],
            ),
            reverse=True,
        )
    if mode in ("strict_btc", "btc_risk_scaled"):
        return sorted(
            features,
            key=lambda x: (x[1]["momentum"], x[1]["median_volume"]),
            reverse=True,
        )
    raise ValueError(f"unknown BTC regime mode: {mode}")


def run_daily_rs_research(loaded: list[tuple[str, list[Candle]]],
                          wf_windows: list[tuple[int, int]]) -> dict:
    """Backtest the exact live daily relative-strength/Donchian allocation rules.

    Signals use completed daily closes and trades execute at the following daily
    open. Exposure is capped at 30%, per-market weight at 10%, and costs apply
    to every rebalance dollar. This intentionally avoids same-close fills.
    """
    base_cost = EXECUTION_COST_PER_SIDE
    commission_cases = {}
    daily_by_pair = {
        pair: resample(candles, 86400)
        for pair, candles in loaded
    }
    daily_by_pair = {p: b for p, b in daily_by_pair.items() if len(b) >= 210}
    btc_pair = next((p for p in daily_by_pair
                     if p.upper().startswith(("BTC", "XBT"))), None)
    if not btc_pair:
        return {"error": "BTC daily history unavailable; risk regime cannot be evaluated."}
    btc_bars = daily_by_pair[btc_pair]
    btc_closes = [b.close for b in btc_bars]
    btc_ema50, btc_ema200 = ema(btc_closes, 50), ema(btc_closes, 200)
    indices = {p: {b.time: i for i, b in enumerate(bars)}
               for p, bars in daily_by_pair.items()}
    # Feature construction is the expensive historical step. Cache it once per
    # market so the three regime modes and commission sensitivities reuse exactly
    # the same completed-bar observations rather than recomputing every prefix.
    feature_series_by_pair = {
        pair: daily_rs_feature_series(bars)
        for pair, bars in daily_by_pair.items()
    }
    btc_times = [b.time for b in btc_bars]
    if len(btc_times) < 220:
        return {"error": "Insufficient BTC daily history for EMA200 regime."}
    start_time, end_time = btc_times[0], btc_times[-1] + 86400
    split_time = start_time + int((end_time-start_time)*0.70)

    def simulate(commission_bps: float, mode: str) -> tuple[list[dict], dict]:
        if mode not in ("strict_btc", "btc_risk_scaled", "independent_strength"):
            raise ValueError(f"unknown BTC regime mode: {mode}")
        cash = INITIAL_EQUITY
        positions: dict[str, float] = {}
        last_prices: dict[str, float] = {}
        history = []
        total_cost = turnover = 0.0
        rebalance_orders = 0
        cost_rate = base_cost + commission_bps/10000.0
        blocked_by_btc = 0
        btc_bear_days = 0
        breadth_sum = 0.0
        breadth_days = 0
        for i in range(200, len(btc_bars)-1):
            signal_bar = btc_bars[i]
            next_time = btc_bars[i+1].time
            if next_time != signal_bar.time + 86400:
                continue
            btc_bull = (
                btc_closes[i] > btc_ema200[i]
                or btc_ema50[i] > btc_ema200[i]
            )
            if not btc_bull:
                btc_bear_days += 1
            features = []
            observed = positive = 0
            for pair, bars in daily_by_pair.items():
                j = indices[pair].get(signal_bar.time)
                if j is None or j+1 >= len(bars) or bars[j+1].time != next_time:
                    continue
                f = feature_series_by_pair[pair][j]
                if not f or f["sigma"] <= 0 or f["median_volume"] < 750_000:
                    continue
                observed += 1
                positive += int(f["signal"] > 0)
                if f["signal"] > 0:
                    btc_momentum = (btc_closes[i] / btc_closes[i-30] - 1
                                    if i >= 30 and btc_closes[i-30] else 0.0)
                    f["relative_strength"] = f["momentum"] - btc_momentum
                    features.append((pair, f, bars[j+1]))
            breadth = positive / observed if observed else 0.0
            breadth_sum += breadth
            breadth_days += 1

            if mode == "strict_btc" and not btc_bull:
                blocked_by_btc += len(features)
                selected = []
                risk_multiplier = 1.0
            else:
                features = rank_daily_rs_candidates(features, mode)
                selected = features[:3]
                if mode == "btc_risk_scaled":
                    # BTC changes portfolio risk, not whether an independently
                    # qualifying altcoin is allowed to enter.
                    risk_multiplier = 1.0 if btc_bull else 0.50
                elif mode == "independent_strength":
                    # Broad market participation scales exposure; it never
                    # hard-vetoes a qualifying relative-strength leader.
                    risk_multiplier = 1.0 if breadth >= 0.50 else (
                        0.75 if breadth >= 0.25 else 0.50
                    )
                else:
                    risk_multiplier = 1.0

            weights = {
                pair: min(0.03/f["sigma"], 0.10)*f["signal"]*risk_multiplier
                for pair, f, _ in selected
            }
            total_weight = sum(weights.values())
            if total_weight > 0.30:
                weights = {p: w*0.30/total_weight for p, w in weights.items()}

            next_bars = {}
            for pair, bars in daily_by_pair.items():
                j = indices[pair].get(signal_bar.time)
                if j is not None and j+1 < len(bars) and bars[j+1].time == next_time:
                    next_bars[pair] = bars[j+1]
            for pair in positions:
                if pair not in next_bars:
                    next_bars[pair] = None
            prices_open = {
                p: b.open for p, b in next_bars.items() if b is not None
            }
            equity_open = cash + sum(
                qty*prices_open.get(pair, last_prices.get(pair, 0.0))
                for pair, qty in positions.items()
            )
            current_weights = {
                pair: qty*prices_open.get(pair, last_prices.get(pair, 0.0))/equity_open
                for pair, qty in positions.items()
            } if equity_open > 0 else {}
            adjusted = {}
            for pair in set(positions) | set(weights):
                wanted = weights.get(pair, 0.0)
                old = current_weights.get(pair, 0.0)
                if wanted <= 0:
                    adjusted[pair] = 0.0
                elif old <= 0 or abs(wanted-old)/old >= 0.20:
                    adjusted[pair] = wanted
                else:
                    adjusted[pair] = old
            weights = adjusted
            total_weight = sum(weights.values())
            if total_weight > 0.30:
                weights = {p: w*0.30/total_weight for p, w in weights.items()}

            for pair in set(positions) | set(weights):
                bar = next_bars.get(pair)
                price = bar.open if bar is not None else last_prices.get(pair)
                if not price:
                    continue
                current_value = positions.get(pair, 0.0)*price
                target_value = equity_open*weights.get(pair, 0.0)
                delta = target_value-current_value
                cost = abs(delta)*cost_rate
                if abs(delta) > 1e-8:
                    turnover += abs(delta)
                    total_cost += cost
                    rebalance_orders += 1
                cash -= delta+cost
                new_qty = positions.get(pair, 0.0)+delta/price
                if new_qty > 1e-12:
                    positions[pair] = new_qty
                else:
                    positions.pop(pair, None)

            close_prices = {}
            for pair, qty in positions.items():
                bar = next_bars.get(pair)
                if bar is not None:
                    close_prices[pair] = bar.close
                    last_prices[pair] = bar.close
                else:
                    close_prices[pair] = last_prices.get(pair, 0.0)
            equity_close = cash + sum(
                qty*close_prices.get(pair, 0.0) for pair, qty in positions.items()
            )
            gross_exposure = sum(
                qty*close_prices.get(pair, 0.0) for pair, qty in positions.items()
            )
            history.append({
                "time": next_time, "equity": equity_close,
                "exposure_pct": gross_exposure/equity_close*100 if equity_close else 0.0,
                "positions": len(positions),
            })
        return history, {
            "total_estimated_cost_usd": round(total_cost, 2),
            "turnover_usd": round(turnover, 2),
            "rebalance_orders": rebalance_orders,
            "blocked_candidate_days": blocked_by_btc,
            "btc_bear_days": btc_bear_days,
            "average_market_breadth_pct": round(
                breadth_sum/breadth_days*100, 2
            ) if breadth_days else 0.0,
        }

    def summarize_mode(mode: str) -> dict:
        history, execution = simulate(0.0, mode)
        if not history:
            return {"error": "No aligned daily observations were available."}
        return {
            "execution": execution,
            "portfolio_all": daily_rs_performance(history),
            "portfolio_in_sample": daily_rs_performance(history, end=split_time),
            "portfolio_out_of_sample": daily_rs_performance(history, start=split_time),
            "walk_forward": [
                {"fold": i+1, **daily_rs_performance(history, start=start, end=end)}
                for i, (start, end) in enumerate(wf_windows)
            ],
        }

    modes = ("strict_btc", "btc_risk_scaled", "independent_strength")
    variants = {mode: summarize_mode(mode) for mode in modes}
    if "error" in variants["strict_btc"]:
        return variants["strict_btc"]
    result = {
        "method": "Daily RS/Donchian; completed daily close signal, next daily open execution",
        "markets": sorted(daily_by_pair),
        "btc_regime_variants": variants,
        # Keep the original strict-gate result at the legacy top-level keys.
        "base_execution": variants["strict_btc"]["execution"],
        "portfolio_all": variants["strict_btc"]["portfolio_all"],
        "portfolio_in_sample": variants["strict_btc"]["portfolio_in_sample"],
        "portfolio_out_of_sample": variants["strict_btc"]["portfolio_out_of_sample"],
        "walk_forward": variants["strict_btc"]["walk_forward"],
    }
    commission_cases = {}
    for bps in COMMISSION_SENSITIVITY_BPS:
        commission_cases[f"{bps}_bps_per_side"] = {}
        for mode in modes:
            history, execution = simulate(float(bps), mode)
            commission_cases[f"{bps}_bps_per_side"][mode] = {
                "execution": execution,
                "portfolio_all": daily_rs_performance(history),
                "portfolio_out_of_sample": daily_rs_performance(history, start=split_time),
                "walk_forward": [
                    daily_rs_performance(history, start=start, end=end)
                    for start, end in wf_windows
                ],
            }
    result["commission_sensitivity"] = commission_cases
    return result


def main():
    ap=argparse.ArgumentParser();ap.add_argument("--data-dir",required=True,type=Path);ap.add_argument("--out",default=Path("research_results"),type=Path);ap.add_argument("--pairs",default="")
    a=ap.parse_args();files=discover_files(a.data_dir)
    if a.pairs:
        want={x.strip().upper() for x in a.pairs.split(",") if x.strip()};files=[p for p in files if any(p.stem.upper().startswith(x) for x in want)]
    loaded=[]
    for p in files:
        d=load_ohlcvt(p)
        if len(d)>=5000:loaded.append((p.stem,d))
    if not loaded:print("No selected markets contain at least 5,000 valid 15m candles.",file=sys.stderr);return 2
    time_bounds=[]
    for _, data in loaded:
        hourly = resample(data, 3600)
        if hourly:
            time_bounds.extend((hourly[0].time, hourly[-1].time + 3600))
    wf_windows = walk_forward_windows(min(time_bounds), max(time_bounds),
                                      folds=4, warmup_fraction=0.5)
    names=("breakout","pullback","mean_reversion","momentum_volume","momentum_volume_live");alltrades={}
    for name in names:
        ts=[]
        for pair,data in loaded:
            h1=resample(data,3600);split=h1[int(len(h1)*.70)].time if len(h1)>10 else None
            ts.extend(run_pair(pair,data,name,split))
        alltrades[name]=ts
    a.out.mkdir(parents=True,exist_ok=True);report={"generated_utc":datetime.now(timezone.utc).isoformat(),
      "assumptions":{"timeframe":"15m source resampled to 1h entries and 4h trend","entry":"next 1h open after completed signal bar",
      "spread_per_side":SPREAD_PER_SIDE,"slippage_per_side":SLIPPAGE_PER_SIDE,
      "total_execution_cost_per_side":EXECUTION_COST_PER_SIDE,
      "commission_per_side":0,
      "commission_sensitivity_bps_per_side":list(COMMISSION_SENSITIVITY_BPS),
      "risk_usd_per_trade":RISK_USD,
      "max_notional_usd":MAX_NOTIONAL_USD,"max_portfolio_positions":MAX_PORTFOLIO_POSITIONS,
      "max_holding_bars":96,"same_bar_stop_target":"stop first","split":"first 70% IS, latest 30% OOS per pair",
      "walk_forward":"first 50% warm-up, next 50% split into 4 chronological fixed-parameter forward folds; no parameter re-optimization",
      "walk_forward_windows":[{"fold":i+1,"start_time":start,"end_time":end}
                              for i,(start,end) in enumerate(wf_windows)],
      "momentum_variants":MOMENTUM_VARIANTS,
      "limitations":"OHLCV cannot reveal intrabar ordering; uses 0.04% spread plus 0.02% slippage each side; stop-first on same-bar stop/target and adverse candle-open fills on gaps; accepted trades capped at 3 simultaneous positions. The live-matched momentum variant is liquidated at the end of the historical sample for measurement only."},
      "markets_loaded":len(loaded),"market_candles":{n:len(d) for n,d in loaded},"strategies":{}}
    flat=[]
    for name,ts in alltrades.items():
        port=portfolio_filter(ts);flat.extend(ts)
        report["strategies"][name] = {
            "signals_all_markets": metrics(ts),
            "portfolio_all": metrics(port),
            "portfolio_in_sample": metrics(t for t in port if t.split == "IS"),
            "portfolio_out_of_sample": metrics(t for t in port if t.split == "OOS"),
            "walk_forward": walk_forward_metrics(port, wf_windows),
            "commission_sensitivity": {
                f"{bps}_bps_per_side": {
                    "portfolio_all": metrics(port, commission_bps_per_side=bps),
                    "portfolio_out_of_sample": metrics(
                        (t for t in port if t.split == "OOS"),
                        commission_bps_per_side=bps,
                    ),
                    "walk_forward": walk_forward_metrics(
                        port, wf_windows, commission_bps_per_side=bps
                    ),
                }
                for bps in COMMISSION_SENSITIVITY_BPS
            },
            "long": metrics(t for t in port if t.direction == "LONG"),
            "short": metrics(t for t in port if t.direction == "SHORT"),
        }
    report["strategies"]["daily_relative_strength"] = run_daily_rs_research(loaded, wf_windows)
    with (a.out/"trades.csv").open("w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(Trade.__dataclass_fields__.keys()));w.writeheader()
        for t in sorted(flat,key=lambda x:(x.entry_time,x.pair,x.strategy)):w.writerow(asdict(t))
    (a.out/"report.json").write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2));return 0
if __name__=="__main__":raise SystemExit(main())
