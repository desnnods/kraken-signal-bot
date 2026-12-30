# A.T.L.A.S. modular migration — phase 1

Development-only. No strategy, order, notification, account, threshold or workflow
changes. The existing production path remains authoritative. Never run this branch
as a production replacement. The archive is a shadow, not a trading database yet.

## Pinned inventory

Main snapshot: `15226a84058d6517b68089b026683865b3841236`, 2026-12-26 11:04 UTC.
Complete recursive Git tree: 78 entries, including directories. 17 implementation
modules, 19 test modules, five workflows, 29 data blobs (seven root JSON ledgers,
14 compressed research chunks and eight dated research records). The Python
implementation uses the standard library. The shared Kraken transport is already
in `atlas_market.py`; shared EMA/RSI/ATR/stop-fill logic was already in
`atlas_common.py`, now in the package with old imports retained.

| Department | Current implementation | Inputs/outputs |
|---|---|---|
| Transport/technical | atlas_market, atlas_common, candle_board | public market candles, cache, pure indicators |
| Discovery | market_discovery | market_discovery_state.json |
| News/market | market_intelligence | market_context.json |
| Main paper execution | bot, signal_quality | paper_state.json, queued Telegram alerts |
| Independent strategies | live_research, confluence_research | live_research_state.json + chunks |
| Challenge paper | challenge_paper | daily_rs, momentum and $35/$50/$100 scenarios in challenge_paper_state.json |
| Coordination | market_team | market_team_state.json |
| Learning/experiments | atlas_learning, learning_loop, learning_experiments, strategy_evolution | learning_feedback_state.json |
| Historical testing | research_backtest | separate historical-only results |
| Persistence | research_storage, per-module state functions | Git checkpoints and compressed research manifest |

Actual scan workflow sequentially invokes seven entry points and persists each
output in a separate commit. This exposes partial-cycle states and delayed
learning; a shared commit alone does not establish synchronized data timestamps.
It is manual-only at the pinned revision. Other push workflows are limited to
main; validation workflows run on PR/manual events. No workflow changes or
dispatches in this branch.

Duplicate names: ADX occurs in three modules, Kraken wrappers in two, state
load/save routines in four, universe selectors in two, JSON readers in two,
metrics in two. Names alone do not prove semantic equivalence; ADX, metrics and
account-specific state methods should only be merged after equivalence tests.
Do not collapse different strategy histories or execution assumptions. News
coverage is zero and missing markouts remain a separate correctness issue.

## New package

- `atlas/indicators.py`: canonical shared calculations; backwards-compatible
  `atlas_common.py` imports preserve existing call sites.
- `atlas/contracts.py`: immutable source-pinned evidence envelopes, explicit
  observed/missing/blocked/replayed status.
- `atlas/storage.py`: content-addressed SQLite archive, source Git blob and
  SHA-256 integrity verification, transactional publish, full-snapshot gate,
  append-only snapshots, idempotent imports and SQLite-aware backups.
- `atlas/core.py`: central offline snapshot controller. Existing paper,
  challenge, market, coordination and learning ledgers use a shared interface.
  A fully verified snapshot permits offline replay of existing coordination
  and feedback functions; this does not promote or deploy challengers.
- `python -m atlas`: one development entry point.

The archive stores exact original bytes, including unknown fields, duplicates,
losses, both challenge accounts, experiment manifests and compressed chunks.
It does not prune underlying history or count risk clones as new trades. The
composite identity is a diagnostic; missing or duplicate identities are surfaced,
not dropped. Canonical record-level indexing and authoritative live writes are
deferred until schema and historical identity validation.

## Run locally

From a clean checkout of the source commit with complete data (not an Actions
dispatch), generate an inventory and import into a DB outside the checkout.
Use the development package with the source checkout as --root.

