# Ensemble research revision 1: portfolio-wide risk sizing and 15-combination matrix.
#!/usr/bin/env python3
"""Portfolio-level strategy-combination research; no exchange orders are sent."""
from __future__ import annotations
import argparse, csv, itertools, json, statistics
from collections import defaultdict
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
import research_backtest as rb

START_EQUITY = 10_000.0
STATIC_MAX_LOSS = 300.0
RISK_FRACTION = 0.001
POSITION_NOTIONAL_FRACTION = 0.10
PORTFOLIO_NOTIONAL_FRACTION = 0.30
MAX_POSITIONS = 3
INTERNAL_DAILY_STOP_FRACTION = 0.01
STRATEGIES = ("breakout", "pullback", "mean_reversion", "momentum_volume")
PRIORITY = {"momentum_volume": 0, "breakout": 1, "pullback": 2, "mean_reversion": 3}


def load_trades(data_dir: Path):
    files = rb.discover_files(data_dir)
    loaded = []
    for path in files:
        candles = rb.load_ohlcvt(path)
        if len(candles) >= 5000:
            hourly = rb.resample(candles, 3600)
            split = hourly[int(len(hourly) * 0.70)].time if len(hourly) > 10 else None
            loaded.append((path.stem, candles, split))
    if not loaded:
        raise SystemExit("No selected markets contain at least 5,000 valid 15m candles")
    by_strategy = defaultdict(list)
    for pair, candles, split in loaded:
        for strategy in STRATEGIES:
            by_strategy[strategy].extend(rb.run_pair(pair, candles, strategy, split))
    return loaded, by_strategy


def portfolio_sim(candidates, label="portfolio"):
    """Simulate one shared account with sizing, concurrency, pair and loss gates."""
    candidates = sorted(candidates, key=lambda t: (t.entry_time, t.pair, PRIORITY[t.strategy]))
    equity, peak, max_dd = START_EQUITY, START_EQUITY, 0.0
    accepted, active = [], []
    realized_by_day = defaultdict(float)
    blocked = {"concurrency": 0, "duplicate_pair": 0, "daily_stop": 0,
               "total_stop": 0, "exposure": 0, "invalid_size": 0}

    def settle(until=None):
        nonlocal equity, peak, max_dd, active
        due = [item for item in active if until is None or item[0].exit_time <= until]
        due.sort(key=lambda item: (item[0].exit_time, item[0].pair, item[0].strategy))
        for item in due:
            trade, pnl, _label = item
            equity += pnl
            peak = max(peak, equity)
            max_dd = max(max_dd, (peak - equity) / peak * 100 if peak > 0 else 100)
            day = datetime.fromtimestamp(trade.exit_time, timezone.utc).date().isoformat()
            realized_by_day[day] += pnl
            active.remove(item)

    for candidate in candidates:
        settle(candidate.entry_time)
        if equity <= START_EQUITY - STATIC_MAX_LOSS:
            blocked["total_stop"] += 1
            continue
        entry_day = datetime.fromtimestamp(candidate.entry_time, timezone.utc).date().isoformat()
        if realized_by_day[entry_day] <= -START_EQUITY * INTERNAL_DAILY_STOP_FRACTION:
            blocked["daily_stop"] += 1
            continue
        if len(active) >= MAX_POSITIONS:
            blocked["concurrency"] += 1
            continue
        if any(item[0].pair == candidate.pair for item in active):
            blocked["duplicate_pair"] += 1
            continue

        stop_fill = (candidate.stop * (1.0 - rb.SPREAD_PER_SIDE)
                     if candidate.direction == "LONG"
                     else candidate.stop * (1.0 + rb.SPREAD_PER_SIDE))
        risk_per_unit = abs(candidate.entry - stop_fill)
        if risk_per_unit <= 0 or candidate.entry <= 0 or candidate.quantity <= 0:
            blocked["invalid_size"] += 1
            continue
        risk_budget = equity * RISK_FRACTION
        per_position_cap = equity * POSITION_NOTIONAL_FRACTION
        open_notional = sum(item[0].entry * item[0].quantity for item in active)
        remaining_notional = equity * PORTFOLIO_NOTIONAL_FRACTION - open_notional
        allowed_notional = min(per_position_cap, remaining_notional)
        if allowed_notional <= 0:
            blocked["exposure"] += 1
            continue
        quantity = min(risk_budget / risk_per_unit, allowed_notional / candidate.entry)
        if quantity <= 0:
            blocked["invalid_size"] += 1
            continue
        scale = quantity / candidate.quantity
        pnl = candidate.net_pnl * scale
        sized = replace(candidate, quantity=quantity,
                        gross_pnl=candidate.gross_pnl * scale, net_pnl=pnl)
        accepted.append(sized)
        active.append((sized, pnl, label))

    settle(None)
    wins = [t.net_pnl for t in accepted if t.net_pnl > 0]
    losses = [t.net_pnl for t in accepted if t.net_pnl < 0]
    stats = {
        "trades": len(accepted), "wins": len(wins),
        "losses": len(accepted) - len(wins),
        "win_rate_pct": round(100 * len(wins) / len(accepted), 2) if accepted else 0.0,
        "net_pnl_usd": round(sum(t.net_pnl for t in accepted), 2),
        "profit_factor": round(sum(wins) / -sum(losses), 3) if losses else None,
        "expectancy_usd": round(statistics.mean(t.net_pnl for t in accepted), 3) if accepted else 0.0,
        "max_realized_drawdown_pct": round(max_dd, 3),
        "ending_equity": round(equity, 2), "blocked": blocked,
    }
    return accepted, stats


