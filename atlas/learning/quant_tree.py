"""Isolated Quant Tree challenger: chronological boosted trees, no orders.

Supersedes the experimental research/quant-tree-v1 prototype with existing
executable-quote markouts and common A.T.L.A.S. opportunity evaluation.
Optional scikit-learn dependency is imported only by explicit offline research.
"""
from collections import Counter
from . import adaptive, evolution as evo
from .adapters import number

VERSION = "atlas-quant-tree-v2"
HORIZON = 4
CALIBRATION_DAYS = 2
TRAIN_DAYS = 30
MIN_TRAIN_DAYS = 5
MIN_SAMPLES = 100
MIN_PROBABILITY = 0.5


def vector(signal):
    """Fixed pre-quote numeric inputs; no entries, exits, outcomes or fee labels."""
    f = signal.get("features")
    if not isinstance(f, dict) or signal.get("strategy") not in evo.STRATEGIES:
        return None
    d = signal.get("direction")
    if d not in evo.DIRECTIONS:
        return None
    volume = number(f.get("relative_volume"))
    momentum = number(f.get("return_4h_pct"))
    if volume is None or volume < 0 or momentum is None:
        return None
    sign = 1 if d == "LONG" else -1
    out = [volume, sign*momentum]
    # Explicit missingness indicators rather than inventing neutral observations.
    def add(value):
        out.extend((0.0 if value is None else value, float(value is None)))
    for k in ("return_24h_pct", "rsi14", "atr_pct"):
        value = number(f.get(k))
        if k == "return_24h_pct" and value is not None:
            value *= sign
        add(value)
    for numerator, denominator in (("close", "ema20"), ("ema20", "ema50"),
                                  ("ema20", "ema20_3bars_ago")):
        a, b = number(f.get(numerator)), number(f.get(denominator))
        add(sign*(a/b-1)*100 if a is not None and b is not None and a > 0 and b > 0 else None)
    out.extend(float(signal["strategy"] == name) for name in evo.STRATEGIES)
    return tuple(out) if all(number(x) is not None for x in out) else None


def weights(rows):
    """Equal pair/day weights within each UTC day, normalized to mean one."""
    cells = Counter((r.day, r.pair) for r in rows)
    per_day = Counter(day for day, pair in cells)
    raw = [1/(cells[r.day, r.pair]*per_day[r.day]) for r in rows]
    scale = len(raw)/sum(raw) if raw else 0
    return [w*scale for w in raw]


def weighted(values, w):
    return sum(x*y for x,y in zip(values,w))/sum(w) if sum(w) else None


