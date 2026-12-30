# A.T.L.A.S. separate paper-system integration

## PR 1 — independent Telegram health monitor

Manual, read-only watchdog checks the latest committed scanner inputs,
including missing/future/stale inputs, empty observed markets, partial
sources, learning errors and missed explicitly expected scan deadlines.
Zero candidates in a valid market scan is not an error. When scanner is
paused/manual, omit expected slot. Staleness can still be inspected.
Notifications are dry-run unless explicitly opted in. The previous health
artifact is used to deduplicate/retry alerts and report recovery.
The manual workflow is independent of the scanner and has read-only
repository permissions. No production schedule is changed. To detect a
miss when Actions itself is unavailable, use an independently scheduled
watchdog once its expected cadence and external execution are approved.

## PR 2 — signal identity

Keep the existing deterministic strategy/pair/candle/direction ID; add an
immutable context/feature checksum envelope for new signals only. The
existing specialist pre-quote decision already uses that signal ID; future
shadow fills and markouts carry it and account-scoped execution IDs.
The independent cycle checks new identities and immutable prior identities.
Historical rows remain unchanged; do not infer missing legacy links.

## PR 3 — strategy register

Append-only TESTING -> PAPER -> RETIRED event history. Versions are sealed
with exact policy definitions; duplicate version labels rejected. Paper
status requires a registered-before-validation finalist and a freshly
recomputed genuinely prospective independent passing screen, with existing
validation criteria untouched. Retirement irreversible for that version.
Current registry starts empty; no old strategy or history is relabeled.

## PR 4 — separate account-wide risk

Isolated account only: predeclared experimental $10,000 virtual capital,
$100 fixed notional, $1,000 gross and $500 per-market exposure caps (including
pending reservations, no long/short netting), $100 UTC-day loss latch and
$300 total loss latch. Mark open positions with fresh executable bid/ask,
modeled spread/slippage and fees; missing marks block new allocations.
Recheck at reservation and execution. Existing paper accounts, risk tiers,
challenge thresholds and validation gates are not modified. These are
proposed paper-only defaults, not user-authorized real sizing.

## PR 5 — central isolated paper decision session

Explicit optional session consumes frozen identity, prior specialist
decision, version register and account-wide risk before the executable
quote. No approved strategy means a reasoned SKIP; every selected
reservation rechecks at fill. Track counterfactual timely markouts on
skipped discoveries separately from account settlements. Existing scanner
baseline and historical account workflows do not activate the session.
Session checkpoints support restart and preserve decisions/results.
No new strategy can become paper-active without recomputed validation.

## PR 6 — SQLite migration and queryable paper checkpoints

Reuse the existing archive, WAL/FULL, content-addressed file blobs,
transactions and SQLite backup API. Preserve exact original research JSON
(or compressed manifest/chunks), exact separate decision checkpoint and
available context/report files. Structured signal, decision, execution,
outcome, strategy-version and account-event tables are indexed with
foreign-key joins. Reject orphaned or modified identities and prior
history; compare-and-advance isolated stream head transactionally. Export
to a new destination and restore every input byte. This is the new isolated
paper persistence path; no production JSON is removed or overwritten.

Manual use (isolated stream; no order submission):

```sh
python -m atlas.paper_store /isolated/paper.sqlite import isolated-research /isolated/source
python -m atlas.paper_store /isolated/paper.sqlite backup /isolated/backup.sqlite
python -m atlas.paper_store /isolated/paper.sqlite export CHECKPOINT_SHA /isolated/restored
```

For later imports supply the expected current head with `--parent`.
The storage adapter is ready for trial use; production remains on JSON
and existing scanners do not automatically switch storage.

## Supervised evidence and main cutover (proposal, not performed)

A bounded five-market public-data scan was completed in a fresh isolated
session on 2026-12-30. See
`research_records/paper_validation/2026-12-30-isolated-system-supervised.json`
for actual counts and SQLite restore evidence. It is not a production
scan or an independent forward-validation result. The news feeds were
partially available; no strategy version was eligible for execution.

Before moving to main:

1. Approve and merge the six stacked system PRs in order into development.
   Keep the horizon/evolution and candidate competition PRs separate until
   specifically approved. Re-run the entire offline suite.
2. Pin the latest main SHA and verified file inventory, including the
   challenge and paper ledgers, all research chunks, context and learning
   evidence. Create a protected backup ref and separate durable copies.
   Restore the archive to a new directory and verify all Git blob hashes,
   logical ledgers, database integrity and counts. Keep JSON originals.
3. Build a code-only integration branch from then-current main. Reconcile
   new modules and existing scheduler without importing old development
   state or altering validation gates, risk tiers or private credentials.
   Audit every changed path, run all unit/regression tests, require explicit
   approval before merging into main.
4. In the approved maintenance window avoid concurrent state writers.
   Run one supervised manual paper scan, with public market data only and
   the new logic confined to its separate paper account; first inspect
   input freshness and existing history checksums, then scan output and
   checkpoint integrity. No synthetic evidence or real orders. Show new
   signal count, healthy/partial/missing news status, liquidity status and
   both, plus account decisions and feed/scan errors. Zero candidates is
   valid; missing coverage must not be reported as observed.
5. On a safety, persistence or timing failure, stop the new path and
   revert the code change through a new commit, not a branch reset.
   Preserve any new append-only evidence and the latest valid paper
   state; use the verified backup only to recover damaged/missing data
   without dropping later history. Validate before resuming the prior
   code. Do not enable automatic cutoff or change cadence without approval.
