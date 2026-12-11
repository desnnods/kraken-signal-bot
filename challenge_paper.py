#!/usr/bin/env python3
"""Two isolated Kraken Funded-style shadow accounts. Public data only; never places orders."""
from __future__ import annotations
import json, math, os, statistics, time, urllib.parse, urllib.request
from pathlib import Path

API = "https://api.kraken.com/0/public/"
STATE_PATH = Path("challenge_paper_state.json")
START = 10_000.0
TARGET = 11_200.0
FLOOR = 9_700.0
SPREAD = 0.0004
SLIPPAGE = 0.0002
# Conservative placeholder aligned with the other Atlas research modules.
# Override with the account's verified Kraken fee tier when known.
COMMISSION_PER_SIDE = float(os.getenv("ATLAS_COMMISSION_PER_SIDE", "0.0026"))
if not math.isfinite(COMMISSION_PER_SIDE) or not 0.0 <= COMMISSION_PER_SIDE <= 0.05:
    raise ValueError("ATLAS_COMMISSION_PER_SIDE must be between 0 and 0.05.")
MAX_MARKETS = 20
MAX_POSITIONS = 3
MAX_NOTIONAL = 1_000.0
MOMENTUM_RISK_FRACTION = 0.001  # legacy momentum ledger; retained for history
RISK_SCENARIOS_USD = (35.0, 50.0, 100.0)
RISK_SCENARIO_KEY = "momentum_risk_scenarios"
# Release capital from stale hourly breakouts; matches the 96-bar research horizon.
MAX_HOLDING_HOURS = 96
DONCHIAN_VOL_TARGET = 0.03
DONCHIAN_REBALANCE_THRESHOLD = 0.20
DONCHIAN_VOLUME_FLOOR = 750_000.0
DONCHIAN_LOOKBACKS = (5, 10, 20, 30, 60, 90)


def stop_fill_price(direction, candle_open, stop):
    """Use the adverse candle open when a stop is gapped through."""
    if direction == "LONG" and candle_open < stop:
        return candle_open
    if direction == "SHORT" and candle_open > stop:
        return candle_open
    return stop


def execution_fill_price(reference_price, direction, side):
    """Apply the modeled spread and slippage adversely to an entry or exit."""
    if direction not in ("LONG", "SHORT"):
        raise ValueError("direction must be LONG or SHORT")
    if side not in ("entry", "exit"):
        raise ValueError("side must be entry or exit")
    rate = SPREAD + SLIPPAGE
    adverse = ((direction == "LONG" and side == "entry")
               or (direction == "SHORT" and side == "exit"))
    return float(reference_price) * (1 + rate if adverse else 1 - rate)


def entry_reference_price(trade):
    """Recover the pre-cost entry reference for legacy trades if not recorded."""
    if trade.get("entry_reference_price") is not None:
        return float(trade["entry_reference_price"])
    rate = SPREAD + SLIPPAGE
    divisor = 1 + rate if trade["direction"] == "LONG" else 1 - rate
    return float(trade["entry"]) / divisor


def entry_execution_cost(trade):
    """Return entry friction without charging it again against fill-based P&L."""
    if trade.get("entry_execution_cost") is not None:
        return float(trade["entry_execution_cost"])
    reference = entry_reference_price(trade)
    return abs(float(trade["entry"]) - reference) * float(trade.get("qty", 0.0))


def api(endpoint, params=None):
    url = API + endpoint
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "KrakenChallengeShadow/1.0"})
    with urllib.request.urlopen(req, timeout=25) as response:
        payload = json.loads(response.read().decode())
    if payload.get("error"):
        raise RuntimeError("; ".join(payload["error"]))
    return payload["result"]


def candles(pair, interval, count=720):
    result = api("OHLC", {"pair": pair, "interval": interval})
    key = next((k for k in result if k != "last"), None)
    if not key:
        return []
    out = []
    for r in result[key][:-1][-count:]:
        out.append({"time": int(r[0]), "open": float(r[1]), "high": float(r[2]),
                    "low": float(r[3]), "close": float(r[4]), "volume": float(r[6])})
    return out


def ema(values, period):
    if len(values) < period:
        return [None] * len(values)
    out = [None] * (period - 1)
    v = sum(values[:period]) / period
    out.append(v)
    alpha = 2.0 / (period + 1)
    for x in values[period:]:
        v = alpha * x + (1 - alpha) * v
        out.append(v)
    return out


