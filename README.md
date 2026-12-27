# A.T.L.A.S. — Integrated Trading Research & Paper-Trading System

## Mission

Build **one connected trading-research system made of specialised compartments**. Each compartment has a clear job, produces structured evidence, and passes its output to the next stage. The goal is to discover, test and validate robust strategies for a Kraken-style $10,000 funded challenge before considering any real-money deployment.

This is not intended to be a pile of unrelated indicators or several bots competing to send alerts. It is one coordinated system with independent specialists, shared market observations, auditable state and strict separation between strategy experiments.

**Current operating mode: public market data + paper trading only.** The system does not place orders, does not use private Kraken API keys and must not be connected to live execution as part of research. No OpenAI API dependency is required or intended.

## Repository layout — modular development branch

```text
atlas/                  canonical implementation
  intelligence/         market data, candles, discovery, news
  strategies/           strategy discovery, scoring, historical testing
  execution/            paper execution and independent challenge accounts
  learning/             coordination, feedback and adaptive experiments
  legacy/               archived compatibility adapters (no duplicate engines)
  core.py, cycle.py      controller and coordinated paper-only cycle
  contracts.py          shared evidence contract
  storage.py            transactional archive
tests/                  regression and integration tests
docs/                   architecture, persistence and strategy research
.github/workflows/      workflow entry points
```

[Architecture and migration evidence](docs/ATLAS_ARCHITECTURE.md) ·
[Research storage](docs/RESEARCH_STORAGE.md) · [Strategy evolution](docs/STRATEGY_EVOLUTION.md)

The original JSON ledgers, compressed history and dated records retain their
existing locations until the real-data shadow cycle and storage cutover are
validated. The running main branch is not changed by this development-only
reorganization. Workflow entry points on this branch use canonical package
modules; the old adapter files remain archived under `atlas/legacy/`.

## System map: one pipeline, specialised compartments

```text
                PUBLIC KRAKEN MARKET DATA
                           |
                   SHARED DATA CLIENT
                    atlas/intelligence/market_data.py
                           |
             +-------------+-------------+
             |                           |
       MARKET DISCOVERY             MARKET SCANNER
       atlas/intelligence/discovery.py          atlas/execution/paper.py
       all online USD markets       paper signals / existing ledger
       all sizes / movers /         established setup logic
       breakout & acceleration
             |                           |
             +-------------+-------------+
                           |
                    MARKET INTELLIGENCE
                    atlas/intelligence/news.py
                    news / macro / broad
                    market context (context only)
             |                           |
             +-------------+-------------+
                           |
                 CANDLE / MARKET ANALYSIS
                 atlas/intelligence/candles.py
                 completed-candle indicators,
                 trend, momentum, volatility,
                 volume and regime readings
                           |
             +-------------+-------------+
             |                           |
       STRATEGY RESEARCH             SIGNAL QUALITY
       atlas/strategies/discovery.py              atlas/strategies/quality.py
       independent hypotheses        transparent setup scoring
       and forward markouts           for scanner prioritisation
             |                           |
             +-------------+-------------+
                           |
                 SPECIALIST COORDINATION
                 atlas/learning/coordination.py
                 compares evidence, regimes,
                 strategy direction and context
                 (descriptive agreement, not a
                 probability or an order command)
                           |
             +-------------+-------------+
             |                           |
      HOURLY MOMENTUM-VOLUME       DAILY RELATIVE-STRENGTH /
      atlas/execution/challenge.py           DONCHIAN
      independent $10k ledger      independent $10k ledger
             |                           |
             +-------------+-------------+
                           |
                 AUDIT, TEST & VALIDATE
                 atlas/strategies/backtest.py
                 costs, fills, trade metrics,
                 out-of-sample and walk-forward
                 comparisons before promotion
```

The diagram describes the information architecture, not a claim that every module runs in one synchronous call. The GitHub workflow orchestrates the scanner, broad discovery, dated market-intelligence refresh, unrestricted research, independent $10k challenge simulations, specialist coordination and the evidence-feedback loop. Market context is refreshed and persisted before research is coordinated. Missing, failed or stale context must never be treated as bullish, bearish or neutral evidence.

## Shared infrastructure and cleanup