```sh
python -m atlas inventory <pinned-source-commit> > /tmp/atlas-inventory.json
python -m atlas --db /durable/path/atlas.sqlite migrate \
    --root /path/to/source-checkout --inventory /tmp/atlas-inventory.json
python -m atlas --db /durable/path/atlas.sqlite audit <snapshot-id>
python -m atlas --db /durable/path/atlas.sqlite replay <snapshot-id>
python -m atlas --db /durable/path/atlas.sqlite backup /durable/path/atlas-backup.sqlite
```

`--allow-partial` is diagnostic only; the manifest lists missing files and the
controller blocks replay. Full mode verifies every inventory blob and the
complete uncompressed research ledger using the existing chunk reader. Never
publish a partial archive as complete. No database or copied trading history is
committed to Git. The database is a single-writer local file, WAL + FULL sync;
backup through SQLite's backup API rather than copying the main file with WAL
outstanding. Verify backup restoration. GitHub-hosted runners are ephemeral;
production requires a durable volume or explicit atomic checkpoint/restore
mechanism with a lock, retention and recovery tests.

## Verified phase-1 results

Pinned source baseline: 203 tests passed. 210 tests passed after phase 1,
including seven new tests for full fixture migration/roundtrip, chunk integrity,
partial gate, duplicate diagnostics, transaction rollback, backup and import
compatibility. Fixture tests are not market validation.

Real partial snapshot: five exact Git blob hashes checked (paper, challenges,
learning, market context, live-research manifest). All five restored
byte-identically from a verified SQLite backup. The other 24 source data blobs
were not imported in this run. Full replay is deliberately blocked.
The main ledger has 473 raw completed rows and 473 distinct complete
composite identities, 151 wins/322 losses, modeled P&L -$2,304.33.
Challenge risk tiers contain eight closed rows and three open each. The two
original accounts and all scenario payloads were preserved byte-for-byte.
Learning reported 134,188 completed, 50,287 pending, 61,600 overdue, no finalist.
These are persisted source observations, not new forward trades.

## Next phases / cutover gates

1. Retrieve all 29 source data blobs, verify complete chunked history and
   identical exports. Validate counts and digests for every account and manifest.
2. Run full offline replay on pinned input; compare unchanged baseline outputs,
   cost and timestamps, preserve experiment manifests; verify no side effects.
3. Move specialist implementations in coherent batches using compatibility
   interfaces and tests; consolidate only proven equivalent algorithms.
4. Implement one cycle coordinator for real paper-only stages with explicit
   dependency status, recovery and atomic checkpointing. Retain all original
   scripts, workflows and data until independently validated.
5. Repair news signal-time capture, overdue markouts and full cost model;
   compare with unchanged baselines, chronological out-of-sample validation.
6. Establish durable storage and recovery, performance and concurrency tests.
   Only then consider a separately approved production cutover. No live trading.

## Phase 2 — verified modular consolidation (26 December)

Sixteen original implementations moved into canonical package departments with
legacy import/CLI compatibility wrappers; the original paths remain present.
No strategy rules, risk tiers, thresholds, or workflow schedules modified.

- `atlas/intelligence/`: public market adapter, candle board, discovery, news.
- `atlas/execution/`: main paper ledger and challenge simulations.
- `atlas/strategies/`: quality, confluence, independent discoveries,
  separate historical backtest.
- `atlas/learning/`: adapters, specialist coordination, feedback,
  experiments and strategy evolution.
- `atlas/legacy_storage.py`: compatibility chunk reader/writer;
  `atlas/storage.py`: central transactional archive.

Canonical internal imports route between departments without duplicate
implementations. Legacy imports alias the canonical module object (including
mocking/patching compatibility). Old entry points still invoke the same
functions, not a second copy.

### Full real migration and replay