def evaluate(by_strategy):
    results, outputs = {}, {}
    for size in range(1, len(STRATEGIES) + 1):
        for combo in itertools.combinations(STRATEGIES, size):
            key = "+".join(combo)
            candidates = [trade for name in combo for trade in by_strategy[name]]
            # One candidate per pair and entry timestamp; fixed priority is declared above,
            # never learned from or tuned on the held-out segment.
            chosen = {}
            for trade in sorted(candidates, key=lambda t: (t.entry_time, t.pair, PRIORITY[t.strategy])):
                chosen.setdefault((trade.pair, trade.entry_time), trade)
            accepted, all_stats = portfolio_sim(list(chosen.values()), key)
            is_trades = [t for t in accepted if t.split == "IS"]
            oos_trades = [t for t in accepted if t.split == "OOS"]
            _, is_stats = portfolio_sim(is_trades, key + "-IS")
            _, oos_stats = portfolio_sim(oos_trades, key + "-OOS")
            results[key] = {"families": list(combo), "all": all_stats,
                            "in_sample": is_stats, "out_of_sample": oos_stats}
            outputs[key] = accepted
    return results, outputs


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--out", default=Path("portfolio_results"), type=Path)
    args = parser.parse_args()
    loaded, by_strategy = load_trades(args.data_dir)
    results, outputs = evaluate(by_strategy)
    args.out.mkdir(parents=True, exist_ok=True)
    report = {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "markets_loaded": len(loaded),
        "markets": {pair: len(candles) for pair, candles, _ in loaded},
        "assumptions": {
            "starting_equity_usd": START_EQUITY, "spread_per_side": rb.SPREAD_PER_SIDE,
            "commission_per_side": 0, "risk_fraction_per_trade": RISK_FRACTION,
            "position_notional_fraction": POSITION_NOTIONAL_FRACTION,
            "portfolio_notional_fraction": PORTFOLIO_NOTIONAL_FRACTION,
            "max_positions": MAX_POSITIONS, "static_max_loss_usd": STATIC_MAX_LOSS,
            "internal_daily_stop_fraction": INTERNAL_DAILY_STOP_FRACTION,
            "note": "The internal daily stop is a conservative safety rule, not asserted to be a provider rule. OHLCV cannot resolve intrabar order; trade exits inherit stop-first assumptions. Short-side feasibility must be checked against the actual funded instrument before deployment."
        },
        "strategy_combinations": results,
    }
    (args.out / "portfolio_report.json").write_text(json.dumps(report, indent=2))
    with (args.out / "portfolio_trades.csv").open("w", newline="") as handle:
        fields = list(rb.Trade.__dataclass_fields__.keys()) + ["portfolio"]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for combo, trades in outputs.items():
            for trade in trades:
                row = asdict(trade)
                row["portfolio"] = combo
                writer.writerow(row)
    print(json.dumps({key: {"all": value["all"], "out_of_sample": value["out_of_sample"]}
                      for key, value in results.items()}, indent=2))


if __name__ == "__main__":
    main()