A.T.L.A.S. (paper research only) shares public Kraken metadata and identical
closed-candle requests within a GitHub Actions job through `atlas/intelligence/market_data.py`.
Asset metadata may be reused for 10 minutes; matching OHLC queries may be reused
for up to five minutes only while the same candle is forming. All tickers and
executable bid/ask quotes are fetched fresh. Each strategy retains its original
market universe, candle resolution, lookbacks, thresholds and execution rules.
For local runs the cache is opt-in via `ATLAS_MARKET_CACHE_DIR`; set
`ATLAS_MARKET_CACHE_DISABLE=1` to bypass it.

The common EMA, latest RSI, latest ATR and adverse stop-gap calculations live
in `atlas/indicators.py`. ADX variants and other intentionally different
historical/strategy computations are kept separate. The candle board reuses
EMA and RSI from its exact same closed bars, and the legacy momentum account and
three risk tiers reuse pure signal computations without sharing positions,
sizing, outcomes or equity.

The scanner no longer calls the challenge simulator internally. The workflow
runs each once, in distinct stages. A silent news refresh can reuse healthy
context generated within the past ten minutes; daily briefings still refresh.
Only the 100 displayed coordinator discoveries receive news annotations.
The live research ledger indexes unfinished observations once per cycle.
It no longer silently truncates completed research or matching board snapshots.
No current state file is modified by this code cleanup. The large JSON archive
still requires a tested, lossless migration before the repository file size
ceiling; the scanner warns at 80,000,000 bytes.

## What each compartment is responsible for

| Compartment | Main file(s) | Responsibility | Must not do |
|---|---|---|---|
| Market discovery | `atlas/intelligence/discovery.py`, `market_discovery_state.json` | Observe all online non-stablecoin Kraken USD markets with usable ticker data, across liquidity tiers; rank activity, inspect a rotating top activity set for 15m breakouts/acceleration, and preserve observations including non-signals. | Reject small markets at discovery, declare an observation a trade signal, or place orders. |
| Market scanner | `atlas/execution/paper.py` | Keep the established setup scanner, general paper ledger and Telegram signal alerts. | Place real orders or silently rewrite challenge history. |
| Market intelligence | `atlas/intelligence/news.py`, `market_context.json` | Summarise relevant crypto, macro and market context from public sources. | Create trade signals or overrule price/volume evidence. |
| Candle analyst | `atlas/intelligence/candles.py` | Calculate transparent readings from completed OHLCV candles. | Pretend indicator agreement is a probability of profit. |
| Signal-quality scorer | `atlas/strategies/quality.py` | Explain and prioritise scanner setups using explicit criteria. | Turn a score into a guaranteed win rate. |
| Strategy lab | `atlas/strategies/discovery.py`, `live_research_state.json` | Discover LONG and SHORT hypotheses without challenge-account restrictions; record executable observed entries and mature markouts. | Mix discovery observations into funded-account P&L or force trades. |
| Specialist coordinator | `atlas/learning/coordination.py`, `market_team_state.json` | Bring together candle readings, strategy observations, dated market context, broad discovery and the independent $35/$50/$100 challenge-tier equity/drawdown outcomes. | Place orders, alter challenge accounts or disguise agreement counts as probabilities. |
| Challenge simulator | `atlas/execution/challenge.py`, `challenge_paper_state.json` | Maintain two independent $10,000 shadow accounts with their own fills, positions, equity and drawdown. | Merge strategies, reset accounts or access live trading credentials. |
| Backtesting and validation | `atlas/strategies/backtest.py` | Compare fixed strategy candidates on historical OHLCVT with execution-cost assumptions, held-out data and chronological walk-forward folds. | Optimise parameters on the final holdout or claim a backtest guarantees future returns. |
| Evidence-gated learning loop | `atlas/learning/feedback.py`, `learning_feedback_state.json` | Feed completed, cost-aware markouts back into strategy, candle, market-context and risk reviews; compare outcomes by horizon, direction, regime and board agreement, while passing parallel challenge-tier risk outcomes through as read-only evidence. | Change strategy rules automatically, treat small samples as proof, or mix execution-model versions. |

## The two challenge strategies stay separate