Pinned main source `15226a84058d6517b68089b026683865b3841236`.
All **29/29** Git data blobs retrieved, hash-verified, archived, backed up,
and restored byte-for-byte; SQLite integrity check passed.
Snapshot ID `2a01dd1a264e43e3a61c53e652fa860a686cb99a81c54a56f9e66bf8fd25e5b5`.
Logical research manifest reconstructed: 49,345 signals; 22,932 candle-board
snapshots. This is a fixed historical snapshot, not fresh trading results.
Exact offline replay matched persisted completed-signal count (47,839),
outcome completeness (134,188 completed, 50,287 pending, 650 processing grace,
61,600 overdue, zero unknown timing), and full cross-department feedback.
Source timestamp 2026-12-26 11:03:51 UTC. Both original challenge accounts,
three risk scenarios, main paper ledger, all experiment manifests and
dated research records remained intact. The source database was not
committed to Git; original ledgers are still authoritative.

### Two specific learning problems

1. **News:** archived source feed errors show CoinDesk HTTP 429. Prior
   capture discarded all context when any feed failed. New branch captures
   *positive* timestamped asset/risk evidence from unaffected configured
   sources in separate partial-news fields. It never interprets incomplete
   feeds as evidence of absent news, never attaches later headlines to old
   signals, and does not backfill existing records. An offline fixture
   using the actual pinned digest produced partial ETH asset/risk features.
   No fresh signal or actual trade was created; new coverage in production
   has not been demonstrated.
2. **Overdue outcomes:** all 61,600 in this source are stored markouts
   whose exits exceeded the allowed horizon plus two-hour grace, not 61,600
   absent rows. Horizon counts: 1h 686, 4h 1,680, 24h 7,976,
   72h 22,322, 168h 28,936. Preserve them as late historical observations;
   do not relabel or invent earlier fills. The common markout validation
   function now exposes exact rejection reasons without changing inclusion.
   Existing prospective scanner gap handling already refuses too-late new
   marks; operational recovery and missed-candle coverage still need tests.

The controller's replay publishes explicit parity and overdue diagnostics to
the new archive, with source-as-of labels rather than volatile run timestamps
to avoid duplicate evidence. Replay remains offline and read-only with respect
to legacy state. Tests: 213 passed locally, including three added integration
tests for module aliases, partial-news evidence and overdue classification.

### Outstanding production gates

The full pinned data migration and offline coordination/learning replay gates
are passed. The authoritative hourly scanner still uses the original workflow
entry points; no production cutover or fresh-data end-to-end execution was
attempted. A single real paper-only cycle coordinator, durable hosted database
checkpoint/recovery, current-head reconciliation, full cost modeling and
fresh prospective learning validation remain necessary. Do not merge this
branch into main until those gates and updated source tests pass.

## Phase 3 — one executable paper-cycle controller (27 December)

`python -m atlas --db <archive> cycle <complete-snapshot-id> --slot <current-UTC-hour>`
now runs the actual seven existing specialist entry functions in one ordered
isolated cycle: paper scanner → broad discovery → news → independent
research → challenge accounts → specialist coordination → learning.

The controller exports a complete parent checkpoint into a disposable
workspace, preflights a current completed public Kraken candle, runs the
specialists without Telegram delivery or exchange credentials, checks fresh
OHLC coverage, validates source timestamps and the learning-source handoff,
checks closed-trade histories, risk scenario identities and experiment
manifests, and only then commits a generated checkpoint in a single SQLite
transaction. The checkpoint explicitly references its parent and a code
fingerprint, and is not represented as a new remote Git commit. All original
snapshots remain accessible. A failed stage or stale parent cannot advance the
stream head. A completed slot is idempotent. Synthetic fixtures use a separate
stream and cannot enter public-shadow checkpoints or public CLI exports.
No strategy rules, risk thresholds or schedules changed.

Use `head --stream <name>` to find the latest successful checkpoint, `backup`
for a transactional database backup, and `export <snapshot> <new-directory>`
to restore a verified checkpoint to a new directory. No export overwrites
the authoritative production checkout.

