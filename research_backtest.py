#!/usr/bin/env python3
"""Offline Kraken OHLCVT strategy research. No exchange keys and no order execution.

Input: Kraken 15-minute OHLCVT CSV files (headerless):
timestamp,open,high,low,close,volume,trades

The runner resamples only complete 4-candle and 16-candle buckets into 1h/4h
bars, generates signals after a completed 1h bar, enters at the next 1h open,
and applies fees/slippage on both sides. If stop and target touch in one bar,
the stop is assumed first. This is intentionally conservative.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

FEE_PER_SIDE = 0.0026
SLIPPAGE_PER_SIDE = 0.0005
RISK_USD = 25.0
MAX_NOTIONAL_USD = 1000.0
INITIAL_EQUITY = 5000.0
BAR_SECONDS = 900


@dataclass
class Candle:
    time: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    trades: float = 0.0


@dataclass
class Trade:
    strategy: str
    pair: str
    direction: str
    entry_time: int
    exit_time: int
    entry: float
    exit: float
    stop: float
    target: float
    quantity: float
    gross_pnl: float
    fees: float
    net_pnl: float
    exit_reason: str
    split: str


def load_ohlcvt(path: Path) -> list[Candle]:
    rows: dict[int, Candle] = {}
    with path.open("r", newline="") as handle:
        for row in csv.reader(handle):
            if not row or len(row) < 6:
                continue
            try:
                t = int(float(row[0]))
                c = Candle(t, *(float(x) for x in row[1:6]),
                           float(row[6]) if len(row) > 6 else 0.0)
            except (ValueError, TypeError):
                continue
            if c.open <= 0 or c.high <= 0 or c.low <= 0 or c.close <= 0:
                continue
            if c.high < max(c.open, c.close, c.low) or c.low > min(c.open, c.close, c.high):
                continue
            rows[t] = c
    return [rows[t] for t in sorted(rows)]


def resample(candles: list[Candle], width: int) -> list[Candle]:
    """Aggregate only full, contiguous buckets; don't invent missing candles."""
    buckets: dict[int, list[Candle]] = defaultdict(list)
    for c in candles:
        start = (c.time // width) * width
        buckets[start].append(c)
    out = []
    expected = width // BAR_SECONDS
    for start, group in sorted(buckets.items()):
        group.sort(key=lambda x: x.time)
        if len(group) != expected:
            continue
        if any(group[i].time - group[i - 1].time != BAR_SECONDS
               for i in range(1, len(group))):
            continue
        if group[0].time != start or group[-1].time != start + width - BAR_SECONDS:
            continue
        out.append(Candle(start, group[0].open,
                          max(x.high for x in group),
                          min(x.low for x in group),
                          group[-1].close,
                          sum(x.volume for x in group),
                          sum(x.trades for x in group)))
    return out


def ema(values: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    value = sum(values[:period]) / period
    out[period - 1] = value
    alpha = 2.0 / (period + 1)
    for i in range(period, len(values)):
        value = values[i] * alpha + value * (1 - alpha)
        out[i] = value
    return out


def rsi(values: list[float], period: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if len(values) <= period:
        return out
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(x, 0.0) for x in changes]
    losses = [max(-x, 0.0) for x in changes]
    ag = sum(gains[:period]) / period
    al = sum(losses[:period]) / period
    out[period] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(period + 1, len(values)):
        ag = (ag * (period - 1) + gains[i - 1]) / period
        al = (al * (period - 1) + losses[i - 1]) / period
        out[i] = 100.0 if al == 0 else 0.0 if ag == 0 else 100 - 100 / (1 + ag / al)
    return out


def atr(candles: list[Candle], period: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(candles)
    if len(candles) <= period:
        return out
    tr = []
    for i, c in enumerate(candles):
        if i == 0:
            tr.append(c.high - c.low)
        else:
            p = candles[i - 1].close
            tr.append(max(c.high - c.low, abs(c.high - p), abs(c.low - p)))
    value = sum(tr[1:period + 1]) / period
    out[period] = value
    for i in range(period + 1, len(candles)):
        value = (value * (period - 1) + tr[i]) / period
        out[i] = value
    return out


def adx(candles: list[Candle], period: int = 14) -> list[float | None]:
    n = len(candles)
    out: list[float | None] = [None] * n
    if n < period * 2 + 2:
        return out
    tr, plus, minus = [0.0] * n, [0.0] * n, [0.0] * n
    for i in range(1, n):
        up = candles[i].high - candles[i - 1].high
        down = candles[i - 1].low - candles[i].low
        plus[i] = up if up > down and up > 0 else 0.0
        minus[i] = down if down > up and down > 0 else 0.0
        tr[i] = max(candles[i].high - candles[i].low,
                    abs(candles[i].high - candles[i - 1].close),
                    abs(candles[i].low - candles[i - 1].close))
    sm_tr = sum(tr[1:period + 1])
    sm_p = sum(plus[1:period + 1])
    sm_m = sum(minus[1:period + 1])
    dx = [None] * n
    for i in range(period, n):
        if i > period:
            sm_tr = sm_tr - sm_tr / period + tr[i]
            sm_p = sm_p - sm_p / period + plus[i]
            sm_m = sm_m - sm_m / period + minus[i]
        pdi = 100 * sm_p / sm_tr if sm_tr else 0
        mdi = 100 * sm_m / sm_tr if sm_tr else 0
        dx[i] = 100 * abs(pdi - mdi) / (pdi + mdi) if pdi + mdi else 0
    first = period * 2 - 1
    if first < n:
        valid = [x for x in dx[period:first + 1] if x is not None]
        if len(valid) == period:
            out[first] = sum(valid) / period
            for i in range(first + 1, n):
                out[i] = ((out[i - 1] * (period - 1)) + (dx[i] or 0)) / period
    return out


def rolling_high(candles: list[Candle], end: int, length: int) -> float:
    return max(c.high for c in candles[end - length:end])


def rolling_low(candles: list[Candle], end: int, length: int) -> float:
    return min(c.low for c in candles[end - length:end])


def stddev(values: list[float]) -> float:
    return statistics.pstdev(values) if len(values) > 1 else 0.0


def align_last(bars: list[Candle], values: list[float | None], timestamp: int):
    """Binary-search the latest fully completed 4h indicator; no look-ahead."""
    target = timestamp - 4 * 3600
    lo, hi = 0, len(bars)
    while lo < hi:
        mid = (lo + hi) // 2
        if bars[mid].time <= target:
            lo = mid + 1
        else:
            hi = mid
    idx = lo - 1
    while idx >= 0 and values[idx] is None:
        idx -= 1
    return (values[idx], idx) if idx >= 0 else (None, None)


def signal_for(strategy: str, i: int, h1: list[Candle], h4: list[Candle],
               e20: list, e50: list, e200_4: list, e50_4: list,
               rs: list, ats: list, adxs: list) -> tuple[str, float, float, float] | None:
    c = h1[i]
    if ats[i] is None or ats[i] <= 0 or rs[i] is None:
        return None
    t4 = c.time + 3600
    e200, idx4 = align_last(h4, e200_4, t4)
    e50h4, _ = align_last(h4, e50_4, t4)
    if e200 is None or e50h4 is None or idx4 is None:
        return None
    close = c.close
    a = ats[i]
    side = None
    stop_dist = 1.8 * a
    target_dist = 2.7 * a

    if strategy == "breakout":
        if i < 21 or e50[i] is None:
            return None
        high = rolling_high(h1, i, 20)
        low = rolling_low(h1, i, 20)
        trend_up = h4[idx4].close > e200 and e50h4 > e200
        trend_dn = h4[idx4].close < e200 and e50h4 < e200
        if trend_up and close > high and adxs[i] is not None and adxs[i] >= 20:
            side = "LONG"
        elif trend_dn and close < low and adxs[i] is not None and adxs[i] >= 20:
            side = "SHORT"
    elif strategy == "pullback":
        if i < 3 or e20[i] is None or e50[i] is None or e20[i - 1] is None:
            return None
        trend_up = h4[idx4].close > e200 and e50h4 > e200
        trend_dn = h4[idx4].close < e200 and e50h4 < e200
        momentum_up = rs[i] > 48 and rs[i - 1] <= 48
        momentum_dn = rs[i] < 52 and rs[i - 1] >= 52
        if trend_up and close > e20[i] and e20[i] > e50[i] and momentum_up:
            side = "LONG"
        elif trend_dn and close < e20[i] and e20[i] < e50[i] and momentum_dn:
            side = "SHORT"
    elif strategy == "mean_reversion":
        if i < 20 or adxs[i] is None or adxs[i] >= 22:
            return None
        window = [x.close for x in h1[i - 19:i + 1]]
        mid = sum(window) / 20
        sd = stddev(window)
        if sd == 0:
            return None
        lower, upper = mid - 2 * sd, mid + 2 * sd
        if close < lower and rs[i] <= 28:
            side = "LONG"
        elif close > upper and rs[i] >= 72:
            side = "SHORT"
        if side:
            stop_dist = 1.5 * a
            target_dist = max(abs(mid - close), 0.8 * a)
    if not side or stop_dist <= 0 or stop_dist >= close * 0.12:
        return None
    stop = close - stop_dist if side == "LONG" else close + stop_dist
    target = close + target_dist if side == "LONG" else close - target_dist
    return side, stop, target, close


def run_pair(pair: str, m15: list[Candle], strategy: str,
             split_time: int | None) -> list[Trade]:
    h1 = resample(m15, 3600)
    h4 = resample(m15, 14400)
    if len(h1) < 500 or len(h4) < 210:
        return []
    closes = [c.close for c in h1]
    e20, e50 = ema(closes, 20), ema(closes, 50)
    rs, ats, adxs = rsi(closes), atr(h1), adx(h1)
    c4 = [c.close for c in h4]
    e50_4, e200_4 = ema(c4, 50), ema(c4, 200)
    trades: list[Trade] = []
    i = 250
    while i < len(h1) - 2:
        sig = signal_for(strategy, i, h1, h4, e20, e50, e200_4,
                         e50_4, rs, ats, adxs)
        if not sig:
            i += 1
            continue
        direction, signal_stop, signal_target, _ = sig
        entry_bar = h1[i + 1]
        entry = entry_bar.open * (1 + SLIPPAGE_PER_SIDE if direction == "LONG"
                                  else 1 - SLIPPAGE_PER_SIDE)
        unit_risk = abs(entry - signal_stop)
        if unit_risk <= 0 or ((direction == "LONG" and entry <= signal_stop)
                              or (direction == "SHORT" and entry >= signal_stop)):
            i += 1
            continue
        quantity = min(RISK_USD / unit_risk, MAX_NOTIONAL_USD / entry)
        if quantity <= 0:
            i += 1
            continue
        # Preserve signal risk distance at the actual next-open entry.
        risk = unit_risk
        stop = entry - risk if direction == "LONG" else entry + risk
        reward = abs(signal_target - h1[i].close)
        target = entry + reward if direction == "LONG" else entry - reward
        entry_fee = entry * quantity * FEE_PER_SIDE
        exit_result = None
        last = min(len(h1), i + 1 + 72)
        for j in range(i + 1, last):
            bar = h1[j]
            if direction == "LONG":
                stop_hit, target_hit = bar.low <= stop, bar.high >= target
            else:
                stop_hit, target_hit = bar.high >= stop, bar.low <= target
            if stop_hit:
                exit_result = (stop, bar.time, "STOP")
                break
            if target_hit:
                exit_result = (target, bar.time, "TARGET")
                break
        if exit_result is None:
            j = last - 1
            exit_result = (h1[j].close, h1[j].time, "TIME")
        raw_exit, exit_time, reason = exit_result
        exit_price = raw_exit * (1 - SLIPPAGE_PER_SIDE if direction == "LONG"
                                 else 1 + SLIPPAGE_PER_SIDE)
        sign = 1 if direction == "LONG" else -1
        gross = (exit_price - entry) * quantity * sign
        fees = entry_fee + exit_price * quantity * FEE_PER_SIDE
        net = gross - fees
        label = "OOS" if split_time and entry_bar.time >= split_time else "IS"
        trades.append(Trade(strategy, pair, direction, entry_bar.time, exit_time,
                            entry, exit_price, stop, target, quantity,
                            gross, fees, net, reason, label))
        # One position per pair at a time; do not overlap its own trades.
        while i < len(h1) and h1[i].time <= exit_time:
            i += 1
    return trades


def metrics(trades: Iterable[Trade]) -> dict:
    ts = list(trades)
    if not ts:
        return {"trades": 0, "wins": 0, "win_rate_pct": 0.0,
                "net_pnl_usd": 0.0, "profit_factor": None,
                "expectancy_usd": 0.0, "max_drawdown_pct": 0.0}
    pnls = [t.net_pnl for t in ts]
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x <= 0]
    gross_win, gross_loss = sum(wins), -sum(losses)
    equity, peak, max_dd = INITIAL_EQUITY, INITIAL_EQUITY, 0.0
    for trade in sorted(ts, key=lambda x: (x.exit_time, x.pair)):
        equity += trade.net_pnl
        peak = max(peak, equity)
        if peak > 0:
            max_dd = max(max_dd, (peak - equity) / peak * 100)
    return {
        "trades": len(ts), "wins": len(wins),
        "losses": len(losses), "win_rate_pct": round(100 * len(wins) / len(ts), 2),
        "net_pnl_usd": round(sum(pnls), 2),
        "profit_factor": round(gross_win / gross_loss, 3) if gross_loss else None,
        "expectancy_usd": round(statistics.mean(pnls), 3),
        "avg_win_usd": round(statistics.mean(wins), 3) if wins else 0.0,
        "avg_loss_usd": round(statistics.mean(losses), 3) if losses else 0.0,
        "max_drawdown_pct": round(max_dd, 2),
    }


def discover_files(data_dir: Path) -> list[Path]:
    files = []
    for p in data_dir.rglob("*.csv"):
        # Kraken archive file names end with the interval in minutes.
        if p.stem.endswith("_15") or p.stem.endswith("-15") or p.stem.endswith("15"):
            files.append(p)
    return sorted(files)


def main() -> int:
    parser = argparse.ArgumentParser(description="Backtest Kraken 15m OHLCVT CSVs")
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--out", default=Path("research_results"), type=Path)
    parser.add_argument("--pairs", default="", help="Optional comma-separated file stem prefixes")
    args = parser.parse_args()
    files = discover_files(args.data_dir)
    if args.pairs:
        wanted = {x.strip().upper() for x in args.pairs.split(",") if x.strip()}
        files = [p for p in files if any(p.stem.upper().startswith(x) for x in wanted)]
    if not files:
        print("No 15-minute Kraken CSVs found. Expected filenames ending in _15.csv.", file=sys.stderr)
        return 2
    loaded = []
    for path in files:
        data = load_ohlcvt(path)
        if len(data) >= 5000:
            loaded.append((path.stem, data))
    if not loaded:
        print("No selected markets contain at least 5,000 valid 15m candles.", file=sys.stderr)
        return 2
    # Hold out the latest 30% of each pair's history. No parameter fitting is done.
    all_trades: dict[str, list[Trade]] = {}
    for strategy in ("breakout", "pullback", "mean_reversion"):
        collected = []
        for pair, data in loaded:
            h1 = resample(data, 3600)
            split_time = h1[int(len(h1) * 0.70)].time if len(h1) > 10 else None
            collected.extend(run_pair(pair, data, strategy, split_time))
        all_trades[strategy] = collected
    args.out.mkdir(parents=True, exist_ok=True)
    report = {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "assumptions": {
            "timeframe": "15m source resampled to 1h entries and 4h regime",
            "entry": "next completed 1h candle open after signal candle close",
            "fee_per_side": FEE_PER_SIDE, "slippage_per_side": SLIPPAGE_PER_SIDE,
            "risk_usd_per_trade": RISK_USD, "max_notional_usd": MAX_NOTIONAL_USD,
            "max_holding_bars": 72, "same_bar_stop_target": "stop first",
            "split": "first 70% IS, latest 30% OOS per pair",
            "limitations": "OHLCV bars cannot reveal intrabar price ordering; costs are assumptions; pairs are independently simulated and portfolio concurrency is not capped."
        },
        "markets_loaded": len(loaded),
        "market_candles": {name: len(data) for name, data in loaded},
        "strategies": {}
    }
    flat = []
    for name, trades in all_trades.items():
        flat.extend(trades)
        report["strategies"][name] = {
            "all": metrics(trades),
            "in_sample": metrics(t for t in trades if t.split == "IS"),
            "out_of_sample": metrics(t for t in trades if t.split == "OOS"),
            "long": metrics(t for t in trades if t.direction == "LONG"),
            "short": metrics(t for t in trades if t.direction == "SHORT"),
        }
    with (args.out / "trades.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(asdict(flat[0]).keys()) if flat else
                                list(Trade.__dataclass_fields__.keys()))
        writer.writeheader()
        for trade in sorted(flat, key=lambda x: (x.entry_time, x.pair, x.strategy)):
            writer.writerow(asdict(trade))
    (args.out / "report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
