# investbot

An agent that advises and executes on a Charles Schwab portfolio.

This file is written for an agent working in the repo, and it is also the
densest description of the design for a person. Every rule below carries
the reason it exists, usually a mistake that was made once. `README.md` is
the human introduction; `docs/SAFETY.md` is the trading safety model;
`docs/JUDGMENT.md` is the manual step between a plan and an order.

Portfolio-specific operating notes -- what is currently quarantined, what
conversion is pending, which account is which -- live in `CLAUDE.local.md`,
which is gitignored. This file must stay free of them.

## Workflow

**Develop directly on `main`** unless explicitly directed otherwise. No feature
branches, no worktrees. Commit in small, working increments.

TDD throughout: write the failing test, watch it fail, implement, watch it pass,
commit. The failing-first step is not optional — several guards in this repo
were verified by deliberately breaking them.

## Project scope

Six subsystems, each with its own spec → plan → implement cycle in
`docs/superpowers/`. All six are built and have placed live orders.

1. Connection + read-only inspection
2. Strategy definition + backtesting
3. Order execution — `investbot place` only; see `docs/SAFETY.md`
4. Tax-lot ledger + loss harvesting
5. Planning — `plan.py` as the referee between harvest, rebalance, deploy
6. Holdings look-through via EDGAR

`docs/ROADMAP.md` holds what is approved and not yet built, and what was
decided against. Do not re-propose the latter.

## The judgment step — read this before drafting orders

**The translation from `investbot plan` output to `orders.toml` is done by
hand, and stays that way by decision.** `plan` is mechanical and blind to
the soft rules; the person or agent translating applies them. Full
description in `docs/JUDGMENT.md`. The short version:

- Run `investbot goals` first. Those are what you apply. `judgment` ones
  are yours; `code` ones are already enforced and say where.
- Check `investbot positions` for the unrealised gain on anything the plan
  wants to sell, and the age of the positions export before trusting any
  tax figure.
- Write every declined trade into `orders.toml` as a comment with its
  reason. A declined trade and a forgotten one look identical otherwise.
- Never edit `risk.toml` to make an order pass. If the gate refuses it,
  the question is the trade, not the gate.
- **Never arm on a prior instruction.** Draft the file, dry-run it, stop.
  Placing needs the user to confirm *that dry run* in words after seeing
  it; "draft the trades" is not "place them", and a go-ahead given before
  the dry run existed does not count. Then `--live --max-orders 1`, report
  the fill, and confirm again for the rest. The skills under
  `.claude/skills/` carry this gate.
- Clear `orders.toml` after every run. The duplicate check is same-day only.

## Non-negotiables

These are enforced by tests in `tests/test_boundaries.py`. If you find yourself
wanting to violate one, that is a design discussion, not a quick edit.

- **Money is `Decimal`, never `float`.** Parse JSON with
  `json.loads(text, parse_float=Decimal)`. Never call `response.json()` — it
  yields floats. Never write `Decimal(1.5)`.
- **schwab-py is imported only in `src/investbot/brokers/schwab/auth.py`.**
  That boundary is what makes the dependency replaceable.
- **Every module that talks to a brokerage sits behind `brokers.protocol.Broker`.**
  `execute.py`, `cli/` and `mcp_server.py` import the protocol and call
  `brokers.load_broker`; none of them names a connector, and a boundary
  test checks. Schwab's wire-format names (`quoteTime`, `orderLegCollection`,
  `transferItems`, `enteredTime`, `/trader/v1`, ...) may appear only under
  `brokers/schwab/`, plus the pydantic aliases in `models.py`, which are how
  the Schwab parser builds the neutral models. See `docs/CONNECTORS.md`.
- **Account numbers and hashes are redacted to last-4 at every output boundary**
  — CLI, logs, MCP responses, and exception messages. MCP output lands in Claude
  transcripts. Error messages were an actual leak once;
  `brokers/schwab/transport.py::safe_path` exists because of it.
- **Retries only ever wrap idempotent GETs.** Order placement must never reuse
  the `transport.get_json` retry path; a boundary test scans every connector.
- **Fail closed.** An unparseable response raises. A confidently wrong number is
  worse than an error.

