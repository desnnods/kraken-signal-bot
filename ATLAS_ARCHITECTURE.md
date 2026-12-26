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
