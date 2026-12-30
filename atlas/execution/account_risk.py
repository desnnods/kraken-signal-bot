"""One isolated experimental paper account; no access to legacy account files."""
from copy import deepcopy
from atlas.identity import digest,execution_id
from atlas.learning.adapters import number,epoch,markout_rejection

VERSION="atlas-account-risk-v1"
DEFAULT_LIMITS={"starting_equity_usd":10000.0,"notional_usd":100.0,
 "gross_exposure_usd":1000.0,"market_exposure_usd":500.0,
 "daily_loss_usd":100.0,"total_loss_usd":300.0,"quote_max_age_seconds":900}
FEE_PER_SIDE=.0026
SLIPPAGE_PER_SIDE=.0005

def seal(s):
    s["sha256"]=digest({k:v for k,v in s.items() if k!="sha256"})
    return s

def verify(s):
    if (s.get("version")!=VERSION or s.get("mode")!="isolated_paper_only" or
            s.get("limits")!=DEFAULT_LIMITS or s.get("sha256")!=digest({k:v for k,v in s.items() if k!="sha256"})):
        raise ValueError("Invalid paper account checkpoint")
    return s

def create(account_id,now):
    if not isinstance(account_id,str) or not account_id.startswith("isolated-") or number(now) is None:
        raise ValueError("Explicit isolated account identity required")
    start=DEFAULT_LIMITS["starting_equity_usd"]
    return seal({"version":VERSION,"mode":"isolated_paper_only","account_id":account_id,
       "limits":dict(DEFAULT_LIMITS),"activated_epoch":now,"realized_equity_usd":start,
       "last_equity_usd":start,"last_epoch":now,"day":int(now//86400),
       "day_start_equity_usd":start,"daily_halted":False,"total_halted":False,
       "pending":{},"open":{},"events":[],"used_execution_ids":[]})

def quote_at(quotes,pair,now):
    q=quotes.get(pair)
    if not isinstance(q,dict): return None
    bid,ask,at=(number(q.get(k)) for k in ("bid","ask","observed_epoch"))
    if bid is None or ask is None or at is None or not 0<bid<=ask or not 0<=now-at<=DEFAULT_LIMITS["quote_max_age_seconds"]:
        return None
    return bid,ask,at

def assess(previous,quotes,now):
    verify(previous)
    if number(now) is None or now<previous["last_epoch"]: raise ValueError("Account time moved backwards")
    s=deepcopy(previous)
    gross=0.0; by_market={}; pnl=0.0
    for p in s["pending"].values():
        v=p["notional_usd"]; gross+=v;by_market[p["pair"]]=by_market.get(p["pair"],0)+v
    for p in s["open"].values():
        q=quote_at(quotes,p["pair"],now)
        if q is None:
            return s,{"status":"UNAVAILABLE","reason":"STALE_OR_MISSING_OPEN_POSITION_QUOTE"}
        bid,ask,_=q
        direction=p["direction"]
        price=bid*(1-SLIPPAGE_PER_SIDE) if direction=="LONG" else ask*(1+SLIPPAGE_PER_SIDE)
        value=p["notional_usd"]*price/p["entry_price"]
        gross+=value;by_market[p["pair"]]=by_market.get(p["pair"],0)+value
        raw=(price/p["entry_price"]-1)*(1 if direction=="LONG" else -1)
        pnl+=p["notional_usd"]*(raw-2*FEE_PER_SIDE)
    equity=s["realized_equity_usd"]+pnl
    day=int(now//86400)
    if day!=s["day"]:
        # Anchor to last observed equity, not a possibly already-losing first mark.
        s.update(day=day,day_start_equity_usd=s["last_equity_usd"],daily_halted=False)
    s.update(last_equity_usd=equity,last_epoch=now)
    s["daily_halted"] |= s["day_start_equity_usd"]-equity>=s["limits"]["daily_loss_usd"]
    s["total_halted"] |= s["limits"]["starting_equity_usd"]-equity>=s["limits"]["total_loss_usd"]
    return seal(s),{"status":"OBSERVED","equity_usd":equity,"gross_exposure_usd":gross,
        "market_exposure_usd":by_market,"daily_loss_usd":max(0,s["day_start_equity_usd"]-equity),
        "daily_halted":s["daily_halted"],"total_halted":s["total_halted"]}

def reserve(previous,signal_id,pair,direction,strategy_version,horizon,quotes,now):
    s,view=assess(previous,quotes,now)
    key=execution_id(s["account_id"],signal_id,strategy_version)
    n=s["limits"]["notional_usd"]
    if key in s["used_execution_ids"]: return s,"DUPLICATE"
    if direction not in ("LONG","SHORT") or horizon not in (1,4,24,72,168): raise ValueError("Invalid orderless reservation")
    if view["status"]!="OBSERVED": return s,view["reason"]
    if view["total_halted"]: return s,"TOTAL_LOSS_LIMIT"
    if view["daily_halted"]: return s,"DAILY_LOSS_LIMIT"
    if view["gross_exposure_usd"]+n>min(s["limits"]["gross_exposure_usd"],view["equity_usd"]):return s,"GROSS_EXPOSURE_LIMIT"
    if view["market_exposure_usd"].get(pair,0)+n>s["limits"]["market_exposure_usd"]:return s,"MARKET_EXPOSURE_LIMIT"
    s["used_execution_ids"].append(key)
    s["pending"][key]={"signal_id":signal_id,"pair":pair,"direction":direction,"strategy_version":strategy_version,
        "horizon":horizon,"notional_usd":n,"reserved_epoch":now}
    s["events"].append({"type":"RESERVED","execution_id":key,"signal_id":signal_id,"epoch":now})
    return seal(s),"RESERVED"

def fill(previous,key,quotes,now):
    s,view=assess(previous,quotes,now)
    p=s["pending"].get(key)
    if p is None: return s,"NO_RESERVATION"
    q=quote_at(quotes,p["pair"],now)
    if (view["status"]!="OBSERVED" or s["daily_halted"] or s["total_halted"] or q is None or
            q[2]<p["reserved_epoch"] or now-p["reserved_epoch"]>s["limits"]["quote_max_age_seconds"] or
            view["gross_exposure_usd"]>min(s["limits"]["gross_exposure_usd"],view["equity_usd"]) or
            view["market_exposure_usd"][p["pair"]]>s["limits"]["market_exposure_usd"]):
        s["pending"].pop(key);s["events"].append({"type":"CANCELED","execution_id":key,"signal_id":p["signal_id"],"epoch":now})
        return seal(s),"RISK_OR_QUOTE_REJECTED"
    bid,ask,at=q
    entry=ask*(1+SLIPPAGE_PER_SIDE) if p["direction"]=="LONG" else bid*(1-SLIPPAGE_PER_SIDE)
    s["open"][key]={**s["pending"].pop(key),"entry_price":entry,"entry_time":at}
    s["events"].append({"type":"PAPER_FILL","execution_id":key,"signal_id":p["signal_id"],"epoch":at,"price":entry})
    return seal(s),"ENTERED_PAPER"

def settle(previous,key,mark,now,quotes):
    verify(previous)
    if now<previous["last_epoch"]: raise ValueError("Account time moved backwards")
    p=previous["open"].get(key)
    if p is None or not isinstance(mark,dict) or mark.get("signal_id")!=p["signal_id"]:
        raise ValueError("Unlinked paper outcome")
    if markout_rejection(mark,p["entry_time"],p["horizon"],now): raise ValueError("Invalid paper outcome timing")
    s=deepcopy(previous);s["open"].pop(key)
    pnl=p["notional_usd"]*number(mark["net_return_pct"])/100
    s["realized_equity_usd"]+=pnl
    s["events"].append({"type":"SETTLED","execution_id":key,"signal_id":p["signal_id"],"epoch":now,"pnl_usd":pnl})
    s,view=assess(seal(s),quotes,now)
    return s,view
