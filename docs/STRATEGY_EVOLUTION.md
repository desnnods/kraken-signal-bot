# ATLAS strategy-policy evolution lab (v1)

## Why it exists

The original coordinator and learning loop are useful but observation-only. The
new lab converts historical evidence into a finite set of frozen *experimental*
policy definitions, followed by a separate forward evaluation. It does not
replace the scanner, the market team, the Quant Tree research, or any of the
legacy and $35/$50/$100 challenge histories.

Architecture research: [Grok Bot Trader's researcher](https://github.com/roan-maverick/grok-bot-trader/blob/main/src/grok_trader/agents/researcher.py),
[validator](https://github.com/roan-maverick/grok-bot-trader/blob/main/src/grok_trader/agents/validator.py),
and [AI Trading Strategy Agents pipeline](https://github.com/roan-maverick/ai-trading-strategy-agents/blob/main/src/atsa/pipeline.py)
(and [robustness gate](https://github.com/roan-maverick/ai-trading-strategy-agents/blob/main/src/atsa/backtest/gate.py)).
Both projects publish MIT licenses. ATLAS independently implements the design
principles of bounded candidate creation, reasoned rejection, cost stress and
separate validation. No source code was copied; no provider API, broker or new
dependency is required. Their demonstrations do not establish profitability.

## Research protocol

1. **Scholar / specialists:** use the version-4 existing live-research ledger
   (four discovery strategies, long and short, 1/4/24h markouts).
2. **Evolution:** evaluate 24 original policies in an explicitly bounded
   development interval. From up to six adequately observed parents, including
   rejected parents, generate up to eighteen mutations: relative volume,
   directional momentum, and momentum without excessive extension. Archive
   every tried rule and rejection reason. Select at most six finalists using
   development evidence alone. This is deterministic policy search, not an
   LLM swarm or online reinforcement learning.
3. **Freeze:** write an exclusive JSON manifest containing time boundaries,
   exact rules, generation/parent links, source timestamp, and content hash.
   A separate validation-start boundary can be set after freezing, so the
   later observations can be collected prospectively. Retrospective splits
   are allowed but labelled as such; timestamps and hashes are not security
   signatures or proof of genuine prior registration.
4. **Skeptic:** a separate validation function consumes the frozen policies
   only and scores them on the fixed, disjoint validation interval. It
   cannot mutate a policy or choose a new one. It demands adequate coverage
   (95%), selected observations (100), selected UTC days (30), weekly blocks
   (8), positive stressed utility and improvement in three chronological
   blocks, and an approximate multiplicity-adjusted weekly paired-difference
   lower diagnostic above zero. The stricter sample gates are design defaults
   for research, not challenge-account rules. They may take weeks to satisfy.
5. **Handoff:** archive every result and reason. A pass means only
   `PASSES_RESEARCH_SCREEN`; it is not permission for any order, signal filter,
   strategy change or allocation. The coordinator can review the new report
   alongside its existing feedback. Do not select or evolve a next generation
   from the same validation window; use a different genuinely forward period.

## Data quality and interpretation

Only version-4, explicitly entered signals with finite prices, known strategies
and directions are considered. Legacy fills, late/missing outcomes and
cross-boundary entries are not used in scoring. Duplicate eligible signal IDs
raise an error. A snapshot older than the period end cannot validate.
Completeness is shown for both the matched opportunity universe and the
selected subset. Training uses only entry/exit observations before its cutoff.

Net percentages come from the original modeled executable-quote entry and
candle-proxy exit markouts, which already include modeled friction. Stress
subtracts the nonnegative difference between gross and net once more, an
approximation to doubled modeled friction, not a second actual fee quote.
Shorting financing, market impact, gaps, concurrent exposure, and portfolio
constraints are not modelled in this lab.

Each policy is evaluated on the *same* completed opportunity set for its
horizon. Accepted observations contribute their return, skipped observations
contribute zero; the benchmark accepts every observation. Average within
pair/day, then across pairs, then across days. Show both that matched
opportunity utility and the selected mean / win rate. Do not sum markouts as
portfolio P&L. Overlapping signals and correlated markets still remain, so
the weekly block interval is a cautious approximate diagnostic, not an
independent-trade probability. Missing observations may not be random.

## Local use (no Github Actions minutes)

From the repository root, using an available local copy of the full
`live_research_state.json`:

```sh
python -m unittest -v test_strategy_evolution
python -m unittest discover -v
```

Example only; choose dates that fit the actual ledger and future collection
period. Supply UTC midnights. The file names must not exist; preserve every
previous manifest and report.

```sh
python strategy_evolution.py propose --start 2026-11-25T00:00:00Z \
  --cutoff 2026-12-07T00:00:00Z --validation-start 2027-01-02T00:00:00Z \
  --end 2027-03-06T00:00:00Z --out evolution_manifest_001.json

# Run only after the fixed validation interval closes and the ledger is updated.
python strategy_evolution.py validate --manifest evolution_manifest_001.json \
  --out evolution_validation_001.json
```

The example is not a request to wait until March for a prototype. Shorter
windows are valuable for interim diagnostics but will not pass the full sample
gate. Keep the existing hourly scanner paused until its allowance is restored.
Do not connect live execution. A passing policy must still undergo cost-aware
portfolio-level, out-of-sample and challenge-risk evaluations before any
consideration of deployment.

## Tests and known limits

The tests create artificial, deliberately separable profitable/losing
observations. They exercise strict time splits, legacy and late markouts,
failed regimes, missing data, stress costs, manifest integrity, no mutation
of the source, and exclusive report creation. Synthetic passes demonstrate
implementation behavior only. Current full archive could not be retrieved
through the repository file connector; no actual forward profitability claim
has been made. The most recent saved feedback read during development was
dated December 7 and reported 28,250 signals with at least one markout.
Real-data comparison is the next required step.


### Version 2: unchanged-parent comparison

New mutation candidates must also beat the unchanged parent strategy's
matched opportunity benchmark, both in development and frozen forward
validation. Passing against an unrelated broad benchmark alone is insufficient.
Version 1 manifests retain their original validation rules rather than being
silently altered. Results across versions are not directly interchangeable.

### Version 5: extended-horizon, liquidity-only research

Use the canonical module `python -m atlas.learning.evolution propose` with
`--version atlas-evolution-v5` (CLI default). Python callers and the
existing specialist experiment pipeline retain v4 behavior unless an
explicit v5 version is selected. All v1–v4 sealed manifests retain their
original horizon sets, validation criteria and IDs.

V5 evaluates 1, 4, 24, 72 and 168-hour marks. Each strategy/direction/horizon
has an unchanged parent and a liquid-only trial (HIGH or MEDIUM, equivalent
to at least $500k contemporaneous USD quote volume; UNKNOWN never qualifies).
Require at least 95% observed liquidity coverage in the matched parent for
the liquid rule, in both development and validation. No current-ticker
lookup or retrospective feature fill. The entire candidate family, including
all 50 base and all 50 liquid candidates plus every bounded mutation, is
sealed and supplied to every independent/parent multiplicity adjustment.
Existing sample, stress, weekly-block and chronological-block gates remain
unchanged. V5 additionally requires 30 observed development days.

Use at least 38 calendar development days and 71 calendar validation days;
the final horizon+2h is purged inside each period. A 168h outcome can
therefore mature without shortening the earlier 30/63-day research windows.
The weekly interval remains approximate (overlapping long-horizon marks).
The 2026-12-30 pinned archive replay evaluated 124 candidates, zero finalists,
and no passing forward rule. It is not a request to deploy.

#### Mandatory independent family reconstruction (v5 draft amendment)

V5 is now deliberately stricter than a replay on the original fit. Supply
TWO explicit development-only research snapshots and canonical JSON SHA-256
pins obtained independently of the manifest from an immutable source
inventory. Both are captured by validation start; each contains only
development-window entries and pre-cutoff outcomes. Snapshot identities,
signal IDs and normalized market-hour observations must be disjoint.
The fit snapshot reproduces every original candidate record, including
metrics, reasons and lineage. A DIFFERENT development dataset reconstructs
the entire ordered search family (base, liquid, simple and compound trials)
and finalists. Their ordered policy IDs, definitions, parents, generations,
trial count, finalists and status must agree exactly. Independent metrics
need not equal fit metrics; both full candidate evidence hashes are sealed.
A smaller OR larger family or changed record fails closed, even after
recomputing the manifest checksum. The verifier derives both searches from
the source ledgers, not manifest metrics or the forward-validation ledger.
No independent snapshot is manufactured from the original observations.

Example (paths and pins are placeholders, not actual market evidence):

```sh
python -m atlas.learning.evolution propose --version atlas-evolution-v5 \
  --fit-source FIT.json --fit-sha256 TRUSTED_FIT_SHA \
  --rebuild-source INDEPENDENT_DEV.json --rebuild-sha256 TRUSTED_REBUILD_SHA --code-sha256 TRUSTED_CODE_SHA \
  --start START --cutoff CUTOFF --validation-start FORWARD_START --end END \
  --out NEW_MANIFEST.json
python -m atlas.learning.evolution --state FORWARD.json validate \
  --manifest NEW_MANIFEST.json --fit-source FIT.json --fit-sha256 TRUSTED_FIT_SHA \
  --rebuild-source INDEPENDENT_DEV.json --rebuild-sha256 TRUSTED_REBUILD_SHA --code-sha256 TRUSTED_CODE_SHA \
  --out NEW_VALIDATION.json
```

The digests are computed by `evolution.digest(read_research(path))`; seal
and record both actual source snapshots and their pins outside the manifest
before looking at forward performance (e.g. pinned repository commits).
Content hashes establish integrity relative to those trusted pins, not proof
of when data were originally observed or whether they were cherry-picked.
If independent development observations do not produce the exact same
family, no v5 validation or activation is allowed. Older v5 draft manifests
without this proof remain historical records, not eligible inputs. The
original 124-trial, zero-finalist archive replay is not rewritten.

V5 now reports an overlap-adjusted effective sample size for both matched
and selected completed markouts, during development and forward validation.
Use actual entry-to-exit intervals and pair/day weights. For normalized
weights w, the shared-clock overlap proxy is
R_ij = overlap(interval_i, interval_j) / sqrt(duration_i * duration_j),
including different markets; effective N = min(observed days, 1/(w'Rw)).
An event sweep computes the same quadratic form without quadratic memory.
This geometric dependence proxy is conservative about synchronous market
exposure, but is not a statistical guarantee or an estimate of all serial
dependence. The 168h group is explicitly labeled WEAKEST_168H; 72h is weaker.
The forward diagnostic uses the minimum of weekly blocks, matched ESS and
selected ESS and rejects below the existing minimum of eight. Thus existing
sample/stress/chronological/coverage thresholds are not relaxed. V1–V4
retain their original validation logic; v5 has an additional dependence gate.
Synthetic tests establish behavior; there is no real 168h forward pass.

Both source pins and the rebuild code fingerprint must be supplied from
a trusted inventory. Obtain the code pin with
`python -c "from atlas.learning.evolution import rebuild_code_sha256; print(rebuild_code_sha256())"`.
It hashes the exact evolution, cost-report, adapter and research-storage
module bytes, strategy/proof version, and Python implementation/version.
The sealed proof stores the fingerprint, fit/rebuild source hashes, both
full family hashes, both candidate-evidence hashes, and ordered family
hashes plus trial counts separately for 1, 4, 24, 72 and 168h. A code
version mismatch fails closed. The rule on ANY family disagreement is
REJECT_NO_WINNER_NO_AUTOMATIC_REFIT; no subset, superset, post hoc repair,
or choosing the more favorable dataset. Research cannot proceed without
a freshly predeclared, separately pinned valid experiment. In particular
the 168h family is not exempt, and its matched/selected effective sample
sizes are reported as the weakest horizon evidence.