The legacy hourly momentum and daily relative-strength accounts remain intact, preserving their full history. In addition, three new independent hourly-momentum challenge simulations run on the same observed signals with fixed-dollar initial stop risk of **$35, $50 and $100 per trade** (0.35%, 0.50% and 1.00% of the initial $10,000 balance). Each has its own pending/open/closed trades, balance, equity curve, peak, drawdown and pass/fail status. The $25 tier is not used in this challenge comparison. Position sizing is capped by the existing per-position notional ceiling, so actual stop risk can be lower than the tier amount when that cap binds.

The new ledgers are stored under `momentum_risk_scenarios` in `challenge_paper_state.json`. Legacy `momentum` and `daily_rs` records are not reset or rewritten. All tiers process the same market snapshot and signal rules independently; results must be compared over time after costs, not treated as a forecast or live-trading instruction.

### A. Hourly momentum-volume

Tests hourly breakout/momentum participation with higher-timeframe trend context, ADX and relative volume. The current challenge implementation uses its own entry, stop, target, time-exit and position rules. Its open and closed trades belong only to the momentum ledger.

### B. Daily relative-strength / Donchian

Ranks eligible markets by relative strength and uses Donchian-style trend/breakout information for selection and portfolio rebalancing. It maintains its own holdings and cash transactions in the daily ledger.

These strategies are **not blended into one signal**. The coordinator may compare their observations, but it does not combine their positions or P&L. A combined strategy is only considered after each approach has enough independently recorded, cost-aware evidence.

## Research discipline and promotion gates

The system must learn from both winners and losers. Do not remove inconvenient trades, force a minimum number of entries, or optimise to a tiny sample.

Every meaningful strategy comparison should report:

- Number of eligible observations, entries, completed trades and still-open trades.
- LONG and SHORT results separately, plus market and regime coverage.
- Entry timing and fill assumptions, stop gaps, spread, slippage and commission.
- Gross and net P&L, win rate, expectancy, profit factor and average win/loss.
- Equity curve, peak-to-trough drawdown, exposure, concurrent positions and capital usage.
- Missed/blocked entries, stale signals, execution delays and other execution-quality diagnostics.
- In-sample, untouched out-of-sample and chronological walk-forward results.
- Sensitivity to plausible fee and slippage assumptions.

A strategy is not promoted because one backtest, one market, one direction or a handful of trades looks good. Require a meaningful trade sample, positive net expectancy after realistic costs, credible drawdown, and repeatability across multiple forward periods and market conditions. Record uncertainty when evidence is insufficient.

### Historical backtest usage

1. Download Kraken's historical OHLCVT archive from the official [Kraken data page](https://support.kraken.com/articles/360047124832-downloadable-historical-ohlcvt-open-high-low-close-volume-trades-data).
2. Extract the 15-minute CSVs. Kraken rows are headerless: timestamp, open, high, low, close, volume, trades.
3. Run:

```bash
python -m atlas.strategies.backtest --data-dir ./Kraken_OHLCVT --out ./research_results
```

Optional pair filter:

```bash
python -m atlas.strategies.backtest --data-dir ./Kraken_OHLCVT --pairs XBTUSD,ETHUSD,SOLUSD
```

The runner includes fixed, interpretable trend-breakout, trend-pullback, range-mean-reversion and hourly momentum-volume candidates, including a live-threshold-matched momentum variant. It reports held-out and fixed-parameter walk-forward results. See the script and generated report for the exact versioned assumptions.

The current historical research model uses 4 bps spread plus 2 bps slippage per side and reports separate commission sensitivity scenarios. Those are model assumptions, not a verified statement of the user's exchange fee tier. The challenge simulator's fill accounting and the historical research model are distinct; do not describe challenge P&L as fully commission-adjusted until the challenge ledger explicitly accounts for commission. Preserve old records and make any accounting-model change versioned and auditable.

Typical outputs:
- `research_results/report.json`: aggregate, in-sample, out-of-sample, directional and walk-forward metrics.
- `research_results/trades.csv`: individual simulated trades.

## Automation and state preservation

