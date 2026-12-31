"""Read-only fee sensitivity on paper challenge closures, never account P&L.

Commission scenarios are additional to known spread/slippage-only fills.
They are not actual Kraken fees or a replay with changed sizing/drawdown rules.
"""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
from atlas.learning.adapters import number, epoch
from atlas.learning.coordination import challenge_trade_index

DEFAULT_BPS=(0,5,10,26)


def _cost_rows(account, rates):
    raw=account.get("closed",[]) if isinstance(account,dict) else []
    if not isinstance(raw,list):
        return {"status":"MISSING_LEDGER"}
    index,excluded=challenge_trade_index(account)
    modeled=[]
    for row in index.values():
        entry, exit_, qty, pnl, cost=(number(row.get(k)) for k in
            ("entry","exit","qty","net_pnl","total_execution_cost"))
        if (row.get("execution_cost_model")!="spread_plus_slippage_only"
                or any(x is None for x in (entry,exit_,qty,pnl,cost))
                or min(entry,exit_,qty)<=0 or cost<0):
            continue
        direction=1 if row["direction"]=="LONG" else -1
        if not math.isclose((exit_-entry)*qty*direction,pnl,rel_tol=1e-6,abs_tol=1e-6):
            continue
        turnover=(entry+exit_)*qty
        if not math.isfinite(turnover) or not math.isfinite(pnl+cost):
            continue
        modeled.append((pnl,cost,turnover))
    net=sum(x[0] for x in modeled); cost=sum(x[1] for x in modeled)
    turnover=sum(x[2] for x in modeled)
    if not all(math.isfinite(x) for x in (net,cost,turnover,net+cost)):
        raise ValueError("Cost aggregates overflow")
    return {"status":"MEASURED_SUBSET" if modeled else "NO_VERIFIED_COST_ROWS",
            "raw_closed":len(raw),"valid_distinct_closed":len(index),"excluded_identity":excluded,
            "known_spread_slippage_only":len(modeled),"excluded_cost_or_fill_model":len(index)-len(modeled),
            "baseline_modeled_net_usd":net if modeled else None,
            "gross_before_existing_friction_usd":net+cost if modeled else None,
            "existing_friction_usd":cost if modeled else None,"turnover_usd":turnover if modeled else None,
            "scenarios":{str(b):{"additional_commission_usd":turnover*b/10000 if modeled else None,
                    "adjusted_closed_pnl_usd":net-turnover*b/10000 if modeled else None} for b in rates}}


def _daily_transactions(account,rates):
    raw=account.get("transactions") if isinstance(account,dict) else None
    if not isinstance(raw,list):
        return {"status":"MISSING_LEDGER"}
    valid=[]
    for row in raw:
        if not isinstance(row,dict) or row.get("side") not in ("BUY","SELL"):
            continue
        t=epoch(row.get("time")); n=number(row.get("notional")); c=number(row.get("estimated_cost"))
        q=number(row.get("quantity")); p=number(row.get("price")); pair=row.get("pair")
        if (t is None or not isinstance(pair,str) or not pair or any(x is None for x in (n,c,q,p))
                or min(n,q,p)<=0 or c<0 or not math.isclose(q*p,n,rel_tol=1e-6,abs_tol=1e-6)
                or not math.isclose(c,n*.0006,rel_tol=1e-6,abs_tol=1e-6)):
            continue
        valid.append(((t,pair,row["side"],str(row.get("reason"))),n,c))
    counts=Counter(key for key,_,_ in valid)
    selected=[(n,c) for key,n,c in valid if counts[key]==1]
    total=sum(n for n,_ in selected); cost=sum(c for _,c in selected)
    if not math.isfinite(total) or not math.isfinite(cost):
        raise ValueError("Daily cost aggregates overflow")
    return {"status":"MEASURED_SUBSET" if selected else "NO_VERIFIED_COST_ROWS",
            "raw_transactions":len(raw),"costed_transactions":len(selected),
            "excluded_transactions":len(raw)-len(selected),"turnover_usd":total if selected else None,
            "existing_friction_usd":cost if selected else None,
            "additional_commission_usd":{str(b):total*b/10000 if selected else None for b in rates},
            "note":"Daily transactions are turnover, not completed independent trades or portfolio return."}


def report(state, rates=DEFAULT_BPS):
    rates=tuple(rates)
    if not rates or any(isinstance(b,bool) or not isinstance(b,(int,float)) or not math.isfinite(b) or not 0<=b<=10000 for b in rates):
        raise ValueError("Nonnegative finite commission bps required")
    if not isinstance(state,dict) or epoch(state.get("updated_utc")) is None:
        raise ValueError("Source-dated paper challenge ledger required")
    tiers=state.get("momentum_risk_scenarios",{})
    if not isinstance(tiers,dict):
        raise ValueError("Invalid risk tier ledger")
    return {"version":"atlas-challenge-cost-sensitivity-v1","mode":"paper_research_only",
            "source_updated_utc":state["updated_utc"],"rates_bps_per_side":list(rates),
            "legacy_momentum":_cost_rows(state.get("momentum",{}),rates),
            "risk_tiers":{k:_cost_rows(v,rates) for k,v in sorted(tiers.items())},
            "daily_relative_strength":_daily_transactions(state.get("daily_rs"),rates),
            "limitations":"Fixed recorded fills; not commission-aware resizing, rebalancing, funding, liquidation, "
                "pass probability or actual fee tier. Tier outcomes are not independent trades. Unknown models excluded."}


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--challenge",required=True,type=Path)
    cli.add_argument("--out",required=True,type=Path)
    cli.add_argument("--bps",nargs="+",type=float,default=DEFAULT_BPS)
    args=cli.parse_args()
    result=report(json.loads(args.challenge.read_text()),args.bps)
    with args.out.open("x") as f:json.dump(result,f,indent=2,allow_nan=False)