- **Only `yahoo.py` imports yfinance**, as only `brokers/schwab/auth.py` imports schwab-py.
- **Never apply expense ratios in the backtest.** Yahoo adjusted closes are
  already net of fees. `simulate.py` may not contain the word "expense".
- **Decimal at the strategy boundary, float inside the analytics.**
  `PortfolioState` and `ProposedOrder` are Decimal; series and metrics are
  float64. The boundary is crossed only in `simulate.py::_state_at`.
- **The fossil number is a sector proxy** and never appears without
  `FOSSIL_PROXY_CAVEAT`.
- **Strategies stay pure.** No I/O and no clock reads in `rebalance.py` --
  `state.as_of` is the only notion of "now".

- **Write verbs exist only under `brokers/`.** Enforced by a boundary test that
  scans every other file for `.post(` and friends. `execute.py` reaches a
  broker only through `preview_order` and `place_order` on the protocol.
- **Every connector's `place_order` attempts exactly once and contains no
  loop.** Schwab has no idempotency key; a retry can double-execute. A
  boundary test scans every `place_order`, `place`, `preview_order` and
  `post_once` under `brokers/` for a loop or a `get_json` call, and the
  conformance suite in `tests/brokers/test_conformance.py` counts attempts
  against every registered connector. HTTP connectors classify status codes
  through `brokers/http.py::classify`, the one place ambiguous codes are listed.
- **An ambiguous outcome aborts the whole run.** A connector raises
  `AmbiguousOutcomeError` for a timeout, a 5xx, a dropped connection or a
  response it does not recognise; `OrderRejectedError` only when the broker
  unambiguously refused. `execute.py` continues after the second and stops
  after the first. Never place another order after one whose result is unknown.
- **A connector is registered in two tables and one test.** `brokers.REGISTRY`
  (from a stored credential), `brokers.AUTH_FLOWS` (interactive login) and
  `test_conformance.CONNECTORS` must name the same set; a boundary test fails
  otherwise, so a connector cannot land without its attempt count being tested.
- **Buys are checked against the cash balance** unless `allow_margin` is
  true, net of the buys already accepted in the run. It is the trade-date
  balance, not settled cash: Schwab reports no settled-cash figure for a
  margin account, so sales filled earlier today count (they settle T+1,
  with the buy); sells in the same run do not. The gate had no cash check
  until 2026-09-03, and on a margin account a deployment armed before the
  wire posted would have filled as a debit. Until 2026-12-09 the docs and
  the refusal said "settled cash", a guarantee the check never made.
- **Two independent flags arm execution:** `execution_enabled` in `risk.toml`
  and `--live` at the call site. MCP tools may never pass `live=True`.
- **Only `investbot place` may arm.** `execute` was disarmed 2026-09-02 and
  has no `--live`; it reports what the rebalancer would do and passes
  `live=False` unconditionally. Its proposals are bulk strategy output that
  nobody read line by line, and the strategy has no notion of a wash-sale
  deferral -- a dry run proposed buying back two symbols harvested at a
  loss nine days earlier. `place` takes named orders from a file that was
  read back first.
- **`orders.toml` is the only input that reaches `/orders`**, and it is
  gitignored. So is `risk.toml`, as `portfolio.toml` already was: a
  populated allowlist names what you hold. Each has a committed
  `.example.toml`. Tests that read the private pair are marked `local_only`
  and skip on a checkout without them.
- **Share counts are derived at run time, never written down.** The orders
  file carries a notional; a share count written into a file is stale by the
  time the file is armed. A missing or stale quote leaves the order unsized
  so the pipeline refuses it by its own rule, rather than the CLI inventing
  a price to get past it.
- **There is no market-order path.** `orders.py` always sends `LIMIT`.
  Default pricing is marketable -- buy at the ask, sell at the bid -- and an
  explicit `limit` in the orders file may only *improve* on that. A BUY above
  the ask is refused as a misplaced decimal, not honoured.
- **Money in the orders file must be a quoted string.** TOML parses a bare
  `322.45` as a float, and `Decimal(float)` is banned repo-wide. The parser
  refuses it rather than absorbing the rounding at the one place it becomes
  dollars.
- **No contract test posts to `/orders`.** `previewOrder` is the only live
  order-path exercise; it validates without executing.