Validation: 216 local tests passed, including three integration tests using
the actual seven specialist functions with explicitly synthetic feed fixtures,
a crash after the challenge stage, rollback/retry, duplicate slot prevention,
stale source rejection and fixture isolation. No fixture trades are counted
as forward observations. Live public Kraken preflight succeeded at
2026-12-27 00:03:10 UTC (closed candle opening 1798326000).
A separate isolated real-data cycle attempt on the archived parent was stopped
by a deliberately bounded 45-second paper-stage test timeout. No output
checkpoint was committed, no fresh trades are claimed, and no production
state changed. This does not establish a failing exchange or scanner; the
full-universe cycle needs a normal runtime budget.

The existing architecture-validation workflow on the **development branch**
now contains an explicit opt-in manual shadow job (read-only permissions)
which pins current main data, runs the full regression suite and unified cycle,
and backs up the completed checkpoint as a private repository artifact.
No workflow was dispatched. The main scan workflow remains unchanged.
The artifact is a validation backup with finite retention, not authoritative
production storage. A full real-data shadow run, runtime/coverage evaluation,
checkpoint reconciliation with main, durable retention and separately approved
production cutover remain necessary.

## Phase 4 — measurable adaptive learning (27 December)

Added a fixed-rule adaptive challenger in `atlas/learning/adaptive.py`, integrated
into the existing feedback state (no separate production ledger). It trains only
on timestamp-verified signal-time features and previously matured 4-hour markouts,
using fixed directional-momentum and relative-volume groups, equal-weight
pair/day clusters, shrinkage toward zero and minimum coverage/support gates.
No parameters were tuned on the evaluated period. No execution decision,
threshold, account, or scheduled workflow is changed.

Historical walk-forward and prospective forecasts are **strictly separate**.
Prospective forecasts are frozen with model and prediction hashes before any
markout exists, for recent entries only. Previously saved forecasts are scored
on subsequent cycles; late, missing or invalid outcomes remain missing.
The paper controller now rejects a checkpoint if existing frozen adaptive
models, forecasts or outcomes were modified. The comparison measures unchanged
baseline opportunity utility, observed selection, stressed costs, coverage and
direction/strategy breakdown, not portfolio returns. Forecasts are not
executable entries; their outcomes cannot count as completed paper trades.

Real archived walk-forward, fixed requested ten-day period ending 26 Dec
00:00 UTC, source commit `15226a84058d6517b68089b026683865b3841236`:
15,573 completed 4h markouts across **three** observed UTC dates, 87 selected
(15 LONG, 72 SHORT). Baseline daily stressed opportunity utility -2.10234%;
adaptive -0.00349%, mainly because it abstained. Selected mean net return
-0.06061%; selected mean stressed return -1.17935%; no qualifying edge.
Only one selected date; inadequate weekly blocks and nonpositive stressed
return. This is negative research evidence, not proof of profitable adaptation.
The original frozen experiment's main rejection reasons were nonpositive
stressed utility (37 candidate reason occurrences), incomplete development
outcomes (19) and insufficient observations (13). These are not distinct trades.

Append-only evidence: `research_records/paper_validation/2026-12-27T001324Z-adaptive-walk-forward.json`.
Record includes pinned source, model hashes, code digests, actual sample size and
rejection reasons. The opportunity baseline and all original results remain
unchanged. 220 local tests passed including new tests for chronological
training, frozen forecasts, delayed scoring, stale/invalid outcomes and
separate retrospective mode. Prospective production improvement remains
unproven; do not merge or enable trading on the strength of this replay.

## Phase 5 — clean physical repository layout (27 December)

The development branch now has one canonical `atlas/` package, regression
tests in `tests/`, and technical documents in `docs/`. The 17 former
root-level Python compatibility files have been moved intact under
`atlas/legacy/` (no additional implementations). Tests import canonical
modules; explicit compatibility regressions still exercise the archived
adapters. Workflow commands reference canonical module paths and compile
the package and tests instead of root Python files. Workflow schedules,
permissions, stages, state file paths and trading parameters are unchanged.

The old root ledger files and compressed history remain at exactly their
existing branch paths. Moving those before an approved current-head
migration would jeopardize the independent ledgers and concurrent hourly
scanner. Neither main nor historical data was modified. Do not merge this
branch as a production cutover until Phase 3 real-data shadow validation,
fresh-state reconciliation and durable storage recovery gates pass.

