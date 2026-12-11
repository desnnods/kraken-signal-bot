import unittest
from unittest.mock import patch
import challenge_paper as cp


class MomentumExecutionCostTests(unittest.TestCase):
    def test_execution_fill_prices_apply_adverse_costs_to_both_directions(self):
        self.assertAlmostEqual(cp.execution_fill_price(100.0, "LONG", "entry"), 100.06)
        self.assertAlmostEqual(cp.execution_fill_price(100.0, "LONG", "exit"), 99.94)
        self.assertAlmostEqual(cp.execution_fill_price(100.0, "SHORT", "entry"), 99.94)
        self.assertAlmostEqual(cp.execution_fill_price(100.0, "SHORT", "exit"), 100.06)

    def test_closed_trade_records_round_trip_cost_without_double_charging_pnl(self):
        account = {"balance": 10000.0, "open": [{
            "pair": "P", "direction": "LONG", "entry": 100.06,
            "entry_reference_price": 100.0, "entry_execution_cost": 0.6,
            "qty": 10.0, "stop": 90.0, "target": 110.0,
            "entry_time": 1, "last_checked_time": 1,
        }], "closed": []}
        bars = {"P": [{
            "time": 2, "open": 100.0, "high": 111.0,
            "low": 99.0, "close": 109.0,
        }]}

        cp.manage_momentum(account, bars, {})

        trade = account["closed"][0]
        self.assertEqual(trade["exit_reason"], "TARGET")
        self.assertAlmostEqual(trade["exit"], 110.0 * 0.9994)
        self.assertAlmostEqual(trade["entry_execution_cost"], 0.6)
        self.assertAlmostEqual(trade["exit_execution_cost"], 0.66)
        self.assertAlmostEqual(trade["total_execution_cost"], 1.26)
        self.assertEqual(trade["execution_cost_model"], "spread_plus_slippage_only")
        self.assertAlmostEqual(trade["net_pnl"], 98.74)
        self.assertAlmostEqual(account["balance"], 10098.74)

    def test_legacy_trade_entry_cost_is_reconstructed_on_terminal_close(self):
        account = {"balance": 10000.0, "open": [{
            "pair": "P", "direction": "LONG", "entry": 100.06, "qty": 10.0,
            "stop": 90.0, "target": 150.0,
        }], "pending": [], "closed": []}
        cp.close_momentum_positions(account, {"P": 110.0}, "TEST", exit_time=456)
        trade = account["closed"][0]
        self.assertAlmostEqual(trade["entry_reference_price"], 100.0)
        self.assertAlmostEqual(trade["entry_execution_cost"], 0.6)
        self.assertAlmostEqual(trade["exit_execution_cost"], 0.66)
        self.assertAlmostEqual(trade["total_execution_cost"], 1.26)


def make_bars(count, start=1_700_000_000, step=86400, rising=True):
    rows = []
    for i in range(count):
        close = 100.0 + i if rising else 500.0 - i
        rows.append({"time": start + i*step, "open": close, "high": close*1.01,
                     "low": close*0.99, "close": close, "volume": 100000.0})
    return rows


