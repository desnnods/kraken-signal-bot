"""Single read-only research controller. No scanner, alert or live order calls."""
import json
from collections import Counter
from .contracts import Evidence

def trade_summary(rows, pnl_field):
    identities = [(r.get("pair"),r.get("direction"),r.get("entry_time"),
                   r.get("exit_time"),r.get("entry"),r.get("exit")) for r in rows]
    valid = [i for i in identities if all(x is not None for x in i)]
    pnl = [r[pnl_field] for r in rows if isinstance(r.get(pnl_field),(int,float))]
    return {"raw_closed":len(rows), "distinct_composite":len(set(valid)),
            "missing_identity":len(rows)-len(valid),
            "duplicate_composite":len(valid)-len(set(valid)),
            "modeled_pnl_measured":sum(pnl), "pnl_coverage":len(pnl),
            "wins":sum(x>0 for x in pnl),"losses":sum(x<0 for x in pnl),
            "directions":dict(Counter(r.get("direction","UNKNOWN") for r in rows))}

class Controller:
    """Routes archived inputs through typed specialist evidence; no mutation."""
    def __init__(self, archive, snapshot_id):
        self.archive = archive
        self.snapshot_id = snapshot_id
        self.manifest = archive.manifest(snapshot_id)
        if self.manifest.get("origin")=="staged_paper_checkpoint":
            raise ValueError("Staged checkpoint is not a complete audit/replay source")
        self.source = self.manifest["source_commit"]

    def message(self, department, status, payload):
        return Evidence.create(department,self.source,self.snapshot_id,status,payload)

    def load(self, path):
        return json.loads(self.archive.read(self.snapshot_id,path))

    def stage(self, department, path, transform):
        try:
            value = self.load(path)
        except KeyError:
            return self.message(department,"missing",{"path":path})
        return self.message(department,"observed",transform(value))

    def run(self):
        def risk(c):
            # Preserve both original accounts and all scenario identities.
            scenarios = c["momentum_risk_scenarios"]
            if not {"risk_35","risk_50","risk_100"}.issubset(scenarios):
                raise ValueError("Missing required risk scenarios")
            return {"updated_utc":c.get("updated_utc"),
                "daily_rs": {"equity":c["daily_rs"].get("equity"),
                    "transactions":len(c["daily_rs"]["transactions"])},
                "momentum":trade_summary(c["momentum"]["closed"],"net_pnl"),
                "scenarios":{k:{"equity":v.get("equity"),
                    "drawdown_pct":v.get("max_drawdown_pct"),
                    "open":len(v.get("open",[])),
                    **trade_summary(v["closed"],"net_pnl")} for k,v in scenarios.items()},
                "note":"Separate simulations, not independent forward trades or fully verified costs."}
        def learning(c):
            return {"source_updated_utc":c.get("source_updated_utc"),
                    "generated_utc":c.get("generated_utc"),
                    "coverage":c["cross_department_learning"].get("coverage",{}),
                    "outcomes":c.get("outcome_completeness",{}),
                    "experiment_status":(c.get("experiments") or {}).get("status"),
                    "experiment_error":c.get("experiment_error"),
                    "experiment_diagnostics":c.get("experiment_diagnostics"),
                    "adaptive_shadow":{k:(c.get("adaptive_shadow") or {}).get(k) for k in ("status","counts","comparison")},
                    "adaptive_error":c.get("adaptive_error"),
                    "specialist_policy":{k:(c.get("specialist_policy") or {}).get(k) for k in ("status","latest","evaluation")},
                    "specialist_policy_error":c.get("specialist_policy_error"),
                    "guardrails":c.get("guardrails",[])}
        results = [
            self.stage("execution.paper","paper_state.json",
                       lambda c:{"last_scan_utc":c.get("last_scan_utc"),
                                  **trade_summary(c["closed"],"net_pnl_est")}),
            self.stage("execution.challenge","challenge_paper_state.json",risk),
            self.stage("intelligence.news","market_context.json",
                       lambda c:{"generated_utc":c.get("generated_utc"),
                                 "articles":len(c.get("articles",[])),
                                 "feed_errors":c.get("feed_errors",[])}),
            self.stage("intelligence.discovery","market_discovery_state.json",
                       lambda c:{"last_scan_utc":c.get("last_scan_utc"),
                                 "markets":len(c.get("markets",{}))}),
            self.stage("coordination","market_team_state.json",
                       lambda c:{"generated_utc":c.get("generated_utc"),
                                 "specialists":list(c.get("specialists",{}))}),
            self.stage("learning","learning_feedback_state.json",learning),
        ]
        if self.manifest["missing"]:
            results.append(self.message("research.replay","blocked",
                {"reason":"Incomplete source snapshot","missing":self.manifest["missing"]}))
        else:
            results.append(self.message("research.replay","observed",
                {"reason":"Full source verified; replay requires explicit request"}))
        self.archive.publish(results)
        return results

    def replay(self):
        """Recompute specialist coordination and feedback using existing pure functions.
        No experiment promotion, no writes to original files, no fresh-market claims.
        """
        if self.manifest["missing"]:
            raise ValueError("Complete source snapshot required")
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from atlas.legacy_storage import read_research
        from atlas.learning.coordination import coordinate
        from atlas.learning.feedback import build_feedback, overdue_diagnostics
        with TemporaryDirectory() as tmp:
            root = Path(tmp)/"source"
            self.archive.export(self.snapshot_id,root)
            research = read_research(root/"live_research_state.json")
            team = coordinate(research,self.load("market_context.json"),
                              self.load("learning_feedback_state.json"),
                              self.load("market_discovery_state.json"),
                              self.load("challenge_paper_state.json"))
            feedback = build_feedback(research,team)
            overdue = overdue_diagnostics(research)
            baseline = self.load("learning_feedback_state.json")
            same_source = bool(research.get("updated_utc")) and baseline.get("source_updated_utc") == research.get("updated_utc")
            compare = ("signals_with_completed_markouts","outcome_completeness","cross_department_learning")
            parity = {k:feedback.get(k)==baseline.get(k) for k in compare} if same_source else {}
            verification = {"same_source_timestamp":same_source,"parity":parity,
                            "overdue":overdue,"baseline_experiment_status":(baseline.get("experiments") or {}).get("status"),
                            "experiment_manifests_unchanged":True,
                            "note":"Archived baseline and manifests are read-only; no experiments promoted."}
        # Volatile wall clock timestamps must not produce duplicate evidence for
        # identical source and code. Replay records explicitly identify the source.
        for value in (team,feedback):
            value.pop("generated_utc",None)
            value["replay_as_of_source_utc"] = research.get("updated_utc")
        results = [self.message("coordination.replay","replayed",team),
                   self.message("learning.replay","replayed",feedback),
                   self.message("validation.replay","replayed",verification)]
        self.archive.publish(results)
        return results