## Phase 6 — make the learning loop change a paper decision

`atlas/learning/policy.py` is a causal, separate paper challenger inside the
existing unrestricted discovery and feedback pipeline. Each fresh learning
cycle publishes a daily frozen model trained on the previously matured 4-hour
cost-stressed markouts. Training uses timestamp-verified, version-4 signal
observations, a fixed 30-day lookback, equal pair/day weighting, shrinkage,
minimum support and coverage. It learns from pre-quote strategy, indicator,
news, market discovery and confluence adapters. Missing specialist inputs do
not become evidence; execution spread is excluded as a pre-quote feature
because it is not known until the quote is obtained.

The next independent scanner reads that prior publication once. It freezes a
hashed SELECT / ABSTAIN / UNAVAILABLE decision **before** calling the quote
endpoint. A SELECT requires at least two supported specialist scores and a
positive equal-weight average of those scores. This is an experimental
research-only rule, not a production filter or a claim that the specialists
are statistically independent. All original LONG and SHORT opportunities
continue through the unchanged baseline fills and markouts. Only SELECT
records a separate shadow entry at the same executable quote (expires after
15 minutes); ABSTAIN does not enter. This does not add independent trades to
the milestone, alter an alert, trade size, original challenge account or
place an order.

Subsequent feedback scores the frozen shadow decisions against the exact
same baseline opportunities, using the existing modeled spread, slippage,
fees and extra-cost stress. It reports actual shadow entries, waiting quotes,
missing marks, matched completed outcomes, cost-stressed opportunity utility
and the existing independent screen. A missing or late outcome is never a
zero-return trade. The evaluator is not a capital-weighted portfolio or a
complete financing/commission model. The new decision policy is explicitly
not promoted, even if an experimental screen is positive.

Models and publications are immutable by hash, and existing decisions and
fills are protected by the isolated cycle checkpoint validator. The normal
scan schedule and baseline strategy/account parameters are unchanged.
Synthetic integration tests exercise the actual scanner and quote ordering:
with a trained fixture, it selects a positive-evidence candidate, abstains
from a negative-evidence candidate, still preserves both baseline entries,
and reports matched modeled outcomes after the existing exit calculation.
A second synthetic test appends a later, reversed-outcome sample to the
original history and verifies that the next model changes its decision while
the original publication remains intact. These are engineering proofs, not
evidence of real-world profitability. Real fresh-data shadow execution and
independent validation are still required before any production change.

The isolated cycle bootstraps a first policy from its **imported prior** data
before scanning, if that source is fresh. On resumed cycles the previously
published policy is reused. The manual development-only architecture
validation workflow now accepts an explicit prior successful shadow workflow
run ID to restore its SQLite backup, check database integrity, and continue
the existing stream head rather than silently resetting the experiment each
time. A missing, expired or corrupt artifact fails closed. Seven-day artifact
retention is still not permanent storage. No new scheduled workflow or
production permissions/account logic were added; the isolated job has
read-only Actions access solely to download the selected prior checkpoint.

### Public-shadow request recovery (2026-12-27)

The isolated controller retries transient transport failures and HTTP
408/429/5xx responses at most twice, with bounded backoff. It honors short
server-directed waits and defers rather than retrying long or unparseable
Retry-After values. Invalid/stale candles are still rejected, and persistent
request failures still prevent the complete checkpoint from advancing.
Stage results include elapsed time, retry counts and bounded failed-request
context. Worker exceptions/timeouts retain the final bounded public log line
in the archive failure record; no private credentials are passed to workers.
This change affects only the experimental public-shadow controller, not the
production scanner cadence, strategy rules, risk tiers or alert delivery.
Offline regression: 234 tests passed; synthetic fixture checks are not forward
paper performance evidence.

### Decision handoff gate (2026-12-27)

