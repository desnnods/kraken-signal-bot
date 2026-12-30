"""Read-only, source-dated breakdown of modeled paper opportunity returns."""
from collections import Counter, defaultdict
from pathlib import Path
import argparse
import json
from atlas.learning.adapters import epoch, number, frozen, markout_rejection
from atlas.legacy_storage import read_research

HORIZONS = (1, 4, 24, 72, 168)
LIQUIDITY_GROUPS = ("HIGH", "MEDIUM", "LOW", "VERY_LOW", "UNKNOWN")

def liquidity_group(signal):
    """Use only the frozen, contemporaneous liquidity snapshot; do not infer."""
    for field in ("market_ticker", "market"):
        tier = frozen(signal, field, 3600).get("liquidity")
        if tier in LIQUIDITY_GROUPS[:-1]:
            return tier
    return "UNKNOWN"

def cost_breakdown(research):
    as_of = epoch(research.get("updated_utc"))
    report = {"source_updated_utc":research.get("updated_utc") ,
              "mode":"paper_opportunity_markouts_only", "status":"OK", "rows":[],
              "excluded_signals":{}, "limitations":
              "Equal-weight per valid markout, not portfolio return or distinct trades. Cost = gross minus net (modeled fees, spread, slippage); financing and market impact excluded. Missing or late rows are not zero. Unknown liquidity is retained."}
    if as_of is None:
        report["status"]="MISSING_SOURCE_TIMESTAMP"
        return report
    signals = [s for s in research.get("signals",[]) if isinstance(s,dict)]
    ids = Counter(s["id"] for s in signals if isinstance(s.get("id"),str))
    excluded = Counter()
    cells = defaultdict(lambda: {"n":0,"gross":0.0,"net":0.0,"cost":0.0,"negative_cost":0,"missing":Counter()})
    for s in signals:
        sid,entry,price=s.get("id"),epoch(s.get("entry_time")),number(s.get("entry_price"))
        if not isinstance(sid,str) or not sid or ids[sid]!=1:
            excluded["duplicate_or_missing_id"]+=1; continue
        if str(s.get("execution_model_version"))!="4":
            excluded["legacy_execution"]+=1; continue
        strategy=s.get("strategy")
        if (entry is None or entry>as_of or price is None or price<=0
                or not isinstance(strategy,str) or not strategy or s.get("direction") not in ("LONG","SHORT")):
            excluded["invalid_entry_or_strategy"]+=1; continue
        liquidity=liquidity_group(s)
        marks=s.get("markouts") if isinstance(s.get("markouts"),dict) else {}
        for h in HORIZONS:
            mark=marks.get(str(h))
            reason=markout_rejection(mark,entry,h,as_of)
            cell=cells[(strategy,h,liquidity)]
            if reason:
                if reason=="missing_markout" and as_of < entry+(h+2)*3600:
                    reason="pending_or_grace"
                cell["missing"][reason]+=1; continue
            gross,net=number(mark.get("gross_return_pct")),number(mark.get("net_return_pct"))
            if gross is None:
                cell["missing"]["missing_or_invalid_gross"]+=1; continue
            cost=gross-net
            cell["n"]+=1; cell["gross"]+=gross; cell["net"]+=net; cell["cost"]+=cost
            cell["negative_cost"]+=int(cost<0)
    report["excluded_signals"]=dict(sorted(excluded.items()))
    for (strategy,h,liquidity),c in sorted(cells.items()):
        n=c["n"]
        report["rows"].append({"strategy":strategy,"horizon_hours":h,"liquidity_group":liquidity,
            "completed":n,"excluded_or_pending":dict(sorted(c["missing"].items())),
            "mean_gross_return_pct":round(c["gross"]/n,6) if n else None,
            "mean_cost_pct":round(c["cost"]/n,6) if n else None,
            "mean_net_return_pct":round(c["net"]/n,6) if n else None,
            "negative_cost_observations":c["negative_cost"]})
    return report

def main(argv=None):
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--state",default="live_research_state.json")
    cli.add_argument("--out",required=True)
    args=cli.parse_args(argv)
    with Path(args.out).open("x", encoding="utf-8") as handle:
        json.dump(cost_breakdown(read_research(Path(args.state))), handle, indent=2, allow_nan=False)
        handle.write("\n")

if __name__=="__main__":
    main()