def atr(bars, period=14):
    if len(bars) <= period:
        return None
    tr = []
    for i in range(1, len(bars)):
        b, p = bars[i], bars[i-1]
        tr.append(max(b["high"]-b["low"], abs(b["high"]-p["close"]), abs(b["low"]-p["close"])))
    v = sum(tr[:period]) / period
    for x in tr[period:]:
        v = (v * (period-1) + x) / period
    return v


def adx(bars, period=14):
    if len(bars) < period * 2 + 1:
        return None
    trs, plus, minus = [], [], []
    for i in range(1, len(bars)):
        b, p = bars[i], bars[i-1]
        up, down = b["high"]-p["high"], p["low"]-b["low"]
        plus.append(up if up > down and up > 0 else 0.0)
        minus.append(down if down > up and down > 0 else 0.0)
        trs.append(max(b["high"]-b["low"], abs(b["high"]-p["close"]), abs(b["low"]-p["close"])))
    def smooth(xs):
        val = sum(xs[:period])
        out = [None] * (period-1) + [val]
        for x in xs[period:]:
            val = val - val/period + x
            out.append(val)
        return out
    tr_s, p_s, m_s = smooth(trs), smooth(plus), smooth(minus)
    dx = []
    for t, p, m in zip(tr_s, p_s, m_s):
        if t is None or t == 0:
            dx.append(None)
        else:
            pdi, mdi = 100*p/t, 100*m/t
            dx.append(100*abs(pdi-mdi)/(pdi+mdi) if pdi+mdi else 0.0)
    valid = [x for x in dx if x is not None]
    if len(valid) < period:
        return None
    value = sum(valid[:period])/period
    for x in valid[period:]:
        value = (value*(period-1)+x)/period
    return value


def fresh_state():
    return {
        "version": 1,
        "execution_cost_config": {
            "version": 2, "spread_per_side": SPREAD,
            "slippage_per_side": SLIPPAGE,
            "commission_per_side": COMMISSION_PER_SIDE,
            "commission_source": "configurable_placeholder_not_verified_account_tier",
        },
        "momentum": {"balance": START, "equity": START, "peak": START,
                     "max_drawdown_pct": 0.0, "equity_history": [],
                     "status": "RUNNING", "pending": [], "open": [],
                     "closed": [], "last_signal": {}},
        "daily_rs": {"cash": START, "positions": {}, "status": "RUNNING",
                     "last_signal_day": None, "equity": START, "peak": START,
                     "transactions": [], "equity_history": [], "max_drawdown_pct": 0.0},
        RISK_SCENARIO_KEY: {
            f"risk_{int(risk)}": {**{
                "balance": START, "equity": START, "peak": START,
                "max_drawdown_pct": 0.0, "equity_history": [],
                "status": "RUNNING", "pending": [], "open": [],
                "closed": [], "last_signal": {}, "risk_usd": risk
            }} for risk in RISK_SCENARIOS_USD
        },
        "updated_utc": None
    }


def load_state():
    if not STATE_PATH.exists():
        return fresh_state()
    state = json.loads(STATE_PATH.read_text())
    default = fresh_state()
    for k, v in default.items():
        state.setdefault(k, v)
    # New cost assumptions apply only to new entries. Existing trades and
    # closed history retain their recorded execution model and are not rewritten.
    state["execution_cost_config"] = default["execution_cost_config"]
    for strategy in ("momentum", "daily_rs"):
        for k, v in default[strategy].items():
            state[strategy].setdefault(k, v)
    # Add new parallel risk ledgers without touching legacy momentum/daily history.
    state.setdefault(RISK_SCENARIO_KEY, {})
    for key, account in default[RISK_SCENARIO_KEY].items():
        state[RISK_SCENARIO_KEY].setdefault(key, account)
        for field, value in account.items():
            state[RISK_SCENARIO_KEY][key].setdefault(field, value)
    return state


