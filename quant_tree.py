"""Isolated offline Quant Tree research; no network, orders or state writes."""
import math
import statistics
from dataclasses import dataclass

@dataclass(frozen=True)
class Sample:
    time: int
    end: int
    features: tuple
    long_return: float
    short_return: float
    hours: float

def samples(bars, horizon=4, bar_seconds=3600, fee=.0026, friction=.0006):
    """Completed OHLCV bars, timestamp at open; enter next open, exit horizon close."""
    if horizon < 1 or bar_seconds <= 0 or not 0 <= fee < 1 or not 0 <= friction < 1:
        raise ValueError("invalid assumptions")
    out = []
    for i in range(24, len(bars)-horizon):
        window = bars[i-24:i+horizon+1]
        if any(b["time"]-a["time"] != bar_seconds for a,b in zip(window,window[1:])):
            continue
        past = bars[i-24:i+1]
        c = [float(b["close"]) for b in past]
        v = [float(b["volume"]) for b in past]
        entry = float(bars[i+1]["open"])
        exit = float(bars[i+horizon]["close"])
        if not all(math.isfinite(x) and x>0 for x in c+[entry,exit]) or not all(math.isfinite(x) and x>=0 for x in v):
            continue
        returns = [b/a-1 for a,b in zip(c,c[1:])]
        avg = statistics.mean(v[:-1])
        features = (c[-1]/c[-2]-1,c[-1]/c[-5]-1,c[-1]/c[0]-1,
                    statistics.stdev(returns),v[-1]/avg if avg else 0.,
                    c[-1]/max(c[:-1])-1,c[-1]/min(c[:-1])-1)
        def net(sign):
            buy = entry*(1+sign*friction)
            sell = exit*(1-sign*friction)
            return (sign*(sell-buy)-fee*(buy+sell))/buy
        out.append(Sample(bars[i]["time"]+bar_seconds,
                          bars[i+horizon]["time"]+bar_seconds,features,
                          net(1),net(-1),horizon*bar_seconds/3600))
    return out

def partitions(rows, train_end, calibration_end, test_end):
    """Purge labels crossing boundaries, including simultaneous markets."""
    if not train_end < calibration_end < test_end:
        raise ValueError("unordered boundaries")
    return ([r for r in rows if r.time < train_end and r.end < train_end],
            [r for r in rows if train_end <= r.time < calibration_end and r.end < calibration_end],
            [r for r in rows if calibration_end <= r.time < test_end and r.end < test_end])

def walk_forward(rows, windows, min_samples=100):
    """Independent direction classifiers and held-out sigmoid calibration."""
    from sklearn.ensemble import GradientBoostingClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import brier_score_loss
    results=[]
    previous_end=None
    for a,b,c in windows:
        if previous_end is not None and b < previous_end:
            raise ValueError("overlapping test windows")
        previous_end=c
        train,cal,test=partitions(rows,a,b,c)
        if min(map(len,(train,cal,test))) < min_samples:
            continue
        for direction in ("long","short"):
            def values(rs): return [getattr(r,direction+"_return") for r in rs]
            def labels(rs): return [int(x>0) for x in values(rs)]
            def features(rs): return [r.features for r in rs]
            if len(set(labels(train)))<2 or len(set(labels(cal)))<2:
                continue
            model=GradientBoostingClassifier(n_estimators=50,max_depth=2,min_samples_leaf=20,random_state=42)
            model.fit(features(train),labels(train))
            def logits(rs): return model.decision_function(features(rs)).reshape(-1,1)
            calibrator=LogisticRegression().fit(logits(cal),labels(cal))
            probs=calibrator.predict_proba(logits(test))[:,1]
            gains=[x for x in values(cal) if x>0]
            losses=[x for x in values(cal) if x<=0]
            gain,loss=statistics.mean(gains),statistics.mean(losses)
            risk=statistics.mean(abs(x) for x in losses)
            predictions=[]
            for row,p,actual in zip(test,probs,values(test)):
                expected=float(p)*gain+(1-float(p))*loss
                predictions.append(dict(time=row.time,end=row.end,direction=direction,
                    probability=float(p),expected_net=expected,
                    rank=expected/max(risk,1e-12)/row.hours,actual_net=actual))
            results.append(dict(direction=direction,test_start=b,test_end=c,
                train_count=len(train),calibration_count=len(cal),test_count=len(test),
                brier=brier_score_loss(labels(test),probs),
                baseline_probability=statistics.mean(labels(cal)),
                baseline_brier=statistics.mean((y-statistics.mean(labels(cal)))**2 for y in labels(test)),
                predictions=predictions))
    return results

def risk_replay(net_r, risk, trailing=False):
    """Sequential closed-trade R multiples only; no intratrade or daily loss model."""
    equity=peak=10000.
    drawdown=0.
    count=0
    status="INCOMPLETE"
    for r in net_r:
        if not math.isfinite(r): raise ValueError("invalid R")
        equity+=risk*r
        count+=1
        peak=max(peak,equity)
        drawdown=max(drawdown,peak-equity)
        floor=peak*.97 if trailing else 9700.
        if equity<=floor: status="FAIL"; break
        if equity>=11200.: status="PASS"; break
    return dict(equity=equity,closed=count,max_drawdown_usd=drawdown,status=status)