Every newly discovered research opportunity must carry a sealed SELECT,
ABSTAIN or UNAVAILABLE record before its first executable baseline quote.
The isolated controller refuses a checkpoint with an absent, corrupted,
misidentified or post-quote decision. Its stage report now distinguishes
partial/unavailable news coverage, counts newly frozen decisions, and
records the learning publication and matched-evaluation counts. No
additional portfolio trades are created by these records.
Regression: 237 tests passed, including missing and post-quote decision
failures. Source limitations remain explicit; passing software tests does
not prove a positive trading expectancy.

### Isolated research runtime (2026-12-27)

The full historical archive contains 20,409 unfinished research observations
across 201 distinct pairs, creating a long sequential OHLC workload. The
isolated public-shadow controller now uses two bounded lookahead workers
for hourly OHLC only. Market processing order, candle freshness checks,
serial executable quotes, research decisions, thresholds, and account
calculations remain intact. A prefetched candle crossing an hourly boundary
is re-fetched before use. All independent-stage shadow public requests (including retries)
start at most once per second; the independent stage has a 30-minute
rather than 15-minute timeout. Normal scanner entry points default to
sequential execution, and production schedules are unchanged.

Real public smoke test: XBTUSD, ETHUSD and SOLUSD each returned 220
completed hourly candles (latest open 1798394400), 5.77 seconds total.
All 240 offline tests passed, including original-order lookahead,
rollover refresh, unchanged default behavior, and the actual scanner's
pre-quote policy decision ordering under two-worker lookahead. This
three-market smoke test is not a full-universe performance benchmark.

## Phase 7 — validated-stage recovery and actual prospective policy handoff (28 December)

The existing SQLite archive now records each validated stage using content-
addressed, transactionally stored scratch snapshots and a cycle-progress
pointer. These snapshots are marked incomplete, cannot become the stream
head, cannot be a cycle parent or complete audit/replay source, and cannot
be exported by the production-facing CLI. Once all seven stages pass,
the complete checkpoint advances the head and removes the progress pointer.
A same-slot retry restores only prior successful stages, validates source,
mode, parent, code fingerprint, stage order and bounded age, then resumes.
An expired stage must not be used for a later slot. The development-only
workflow attempts to back up interrupted runs and retains artifacts for
seven days; hard job cancellation can still prevent artifact upload.
Use `python -m atlas --db <archive> progress --stream public-shadow-validation --slot <UTC-hour>`
to inspect staged progress. A backed-up interrupted fixture was recovered
and completed without repeating its four successful stages. No production
schedule or trading rule was changed.

A fresh pinned main archive (34 byte-verified files, including all seven
ledgers, compressed research and both challenge accounts) was retrieved
from b82dce91020688914b623995b1689cdef66505d4. On 28 December, real public
Kraken data and its prior research generated a frozen specialist model
from 60,730 historical training observations (133 qualified groups,
16 positive cost-stressed groups). An explicitly bounded eight-market
shadow smoke scan then recorded 19 actual executable baseline quote
entries (9 LONG, 10 SHORT). All 19 pre-quote policy decisions were ABSTAIN
due to nonpositive matured specialist evidence. There were no selected
challenger entries and no new independent production trades. The historical
68,101 research signals were retained. No requested market endpoint failed.

The exact sealed prospective records and the model are stored in the
dated research record `research_records/paper_validation/2026-12-28T100117Z-prospective-specialist-smoke.json`.
Their four-hour markouts are due after 2026-12-28 15:00 UTC. Use
`python -m atlas score-frozen-smoke <dated-record>` to obtain a separate
actual outcome report from public closed candles after maturity; before
maturity it returns NOT_DUE without requesting data. The original frozen
quotes/decisions are never changed. Missing/late markouts are not zero
returns, and this small matched cohort does not establish a portfolio edge.
The full seven-stage real-market cycle is still a separate deployment gate.

Offline regression: 244 tests passed, including SQLite backup and same-slot
resume, stale/incompatible-stage rejection, and frozen cohort scoring.

