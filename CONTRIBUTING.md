# Contributing

## Before anything else

Read [docs/SAFETY.md](docs/SAFETY.md). Most of what looks odd in this
codebase is a safety layer, and a pull request that "simplifies" one will
be declined with a pointer to the mistake it was standing in front of.

## Workflow

**Develop on `main`.** Small, working commits. No long-lived branches.

**TDD, and the failing step is not optional.** Write the test, watch it
fail, implement, watch it pass, commit. Several guards in this repo were
verified by deliberately breaking them. A test that has never been seen
to fail has never been seen to test anything.

**Commit messages say why.** The subject says what changed; the body says
what was wrong, what it cost, and why this fix rather than another.
`git log` is the design history. A future reader should be able to
reconstruct the reasoning from it.

## The invariants

`tests/test_boundaries.py` enforces architecture as assertions. If a
change makes one fail, that is a design discussion, not a test to update.
The short list:

- Money is `Decimal`, never `float`. Parse JSON with `parse_float=Decimal`.
- `schwab-py` is imported only in `brokers/schwab/auth.py`; `sqlite3` only
  in `ledger.py`; `yfinance` only in `yahoo.py`; `sec.gov` only in
  `edgar.py`.
- Everything that talks to a brokerage sits behind `brokers.protocol.Broker`.
  `execute.py`, `cli/` and `mcp_server.py` never name a connector; Schwab's
  wire-format names appear only under `brokers/schwab/`.
- Write verbs exist only under `brokers/`. Every connector's `place_order`
  attempts exactly once and contains no loop; the conformance suite in
  `tests/brokers/test_conformance.py` counts. To add a connector, read
  [docs/CONNECTORS.md](docs/CONNECTORS.md).
- Only `place` can arm. `execute` has no `--live`. The MCP server never
  passes `live=True`.
- Strategies (`rebalance.py`) do no I/O and read no clock.
- Account numbers are redacted to last-four at every output boundary.
- `portfolio.toml`, `risk.toml` and `orders.toml` are gitignored and each
  has a committed `.example.toml`.

`CLAUDE.md` is the full list, with the reasoning attached to each. It is
written for an agent working in the repo but it is the best single
description of the design for a person too.

## Tests

```bash
uv run pytest              # offline. Must pass. Never touches the network.
uv run pytest -m contract  # live read-only calls. Maintainer-run.
```

The default suite refuses real HTTP via an autouse fixture in
`tests/conftest.py`. If your test needs a network response, it needs a
fixture under `tests/fixtures/`.

**Contract tests need a real Schwab account** with the Accounts, Trading
and Market Data entitlements. Contributors will not usually have one; that
is fine. They run after dependency bumps and before releases. No contract
test may POST to `/orders` -- `previewOrder` is the only order-path call
permitted, and a test enforces that.

**Tests marked `local_only`** read the private `portfolio.toml` /
`risk.toml` pair and skip on a checkout without them.

## Fixtures

Committed fixtures are anonymised derivatives of real API payloads. To
refresh one:

1. Capture the real response into `tests/fixtures/real/` (gitignored).
2. Run `scripts/anonymize_fixtures.py`.
3. Run `tests/test_fixture_anonymization.py`. It fails if any real symbol,
   CUSIP, share count or dollar amount survives.

**Never commit real portfolio data.** Not in a fixture, not in a test's
hardcoded numbers, not in a config file's explanatory comment, not in a
commit message. All four have happened. The test suite catches the first;
the other three are on you. When in doubt, use round synthetic numbers or
derive the value from the policy file at test time.

## Things you will want to change and should not

- **The 31-day quarantine.** Day 30 is inside the ±30-day window. The
  first clear day is 31.
- **The proportional wash-sale disallowance.** It is per share
  reacquired, not all-or-nothing.
- **Rounding shares down.** Trading less than asked is the safe direction.
- **Refusing `Decimal(float)`.** The representation error lands in a
  dollar amount.
- **The bare-float refusal in the orders parser.** Yes, it is annoying to
  quote a number. It is more annoying to find out which order was off by
  a cent.

## Style

Match the surrounding code. Comments say *why*, not what; the code says
what. A number that was chosen rather than derived gets a comment saying
how it was chosen and against what evidence, so the next person can tell
whether the evidence still holds.
