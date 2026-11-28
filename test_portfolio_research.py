import unittest
import research_backtest as rb
import portfolio_research as pr


def make_trade(pair, strategy, entry_time, exit_time, pnl, direction="LONG",
               entry=100.0, stop=99.0, split="IS"):
    return rb.Trade(strategy, pair, direction, entry_time, exit_time, entry,
                    entry + 1, stop, entry + 2, 10.0, pnl, 0.0, pnl,
                    "TARGET", split)


class PortfolioResearchTests(unittest.TestCase):
    def test_shared_portfolio_caps_concurrency_and_duplicate_pair(self):
        candidates = [
            make_trade("BTCUSD", "breakout", 100, 300, 10),
            make_trade("BTCUSD", "pullback", 110, 250, 10),
            make_trade("ETHUSD", "pullback", 120, 280, 10),
            make_trade("SOLUSD", "momentum_volume", 130, 290, 10),
            make_trade("XRPUSD", "mean_reversion", 140, 310, 10),
        ]
        accepted, stats = pr.portfolio_sim(candidates)
        self.assertEqual(len(accepted), 3)
        self.assertEqual(stats["blocked"]["duplicate_pair"], 1)
        self.assertEqual(stats["blocked"]["concurrency"], 1)

    def test_sizing_respects_all_in_stop_risk_and_notional(self):
        accepted, _ = pr.portfolio_sim([
            make_trade("BTCUSD", "breakout", 100, 300, 10)
        ])
        self.assertEqual(len(accepted), 1)
        trade = accepted[0]
        stop_fill = trade.stop * (1 - rb.SPREAD_PER_SIDE)
        all_in_stop_risk = (trade.entry - stop_fill) * trade.quantity
        self.assertLessEqual(all_in_stop_risk, pr.START_EQUITY * pr.RISK_FRACTION + 1e-8)
        self.assertLessEqual(trade.entry * trade.quantity,
                             pr.START_EQUITY * pr.POSITION_NOTIONAL_FRACTION + 1e-8)

    def test_reprice_trade_applies_new_spread_without_changing_raw_fill(self):
        base = 0.0004
        raw_entry, raw_exit, qty = 100.0, 110.0, 2.0
        t = rb.Trade("breakout", "BTCUSD", "LONG", 100, 200,
                     raw_entry * (1 + base), raw_exit * (1 - base),
                     99.0, 112.0, qty, 0.0, 0.0, 0.0, "TARGET", "IS")
        repriced = pr.reprice_trade(t, base, 0.0010)
        self.assertAlmostEqual(repriced.entry, raw_entry * 1.001)
        self.assertAlmostEqual(repriced.exit, raw_exit * 0.999)
        self.assertAlmostEqual(repriced.net_pnl,
                               (raw_exit * 0.999 - raw_entry * 1.001) * qty)
        self.assertEqual(repriced.fees, 0.0)

    def test_evaluates_all_fifteen_strategy_subsets(self):
        by_strategy = {name: [] for name in pr.STRATEGIES}
        results, _ = pr.evaluate(by_strategy)
        self.assertEqual(len(results), 15)
        self.assertIn("breakout+pullback+mean_reversion+momentum_volume", results)


if __name__ == "__main__":
    unittest.main()