- **Use `display_number`/`display_hash`, never the raw fields.** Both `Account`
  and `AccountRef` expose redacting accessors. The raw values are for API calls
  only. This leaked once from an ad-hoc script and once from the `orders` CLI.

## Schwab API gotchas

Learned the hard way against the live API — do not re-derive these:

- **Refresh tokens expire in exactly 7 days** and cannot be extended. Renewal
  needs an interactive login. Fully unattended operation is impossible; every
  operation calls `ensure_fresh()` first so nothing half-completes.
- **ETFs report as `assetType: COLLECTIVE_INVESTMENT`**, bonds as `FIXED_INCOME`.
  There is no `ETF` asset type on the wire.
- **Treasuries use their CUSIP as their symbol** (e.g. `912810QY7`).
- **Orders and transactions return 400 without an explicit date range**, capped
  at 60 days back.
- **Quotes need the Market Data entitlement**, approved separately from Accounts
  and Trading.
- **The quotes response is keyed by symbol** and reports unquotable symbols under
  an `errors` key rather than failing.

## Execution gotchas

- **Schwab has no paper trading.** The first real POST to `/orders` is the only
  untested line in the system; `previewOrder` exercises everything before it.
- **`place_order` returns no JSON body.** The order id is only in the
  `Location` header.
- **`markets.isOpen` means "today is a trading day"**, not "open right now".
  Check the `regularMarket` window too.
- **`quote.quoteTime` is epoch MILLISECONDS.** Treating it as seconds makes
  every quote read as decades stale.
- **mcp 2.0 uses `input_schema`**, not `inputSchema`.

## Market data gotchas

Verified against the live APIs — do not re-derive:

- **Schwab price history is split-adjusted but NOT dividend-adjusted.** SPY on
  2020-03-23 reads 222.95, the raw close. Use yfinance for total return.
- **Treasury CUSIPs return empty from pricehistory** in both sources.
- **Money market funds return 0.0% in both Schwab and yfinance.** Their entire
  return is distributions; model them as cash accruing a declared yield.
- **`yf.download` defaults to `period="1mo"`.** Always pass `period="max"` or
  you silently backtest on ~24 rows. This shipped as a bug once.
- **`yf.download` returns MultiIndex `(Price, Ticker)` columns even for one
  symbol**, and Yahoo exposes only top-10 fund holdings.
- **Correlation is measured on returns, not prices.** Two linear ramps have
  prices correlated at -1.0 but returns at +0.98.

## Holdings look-through (subsystem 6)

- **Only `edgar.py` touches sec.gov**, as only `brokers/schwab/auth.py` imports schwab-py.
- **`pctVal` in N-PORT is a PERCENTAGE, not a fraction, and does not sum
  to 100.** It is a share of *net* assets while holdings total *gross*: a
  live filing's 1,426 lines summed to 104.89. Never divide by 100.
  Weights are normalized within the fund instead.
- **A missing LEI is the literal string `N/A`**, not an omitted element.
  Taken at face value, 42 unrelated companies in one SUSL filing became a
  single issuer and inflated its overlap with SUSC to 24%. All-zero CUSIPs
  are placeholders too. Normalized in `edgar.py`, which owns the format.
- **The issuer key is LEI, then CUSIP-6, then a normalized name.** A
  CUSIP's first six digits are the issuer; the last three are the issue
  and a check digit. Keying on the full CUSIP splits one company's share
  classes and understates overlap.
- **The EDGAR archive path is keyed by CIK, not series id.** The filing
  index is queried by series; `/Archives/edgar/data` is not. An offline
  test with a stubbed fetcher cannot see the difference, so the URL shape
  is asserted directly.
- **Unknown overlap is never low overlap.** A substitute whose overlap
  cannot be computed reports `None`, mirroring `harvest` emitting
  candidates only at `exact` basis confidence.
- **Look-through gives issuer identity, not classification.** It cannot
  retire `FOSSIL_PROXY_CAVEAT`; that needs an issuer classification
  source and is deliberately out of scope.
- **Commodity and currency trusts file no N-PORT.** GLDM, SLV and FXF are
  not registered investment companies. They are declared under
  `[single_asset]` and resolved by declaration, never a coverage gap.
- **Money market funds file N-MFP, not N-PORT.** SWVXX resolves to a series
  with no N-PORT filing at all. It is declared `[single_asset]`, which
  understates its bank commercial-paper issuer exposure -- an accepted
  simplification for a symbol the policy already classes as cash.