def save_state(state):
    state["updated_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
    tmp.replace(STATE_PATH)


def get_universe(held_pairs=None):
    # Held positions must remain in the data universe even if they fall below
    # the rotating liquidity cutoff or outside the top-ranked market list.
    held_pairs = set(held_pairs or ())
    pairs, tickers = api("AssetPairs"), api("Ticker")
    rows = []
    stablecoin_bases = {
    # Kraken-supported stablecoins; these are not directional momentum markets.
    "DAI", "EURC", "EURQ", "USDE", "USDG", "PYUSD", "QCAD",
    "BRL1", "RLUSD", "EUROP", "EURR", "USDR", "USDT", "EURT",
    "TGBP", "TUSD", "USDC", "USDD", "USDQ", "USDS", "UST", "USDP"
}
    excluded = stablecoin_bases | {"EUR","GBP","USD"}
    for key, info in pairs.items():
        if info.get("status") != "online":
            continue
        ws = info.get("wsname", "")
        if "/" in ws:
            base, quote = ws.split("/", 1)
        else:
            base, quote = info.get("base",""), info.get("quote","")
            base = base[1:] if len(base)>3 and base[0] in "XZ" else base
            quote = quote[1:] if len(quote)>3 and quote[0] in "XZ" else quote
        altname = info.get("altname", key)
        is_held = key in held_pairs or altname in held_pairs
        if quote not in ("USD","ZUSD") or (base.upper() in excluded and not is_held):
            continue
        t = tickers.get(key) or tickers.get(altname)
        if not t:
            continue
        try:
            last, vol = float(t["c"][0]), float(t["v"][1])
            qv = last*vol
            if last > 0 and (qv >= 1_000_000 or is_held):
                rows.append({"pair":key,"altname":altname,"base":base,
                             "price":last,"quote_volume":qv})
        except (ValueError, TypeError, KeyError, IndexError):
            continue
    ranked = sorted(rows, key=lambda x:x["quote_volume"], reverse=True)
    selected = ranked[:MAX_MARKETS]
    selected_pairs = {x["pair"] for x in selected}
    # Keep every held pair in addition to the rotating top-liquidity universe.
    selected.extend(x for x in ranked if (x["pair"] in held_pairs or x["altname"] in held_pairs)
                    and x["pair"] not in selected_pairs)
    return selected


def momentum_signal(h1, h4):
    if len(h1) < 70 or len(h4) < 205:
        return None
    c1 = [x["close"] for x in h1]
    c4 = [x["close"] for x in h4]
    e50, e200 = ema(c4,50), ema(c4,200)
    if e50[-1] is None or e200[-1] is None:
        return None
    a, d = atr(h1), adx(h1)
    # Exploratory mode: do not suppress otherwise valid breakouts with an ADX gate.
    if not a or d is None:
        return None
    latest = h1[-1]
    previous = h1[-21:-1]
    hi = max(x["high"] for x in previous)
    lo = min(x["low"] for x in previous)
    avgvol = statistics.mean(x["volume"] for x in h1[-21:-1])
    # Keep data-integrity validation, but do not require a relative-volume threshold.
    if avgvol <= 0:
        return None
    up = h4[-1]["close"] > e200[-1] and e50[-1] > e200[-1]
    down = h4[-1]["close"] < e200[-1] and e50[-1] < e200[-1]
    direction = "LONG" if up and latest["close"] > hi else (
        "SHORT" if down and latest["close"] < lo else None)
    if not direction:
        return None
    stop_dist = 2*a
    if stop_dist >= latest["close"]*0.12:
        return None
    return {"direction":direction, "signal_time":latest["time"],
            "stop_distance":stop_dist, "target_distance":5*a,
            "signal_close":latest["close"], "adx":d}


def manage_momentum(account, data, prices):
    still = []
    for trade in account["open"]:
        pair = trade["pair"]
        if pair in prices:
            trade["last_price"] = float(prices[pair])
        else:
            latest = data.get(pair, [])
            if latest:
                trade["last_price"] = float(latest[-1]["close"])
        bars = [b for b in data.get(pair,[]) if b["time"] > trade["last_checked_time"]]
        closed = None
        for b in bars:
            if trade["direction"] == "LONG":
                stop_hit, target_hit = b["low"] <= trade["stop"], b["high"] >= trade["target"]
            else:
                stop_hit, target_hit = b["high"] >= trade["stop"], b["low"] <= trade["target"]
            if stop_hit:
                fill = stop_fill_price(trade["direction"], b["open"], trade["stop"])
                closed = ("STOP", fill, b["time"]); break
            if target_hit:
                closed = ("TARGET", trade["target"], b["time"]); break
            if b["time"] >= int(trade["entry_time"]) + MAX_HOLDING_HOURS * 3600:
                # Time exit uses the completed candle close, then applies normal exit costs.
                closed = ("TIME", b["close"], b["time"]); break
            trade["last_checked_time"] = b["time"]
        if not closed:
            still.append(trade); continue
        reason, raw, xt = closed
        exitp = execution_fill_price(raw, trade["direction"], "exit")
        sign = 1 if trade["direction"]=="LONG" else -1
        pnl = (exitp-trade["entry"])*trade["qty"]*sign
        entry_ref = entry_reference_price(trade)
        entry_cost = entry_execution_cost(trade)
        exit_cost = abs(exitp-raw)*trade["qty"]
        commission_rate = float(trade.get("commission_per_side", 0.0) or 0.0)
        entry_commission = float(trade.get("entry_commission_est", 0.0) or 0.0)
        exit_commission = exitp * trade["qty"] * commission_rate
        commission_total = entry_commission + exit_commission
        net_pnl = pnl - commission_total
        account["balance"] += net_pnl
        account["closed"].append({
            **trade,
            "entry_reference_price": entry_ref,
            "entry_execution_cost": entry_cost,
            "exit_reference_price": raw,
            "exit_execution_cost": exit_cost,
            "spread_slippage_execution_cost": entry_cost + exit_cost,
            "commission_estimate": commission_total,
            "total_execution_cost": entry_cost + exit_cost + commission_total,
            "execution_cost_model": trade.get("execution_cost_model") or (
                "spread_slippage_plus_commission_v2"
                if commission_rate or entry_commission
                else "legacy_spread_plus_slippage_only"
            ),
            "exit": exitp, "exit_time": xt,
            "exit_reason": reason, "gross_pnl": pnl, "net_pnl": net_pnl
        })
    account["open"] = still


def momentum_equity(account, prices):
    unreal = 0.0
    for t in account["open"]:
        p = prices.get(t["pair"])
        if p is None:
            p = t.get("last_price", t["entry"])
        if p is not None and float(p) > 0:
            p = float(p)
            sign = 1 if t["direction"]=="LONG" else -1
            mark = p*(1-SPREAD-SLIPPAGE) if sign==1 else p*(1+SPREAD+SLIPPAGE)
            commission_rate = float(t.get("commission_per_side", 0.0) or 0.0)
            entry_commission = float(t.get("entry_commission_est", 0.0) or 0.0)
            estimated_exit_commission = mark * t["qty"] * commission_rate
            unreal += ((mark-t["entry"])*t["qty"]*sign
                       - entry_commission - estimated_exit_commission)
    return account["balance"] + unreal


def record_momentum_equity(account, equity, timestamp=None):
    """Persist cost-adjusted mark-to-market equity and drawdown for the hourly account."""
    timestamp = int(time.time()) if timestamp is None else int(timestamp)
    equity = float(equity)
    account["equity"] = equity
    account["peak"] = max(float(account.get("peak", START)), equity)
    drawdown = (account["peak"] - equity) / account["peak"] * 100 if account["peak"] > 0 else 0.0
    account["max_drawdown_pct"] = max(float(account.get("max_drawdown_pct", 0.0)), drawdown)
    snapshot = {"time": timestamp, "equity": round(equity, 8),
                "peak": round(account["peak"], 8), "drawdown_pct": round(drawdown, 6)}
    history = account.setdefault("equity_history", [])
    if not history or history[-1].get("time") != timestamp:
        history.append(snapshot)
    account["equity_history"] = history[-5000:]
    return drawdown


def close_momentum_positions(account, prices, reason, exit_time=None):
    """Close every open paper trade at a cost-adjusted current market mark."""
    exit_time = int(time.time()) if exit_time is None else int(exit_time)
    for trade in list(account.get("open", [])):
        price = prices.get(trade["pair"], trade["entry"])
        sign = 1 if trade["direction"] == "LONG" else -1
        exit_price = execution_fill_price(price, trade["direction"], "exit")
        pnl = (exit_price-trade["entry"])*trade["qty"]*sign
        entry_ref = entry_reference_price(trade)
        entry_cost = entry_execution_cost(trade)
        exit_cost = abs(exit_price-price)*trade["qty"]
        commission_rate = float(trade.get("commission_per_side", 0.0) or 0.0)
        entry_commission = float(trade.get("entry_commission_est", 0.0) or 0.0)
        exit_commission = exit_price * trade["qty"] * commission_rate
        commission_total = entry_commission + exit_commission
        net_pnl = pnl - commission_total
        account["balance"] += net_pnl
        # Keep the complete closed-trade ledger and its round-trip cost audit.
        account.setdefault("closed", []).append({
            **trade,
            "entry_reference_price": entry_ref,
            "entry_execution_cost": entry_cost,
            "exit_reference_price": price,
            "exit_execution_cost": exit_cost,
            "spread_slippage_execution_cost": entry_cost + exit_cost,
            "commission_estimate": commission_total,
            "total_execution_cost": entry_cost + exit_cost + commission_total,
            "execution_cost_model": trade.get("execution_cost_model") or (
                "spread_slippage_plus_commission_v2"
                if commission_rate or entry_commission
                else "legacy_spread_plus_slippage_only"
            ),
            "exit": exit_price, "exit_time": exit_time,
            "exit_reason": reason, "gross_pnl": pnl, "net_pnl": net_pnl
        })
    account["open"] = []
    account["pending"] = []


def update_momentum(account, universe, hourly, fourhour):
    if account["status"] != "RUNNING":
        return 0
    current_prices = {x["pair"]: x["price"] for x in universe}
    manage_momentum(account, hourly, current_prices)
    open_pairs = {t["pair"] for t in account["open"]}
    pending_pairs = {t["pair"] for t in account["pending"]}
    # Activate only after the next completed hourly candle exists; fill at its OPEN.
    remaining = []
    for s in account["pending"]:
        bars = hourly.get(s["pair"],[])
        nxt = next((b for b in bars if b["time"] > s["signal_time"]),None)
        if not nxt:
            remaining.append(s); continue
        sign = 1 if s["direction"]=="LONG" else -1
        entry_reference = nxt["open"]
        entry = execution_fill_price(entry_reference, s["direction"], "entry")
        dist = s["stop_distance"]
        stop = entry-sign*dist
        target = entry+sign*s["target_distance"]
        equity = momentum_equity(account, current_prices)
        risk = min(float(account.get("risk_usd", equity*MOMENTUM_RISK_FRACTION)), equity)
        qty = min(risk/dist, MAX_NOTIONAL/entry)
        if qty > 0 and ((sign==1 and entry>stop) or (sign==-1 and entry<stop)):
            account["open"].append({"pair":s["pair"],"altname":s["altname"],
                "direction":s["direction"],"signal_time":s["signal_time"],
                "entry_time":nxt["time"],"entry":entry,"entry_reference_price":entry_reference,
                "entry_execution_cost":abs(entry-entry_reference)*qty,
                "commission_per_side":COMMISSION_PER_SIDE,
                "entry_commission_est":entry*qty*COMMISSION_PER_SIDE,
                "execution_cost_model":"spread_slippage_plus_commission_v2",
                "initial_stop_risk_usd":abs(entry-stop)*qty,
                "stop":stop,"target":target,"qty":qty,
                "last_price":current_prices.get(s["pair"], entry),
                "last_checked_time":nxt["time"]-1})
        open_pairs.add(s["pair"])
    account["pending"] = remaining
    new = 0
    if len(account["open"])+len(account["pending"]) < MAX_POSITIONS:
        for x in universe:
            pair=x["pair"]
            if pair in open_pairs or pair in pending_pairs or pair not in hourly or pair not in fourhour:
                continue
            sig=momentum_signal(hourly[pair],fourhour[pair])
            if not sig or account["last_signal"].get(pair)==sig["signal_time"]:
                continue
            account["pending"].append({**sig,"pair":pair,"altname":x["altname"]})
            account["last_signal"][pair]=sig["signal_time"]
            new+=1
            if len(account["open"])+len(account["pending"])>=MAX_POSITIONS: break
    equity=momentum_equity(account, current_prices)
    prices=current_prices
    if equity <= FLOOR:
        account["status"]="FAILED"
        close_momentum_positions(account, prices, "CHALLENGE_FAILURE")
    elif equity >= TARGET:
        account["status"]="PASSED"
        close_momentum_positions(account, prices, "CHALLENGE_TARGET")
    return new


def donchian_signal(closes):
    n=len(closes)
    if n < max(DONCHIAN_LOOKBACKS)+1:
        return 0.0
    active_count=0
    for lookback in DONCHIAN_LOOKBACKS:
        active=False
        stop=None
        for i in range(lookback,n):
            prev=closes[i-lookback:i]
            upper,lower=max(prev),min(prev)
            midpoint=(upper+lower)/2
            if active:
                stop=max(stop,midpoint)
                if closes[i] <= stop:
                    active=False; stop=None
            if not active and closes[i] >= upper:
                active=True; stop=midpoint
        active_count += int(active)
    return active_count/len(DONCHIAN_LOOKBACKS)


def daily_features(bars):
    closes=[b["close"] for b in bars]
    if len(closes)<91:
        return None
    sigma_returns=[closes[i]/closes[i-1]-1 for i in range(len(closes)-90,len(closes))]
    sigma=statistics.pstdev(sigma_returns)*math.sqrt(365)
    medvol=statistics.median(b["volume"]*b["close"] for b in bars[-31:-1])
    mom=closes[-1]/closes[-31]-1
    return {"signal":donchian_signal(closes),"sigma":sigma,"median_volume":medvol,
            "momentum":mom,"day":bars[-1]["time"]}


def daily_liquidation_equity(account, prices):
    """Equity after estimated costs to liquidate every held daily position."""
    return account["cash"] + sum(
        pos["qty"] * prices.get(pair, pos["last_price"])
        * (1-SPREAD-SLIPPAGE-COMMISSION_PER_SIDE)
        for pair, pos in account.get("positions", {}).items()
    )


def daily_actual_exposure_pct(account, prices):
    """Gross marked position value as a percentage of marked account equity."""
    positions = account.get("positions", {})
    gross_value = sum(
        float(pos.get("qty", 0.0)) * float(prices.get(pair, pos.get("last_price", 0.0)))
        for pair, pos in positions.items()
    )
    marked_equity = float(account.get("cash", 0.0)) + gross_value
    return gross_value / marked_equity * 100.0 if marked_equity > 0 else 0.0


def liquidate_daily_positions(account, prices, reason, timestamp=None):
    """Sell all daily holdings and persist the cost-adjusted terminal fills."""
    timestamp = int(time.time()) if timestamp is None else int(timestamp)
    for pair, pos in list(account.get("positions", {}).items()):
        price = prices.get(pair, pos["last_price"])
        notional = pos["qty"] * price
        spread_slippage_cost = notional * (SPREAD+SLIPPAGE)
        commission = notional * COMMISSION_PER_SIDE
        cost = spread_slippage_cost + commission
        account["cash"] += notional - cost
        # Keep the complete transaction ledger; it is the daily strategy execution history.
        account.setdefault("transactions", []).append({
            "time": timestamp, "pair": pair, "side": "SELL",
            "quantity": pos["qty"], "price": price, "notional": notional,
            "spread_slippage_cost": spread_slippage_cost,
            "commission_estimate": commission,
            "estimated_cost": cost, "reason": reason
        })
    account["positions"] = {}
    account["equity"] = account["cash"]


def update_daily_rs(account, universe, daily):
    if account["status"]!="RUNNING":
        return False
    btc=next((x for x in universe if x["base"].upper() in ("BTC","XBT")),None)
    btc_bars=daily.get(btc["pair"],[]) if btc else []
    btc_closes=[b["close"] for b in btc_bars]
    b50,b200=ema(btc_closes,50),ema(btc_closes,200)
    btc_bull=bool(btc_bars and b50[-1] is not None and b200[-1] is not None
                  and (btc_bars[-1]["close"]>b200[-1] or b50[-1]>b200[-1]))
    features=[]
    diagnostics={
        "universe_markets": len(universe),
        "markets_with_daily_data": sum(bool(daily.get(x["pair"])) for x in universe),
        "insufficient_history": 0,
        "no_donchian_trend": 0,
        "invalid_volatility": 0,
        "below_liquidity_floor": 0,
        "btc_bull": btc_bull,
        "btc_close": btc_closes[-1] if btc_closes else None,
        "btc_ema50": b50[-1] if b50 else None,
        "btc_ema200": b200[-1] if b200 else None,
        "strategy_qualified_markets": 0,
        "blocked_by_btc_regime": 0,
        "eligible_markets": 0,
        "selected_markets": 0,
        "target_exposure_pct": 0.0,
    }
    for x in universe:
        bars=daily.get(x["pair"],[])
        f=daily_features(bars) if bars else None
        if not f:
            diagnostics["insufficient_history"] += 1
            continue
        if f["signal"]<=0:
            diagnostics["no_donchian_trend"] += 1
            continue
        if f["sigma"]<=0:
            diagnostics["invalid_volatility"] += 1
            continue
        if f["median_volume"]<DONCHIAN_VOLUME_FLOOR:
            diagnostics["below_liquidity_floor"] += 1
            continue
        diagnostics["strategy_qualified_markets"] += 1
        # Exploratory mode: BTC regime is recorded as context, not used as an entry veto.
        features.append((x,f))
    diagnostics["eligible_markets"] = len(features)
    # Persist rejection counts even when no trade is made; diagnostics never alter signals.
    day=max((bars[-1]["time"] for bars in daily.values() if bars),default=None)
    diagnostics["latest_daily_bar_time"] = day
    prices={x["pair"]:x["price"] for x in universe}
    if day is None or day==account["last_signal_day"]:
        diagnostics["selected_markets"] = min(len(features), MAX_POSITIONS)
        diagnostics["actual_exposure_pct"] = round(
            daily_actual_exposure_pct(account, prices), 4
        )
        account["diagnostics"] = diagnostics
        return False
    features.sort(key=lambda z:(z[1]["momentum"],z[0]["quote_volume"]),reverse=True)
    chosen=features[:MAX_POSITIONS]
    diagnostics["selected_markets"] = len(chosen)
    weights={}
    for x,f in chosen:
        weights[x["pair"]]=min(DONCHIAN_VOL_TARGET/f["sigma"],0.10)*f["signal"]
    total=sum(weights.values())
    if total>0.30:
        weights={p:w*0.30/total for p,w in weights.items()}
    diagnostics["target_exposure_pct"] = round(sum(weights.values())*100, 4)
    account["diagnostics"] = diagnostics
    equity=account["cash"]+sum(pos["qty"]*prices.get(pair,pos["last_price"])
                              for pair,pos in account["positions"].items())
    current_weights={pair:(pos["qty"]*prices.get(pair,pos["last_price"])/equity)
                     for pair,pos in account["positions"].items()} if equity>0 else {}
    adjusted={}
    for pair in set(account["positions"])|set(weights):
        wanted=weights.get(pair,0.0)
        old=current_weights.get(pair,0.0)
        if wanted<=0:
            adjusted[pair]=0.0
        elif old<=0 or abs(wanted-old)/old>=DONCHIAN_REBALANCE_THRESHOLD:
            adjusted[pair]=wanted
        else:
            adjusted[pair]=old
    weights=adjusted
    total=sum(weights.values())
    if total>0.30:
        weights={p:w*0.30/total for p,w in weights.items()}
    for pair in set(account["positions"])|set(weights):
        price=prices.get(pair)
        if not price: continue
        pos=account["positions"].get(pair,{"qty":0.0,"last_price":price})
        current_value=pos["qty"]*price
        target_value=equity*weights.get(pair,0.0)
        delta=target_value-current_value
        cost=abs(delta)*(SPREAD+SLIPPAGE)
        if abs(delta) > 1e-8:
            account.setdefault("transactions", []).append({
                "time": day, "pair": pair,
                "side": "BUY" if delta > 0 else "SELL",
                "quantity": abs(delta/price), "price": price,
                "notional": abs(delta),
                "spread_slippage_cost": spread_slippage_cost,
                "commission_estimate": commission,
                "estimated_cost": cost, "reason": "daily_rebalance"
            })
        account["cash"]-=delta+cost
        new_qty=pos["qty"]+delta/price
        if new_qty>1e-12:
            account["positions"][pair]={"qty":new_qty,"last_price":price}
        else:
            account["positions"].pop(pair,None)
    account["last_signal_day"]=day
    account["equity"]=account["cash"]+sum(p["qty"]*prices.get(k,p["last_price"])
                                             for k,p in account["positions"].items())
    account["diagnostics"]["actual_exposure_pct"] = round(
        daily_actual_exposure_pct(account, prices), 4
    )
    account["peak"]=max(account["peak"],account["equity"])
    return True


def run_shadow():
    state=load_state()
    held_pairs=set(state["daily_rs"].get("positions", {}))
    held_pairs.update(t["pair"] for t in state["momentum"].get("open", []))
    held_pairs.update(t["pair"] for t in state["momentum"].get("pending", []))
    for scenario in state.get(RISK_SCENARIO_KEY, {}).values():
        held_pairs.update(t["pair"] for t in scenario.get("open", []))
        held_pairs.update(t["pair"] for t in scenario.get("pending", []))
    universe=get_universe(held_pairs)
    hourly, fourhour, daily={}, {}, {}
    for x in universe:
        p=x["pair"]
        try: hourly[p]=candles(p,60,120)
        except Exception as e: print("shadow 1h",p,str(e)[:100])
        try: fourhour[p]=candles(p,240,220)
        except Exception as e: print("shadow 4h",p,str(e)[:100])
        try: daily[p]=candles(p,1440,500)
        except Exception as e: print("shadow 1d",p,str(e)[:100])
        time.sleep(0.15)
    new_momentum=update_momentum(state["momentum"],universe,hourly,fourhour)
    scenario_new = {}
    for key, account in state[RISK_SCENARIO_KEY].items():
        scenario_new[key] = update_momentum(account, universe, hourly, fourhour)
    changed_daily=update_daily_rs(state["daily_rs"],universe,daily)
    save_state(state)
    m=state["momentum"]; d=state["daily_rs"]
    prices={x["pair"]:x["price"] for x in universe}
    meq=momentum_equity(m,prices)
    record_momentum_equity(m,meq)
    # Use net liquidation value for daily-account performance and challenge checks.
    deq=daily_liquidation_equity(d,prices)
    if d["status"]=="RUNNING":
        if deq<=FLOOR:
            d["status"]="FAILED"
            liquidate_daily_positions(d,prices,"CHALLENGE_FAILURE")
            deq=d["cash"]
        elif deq>=TARGET:
            d["status"]="PASSED"
            liquidate_daily_positions(d,prices,"CHALLENGE_TARGET")
            deq=d["cash"]
    d["equity"]=deq
    d["peak"]=max(d.get("peak",START),deq)
    drawdown=(d["peak"]-deq)/d["peak"]*100 if d["peak"]>0 else 0.0
    d["max_drawdown_pct"]=max(d.get("max_drawdown_pct",0.0),drawdown)
    snapshot={"time":int(time.time()),"equity":round(deq,8),
              "peak":round(d["peak"],8),"drawdown_pct":round(drawdown,6)}
    history=d.setdefault("equity_history", [])
    if not history or history[-1].get("time") != snapshot["time"]:
        history.append(snapshot)
        d["equity_history"]=history[-5000:]
    scenario_summary = {}
    for key, account in state[RISK_SCENARIO_KEY].items():
        eq = momentum_equity(account, prices)
        record_momentum_equity(account, eq)
        if account["status"] == "RUNNING":
            if eq <= FLOOR:
                account["status"] = "FAILED"
                close_momentum_positions(account, prices, "CHALLENGE_FAILURE")
            elif eq >= TARGET:
                account["status"] = "PASSED"
                close_momentum_positions(account, prices, "CHALLENGE_TARGET")
        scenario_summary[key] = {
            "risk_usd": account["risk_usd"], "equity": round(eq, 2),
            "status": account["status"], "open": len(account["open"]),
            "closed": len(account["closed"]), "new_signals": scenario_new[key],
            "max_drawdown_pct": round(account.get("max_drawdown_pct", 0.0), 4)
        }
    save_state(state)
    return {
        "markets":len(universe),"new_momentum":new_momentum,"daily_rebalanced":changed_daily,
        "risk_scenarios": scenario_summary,
        "momentum_equity":round(meq,2),"momentum_status":m["status"],
        "momentum_open":len(m["open"]),"momentum_closed":len(m["closed"]),
        "daily_equity":round(deq,2),"daily_status":d["status"],
        "daily_positions":len(d["positions"]),
        "summary":(f"SHADOW CHALLENGE — Momentum/volume: ${meq:,.2f} ({m['status']}, "
                   f"{len(m['open'])} open); Daily relative strength: ${deq:,.2f} "
                   f"({d['status']}, {len(d['positions'])} positions). "
                   f"Both are simulated only; no orders sent.")
    }


if __name__=="__main__":
    print(json.dumps(run_shadow(),indent=2))
