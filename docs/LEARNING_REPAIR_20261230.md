# Learning repair audit — 2026-12-30

Source: canonical development commit `3f4d9169d4960b9f551bb22e8dfe885760bafcfe`.
All 14 compressed research chunks verified against their Git blob IDs and
the logical manifest digest. Snapshot: 2026-12-26 11:03:51 UTC; 49,345 signals.

## PR 1 — markout timing

Reproduced 61,600 overdue marks, all execution v4, all COMPLETE, all
`late_exit`: 1h 686; 4h 1,680; 24h 7,976; 72h 22,322; 168h 28,936.
Every exit is 2026-12-14 19:00 UTC. In pre-guard commit
`b547cf4c78d4dbdb936736320c312232901733db`, the algorithm selected the
first available close >= target without a maximum delay; the synchronized
exit hour and delayed targets are consistent with a bounded OHLC window
after interrupted scanning. The exact upstream outage reason is not
established by these records. The existing two-hour rejection/creation
guard remains unchanged.

Use all available completed hourly candles (up to 719, still one request)
for active outcome recovery; preserve 220-bar feature lookback. Recover
entered observations before indicator availability checks, and reject
unclosed/future bars at observation time. Out-of-window marks remain gaps,
not fabricated returns. Existing markouts and COMPLETE records untouched.
No ledger, account, schedule or execution model change.

## PR 2 — news coverage

All 49,345 pinned signals: 34,470 have no frozen context; 13,104 have only
the version; 1,771 have version and market context. None stores news.
The archived digest is dated 2026-12-26 11:02:26 UTC and has ten articles
from Cointelegraph/Decrypt; CoinDesk failed with HTTP 429. The historical
full-feed-only capture discarded that digest. The canonical branch already
has separate partial/observed-digest fields but they have never been
demonstrated on a newly captured and matured production signal.

Preserve subsecond detection times (previous truncation could make a
fresh same-second digest look like future data), and log collection status
for every newly discovered signal separately from completed outcome
coverage. The healthy-subset features are distinct from full-feed presence
and never imply that missing news is neutral. Regression simulates scanner
capture then timely maturity; observed coverage goes from 0 to 1 without
backfilling the existing signal. No real forward observations claimed.

## PR 3 — gross/cost/net by strategy, horizon and liquidity

The read-only report is now also a learning-feedback field
(`return_cost_breakdown`). Reproduce independently with
`python -m atlas.learning.cost_report --out <new-file>.json`.
The archived report contains 120 populated or pending slices across detected
strategies, five horizons and frozen liquidity groups. Each row reports
matched means, count, negative modeled-cost anomalies and exclusions.
On the pinned archive: 134,188 timely markouts; 130,091 have UNKNOWN
liquidity, 166 HIGH, 779 MEDIUM, 2,294 LOW and 858 VERY_LOW.
No valid 168h outcomes. Do not treat unknown liquidity as liquid.
Gross minus net measures modeled friction, not actual trading costs;
overlap makes markouts non-independent, not portfolio returns.

## PR 4 — v5 evolution

Historical archive spans December 3–26; v5 uses a 38-day development
window, 71-day independent validation window and at least 30 observed
development days. Existing validation thresholds are unchanged. Liquid-only
means frozen HIGH/MEDIUM ($500k+ USD 24h turnover); require 95% observed
liquidity in candidate's matched parent, reject unknowns. V5 adds 72h/168h
and evaluates the full 50 base + 50 liquid-only trials + bounded mutations.
The manifest records all 124 trials; zero finalists. Every trial lacked
30 observed development days, every liquid trial lacked liquidity coverage.
There is nothing to forward-validate or deploy on this snapshot.

### Follow-up: independent family integrity
The original 124-trial replay remains historical evidence and cannot be
promoted under the amended v5. Two independently pinned, disjoint
development-only snapshots must reproduce the complete ordered adaptive
family/finalists; reject both undercounts and overcounts, including resealed
simple/compound omissions/additions. Every fit metric/reason must match
the fit reconstruction as well. Report horizon-specific shared-clock
interval-overlap ESS and classify 168h as weakest; v5 requires at least
eight effective validation blocks without relaxing the old gates.

Both input source hashes, exact search-code/runtime fingerprint and
fit/rebuild family hashes (including separate 168h hashes) are pinned.
A disagreement rejects the entire experiment; neither dataset wins.

## PR 5 — gated separate paper challenger

No rule passed forward validation. No real challenger account was opened.
The new isolated CLI starts only a sealed v5 finalist with no development
rejection reasons and a recomputed prospective `PASSES_RESEARCH_SCREEN`
result on a fresh-enough fixed-window source. Historical snapshots cannot
be replayed as new allocations. The original paper/challenge ledgers are
read-only and never modified. The benchmark is a separate shadow of the
unchanged parent strategy/direction from the same prospective signal stream,
not a replacement for, or statement about, the actual challenge account.

Predeclared research defaults (not live sizing or the existing risk tiers):
$10,000 virtual equity per shadow, $100 fixed notional per matched signal,
$1,000 common open-notional cap. Retire on >=3% challenger realized-equity
drawdown from peak, or >=2 percentage-point cumulative lag versus baseline
after >=30 baseline settlements. Missing/late due outcomes or unknown
liquidity for the liquid-only policy also retire fail-closed. Retirement
blocks new allocations but outstanding observations may settle; missing
returns remain unresolved. Checkpoints are digest-sealed, exclusive new
files. A hash is an audit aid, not a signature or evidence of genuine prior
registration. Modeled markout settlement is not real fills, mark-to-market,
full portfolio execution, financing or real-order authorization.

Only after a genuine prospectively frozen finalist has passed:

```sh
python -m atlas.learning.challenger start --manifest <frozen-v5.json> \
  --policy-id <validated-id> --fit-source FIT.json --fit-sha256 TRUSTED_FIT_SHA \
  --rebuild-source INDEPENDENT_DEV.json --rebuild-sha256 TRUSTED_REBUILD_SHA \
  --code-sha256 TRUSTED_CODE_SHA --out <new-challenger-checkpoint.json>
python -m atlas.learning.challenger advance --checkpoint <prior-checkpoint.json> \
  --out <new-checkpoint.json>
```

No scheduler change or auto-deployment. The account lifecycle tests use
artificial data including a synthetic passing screen, retirement and
duplicate/stale snapshot prevention. The actual archive has no finalist,
so it remains blocked at the initialization gate.

PR 5 amendment: challenger start requires the same explicit pinned
development sources and recomputes v5 validation; checkpoints lacking
the new proof or effective-block gate cannot advance. No challenger is
created by these tests using actual market history.

The challenger requires the trusted rebuild-code pin as well and will
not advance a checkpoint under a different rebuild implementation/runtime.
