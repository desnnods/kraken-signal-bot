#!/usr/bin/env python3
"""Long-only daily Donchian ensemble adapted for Kraken Funded constraints.

No orders are sent. Signals are computed after each daily close and returns
are applied to the following day. The portfolio is unlevered and tightly capped.
"""
from __future__ import annotations
import argparse, csv, itertools, json, math, statistics
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import research_backtest as rb

LOOKBACKS = (5, 10, 20, 30, 60, 90, 150, 250, 360)
START_EQUITY = 10_000.0
PROFIT_TARGET = 11_200.0
FAILURE_FLOOR = 9_700.0
MAX_ASSET_WEIGHT = 0.10
MAX_PORTFOLIO_EXPOSURE = 0.30
MAX_POSITIONS = 3
SPREADS = (0.0004, 0.0006, 0.0010, 0.0020)
VOL_TARGETS = (0.03, 0.05, 0.08, 0.12, 0.25)
VOLUME_THRESHOLDS = (1_000_000.0, 2_000_000.0)
SELECTION_MODES = ("volume", "relative_strength")
BTC_FILTERS = (False, True)
REBALANCE_THRESHOLDS = (0.0, 0.20)
DAILY_STOPS = (0.0, 0.01)


@dataclass
class AssetFeatures:
    pair: str
    bars: list
    signal: list[float]
    sigma90: list[float | None]
    median_quote_volume30: list[float | None]
    momentum30: list[float | None]
    btc_bull: list[bool]


def donchian_ensemble_positions(closes, lookbacks=LOOKBACKS):
    """Nine binary long-only models with ratcheting Donchian-mid trailing stops."""
    n = len(closes)
    model_positions = []
    for lookback in lookbacks:
        position = [0.0] * n
        active = False
        trailing_stop = None
        for i in range(lookback, n):
            previous = closes[i - lookback:i]
            upper = max(previous)
            lower = min(previous)
            midpoint = (upper + lower) / 2.0
            if active:
                trailing_stop = max(trailing_stop, midpoint)
                if closes[i] <= trailing_stop:
                    active = False
                    trailing_stop = None
            if not active and closes[i] >= upper:
                active = True
                trailing_stop = midpoint
            position[i] = 1.0 if active else 0.0
        model_positions.append(position)
    return [sum(model[i] for model in model_positions) / len(model_positions)
            for i in range(n)]


def rolling_sigma90(closes):
    returns = [None] + [closes[i] / closes[i - 1] - 1.0 for i in range(1, len(closes))]
    out = [None] * len(closes)
    for i in range(90, len(closes)):
        window = [x for x in returns[i - 89:i + 1] if x is not None]
        if len(window) == 90:
            out[i] = statistics.pstdev(window) * math.sqrt(365.0)
    return out


def rolling_median_quote_volume(bars, window=30):
    out = [None] * len(bars)
    for i in range(window, len(bars)):
        values = [bars[j].volume * bars[j].close for j in range(i - window, i)]
        out[i] = statistics.median(values)
    return out


def rolling_momentum30(closes):
    out = [None] * len(closes)
    for i in range(30, len(closes)):
        out[i] = closes[i] / closes[i - 30] - 1.0
    return out


def compute_asset_features(pair, bars, btc_bull=None):
    closes = [b.close for b in bars]
    signal = donchian_ensemble_positions(closes)
    sigma = rolling_sigma90(closes)
    quote_volume = rolling_median_quote_volume(bars)
    momentum = rolling_momentum30(closes)
    return AssetFeatures(pair, bars, signal, sigma, quote_volume, momentum,
                         btc_bull if btc_bull is not None else [False] * len(bars))