def walk_forward(research, start, end):
    """Daily expanding/purged training, preceding 2-day calibration, later test.

    Only training/calibration outcomes fit the model or payoff estimates. Every
    eligible test opportunity remains in the baseline, including abstentions.
    Returns descriptive historical results, not realized P&L or forward proof.
    """
    try:
        from sklearn.ensemble import GradientBoostingClassifier
        from sklearn.linear_model import LogisticRegression
        from sklearn import __version__ as sklearn_version
    except ImportError as exc:
        raise RuntimeError("Optional research dependency required: scikit-learn") from exc
    start, end = map(evo.midnight, (start, end))
    if start >= end:
        raise ValueError("invalid test period")
    evo.source_fresh(research, end)
    trusted = adaptive.trusted_feature_ids(research)
    features = {str(s["id"]): vector(s) for s in research.get("signals", [])
                if isinstance(s, dict) and str(s.get("id")) in trusted}
    scored, windows = [], []
    for day in range(start, end, evo.DAY):
        cal_start = day - CALIBRATION_DAYS*evo.DAY
        train = evo.extract(research, HORIZON, cal_start-TRAIN_DAYS*evo.DAY, cal_start)
        cal = evo.extract(research, HORIZON, cal_start, day)
        test = evo.extract(research, HORIZON, day, day+evo.DAY)
        for direction in evo.DIRECTIONS:
            def relevant(rows):
                return [r for r in rows if r.direction == direction]
            def known(rows):
                return [r for r in relevant(rows) if features.get(r.key) is not None
                        and r.net is not None and r.stress is not None]
            tr, ca, te = known(train), known(cal), relevant(test)
            report = {"test_start": day, "test_end": day+evo.DAY,
                      "train_end": cal_start, "calibration_end": day, "direction": direction,
                      "train_count": len(tr), "calibration_count": len(ca),
                      "test_eligible": len(te), "train_days": len({r.day for r in tr}),
                      "calibration_days": len({r.day for r in ca})}
            selected = set()
            if (min(len(tr),len(ca)) < MIN_SAMPLES or report["train_days"] < MIN_TRAIN_DAYS
                    or report["calibration_days"] < CALIBRATION_DAYS
                    or len({r.net > 0 for r in tr}) < 2 or len({r.net > 0 for r in ca}) < 2):
                report["status"] = "INSUFFICIENT_TRAINING_OR_CALIBRATION"
            else:
                x = lambda rows: [features[r.key] for r in rows]
                y = lambda rows: [int(r.net > 0) for r in rows]
                model = GradientBoostingClassifier(n_estimators=50,max_depth=2,
                              min_samples_leaf=40,random_state=42)
                tw,cw = weights(tr),weights(ca)
                model.fit(x(tr),y(tr),sample_weight=tw)
                logits = lambda rows: model.decision_function(x(rows)).reshape(-1,1)
                calibrator = LogisticRegression(random_state=42)
                calibrator.fit(logits(ca),y(ca),sample_weight=cw)
                gain = [(r,w) for r,w in zip(ca,cw) if r.net>0]
                loss = [(r,w) for r,w in zip(ca,cw) if r.net<=0]
                def payoff(group,key):
                    return weighted([getattr(r,key) for r,w in group],[w for r,w in group])
                gnet,lnet = payoff(gain,"net"),payoff(loss,"net")
                gstress,lstress = payoff(gain,"stress"),payoff(loss,"stress")
                observed = [r for r in te if features.get(r.key) is not None]
                probs = calibrator.predict_proba(logits(observed))[:,1] if observed else []
                baseline_probability = weighted(y(ca),cw)
                forecasts, ranked = [], []
                downside=weighted([max(0,-r.stress) for r in ca],cw)
                for r,p in zip(observed,probs):
                    p=float(p)
                    net=p*gnet+(1-p)*lnet
                    stress=p*gstress+(1-p)*lstress
                    # Fixed research gate, not a production signal or risk rule.
                    choose=p>=MIN_PROBABILITY and net>0 and stress>0
                    if choose:
                        selected.add(r.key)
                        ranked.append({"signal_id":r.key,"pair":r.pair,"strategy":r.strategy,
                            "probability_positive_net":p,"expected_net_pct":net,
                            "expected_stress_pct":stress,
                            "rank_per_hour":stress/max(downside,1e-12)/HORIZON})
                    forecasts.append((r,p))
                evaluated=[(r,p) for r,p in forecasts if r.net is not None]
                ew=weights([r for r,p in evaluated])
                report.update({"status":"HISTORICAL_SCORED","forecast_count":len(forecasts),
                    "evaluated_forecasts":len(evaluated),"selected":len(selected),
                    "calibration_base_probability":baseline_probability,
                    "top_ranked_examples":sorted(ranked,key=lambda p:(-p["rank_per_hour"],p["signal_id"]))[:5],
                    "brier":weighted([(p-int(r.net>0))**2 for r,p in evaluated],ew),
                    "baseline_brier":weighted([(baseline_probability-int(r.net>0))**2 for r,p in evaluated],ew),
                    "calibration_payoffs":{"positive_net":gnet,"nonpositive_net":lnet,
                                           "positive_stress":gstress,"nonpositive_stress":lstress}})
            windows.append(report)
            scored.extend(adaptive.Scored(r.day,r.pair,r.net,r.stress,r.key in selected,
                                          r.direction,r.strategy) for r in te)
    return {"version":VERSION,"sklearn_version":sklearn_version,
            "mode":"retrospective_walk_forward_only","source_updated_utc":research["updated_utc"],
            "start":start,"end":end,"windows":windows,"comparison":adaptive.compare(scored),
            "limitations":"No new trades; 4h executable-quote markouts, not portfolio returns. "
              "Fixed research gate, cost stress proxy, overlapping opportunities, no live or prospective validation."}
