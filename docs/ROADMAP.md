# Roadmap

Decisions taken on 2026-09-02 after the first live deployment, in
priority order. Each item names what it fixes. Items marked **decided
against** are recorded so the reasoning is not re-derived.

## Approved, not yet built

### 1. Fill tracking in the ledger, reconciled against the API

**Fixes:** the same-day-only duplicate check. Today a filled order left in
`orders.toml` is placed again tomorrow; the workaround is a procedure
(clear the file) standing in for a mechanism.

**Shape:** `place` records every placement in the ledger (symbol, side,
shares, limit, order id, run id) at the moment `post_once` returns. The
duplicate check consults that table for anything not yet settled, not
just Schwab's list for today. A `reconcile` step -- part of `sync`, or its
own command -- matches the table against the API's order list, marks
settled fills, and removes the matching `[[order]]` from `orders.toml` so
the file clears itself. Settled means Schwab says `FILLED` and the trade
date has passed.

**Why the ledger:** it is the one persistent store, it already holds
money as `TEXT`, and the fills are tax lots in waiting.

### 2. Ledger staleness guard

**Fixes:** tax figures computed silently on an out-of-date basis snapshot.
On 2026-09-02 the positions export was nine fills behind and nothing
said so.

**Shape:** the ledger records the `as_of` date of the last positions
import. `harvest`, `gains` and `plan` compare it to the most recent fill
they know about (from the trade sync, or from item 1) and **refuse** to
report if the export is older -- with the message "re-export positions
from Schwab and run `import-positions`." A `--stale-ok` flag overrides
with a loud banner.

### 3. `investbot doctor`

**Fixes:** the cross-file invariants that live in `tests/test_risk.py`
marked `local_only`, which means they skip silently for every user but
one. A user's config needs a validator, not a test.

**Checks:** allowlist ⊆ policy symbols; no `hold_only` on the allowlist;
`max_position_pct` ≥ largest class target; `max_order_value` above the
example default; every `code`-enforced goal names an `enforced_in`; any
quarantine date in `risk.toml` comments that has passed; token remaining;
positions-export age (item 2); `orders.toml` non-empty while
`execution_enabled` is true. Exit non-zero on any failure so it can run
from cron.

### 5. Audit-log reader

`~/.investbot/audit.jsonl` is written and never read. `investbot audit`
lists runs; `investbot audit --reconcile` compares each `placing` /
`placed` pair against Schwab's order list and flags any `placing` with no
`placed` -- the ambiguous-outcome case -- and any Schwab order with no
audit entry. Build it before it is needed.

### 6. `min_drift` in the policy, honoured by live rebalance

`rebalance.propose` is unconditional. `should_rebalance` has band
triggers but only the backtest uses them. A `min_drift` in
`portfolio.toml`, below which a class is not traded, is the code form of
the `no_small_gains` goal. **Not yet built** because the goal has been
applied once; see [JUDGMENT.md](JUDGMENT.md) on graduation.

## Decided against

- **`plan --emit orders.toml`.** Closes the loop mechanically, which is
  exactly what was not wanted. The translation stays manual so judgment
  can be applied. See [JUDGMENT.md](JUDGMENT.md).
- **Re-arming `execute`.** Bulk strategy output should not be placeable.
- **A "primary absorbs new money" rule in the rebalancer.** Stays a
  `judgment` goal. The right split depends on the tax picture that
  quarter.
- ~~**Broker abstraction.**~~ Reversed 2026-09-02, the day the repo went
  public: right call for a private tool, wrong one for contributors. Built
  the same day; see *Done* below. Items 1, 2, 5 and 7 above are to be
  built against it (Phase 3 of the plan) and `doctor` after (Phase 4).

## Done 2026-09-02

- **The broker seam.** Every Schwab-specific line sits under
  `brokers/schwab/` behind `brokers.protocol.Broker`; `FakeBroker` is the
  second implementation and the test suite's only broker; a conformance
  suite counts attempts against every registered connector; selection is
  `BROKER=` in `.env`. Spec: `docs/superpowers/specs/2026-09-02-broker-seam-design.md`;
  how to add a connector: [CONNECTORS.md](CONNECTORS.md).
- **Multi-account execution.** An `[[order]]` may name its `account`
  (last-4); `place --account` sets the default; one pipeline run per
  account with `--max-orders` shared across them.
- **`cli.py` split** into a `cli/` package, one module per subsystem, with
  a layout test pinning every command to its module.
- `investbot place` -- the only armed path; `execute` disarmed
- `orderfile.py` -- fail-closed parser, explicit `limit` with
  improvement-only guard
- `max_quote_age_s` -- moved to config, raised 60s → 600s against the live
  feed
- `max_position_pct` -- raised off a placeholder that blocked the five
  largest buys; floor now derived from the policy by a test
- `[[goals]]` -- soft rules declared, printed by `plan` and `goals`
- `investbot init`, `.env.example`, env-overridable data paths
- `risk.toml` and `orders.toml` gitignored with committed examples;
  enforced by a boundary test
- `deploy.py` deleted (dead code)
- `gains` and `plan` -- fixed a `NameError` that crashed both on every
  invocation
