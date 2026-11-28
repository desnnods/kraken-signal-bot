import unittest
from types import SimpleNamespace
import walk_forward_validation as wf


class WalkForwardValidationTests(unittest.TestCase):
    def test_summary_detects_static_failure_floor(self):
        returns = [(1, -0.02), (2, -0.02)]
        result = wf.summarize_path(returns)
        self.assertEqual(result["challenge_outcome"], "failure_floor_hit")
        self.assertIsNotNone(result["failure_floor_first_hit"])

    def test_summary_detects_profit_target(self):
        returns = [(1, 0.03), (2, 0.03)]
        result = wf.summarize_path(returns)
        self.assertEqual(result["challenge_outcome"], "profit_target_hit")
        self.assertIsNotNone(result["profit_target_first_hit"])

    def test_fixed_periods_are_chronological(self):
        self.assertLess(wf.date_ts(wf.PERIODS[0][1]), wf.date_ts(wf.PERIODS[1][1]))
        self.assertLess(wf.date_ts(wf.PERIODS[1][1]), wf.date_ts(wf.PERIODS[2][1]))


if __name__ == "__main__":
    unittest.main()