- **Directly-held Treasury CUSIPs are `[single_asset]` too.** They have one
  issuer and file nothing; without the declaration they read as a coverage
  gap the size of the Treasury allocation.
- **N-PORT fixtures are public and committed verbatim. Test portfolio
  weights are synthetic** -- the private half of a look-through is the
  weights, not the holdings.

## Testing

```bash
uv run pytest              # offline; never touches the network
uv run pytest -m contract  # live read-only calls; run after any dependency bump
```

`investbot init` copies the example configs into place on a fresh checkout.
Tests marked `local_only` read the private `portfolio.toml`/`risk.toml`
pair and skip without them.

The default suite must never make a network call. `addopts = "-m 'not contract'"`
in `pyproject.toml` deselects the contract tests, and an autouse fixture in
`tests/conftest.py` refuses real HTTP everywhere else — deselection alone never
stopped a unit test from reaching the network.

Fixtures in `tests/fixtures/` are anonymized derivatives of real payloads. Real
captures live in the gitignored `tests/fixtures/real/`. After re-capturing, run
`scripts/anonymize_fixtures.py` and then `tests/test_fixture_anonymization.py`,
which fails if any real symbol, CUSIP, share count, or dollar amount survives.

**Never commit real portfolio data.** The committed fixtures are safe by
construction; anything captured fresh is not.

## Tax-lot ledger (subsystem 4)

- **The ledger is the only persistent state**, and a deliberate exception to
  subsystem 1's "no database". Tax lots cannot be re-derived from the API.
  `data/` is gitignored and never committed.
- **Only `ledger.py` imports sqlite3**, as only `brokers/schwab/auth.py` imports schwab-py.
- **No ledger money column is `REAL`.** SQLite `REAL` is an IEEE double.
  Money is stored `TEXT` and parsed back through `Decimal`.
- **The ledger stores account last-4 only.** A full number reaching it is
  refused at write time, not sanitized at read time.
- **`harvest` emits candidates only at `exact` basis confidence.** Exact
  means the reconstructed share count reconciles against Schwab's live
  count. Anything else is reported as a gap. Never estimate a cost basis.
- **Import is idempotent.** Re-importing an overlapping export merges on a
  natural key. Verified by a test, because double-counted buys silently
  corrupt basis.
- **A positions export older than a known fill refuses to report.**
  `Ledger.assert_fresh` compares the newest `holdings.as_of` with the newest
  buy, sell, reinvestment or recorded placement; `harvest`, `gains` and
  `plan` stop with the fix named, or print under a WARNING with
  `--stale-ok`. On 2026-09-02 the export was nine fills behind and nothing
  said so.
- **Placements are recorded by `place` after the pipeline returns**, not
  inside `execute_orders`, so `execute.py` stays free of the ledger. The
  audit log is the write-ahead record; `investbot audit --reconcile` closes
  the gap between a `placing` and a `placed` against the broker's order list.
- **Subsystem 4 never trades.** `tlh.py` contains no order path.

## Planning (subsystem 5)

- **`plan.py` is the referee.** Harvest and rebalance are each correct alone
  and dangerous together: the rebalancer will buy back a symbol the harvester
  just sold at a loss. Never run `execute` against raw rebalance proposals
  while a harvest is in flight.
- **The quarantine is 31 days, not 30.** Day 30 is still inside the window,
  so the first clear day is day 31.
- **Conflicts are suppressed and dated, never dropped.** A silently removed
  order looks identical to one the plan never wanted.
- **`whole_position` is a fact about quantity, not basis granularity.** A
  single-lot holding has perfect lot detail and is still emptied when
  harvested. Deciding it from granularity missed exactly that case.
- **The loss target nets against losses already banked** (`loss_target_for`).
  Targeting the full $3,000 allowance regardless of what is realised sells
  real holdings to manufacture loss the year cannot use. Once the allowance
  is spent the target is zero, never positive.
- **Harvest is sized, never maximised.** `tlh.size_harvest` sells only as
  much as the loss target and the class bands allow. Past the point where
  losses offset gains plus the $3,000 allowance, extra loss only carries
  forward while the sale has already emptied a sleeve.
