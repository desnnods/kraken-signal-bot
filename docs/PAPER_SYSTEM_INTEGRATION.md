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
