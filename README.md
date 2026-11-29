# Kraken paper-signal bot

The live scanner in bot.py uses public Kraken market data only. It never places orders and does not require Kraken API keys.

## Research and backtesting

research_backtest.py is a separate offline research runner. It does not change the live scanner or Telegram signal logic.

1. Download Kraken's historical OHLCVT archive from the official [Kraken data page](https://support.kraken.com/articles/360047124832-downloadable-historical-ohlcvt-open-high-low-close-volume-trades-data).
2. Extract the 15-minute CSVs. Kraken rows are headerless: timestamp, open, high, low, close, volume, trades.
3. Run: python research_backtest.py --data-dir ./Kraken_OHLCVT --out ./research_results

Optional pair filter: python research_backtest.py --data-dir ./Kraken_OHLCVT --pairs XBTUSD,ETHUSD,SOLUSD

The runner tests four fixed, interpretable candidates:
- Trend breakout: 4h EMA200 regime, 1h Donchian-20 breakout and ADX filter.
- Trend pullback: 4h EMA50/EMA200 alignment, 1h EMA20/EMA50 structure and RSI recovery.
- Range mean reversion: 1h Bollinger extremes, RSI exhaustion and ADX range filter.
- Hourly momentum-volume: 4h trend alignment, 1h 55-bar breakout, ADX and relative-volume confirmation.

Important: the historical hourly momentum-volume candidate currently uses stricter ADX/volume thresholds (25 and 1.20x) and a 96-bar time stop. The live shadow strategy uses ADX 18 and 1.05x relative volume and has no time stop. Its exact live configuration is not yet validated by this historical candidate; keep it paper-only until a matching walk-forward test is added.

Execution assumptions are intentionally cautious: signal after a completed 1h bar, entry at the next 1h open, 0.04% spread plus 0.02% slippage on each side (6 bps per side), no separate commission, stop-first if stop and target occur in the same candle, adverse candle-open fills when a stop is gapped through, and a 96-bar time stop. The latest 30% of each market's history is held out as out-of-sample; thresholds are fixed, not optimized on that holdout. A separate fixed-parameter walk-forward report divides the later half of the combined sample into four chronological forward folds; parameters are not re-optimized between folds.

Outputs:
- research_results/report.json: overall, in-sample, out-of-sample, long and short metrics.
- research_results/trades.csv: individual simulated trades.

Metrics include win rate, net P&L, profit factor, expectancy and trade-sequence drawdown. The portfolio view applies a three-position concurrency cap, fixed $10 stop-risk and a $1,000 notional cap per trade, but it does not model shared account equity/compounding, cross-strategy overlap, funding/borrow or margin; treat it as a fixed-dollar research screen, not a complete funded-account simulation. Base-case commission is zero. The report now adds commission sensitivity at 0, 5, 10 and 26 basis points per side; these are stress scenarios, not claims about the account's actual fee schedule. OHLC candles cannot reveal the true intrabar order of fills. Verify the funded venue's actual commission and shorting costs before interpreting any edge.

No strategy is presumed profitable. A candidate only earns consideration for paper deployment if it has enough trades, positive net expectancy after costs, a profit factor comfortably above 1, and positive out-of-sample results across more than one market and both market regimes. Backtests are not a promise of future returns.