- **Two orderings do the sizing work**: candidates short-term first (those
  losses offset ordinary-rate gains), and within a candidate the
  highest-basis lots first (most loss per dollar liquidated).
- **Rebalance runs against the post-harvest state.** `PortfolioState.after`
  applies the sized sales first; proposals computed against the pre-harvest
  portfolio size to holdings about to be sold and to cash not yet raised.
  A useful consequence: the rebalancer then routes into the non-harvested
  siblings on its own (the sibling fund, not the harvested one), so
  substitution falls out of
  correct sequencing instead of needing its own machinery.
- **`after` keeps total value invariant** and drops emptied positions. A
  zero-quantity holding left in state reads as a tiny position and gets
  traded.
- **Buying a symbol that sits on an unrealised loss is flagged, not
  blocked.** It is legal today and prices a *future* harvest: sell within 30
  days and the loss on those shares is disallowed.

## Syncing (`sync.py`)

- **`investbot sync` pulls trades from the API and reconciles.** The exports
  establish history the API cannot reach; the API covers 60 days exactly.
  Run it before trusting any tax figure -- a ledger that silently missed a
  sale reports a confidently wrong realized number.
- **Trade direction comes from the sign of the security leg**, never a
  label. Schwab reports a sale as a negative `amount` and names no side.
- **Fees are split across separate currency legs** (SEC_FEE, TAF_FEE, ...)
  and must be summed. Proceeds net of fees is what the gain measures against.
- **`activityId` is the identity for API-sourced rows**, not a field hash.
- **Realization is FIFO and marked `source='computed'`.** Schwab's realized
  export knows which lots were actually specified and supersedes it --
  `drop_computed_realized` runs on import.
- **`reconcile_lots` must resolve basis first.** Summing raw lots
  double-counts a holding that has both position-level and lot-level records
  and invents drift that is not there.
- **Skip fixed income when reconciling.** The export quantifies bonds by
  face value, the API in $1,000 units.

### Migrations

- **`CREATE TABLE IF NOT EXISTS` never alters an existing table.** A column
  added to `_SCHEMA` is invisible to any ledger built by an earlier version,
  and every write to it fails. Add it to `Ledger._ADDED_COLUMNS` as well.

### Schwab unit traps (verified against the web exports 2026-08-23)

- **The API's fixed-income cost basis is unusable.** `quantity` is in $1,000
  units, `averagePrice` is per $100 face. Their product understates basis by
  ~10x. `Position.cost_basis` returns `None` for `FIXED_INCOME`; the real
  basis comes from the positions export.
- **The positions export quantifies bonds by face value**, the API by $1,000
  units. Never compare a price from one source against a basis from the
  other — check the share counts agree first (`cli.resolve_prices`).
- **The positions export's `Reinvest?` column is authoritative for DRIP**,
  and better than inferring from transactions: it is right for holdings that
  have not distributed yet.
- **Position-level basis is `exact` but `position` granularity.** It permits
  a whole-position sale and nothing finer, and carries no holding period.

- **The CSV importers are Schwab's and live with the connector**, in
  `brokers/schwab/exports.py`. No live API at any broker exposes lot-level
  basis, so another connector brings its own importers; the ledger rows
  they produce are the neutral part.
- **The lot-details export has no Symbol column.** The ticker is only in the
  title line, and the filename defaults to `Lot-Details.csv`. Read the
  title; raise rather than guess. Mask fragments appear as `XXX794` in
  filenames and `...794` in contents — `infer_account_from_file` tries both.
- **A harvested loss is usually not a deduction.** $3,000/yr against
  ordinary income, then carryforward. Its real value is offsetting realised
  gains, which is what `tlh.offset_plan` reports.

### Tax gotchas encoded in `washsale.py`

- **The window is ±30 days inclusive**, so 61 days total. Day −30 and day
  +30 are both inside.
- **Disallowance is proportional** to shares reacquired, not all-or-nothing.
- **Dividend reinvestment is a purchase.** The most common accidental
  trigger. Check the forward window, not just the backward one.
- **An IRA replacement disallows the loss permanently** (Rev. Rul. 2008-5) —
  no basis adjustment, unlike a taxable wash sale.
- **Long-term needs *more* than a year.** A sale on the anniversary is
  still short-term.
