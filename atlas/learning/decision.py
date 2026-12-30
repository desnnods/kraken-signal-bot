"""One causal decision pathway for a separate, explicitly enabled paper session."""
from copy import deepcopy
from atlas import identity
from atlas.learning import register,evolution as evo,policy
from atlas.learning.adapters import epoch,number,markout_rejection
from atlas.learning.cost_report import liquidity_group
from atlas.execution import account_risk as risk

VERSION="atlas-paper-decision-v1"

class Session:
    def __init__(self, account, registry, *, previous=None, quotes=None):
        risk.verify(account);register.verify(registry)
        self.account=deepcopy(account);self.registry=deepcopy(registry)
        self.quotes=deepcopy(quotes or {})
        self.decisions={};self.outcomes={};self.execution_results={};self.errors=[]
        if previous is not None:
            if (previous.get("version")!=VERSION or previous.get("sha256")!=identity.digest({k:v for k,v in previous.items() if k!="sha256"})
                    or previous["account"]!=account):
                raise ValueError("Invalid separate decision checkpoint")
            # Registry is allowed to advance only by appending events.
            old=previous["registry"]["events"]
            if registry["events"][:len(old)]!=old:
                raise ValueError("Register history changed")
            self.decisions=deepcopy(previous["decisions"]);self.outcomes=deepcopy(previous["outcomes"])
            self.execution_results=deepcopy(previous["execution_results"]);self.errors=deepcopy(previous["errors"])
    def decide(self, signal, now):
        sid=identity.verify(signal)
        if sid in self.decisions: raise ValueError("Duplicate decision")
        if signal.get("entry_price") is not None or signal.get("markouts"):
            raise ValueError("Decision requires pre-quote signal")
        d=signal["shadow_decision"];policy.verify(d)
        if d["signal_id"]!=sid or not epoch(signal["detected_utc"])<=d["decision_epoch"]<=now:
            raise ValueError("Invalid prior specialist evidence")
        if now<self.account["activated_epoch"]: raise ValueError("Pre-activation decision")
        options=[(k,v) for k,v in self.registry["entries"].items()
                 if v["status"]=="PAPER" and v["updated_epoch"]<=now and
                 v["policy"]["strategy"]==signal["strategy"] and v["policy"]["direction"]==signal["direction"]]
        reason="NO_VALIDATED_PAPER_STRATEGY";key=None;ex=None;horizon=4
        if self.errors:
            reason="SESSION_FAILURE"
        elif len(options)>1:
            reason="AMBIGUOUS_PAPER_VERSION"
        elif len(options)==1:
            key,entry=options[0];p=evo.Policy(**entry["policy"]);horizon=p.horizon
            f=signal["features"]
            row=evo.Observation(sid,signal["pair"],int(now//86400),signal["strategy"],signal["direction"],
                 number(f.get("relative_volume")),number(f.get("return_4h_pct")),None,None)
            # v4 policies are canonical; if a later approved v5 adds liquidity,
            # the observation must be passed with that field before enabling it.
            if hasattr(row,"liquidity"):
                from dataclasses import replace
                row=replace(row,liquidity=liquidity_group(signal))
            if not p.accepts(row):
                reason="REGISTERED_POLICY_REJECTED"
            elif d["action"]!="SELECT":
                reason="SPECIALIST_"+d["action"]+":"+d["reason"]
            else:
                self.account,reason=risk.reserve(self.account,sid,signal["pair"],signal["direction"],key,horizon,self.quotes,now)
                if reason=="RESERVED":
                    ex=identity.execution_id(self.account["account_id"],sid,key)
        record={"signal_id":sid,"strategy_version":key,"action":"SELECT" if ex else "SKIP",
                "reason":reason,"decision_epoch":now,"identity_sha256":signal["identity"]["sha256"],
                "specialist_decision_sha256":d["sha256"],"execution_id":ex,"horizon":horizon}
        self.decisions[sid]={**record,"sha256":identity.digest(record)}
        return self.decisions[sid]
    def observe_quote(self,pair,quote,at):
        if quote:
            self.quotes[pair]={"bid":quote["bid"],"ask":quote["ask"],"observed_epoch":at}
    def execute(self,signal,at):
        sid=identity.verify(signal);d=self.decisions.get(sid)
        if not d or sid in self.execution_results:return
        if d["execution_id"] is None:
            self.execution_results[sid]={"status":"SKIPPED","signal_id":sid,"reason":d["reason"]}
            return
        if signal.get("entry_price") is None:
            # Remove any stale prior quote; reserve is canceled, not filled.
            self.quotes.pop(signal["pair"],None)
        self.account,status=risk.fill(self.account,d["execution_id"],self.quotes,at)
        self.execution_results[sid]={"status":status,"signal_id":sid,"execution_id":d["execution_id"]}
    def reconcile(self,research,now):
        for s in research.get("signals",[]):
            sid=s.get("id")
            d=self.decisions.get(sid)
            if d is None or sid in self.outcomes:continue
            identity.verify(s)
            h=d["horizon"];mark=(s.get("markouts") or {}).get(str(h));entry=epoch(s.get("entry_time"))
            if not isinstance(mark,dict) or mark.get("signal_id")!=sid or markout_rejection(mark,entry,h,now):continue
            result=self.execution_results.get(sid,{})
            if result.get("status")=="ENTERED_PAPER":
                ex=d["execution_id"];position=self.account["open"].get(ex)
                if not position or position["entry_time"]!=entry or abs(position["entry_price"]-s["entry_price"])>1e-8:
                    raise ValueError("Paper fill differs from causal research quote")
                self.account,_=risk.settle(self.account,ex,mark,now,self.quotes)
            self.outcomes[sid]={"signal_id":sid,"execution_id":d["execution_id"],
                "classification":"PAPER_SETTLED" if result.get("status")=="ENTERED_PAPER" else "SKIPPED_COUNTERFACTUAL",
                "horizon":h,"markout":deepcopy(mark)}
    def checkpoint(self):
        body={"version":VERSION,"mode":"isolated_paper_only","account":self.account,"registry":self.registry,
            "decisions":self.decisions,"execution_results":self.execution_results,"outcomes":self.outcomes,"errors":self.errors}
        return {**deepcopy(body),"sha256":identity.digest(body)}