def build_features(data_dir: Path):
    raw = {}
    for path in rb.discover_files(data_dir):
        candles = rb.load_ohlcvt(path)
        daily = rb.resample(candles, 86400)
        if len(daily) >= 500:
            pair = path.stem.replace("_15", "").replace("_15m", "")
            raw[pair] = daily
    if not raw:
        raise SystemExit("No selected markets contain at least 500 complete daily candles")

    btc_key = next((p for p in raw if p.upper() in ("BTC", "XBT")), None)
    btc_regime_by_time = {}
    if btc_key:
        btc_bars = raw[btc_key]
        btc_closes = [b.close for b in btc_bars]
        ema50 = rb.ema(btc_closes, 50)
        ema200 = rb.ema(btc_closes, 200)
        for i, bar in enumerate(btc_bars):
            btc_regime_by_time[bar.time] = bool(
                ema200[i] is not None and ema50[i] is not None
                and bar.close > ema200[i] and ema50[i] > ema200[i]
            )

    features = {}
    for pair, bars in raw.items():
        btc_flags = [btc_regime_by_time.get(b.time, False) for b in bars]
        features[pair] = compute_asset_features(pair, bars, btc_flags)
    timeline = sorted({b.time for f in features.values() for b in f.bars})
    return features, timeline


def calc_metrics(daily_returns, start_equity=START_EQUITY):
    equity = peak = start_equity
    max_dd = 0.0
    for _day, ret in daily_returns:
        equity *= 1.0 + ret
        peak = max(peak, equity)
        if peak > 0:
            max_dd = max(max_dd, (peak - equity) / peak * 100.0)
    rets = [r for _, r in daily_returns]
    std = statistics.pstdev(rets) if len(rets) > 1 else 0.0
    vol = std * math.sqrt(365.0)
    sharpe = statistics.mean(rets) / std * math.sqrt(365.0) if std > 0 else 0.0
    years = len(rets) / 365.0
    cagr = ((equity / start_equity) ** (1.0 / years) - 1.0) * 100.0 if years > 0 and equity > 0 else 0.0
    return {
        "days": len(rets), "net_pnl_usd": round(equity - start_equity, 2),
        "return_pct": round((equity / start_equity - 1.0) * 100.0, 2),
        "cagr_pct": round(cagr, 2), "annualized_volatility_pct": round(vol * 100.0, 2),
        "sharpe": round(sharpe, 3), "max_drawdown_pct": round(max_dd, 3),
        "ending_equity": round(equity, 2),
    }


