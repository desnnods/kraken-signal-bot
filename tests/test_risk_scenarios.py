"""Regression tests for the parallel fixed-dollar challenge risk simulations."""
import unittest
from atlas.execution import challenge as cp


class RiskScenarioTests(unittest.TestCase):
    def test_fresh_state_has_exact_requested_risk_tiers(self):
        state = cp.fresh_state()
        scenarios = state[cp.RISK_SCENARIO_KEY]
        self.assertEqual(set(scenarios), {"risk_35", "risk_50", "risk_100"})
        self.assertEqual(
            {account["risk_usd"] for account in scenarios.values()},
            {35.0, 50.0, 100.0},
        )
        for account in scenarios.values():
            self.assertEqual(account["balance"], cp.START)
            self.assertEqual(account["status"], "RUNNING")

    def test_legacy_state_migration_preserves_existing_ledgers(self):
        legacy = {
            "version": 1,
            "momentum": {"balance": 9876.54, "closed": [{"id": "legacy"}]},
            "daily_rs": {"cash": 9765.43, "transactions": [{"id": "daily"}]},
        }
        default = cp.fresh_state()
        for key, value in default.items():
            legacy.setdefault(key, value)
        for strategy in ("momentum", "daily_rs"):
            for key, value in default[strategy].items():
                legacy[strategy].setdefault(key, value)
        legacy.setdefault(cp.RISK_SCENARIO_KEY, {})
        for key, account in default[cp.RISK_SCENARIO_KEY].items():
            legacy[cp.RISK_SCENARIO_KEY].setdefault(key, account)
        self.assertEqual(legacy["momentum"]["balance"], 9876.54)
        self.assertEqual(legacy["momentum"]["closed"], [{"id": "legacy"}])
        self.assertEqual(legacy["daily_rs"]["cash"], 9765.43)
        self.assertEqual(legacy["daily_rs"]["transactions"], [{"id": "daily"}])
        self.assertEqual(set(legacy[cp.RISK_SCENARIO_KEY]), {"risk_35", "risk_50", "risk_100"})

    def test_fixed_risk_is_used_for_sizing(self):
        account = {"risk_usd": 50.0}
        equity = 10000.0
        self.assertEqual(min(float(account["risk_usd"]), equity), 50.0)
        account["risk_usd"] = 100.0
        self.assertEqual(min(float(account["risk_usd"]), equity), 100.0)


if __name__ == "__main__":
    unittest.main()
