# Roadmap

Decisions taken on 2026-09-02 after the first live deployment, in
priority order. Each item names what it fixes. Items marked **decided
against** are recorded so the reasoning is not re-derived.

## Approved, not yet built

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
  the same day, with fill tracking, the staleness guard, the audit reader,
  multi-account execution and `doctor` against it; see *Done* below.

## Done 2026-09-02

- **Fill tracking.** `place` records every accepted order in the ledger's
  `placements` table and refuses an order with one unsettled; `sync`
  settles them against the broker and removes each filled `[[order]]`
  from `orders.toml`, so the file empties itself.
- **Ledger staleness guard.** `harvest`, `gains` and `plan` refuse when
  the positions export predates a known fill; `--stale-ok` prints the
  numbers under a warning.
- **`investbot doctor`.** The cross-file invariants that lived in
  `local_only` tests, as a command that runs on the user's machine and
  exits non-zero for cron; `--strict` fails on warnings too.
- **Audit-log reader.** `investbot audit` lists runs; `--reconcile` matches
  every dangling `placing` against the broker and flags broker orders with
  no audit record.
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