The GitHub Actions workflow `.github/workflows/scan.yml` runs the regression suite and, on the main branch, runs the paper scanner, broad discovery, market/news intelligence, unrestricted signal research and the independent $10k challenge simulations. It persists each state file before specialist coordination, then computes and persists evidence-gated learning feedback. The coordinator consumes the previous cycle's feedback; the next cycle feeds newly completed outcomes and challenge-tier risk comparisons back into specialist review. The scanner workflow refreshes and saves news context without sending a full Telegram digest on every scan, avoiding repeated briefing spam. The workflow is currently **manual-dispatch only** because the GitHub Actions allowance is exhausted; the hourly schedule remains paused until the allowance resets and the workflow is validated again.

State files are part of the research record:
- `market_discovery_state.json` — broad all-size market observations, event tags and per-market discovery history.\n- `paper_state.json` — general scanner paper history.
- `challenge_paper_state.json` — the two independent challenge ledgers.
- `live_research_state.json` — independent discovery observations and markouts.
- `market_team_state.json` — coordinated specialist snapshots, including the previous cycle's feedback.
- `learning_feedback_state.json` — completed-markout performance slices and evidence-gated department handoffs.
- `market_context.json` — saved market/news context when generated.

Do not delete, reset, truncate or replace account histories to make performance look better. Any schema migration must preserve old records, be tested against legacy state and be safely recoverable. A successful manual Actions run does not prove that scheduled runs are reliable; monitor event type, cadence, job steps, state timestamps and commit/push outcomes separately.

## Tests

Run the complete local regression suite:

```bash
python -m py_compile *.py
python -m unittest discover -v
```

Changes should be incremental. Add tests for new behavior, preserve existing working scanner behavior and paper history, and verify the corresponding GitHub Actions run succeeds before reporting completion.

## Safety and scope

- Public market data only; no private Kraken API keys.
- No live orders, auto-execution or real-money trading.
- No OpenAI API dependency.
- News and macro are context, never the primary trading engine.
- LONG and SHORT discovery may be researched independently; actual product availability, margin rules and shorting costs must be verified before any future live-use discussion.
- Paper results and historical simulations are not proof of future profitability.

### Broad discovery versus execution decisions

Discovery is intentionally wide: online non-stablecoin USD markets are observed regardless of market size or a hard 24-hour quote-volume minimum. The discovery department tags 15-minute range breaks, volume-backed acceleration and active movers. Low-liquidity markets remain visible in research with an explicit execution caution; they are not automatically approved for a paper entry. The existing scanner and challenge risk controls remain separate decision layers. The discovery state is append-preserving and bounded, and its observations are not counted as trades or profitability.

The discovery job checks up to 60 markets for 15-minute OHLCV per run: the 20 highest-activity markets plus a rotating sample of 40 from the remaining universe. This keeps active leaders under continuous observation while progressively covering smaller and less-active markets. The ticker universe is broad, but this is not a claim that every market receives candle-level analysis on every cycle.

**North-star objective:** one dependable, auditable research system whose specialised compartments share evidence, challenge each other, and improve independently—then promote only strategies that survive realistic, out-of-sample testing.


## Extensible cross-department learning (experimental)

`atlas/learning/adapters.py` adds a versioned feature-adapter registry shared by the
learning loop. Its initial adapters cover strategy, individual indicators,
market/news, discovery/liquidity and execution risk. A new named versioned
adapter can supply categorical point-in-time evidence without changing the
scoring engine. It receives a copy of allowlisted inputs, not future markouts.
The scanner freezes healthy, timestamp-checked news/discovery context on new
signals; existing signals are not rewritten to fill missing historical context.
Market discovery snapshots must be at most one hour old; news must be at most
36 hours old and have no reported feed errors. Missing coverage remains missing.

The existing learning feedback now also includes cross-department cohorts
separated by strategy, direction and 1/4/24h horizon, with wins, losses,
coverage, and matched pair-day differences averaged across UTC days. Only
version-4 modeled markouts whose recorded exit time satisfies the horizon are
used. Candidate labels are descriptive development hypotheses (at least 100
observations and 30 paired dates), not evidence of independent trials,
statistical significance, validated profitability, or permission to trade.
The coordinator receives this feedback on the next cycle. Future Quant Tree
outputs may join via their own versioned, causally recorded adapter; no model
training or validation is implied by this interface. The strategy evolution
lab must freeze and evaluate hypotheses independently before any promotion.
Existing state and discovery rules remain intact. No live execution.