class ChallengePaperTests(unittest.TestCase):
    def test_donchian_signal_is_bounded(self):
        signal = cp.donchian_signal([100.0 + i for i in range(400)])
        self.assertGreaterEqual(signal, 0.0)
        self.assertLessEqual(signal, 1.0)
        self.assertEqual(signal, 1.0)

    def test_daily_features_reject_short_history(self):
        self.assertIsNone(cp.daily_features(make_bars(60)))

    def test_daily_features_use_prior_volume_and_recent_returns(self):
        bars = make_bars(400)
        features = cp.daily_features(bars)
        self.assertIsNotNone(features)
        self.assertGreater(features["sigma"], 0)
        self.assertEqual(features["median_volume"], 100000.0 * 483.5)
        self.assertEqual(features["day"], bars[-1]["time"])

    def test_momentum_signal_rejects_insufficient_history(self):
        self.assertIsNone(cp.momentum_signal(make_bars(60, step=3600),
                                             make_bars(100, step=14400)))

    def test_bearish_btc_regime_liquidates_daily_positions_when_no_setup_exists(self):
        btc_bars = make_bars(400, rising=False)
        account = {"cash": 9000.0, "positions": {
            "XXBTZUSD": {"qty": 1.0, "last_price": 1000.0}},
            "status": "RUNNING", "last_signal_day": None,
            "equity": 10000.0, "peak": 10000.0}
        universe = [{"pair":"XXBTZUSD","base":"XBT","price":1000.0,"quote_volume":5e8}]
        changed = cp.update_daily_rs(account, universe, {"XXBTZUSD":btc_bars})
        self.assertTrue(changed)
        self.assertEqual(account["positions"], {})
        self.assertGreater(account["cash"], 9990.0)

    def test_held_market_remains_in_universe_below_liquidity_floor(self):
        pairs = {
            "AAAUSD": {"status": "online", "wsname": "AAA/USD", "altname": "AAAUSD"},
            "BBBUSD": {"status": "online", "wsname": "BBB/USD", "altname": "BBBUSD"},
        }
        tickers = {
            "AAAUSD": {"c": ["10"], "v": ["1", "500"]},
            "BBBUSD": {"c": ["10"], "v": ["1", "200000"]},
        }
        with patch.object(cp, "api", side_effect=[pairs, tickers]):
            universe = cp.get_universe({"AAAUSD"})
        names = {x["altname"] for x in universe}
        self.assertIn("AAAUSD", names)
        self.assertIn("BBBUSD", names)

    def test_daily_rebalance_records_execution_and_cost(self):
        bars = make_bars(400)
        account = {"cash": 10000.0, "positions": {}, "status": "RUNNING",
                   "last_signal_day": None, "equity": 10000.0, "peak": 10000.0}
        universe = [
            {"pair": "XXBTZUSD", "base": "XBT", "price": bars[-1]["close"], "quote_volume": 5e8},
            {"pair": "XETHZUSD", "base": "ETH", "price": bars[-1]["close"], "quote_volume": 2e8},
        ]
        changed = cp.update_daily_rs(account, universe,
            {"XXBTZUSD": bars, "XETHZUSD": bars})
        self.assertTrue(changed)
        self.assertTrue(account["transactions"])
        self.assertTrue(all(x["side"] == "BUY" for x in account["transactions"]))
        self.assertTrue(all(x["estimated_cost"] > 0 for x in account["transactions"]))

    def test_daily_rs_persists_diagnostics_when_btc_regime_is_bearish(self):
        btc_bars = make_bars(400, rising=False)
        account = {"cash": 10000.0, "positions": {}, "status": "RUNNING",
                   "last_signal_day": None, "equity": 10000.0, "peak": 10000.0}
        universe = [{"pair":"XXBTZUSD","base":"XBT","price":btc_bars[-1]["close"],
                     "quote_volume":500_000_000.0}]
        changed = cp.update_daily_rs(account, universe, {"XXBTZUSD":btc_bars})
        self.assertTrue(changed)
        diag = account["diagnostics"]
        self.assertFalse(diag["btc_bull"])
        self.assertEqual(diag["selected_markets"], 0)
        self.assertEqual(diag["target_exposure_pct"], 0.0)
        self.assertEqual(diag["markets_with_daily_data"], 1)

    def test_daily_rs_reports_setups_blocked_by_btc_regime(self):
        btc_bars = make_bars(400, rising=False)
        alt_bars = make_bars(400, rising=True)
        account = {"cash": 10000.0, "positions": {}, "status": "RUNNING",
                   "last_signal_day": None, "equity": 10000.0, "peak": 10000.0}
        universe = [
            {"pair": "XXBTZUSD", "base": "XBT", "price": btc_bars[-1]["close"],
             "quote_volume": 500_000_000.0},
            {"pair": "AAAUSD", "base": "AAA", "price": alt_bars[-1]["close"],
             "quote_volume": 10_000_000.0},
        ]

        changed = cp.update_daily_rs(
            account, universe, {"XXBTZUSD": btc_bars, "AAAUSD": alt_bars}
        )

        self.assertTrue(changed)
        diag = account["diagnostics"]
        self.assertFalse(diag["btc_bull"])
        self.assertEqual(diag["strategy_qualified_markets"], 1)
        self.assertEqual(diag["blocked_by_btc_regime"], 0)
        self.assertEqual(diag["eligible_markets"], 1)
        self.assertEqual(diag["selected_markets"], 1)
        self.assertTrue(account.get("transactions", []))

    def test_daily_rs_reports_actual_exposure_on_repeated_candle(self):
        bars = make_bars(400)
        day = bars[-1]["time"]
        account = {
            "cash": 9000.0,
            "positions": {"AAAUSD": {"qty": 10.0, "last_price": 100.0}},
            "status": "RUNNING", "last_signal_day": day,
            "equity": 10000.0, "peak": 10000.0,
        }
        universe = [{"pair": "AAAUSD", "base": "AAA", "price": 100.0,
                     "quote_volume": 5_000_000.0}]
        changed = cp.update_daily_rs(account, universe, {"AAAUSD": bars})
        self.assertFalse(changed)
        diag = account["diagnostics"]
        self.assertEqual(diag["target_exposure_pct"], 0.0)
        self.assertAlmostEqual(diag["actual_exposure_pct"], 10.0)

    def test_daily_actual_exposure_uses_marked_prices_and_equity(self):
        account = {"cash": 800.0, "positions": {
            "P": {"qty": 2.0, "last_price": 90.0},
            "Q": {"qty": 1.0, "last_price": 100.0},
        }}
        self.assertAlmostEqual(cp.daily_actual_exposure_pct(
            account, {"P": 100.0}), 300.0 / 1100.0 * 100.0)

    def test_daily_rs_refreshes_diagnostics_without_rebalancing_same_day(self):
        bars = make_bars(400)
        day = bars[-1]["time"]
        account = {"cash": 10000.0, "positions": {}, "status": "RUNNING",
                   "last_signal_day": day, "equity": 10000.0, "peak": 10000.0}
        universe = [{"pair":"XXBTZUSD","base":"XBT","price":bars[-1]["close"],
                     "quote_volume":500_000_000.0}]
        changed = cp.update_daily_rs(account, universe, {"XXBTZUSD":bars})
        self.assertFalse(changed)
        self.assertIn("diagnostics", account)
        self.assertEqual(account["diagnostics"]["latest_daily_bar_time"], day)
        self.assertGreaterEqual(account["diagnostics"]["eligible_markets"], 0)

    def test_daily_liquidation_equity_includes_exit_costs(self):
        account = {"cash": 0.0, "positions": {
            "P": {"qty": 100.0, "last_price": 112.04}}}
        net_equity = cp.daily_liquidation_equity(account, {"P": 112.04})
        self.assertLess(net_equity, 11204.0)
        self.assertAlmostEqual(net_equity, 11204.0 * (1 - cp.SPREAD - cp.SLIPPAGE - cp.COMMISSION_PER_SIDE))

    def test_daily_terminal_liquidation_records_sell_fill_and_cost(self):
        account = {"cash": 9000.0, "positions": {
            "P": {"qty": 10.0, "last_price": 100.0}}, "transactions": []}
        cp.liquidate_daily_positions(account, {"P": 100.0},
                                     "CHALLENGE_TARGET", timestamp=123)
        self.assertEqual(account["positions"], {})
        self.assertAlmostEqual(account["cash"], 9996.8)
        self.assertEqual(account["transactions"][-1]["reason"], "CHALLENGE_TARGET")
        self.assertAlmostEqual(account["transactions"][-1]["estimated_cost"], 3.2)
        self.assertAlmostEqual(account["transactions"][-1]["commission_estimate"], 2.6)

    def test_daily_terminal_liquidation_records_every_position(self):
        account = {
            "cash": 8000.0,
            "positions": {
                "P1": {"qty": 2.0, "last_price": 100.0},
                "P2": {"qty": 3.0, "last_price": 50.0},
            },
            "transactions": [],
        }
        cp.liquidate_daily_positions(
            account, {"P1": 110.0}, "CHALLENGE_TARGET", timestamp=789
        )
        self.assertEqual(account["positions"], {})
        self.assertEqual({x["pair"] for x in account["transactions"]}, {"P1", "P2"})
        self.assertEqual(len(account["transactions"]), 2)
        self.assertAlmostEqual(account["cash"], 8000.0 + 220.0*0.9968 + 150.0*0.9968)
        by_pair = {x["pair"]: x for x in account["transactions"]}
        self.assertAlmostEqual(by_pair["P1"]["estimated_cost"], 220.0*0.0032)
        self.assertAlmostEqual(by_pair["P2"]["estimated_cost"], 150.0*0.0032)

    def test_daily_terminal_liquidation_handles_no_positions(self):
        account = {"cash": 9700.0, "positions": {}, "transactions": []}
        cp.liquidate_daily_positions(
            account, {}, "CHALLENGE_FAILURE", timestamp=790
        )
        self.assertEqual(account["cash"], 9700.0)
        self.assertEqual(account["positions"], {})
        self.assertEqual(account["transactions"], [])
        self.assertEqual(account["equity"], 9700.0)

    def test_momentum_terminal_liquidation_records_closed_trade(self):
        account = {"balance": 10000.0, "open": [{
            "pair": "P", "direction": "LONG", "entry": 100.0, "qty": 1.0,
            "stop": 90.0, "target": 150.0}], "pending": [], "closed": []}
        cp.close_momentum_positions(account, {"P": 120.0},
                                    "CHALLENGE_TARGET", exit_time=456)
        self.assertEqual(account["open"], [])
        self.assertEqual(account["pending"], [])
        self.assertEqual(len(account["closed"]), 1)
        self.assertEqual(account["closed"][0]["exit_reason"], "CHALLENGE_TARGET")
        self.assertGreater(account["closed"][0]["total_execution_cost"], 0.0)
        self.assertAlmostEqual(
            account["closed"][0]["total_execution_cost"],
            account["closed"][0]["entry_execution_cost"]
            + account["closed"][0]["exit_execution_cost"],
        )
        self.assertAlmostEqual(account["balance"], 120.0*(1-cp.SPREAD-cp.SLIPPAGE)-100.0+10000.0)

    def test_new_momentum_trade_commission_is_included_in_net_pnl_and_cost_ledger(self):
        account = {"balance": 10000.0, "open": [{
            "pair": "P", "direction": "LONG", "entry": 100.0, "qty": 2.0,
            "entry_execution_cost": 0.12,
            "commission_per_side": cp.COMMISSION_PER_SIDE,
            "entry_commission_est": 100.0 * 2.0 * cp.COMMISSION_PER_SIDE,
            "stop": 90.0, "target": 150.0,
        }], "pending": [], "closed": []}
        cp.close_momentum_positions(account, {"P": 110.0}, "TEST", exit_time=456)
        trade = account["closed"][0]
        expected_commission = (100.0 * 2.0 + trade["exit"] * 2.0) * cp.COMMISSION_PER_SIDE
        self.assertAlmostEqual(trade["commission_estimate"], expected_commission)
        self.assertAlmostEqual(trade["net_pnl"], trade["gross_pnl"] - expected_commission)
        self.assertAlmostEqual(trade["total_execution_cost"],
                               trade["spread_slippage_execution_cost"] + expected_commission)
        self.assertAlmostEqual(account["balance"], 10000.0 + trade["net_pnl"])

    def test_momentum_time_exit_closes_stale_long_at_completed_close(self):
        account = {"balance": 10000.0, "open": [{
            "pair": "P", "direction": "LONG", "entry": 100.0, "qty": 2.0,
            "stop": 80.0, "target": 150.0, "entry_time": 1000,
            "last_checked_time": 1000,
        }], "closed": []}
        exit_time = 1000 + cp.MAX_HOLDING_HOURS * 3600
        bars = {"P": [{
            "time": exit_time, "open": 110.0, "high": 112.0,
            "low": 108.0, "close": 111.0,
        }]}
        cp.manage_momentum(account, bars, {})
        self.assertEqual(account["open"], [])
        self.assertEqual(account["closed"][0]["exit_reason"], "TIME")
        self.assertAlmostEqual(account["closed"][0]["exit"],
                               111.0 * (1-cp.SPREAD-cp.SLIPPAGE))

    def test_momentum_time_exit_does_not_close_before_limit(self):
        account = {"balance": 10000.0, "open": [{
            "pair": "P", "direction": "SHORT", "entry": 100.0, "qty": 1.0,
            "stop": 120.0, "target": 70.0, "entry_time": 1000,
            "last_checked_time": 1000,
        }], "closed": []}
        bars = {"P": [{
            "time": 1000 + (cp.MAX_HOLDING_HOURS-1)*3600,
            "open": 99.0, "high": 101.0, "low": 98.0, "close": 99.5,
        }]}
        cp.manage_momentum(account, bars, {})
        self.assertEqual(len(account["open"]), 1)
        self.assertEqual(account["closed"], [])

    def test_momentum_stop_gap_uses_adverse_open(self):
        account = {"balance": 10000.0, "open": [{
            "pair": "P", "direction": "LONG", "entry": 100.0, "qty": 1.0,
            "stop": 90.0, "target": 120.0, "last_checked_time": 1
        }], "closed": []}
        bars = {"P": [{"time": 2, "open": 80.0, "high": 85.0,
                       "low": 75.0, "close": 82.0}]}
        cp.manage_momentum(account, bars, {})
        self.assertEqual(len(account["closed"]), 1)
        self.assertEqual(account["closed"][0]["exit_reason"], "STOP")
        self.assertAlmostEqual(account["closed"][0]["exit"],
                               80.0 * (1 - cp.SPREAD - cp.SLIPPAGE))

    def test_stop_fill_only_moves_to_open_when_gap_is_adverse(self):
        self.assertEqual(cp.stop_fill_price("LONG", 80.0, 90.0), 80.0)
        self.assertEqual(cp.stop_fill_price("LONG", 95.0, 90.0), 90.0)
        self.assertEqual(cp.stop_fill_price("SHORT", 110.0, 105.0), 110.0)
        self.assertEqual(cp.stop_fill_price("SHORT", 100.0, 105.0), 105.0)

    def test_momentum_equity_history_tracks_mark_to_market_drawdown(self):
        account = {"balance": 10000.0}
        cp.record_momentum_equity(account, 10000.0, timestamp=1)
        cp.record_momentum_equity(account, 9900.0, timestamp=2)
        cp.record_momentum_equity(account, 10050.0, timestamp=3)
        self.assertEqual(account["peak"], 10050.0)
        self.assertAlmostEqual(account["max_drawdown_pct"], 1.0)
        self.assertEqual(len(account["equity_history"]), 3)

    def test_momentum_equity_uses_last_known_price_when_ticker_is_missing(self):
        account = {"balance": 10000.0, "open": [{
            "pair": "P", "direction": "LONG", "entry": 100.0,
            "qty": 2.0, "last_price": 90.0,
        }]}
        expected = 10000.0 + (
            90.0 * (1 - cp.SPREAD - cp.SLIPPAGE) - 100.0
        ) * 2.0
        self.assertAlmostEqual(cp.momentum_equity(account, {}), expected)

    def test_manage_momentum_refreshes_last_known_price_from_ticker_or_candle(self):
        account = {"balance": 10000.0, "open": [{
            "pair": "P", "direction": "LONG", "entry": 100.0,
            "qty": 1.0, "stop": 80.0, "target": 120.0,
            "entry_time": 1000, "last_checked_time": 1000,
        }], "closed": []}
        cp.manage_momentum(account, {}, {"P": 95.0})
        self.assertEqual(account["open"][0]["last_price"], 95.0)

        cp.manage_momentum(account, {"P": [{
            "time": 1001, "open": 92.0, "high": 94.0,
            "low": 91.0, "close": 93.0,
        }]}, {})
        self.assertEqual(account["open"][0]["last_price"], 93.0)
        expected = 10000.0 + (
            93.0 * (1 - cp.SPREAD - cp.SLIPPAGE) - 100.0
        )
        self.assertAlmostEqual(cp.momentum_equity(account, {}), expected)

    def test_challenge_thresholds_are_explicit(self):
        self.assertEqual(cp.START, 10000.0)
        self.assertEqual(cp.TARGET, 11200.0)
        self.assertEqual(cp.FLOOR, 9700.0)


    def test_momentum_closed_trade_history_is_not_truncated(self):
        existing = [{"id": i} for i in range(1001)]
        account = {"open": [], "pending": [], "closed": list(existing)}
        cp.manage_momentum(account, {}, {})
        self.assertEqual(account["closed"], existing)

        cp.close_momentum_positions(account, {}, "TEST", exit_time=123)
        self.assertEqual(account["closed"], existing)

    def test_daily_transaction_history_is_not_truncated_on_liquidation(self):
        existing = [{"id": i} for i in range(5001)]
        account = {
            "cash": 0.0,
            "positions": {"P": {"qty": 1.0, "last_price": 100.0}},
            "transactions": list(existing),
        }
        cp.liquidate_daily_positions(
            account, {"P": 100.0}, "TEST", timestamp=456
        )
        self.assertEqual(len(account["transactions"]), 5002)
        self.assertEqual(account["transactions"][:5001], existing)

    def test_daily_rebalance_keeps_transactions_beyond_legacy_limit(self):
        existing = [{"id": i} for i in range(5001)]
        btc_bars = make_bars(400, rising=False)
        alt_bars = make_bars(400, start=1_700_000_000, rising=True)
        account = {
            "cash": 9900.0,
            "positions": {"P": {"qty": 1.0, "last_price": 100.0}},
            "transactions": list(existing),
            "status": "RUNNING",
            "last_signal_day": None,
            "equity": 10000.0,
            "peak": 10000.0,
        }
        universe = [
            {"pair": "XXBTZUSD", "base": "XBT", "price": btc_bars[-1]["close"],
             "quote_volume": 500_000_000.0},
            {"pair": "P", "base": "AAA", "price": alt_bars[-1]["close"],
             "quote_volume": 2_000_000.0},
        ]
        changed = cp.update_daily_rs(
            account, universe, {"XXBTZUSD": btc_bars, "P": alt_bars}
        )
        self.assertTrue(changed)
        self.assertEqual(account["transactions"][:5001], existing)
        self.assertEqual(len(account["transactions"]), 5002)


    def test_held_stablecoin_remains_fetchable_but_new_stablecoins_are_excluded(self):
        pairs = {
            "EURCUSD": {"status": "online", "wsname": "EURC/USD", "altname": "EURCUSD"},
            "PYUSDUSD": {"status": "online", "wsname": "PYUSD/USD", "altname": "PYUSDUSD"},
            "AAAUSD": {"status": "online", "wsname": "AAA/USD", "altname": "AAAUSD"},
        }
        tickers = {
            "EURCUSD": {"c": ["1"], "v": ["1", "500"]},
            "PYUSDUSD": {"c": ["1"], "v": ["1", "2000000"]},
            "AAAUSD": {"c": ["10"], "v": ["1", "200000"]},
        }
        with patch.object(cp, "api", side_effect=[pairs, tickers]):
            universe = cp.get_universe({"EURCUSD"})

        names = {row["altname"] for row in universe}
        self.assertIn("EURCUSD", names)
        self.assertNotIn("PYUSDUSD", names)
        self.assertIn("AAAUSD", names)


if __name__ == "__main__":
    unittest.main()