def simulate(features, timeline, spread, target_vol, volume_threshold,
             selection, btc_filter, rebalance_threshold, daily_stop,
             stop_on_challenge=True):
    current_weights = {pair: 0.0 for pair in features}
    index_by_time = {pair: {bar.time: i for i, bar in enumerate(feat.bars)}
                     for pair, feat in features.items()}
    equity = peak = START_EQUITY
    daily_returns = []
    total_cost = total_turnover = max_exposure = exposure_sum = 0.0
    active_days = entries = exits = daily_stop_events = 0
    paused = False
    outcome = "not_reached"
    finish_time = None

    for day_index, timestamp in enumerate(timeline[:-1]):
        next_timestamp = timeline[day_index + 1]
        candidates = []
        for pair, feat in features.items():
            idx = index_by_time[pair].get(timestamp)
            if idx is None or idx + 1 >= len(feat.bars):
                continue
            signal = feat.signal[idx]
            sigma = feat.sigma90[idx]
            med_vol = feat.median_quote_volume30[idx]
            mom = feat.momentum30[idx]
            if signal <= 0 or sigma is None or sigma <= 0 or med_vol is None or mom is None:
                continue
            if med_vol < volume_threshold:
                continue
            if btc_filter and not feat.btc_bull[idx]:
                continue
            candidates.append((pair, signal, sigma, med_vol, mom))

        if selection == "volume":
            candidates.sort(key=lambda x: (x[3], x[1], x[0]), reverse=True)
        else:
            candidates.sort(key=lambda x: (x[4], x[1], x[0]), reverse=True)
        chosen = candidates[:MAX_POSITIONS]
        desired = {pair: 0.0 for pair in features}
        for pair, signal, sigma, _med_vol, _mom in chosen:
            desired[pair] = min(target_vol / sigma, MAX_ASSET_WEIGHT) * signal
        total_desired = sum(desired.values())
        if total_desired > MAX_PORTFOLIO_EXPOSURE:
            scale = MAX_PORTFOLIO_EXPOSURE / total_desired
            desired = {p: w * scale for p, w in desired.items()}

        if paused:
            desired = {p: 0.0 for p in features}
            paused = False

        new_weights = {}
        for pair, wanted in desired.items():
            old = current_weights[pair]
            if wanted == 0.0:
                new_weights[pair] = 0.0
            elif old == 0.0 or rebalance_threshold == 0.0:
                new_weights[pair] = wanted
            elif abs(wanted - old) / old >= rebalance_threshold:
                new_weights[pair] = wanted
            else:
                new_weights[pair] = old

        total = sum(new_weights.values())
        if total > MAX_PORTFOLIO_EXPOSURE:
            scale = MAX_PORTFOLIO_EXPOSURE / total
            new_weights = {p: w * scale for p, w in new_weights.items()}

        turnover = sum(abs(new_weights[p] - current_weights[p]) for p in features)
        cost_usd = equity * turnover * spread
        total_cost += cost_usd
        total_turnover += turnover
        entries += sum(current_weights[p] == 0 and new_weights[p] > 0 for p in features)
        exits += sum(current_weights[p] > 0 and new_weights[p] == 0 for p in features)

        portfolio_return = 0.0
        exposure = sum(new_weights.values())
        max_exposure = max(max_exposure, exposure)
        exposure_sum += exposure
        active_days += int(exposure > 0)
        for pair, weight in new_weights.items():
            if weight <= 0:
                continue
            feat = features[pair]
            idx = index_by_time[pair].get(timestamp)
            if idx is None or idx + 1 >= len(feat.bars) or feat.bars[idx + 1].time != next_timestamp:
                continue
            portfolio_return += weight * (feat.bars[idx + 1].close / feat.bars[idx].close - 1.0)

        equity_before_cost = equity
        equity_after_cost = equity - cost_usd
        equity = equity_after_cost * (1.0 + portfolio_return)
        daily_return = equity / equity_before_cost - 1.0
        daily_returns.append((next_timestamp, daily_return))
        peak = max(peak, equity)
        current_weights = new_weights

        if daily_stop > 0 and daily_return <= -daily_stop:
            daily_stop_events += 1
            paused = True
        if stop_on_challenge and equity <= FAILURE_FLOOR:
            outcome, finish_time = "failure_floor_hit", next_timestamp
            break
        if stop_on_challenge and equity >= PROFIT_TARGET:
            outcome, finish_time = "profit_target_hit", next_timestamp
            break

    metrics = calc_metrics(daily_returns)
    metrics.update({
        "outcome": outcome,
        "finish_date_utc": datetime.fromtimestamp(finish_time, timezone.utc).date().isoformat() if finish_time else None,
        "total_cost_usd": round(total_cost, 2),
        "turnover_weight_sum": round(total_turnover, 4),
        "entries": entries, "exits": exits,
        "max_exposure_pct": round(max_exposure * 100.0, 2),
        "average_exposure_pct": round(exposure_sum / max(len(daily_returns), 1) * 100.0, 2),
        "active_days": active_days, "daily_stop_events": daily_stop_events,
    })
    return metrics, daily_returns