### Automatic paper experiment lifecycle

The active hourly learning feedback now runs the integrated cross-department
adapter registry and the strategy-evolution research lab. The same saved
feedback ledger contains a versioned append-preserving experiment archive.
A fresh source may propose candidates using up to 30 completed UTC days;
rules are frozen before the next UTC day's forward collection window. Failed
or insufficient proposals retry no more often than weekly; selected candidates
remain immutable for a 63-day forward window. A separate validator compares
cost-stressed opportunity utility and multiple chronological blocks. A
completed screen is still research only, not a portfolio backtest or order
approval. After actual validation, later development waits for a new period
rather than reusing its holdout. Cross-department feature candidates compare
against all known-context opportunities of the unchanged parent strategy;
unknown features and missing outcomes fail coverage gates. Existing strategy
lab candidates use the broader matched opportunity benchmark. No live or
paper account entry, sizing, threshold or schedule changes are made.

The original markout summary also splits missing horizons into pending,
within a two-hour processing grace, overdue, or unknown timing. These are
diagnostics relative to the source state timestamp, not claims that a missing
observation can be reconstructed. Legacy research records are unchanged.
Quant Tree predictions are not yet integrated into this experiment lifecycle.


### Evidence integrity audit (2026-12-24)

Late, premature, duplicate-ID and future-dated outcomes are excluded from
learning summaries; delayed observations beyond the two-hour tolerance are
recorded as gaps rather than assigned to an incorrect horizon. New horizon
excursions use contiguous fully closed candles only; unknown legacy excursions
remain unknown. Invalid research inputs cannot replace previous feedback.
New strategy mutations must improve both the broad benchmark and their matched
unchanged parent in development and forward validation. Archived v1 experiment
rules remain frozen. No historical trades are rewritten; eligible evidence
counts may decrease as invalid observations are excluded.


### Storage hygiene

On each live research save, the persistence layer omits only Boolean-true
duplicate-discovery index entries whose IDs are independently retained in
the signal ledger. Loading reconstructs those entries; orphaned keys and
noncanonical values are retained. The `seen_storage` marker distinguishes
the compact disk representation from the reconstructed in-memory index.
The diagnostics record how many redundant index entries were omitted and
how many signal and board records were preserved. All trades, conflicting
and duplicate observations, board snapshots and learning outcomes remain
unchanged. This is a conservative first storage optimization, not a
migration to archival partitions; the file-size warning remains active.

### Five-factor confluence challenger (paper research)

`atlas/strategies/confluence.py` is an independent Python implementation inspired by
the published [Opus-5.6-Trader specification](https://github.com/roan-maverick/Opus-5.6-Trader)
(MIT; no source code copied). It evaluates trend, momentum, Wilder directional
strength, relative volume and higher-timeframe confirmation (20 points each).
The fixed initial hypothesis is a crossing of 70 in either direction, excluding
opposing trend regimes and high volatility. Four-hour closes are assembled from
closed, contiguous, UTC-aligned hourly candles already fetched; no extra API
calls or language-model fees. Stale, incomplete or gapped histories produce no
candidate, not a neutral signal. ATR percentile uses midrank ties, and EMA
warmup comes from the existing 220-hour window, so scores are not asserted to
match TradingView exactly.

New `confluence_v1` observations use the same executable quote entry and
cost-modeled fixed horizon markouts as other research strategies. Their exact
signal-time factor breakdown is retained and the `confluence.v1` adapter
evaluates factor strength and 70–79 versus 80+ score bands. This can examine
stricter thresholds, not lower thresholds or counterfactual trades absent from
the sample. The new strategy is observation-only (no Telegram trade alert,
challenge execution, ATR-stop portfolio or live order integration). Scanner
diagnostics count evaluated, unavailable and newly recorded candidates.

Evolution v3 includes the fifth strategy in new development and forward
opportunity comparisons. Frozen v1/v2 manifests retain their original
four-strategy universe, and v2 retains its unchanged-parent screen. The
research is not proof of profitability; existing cost and portfolio limitations
still apply.