## Phase 8 — redundancy audit (28 December)

Pinned development source: `473ac2d24f63bf6b6497235fefe0bda2410cbdf4`.
Inventory: 114 tracked files, 72 Python files (47 in the atlas package,
25 in tests including the test package marker), zero root Python files.
The 17 legacy adapters are small import/CLI compatibility shims, not copies
of the engines. Static import inspection of all canonical Python modules and
workflow commands found no dependency on these adapters. The compatibility
tests intentionally exercise their module identity; keep them until the
production cutover and external invocation review. The live chunk reader
`atlas/legacy_storage.py` is actively used and is not an obsolete adapter.

Audit method: inspected all source and test modules plus workflow and
documentation paths. Compared function bodies using Python AST fingerprints,
checked repeated function names and references (including import names,
attributes and literal names), and checked top-level imported identifiers.
No unreferenced top-level function was proven safe to remove. Two unused
imports were removed (cycle git_blob and experiments Counter). Three
identical public-market forwarding functions retain their call/test seams
and already delegate to a single public transport. The ADX implementations
are not interchangeable: candle-board uses rolling sums, challenge uses
Wilder smoothing with different zero-range behavior, and historical backtest
returns a causal series. EMA/RSI wrappers preserve padding and flat-price
semantics; do not merge distinctive strategy or universe/account rules by
name alone. No strategy calculations were changed.

Consolidated five existing sorted JSON temporary-file/replace writes into
one routine in the existing storage module; account timestamp and existing
serialization, file paths and failure behavior preserved. Both learning
readers now share one implementation with their original per-reader error
messages and fail-closed chunk handling. No schema changes and no historical
data or workflow edits. The legacy adapters remain intact; no files added.

Local validation: 244 baseline tests passed; 247 after changes, including
three additional regression tests covering exact checkpoint bytes with
duplicate/loss/unknown fields, challenge timestamp retention, interrupted
replace preserving the previous ledger, ordinary read errors and corrupt
research chunk rejection by both learning readers. Compileall and diff
whitespace checks passed. The full tests use controlled fixtures; no new
real-market run or profitability evidence was generated. The changed code
fingerprint requires a new compatible shadow cycle; never reuse an old
incomplete staged checkpoint under the new code.


### Signal-time specialist coverage (December 29)

New independent candidates retain three additional observation channels before
the executable quote: a validated subset of dated, non-sponsored articles from
recognized non-failing publishers; ticker liquidity and measured 24-hour movement from the scanner's existing
universe call (separate from specialist 15-minute event observations); and
the existing same-candle confluence evaluation for other strategy candidates.
Digest NOT_OBSERVED means only that a match was not observed in the validated
subset, not that no headline or risk exists. These separately named features
must earn their own evidence; they do not reinterpret historical missing
context, change production thresholds, or modify baseline candidate selection.
Pending-only markets without a fresh ticker and unavailable confluence
evaluations remain missing. All decisions remain observation-only paper
challengers pending prospective validation.

### Department research workers and discovery audit

Use one controller and experiment archive, not detached bots or additional
scheduled workflows. Each hourly learning update builds separate positive
hypothesis and loss-investigation inboxes from the same existing cross-department
summary. At the existing experiment proposal boundary each registered specialist
can test up to three development-ranked hypotheses, stopping at one finalist;
a rejected first hypothesis no longer blocks additional alternatives. Existing
sealed rounds and their independent forward windows are unchanged. The trial
count still uses the entire candidate pool for multiple-testing protection.
A specialist with no evidence gets a collection status, not a forced selection.

The coordinator reviews directional breakout/acceleration events from up to
12 retained discovery scans, deduplicating by pair, closed 15m candle and
direction. It uses only uniquely identified research signals with recorded
detection times, reporting matches within one hour before or two hours after
the observed event; immature windows remain pending. A mature unmatched event
is a review hypothesis, not a verified missed trade or measured lost profit.
This audit is handed to market discovery's learning inbox; it does not
retroactively generate trades, modify strategy thresholds or change scan cadence.