def run_grid(features, timeline):
    split_time = timeline[int(len(timeline) * 0.70)]
    results, equity_rows = {}, []
    grid = itertools.product(SPREADS, VOL_TARGETS, VOLUME_THRESHOLDS,
                              SELECTION_MODES, BTC_FILTERS,
                              REBALANCE_THRESHOLDS, DAILY_STOPS)
    for spread, target_vol, vol_floor, selection, btc_filter, rebalance, daily_stop in grid:
        # Run the entire fixed-parameter path. Do not truncate at a challenge
        # target/floor before the held-out segment has been evaluated.
        metrics, daily_returns = simulate(features, timeline, spread, target_vol,
                                          vol_floor, selection, btc_filter,
                                          rebalance, daily_stop,
                                          stop_on_challenge=False)
        full_equity = START_EQUITY
        full_outcome, full_finish = "not_reached", None
        for day, ret in daily_returns:
            full_equity *= 1.0 + ret
            if full_equity <= FAILURE_FLOOR:
                full_outcome, full_finish = "failure_floor_hit", day
                break
            if full_equity >= PROFIT_TARGET:
                full_outcome, full_finish = "profit_target_hit", day
                break
        metrics["challenge_outcome"] = full_outcome
        metrics["challenge_finish_date_utc"] = (
            datetime.fromtimestamp(full_finish, timezone.utc).date().isoformat()
            if full_finish else None
        )
        oos = [(day, ret) for day, ret in daily_returns if day >= split_time]
        oos_metrics = calc_metrics(oos)
        oos_equity = START_EQUITY
        oos_outcome, oos_finish = "not_reached", None
        for day, ret in oos:
            oos_equity *= 1.0 + ret
            if oos_equity <= FAILURE_FLOOR:
                oos_outcome, oos_finish = "failure_floor_hit", day
                break
            if oos_equity >= PROFIT_TARGET:
                oos_outcome, oos_finish = "profit_target_hit", day
                break
        oos_metrics["challenge_outcome"] = oos_outcome
        oos_metrics["challenge_finish_date_utc"] = (
            datetime.fromtimestamp(oos_finish, timezone.utc).date().isoformat() if oos_finish else None
        )
        key = (f"spread{int(spread*10000)}bp_vol{int(target_vol*100)}pct_"
               f"minvol{int(vol_floor/1_000_000)}m_{selection}_"
               f"btc{int(btc_filter)}_reb{int(rebalance*100)}_daily{int(daily_stop*100)}")
        results[key] = {
            "params": {"spread_bps_per_side": int(spread*10000),
                       "target_vol_pct": target_vol*100,
                       "median_quote_volume_floor_usd": vol_floor,
                       "selection": selection, "btc_regime_filter": btc_filter,
                       "rebalance_threshold_pct": rebalance*100,
                       "internal_daily_stop_pct": daily_stop*100},
            "full_sample": metrics, "out_of_sample": oos_metrics,
        }
        for day, ret in daily_returns:
            equity_rows.append({"scenario": key,
                                "date": datetime.fromtimestamp(day, timezone.utc).date().isoformat(),
                                "daily_return": ret})
    return results, equity_rows, split_time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--out", default=Path("daily_donchian_results"), type=Path)
    args = parser.parse_args()
    features, timeline = build_features(args.data_dir)
    results, equity_rows, split_time = run_grid(features, timeline)
    args.out.mkdir(parents=True, exist_ok=True)
    report = {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "markets": {p: len(f.bars) for p, f in features.items()},
        "date_start_utc": datetime.fromtimestamp(timeline[0], timezone.utc).date().isoformat(),
        "date_end_utc": datetime.fromtimestamp(timeline[-1], timezone.utc).date().isoformat(),
        "out_of_sample_start_utc": datetime.fromtimestamp(split_time, timezone.utc).date().isoformat(),
        "method": "Nine Donchian lookbacks (5,10,20,30,60,90,150,250,360 days), long-only binary signals, ratcheting channel-mid stops, 90-day volatility targeting, next-day returns.",
        "funded_constraints": {
            "starting_equity_usd": START_EQUITY, "profit_target_usd": PROFIT_TARGET,
            "failure_floor_usd": FAILURE_FLOOR, "max_asset_weight_pct": MAX_ASSET_WEIGHT*100,
            "max_portfolio_exposure_pct": MAX_PORTFOLIO_EXPOSURE*100,
            "max_positions": MAX_POSITIONS, "leverage": 1,
            "commission_per_side": 0, "spread_scenarios_bps_per_side": [4,6,10,20],
            "note": "The published paper targets 25% annual volatility and allows 200% exposure; this challenge adaptation caps each asset at 10%, total exposure at 30%, and never uses leverage. All entries/exits are daily close decisions applied to next-day returns; this is a signal-level simulation, not a live execution guarantee."
        },
        "scenario_count": len(results), "scenarios": results,
    }
    (args.out / "daily_donchian_report.json").write_text(json.dumps(report, indent=2))
    with (args.out / "daily_donchian_equity.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["scenario", "date", "daily_return"])
        writer.writeheader()
        writer.writerows(equity_rows)
    shortlist = sorted(
        ((k, v) for k, v in results.items()
         if v["out_of_sample"]["net_pnl_usd"] > 0
         and v["out_of_sample"]["challenge_outcome"] != "failure_floor_hit"),
        key=lambda item: (item[1]["out_of_sample"]["sharpe"],
                          item[1]["out_of_sample"]["net_pnl_usd"]), reverse=True
    )[:20]
    print(json.dumps({k: {"oos": v["out_of_sample"], "params": v["params"]}
                      for k, v in shortlist}, indent=2))


if __name__ == "__main__":
    main()
