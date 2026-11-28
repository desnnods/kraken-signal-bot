#!/usr/bin/env python3
"""Fixed-parameter walk-forward stress tests for the daily Donchian candidate.

Parameters are predeclared from the previous research run; this script does
not optimise against the evaluation windows. No orders are sent.
"""
from __future__ import annotations
import argparse, json, statistics
from datetime import datetime, timezone
from pathlib import Path
import daily_donchian_research as dr

PERIODS = (
    ("2019_2020", "2019-01-01", "2021-01-01"),
    ("2021_2022", "2021-01-01", "2023-01-01"),
    ("2023_2026", "2023-01-01", "2026-10-01"),
)
SPREADS = (0.0004, 0.0010, 0.0020)
VOL_TARGETS = (0.015, 0.03, 0.06, 0.12)
VOLUME_FLOOR = 2_000_000.0
DAILY_STOP = 0.01
REBALANCE = 0.20


def date_ts(value: str) -> int:
    return int(datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


def summarize_path(daily_returns, start_equity=dr.START_EQUITY):
    equity = peak = start_equity
    max_dd = 0.0
    min_equity = equity
    floor_hit = None
    target_hit = None
    wins = losses = 0
    for day, ret in daily_returns:
        if ret > 0:
            wins += 1
        elif ret < 0:
            losses += 1
        equity *= 1.0 + ret
        min_equity = min(min_equity, equity)
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak * 100.0)
        if floor_hit is None and equity <= dr.FAILURE_FLOOR:
            floor_hit = datetime.fromtimestamp(day, timezone.utc).date().isoformat()
        if target_hit is None and equity >= dr.PROFIT_TARGET:
            target_hit = datetime.fromtimestamp(day, timezone.utc).date().isoformat()
    rets = [r for _, r in daily_returns]
    std = statistics.pstdev(rets) if len(rets) > 1 else 0.0
    sharpe = statistics.mean(rets) / std * (365 ** 0.5) if std > 0 else 0.0
    outcome = "failure_floor_hit" if floor_hit and (not target_hit or floor_hit < target_hit) else (
        "profit_target_hit" if target_hit else "not_reached")
    return {
        "days": len(rets),
        "net_pnl_usd": round(equity - start_equity, 2),
        "return_pct": round((equity / start_equity - 1) * 100, 2),
        "sharpe": round(sharpe, 3),
        "max_drawdown_pct": round(max_dd, 3),
        "minimum_equity": round(min_equity, 2),
        "failure_floor_first_hit": floor_hit,
        "profit_target_first_hit": target_hit,
        "challenge_outcome": outcome,
        "positive_days_pct": round(wins / max(wins + losses, 1) * 100, 2),
    }


def run_walk_forward(features, timeline):
    results = {}
    btc_key = next((p for p in features if p.upper() in ("BTC", "XBT")), None)
    if btc_key is None:
        raise ValueError("BTC data is required for the regime filter and BTC-only benchmark")
    btc_features = {btc_key: features[btc_key]}
    for period_name, start, end in PERIODS:
        start_ts, end_ts = date_ts(start), date_ts(end)
        period_timeline = [t for t in timeline if start_ts <= t < end_ts]
        if len(period_timeline) < 30:
            continue
        # The same fixed parameters are used in each period; no period-specific tuning.
        for strategy_name, universe in (("relative_strength", features), ("btc_only", btc_features)):
            for vol_target in VOL_TARGETS:
                for spread in SPREADS:
                    metrics, daily_returns = dr.simulate(
                        universe, period_timeline, spread=spread,
                        target_vol=vol_target, volume_threshold=VOLUME_FLOOR,
                        selection="relative_strength", btc_filter=True,
                        rebalance_threshold=REBALANCE, daily_stop=DAILY_STOP,
                        stop_on_challenge=False,
                    )
                    summary = summarize_path(daily_returns)
                    key = f"{period_name}_{strategy_name}_vol{int(vol_target*100)}_spread{int(spread*10000)}bp"
                    results[key] = {
                        "period": period_name,
                        "strategy": strategy_name,
                        "parameters": {
                            "target_vol_pct": vol_target * 100,
                            "spread_bps_per_side": spread * 10000,
                            "volume_floor_usd": VOLUME_FLOOR,
                            "btc_regime_filter": True,
                            "rebalance_threshold_pct": REBALANCE * 100,
                            "internal_daily_stop_pct": DAILY_STOP * 100,
                        },
                        "metrics": summary,
                    }
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--out", default=Path("walk_forward_results"), type=Path)
    args = parser.parse_args()
    features, timeline = dr.build_features(args.data_dir)
    results = run_walk_forward(features, timeline)
    args.out.mkdir(parents=True, exist_ok=True)
    report = {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "method": "Fixed parameters across three chronological windows; no optimisation inside evaluation windows. Each window starts at $10,000 and is evaluated against the $9,700 static floor and $11,200 target.",
        "periods": PERIODS,
        "scenario_count": len(results),
        "results": results,
    }
    (args.out / "walk_forward_report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