Offline replay on December 29 used the already retained December 28
09:04:56 UTC research snapshot (68,101 signal records, not distinct trades).
The recent discovery review counted 30 leading matches, 4 following matches,
44 mature unmatched events and 11 pending event windows. Development search
ranked 57 hypotheses, tested 10 within the specialist budgets, and found one
development finalist (execution-spread context for SHORT RSI mean reversion).
Its pair/day-weighted stressed utility improved by 0.107588 percentage points
over the parent, but the selected observations averaged -1.013039% under
modeled stress. This is not a validated edge or recommendation. No forward
window was sealed by this offline replay and no production trade was added.

### Paper challenge mistake review

The coordinator now summarizes distinct real paper closures by direction,
win/loss payoff, recorded net expectancy, conditional break-even win rate,
exit reason, losing streak and recorded execution-cost model, and retains
the ten most recent losses for review. Risk-tier matches are counted once
by pair, direction and original signal candle. Invalid/duplicate closures
are excluded from analytics without editing the ledger. The existing
learning feedback supplies negative recorded directional expectancy as an
investigation handoff, never a strategy filter. On the December 29 13:05:29
UTC production ledger, all three tiers matched 26 closures: LONG 2/11 wins,
SHORT 5/15 wins. All had recorded LONG losses; only the 35 USD tier also
had negative recorded SHORT P&L. Cost models recorded spread/slippage only;
these samples do not demonstrate a validated direction or fee-adjusted edge.

### Quant Tree isolated research challenger (December 29)

The historical research branch research/quant-tree-v1 (f808340) provided
the prior boosted-tree/calibration design. The canonical package now has
one optional research module, atlas.learning.quant_tree, without a new
scanner or production dependency. It fits independent LONG/SHORT shallow
gradient boosted classifiers on recorded version-4 executable opportunities,
then calibrates win probabilities and expected net/stress payoff on a
separate preceding two-day window. Labels crossing a window boundary are
purged. Fixed pre-quote features only, equal pair/day weighting, explicit
missingness, and a fixed paper-research selection gate. Ranking normalizes
expected stressed payoff by calibration downside and the four-hour horizon.
All eligible test observations remain in the unchanged baseline.
No live entry, exit or adaptive policy is altered.

Run offline with Python and optional scikit-learn (replay used 1.8.0):
python -m atlas quant-tree path/to/live_research_state.json --start 2026-12-25T00:00:00Z --end 2026-12-28T00:00:00Z

The immutable replay record 2026-12-29-quant-tree-walk-forward.json uses the
December 28 pinned main snapshot (b82dce9). It evaluated 18,177 historical
eligible four-hour markouts on six direction/day windows; only one SHORT
was selected, with -4.824871% modeled net and -6.370569% stressed return.
Rejected/insufficient: sparse selections, insufficient weeks, negative
stressed outcome. Three days are not sufficient for promotion. Do not feed
this candidate into production or assume abstention is a profitable edge.
The optional estimator is not imported by the normal scanner/learning
workflow. Future candidate revisions require new untouched chronological
evidence; do not tune rules against this test period then report it as unseen.

### Experience-driven strategy combinations (December 30)

Evolution v4 adds a bounded third generation of volume-and-directional
momentum compound hypotheses to the existing shared experiment engine. It
ranks adequately observed prior single-condition mutations on development data,
combines them, and requires positive stressed selected returns and improvement
over both the original strategy/direction and the immediate parent. Forward
screening must independently pass both matched comparisons; trial multiplicity
continues to count every generated policy. Legacy v1/v2/v3 sealed manifests
remain readable with their original strategy universes and screens.
No production restrictions are introduced. A December 28 pinned snapshot
replay on December 30 evaluated 54 hypotheses (30 original, 18 single-condition,
6 compound), with all six compound candidates rejected and one simple
development finalist. This evidence is archived separately from forward results;
it does not establish a profitable strategy or a new trade.
