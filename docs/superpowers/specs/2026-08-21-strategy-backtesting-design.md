# investbot: Strategy Definition & Backtesting

**Date:** 2026-08-21
**Status:** Approved
**Scope:** Subsystem 2 of 3

## Context

Subsystem 1 shipped read-only portfolio inspection. This spec covers
strategy definition and backtesting, which sits on top of it. Order
execution (subsystem 3) consumes what this produces.

Two concerns raised during design are deferred to their own cycles
because each needs a data source we do not have:

- **Tax-aware harvesting** needs per-lot cost basis. The Schwab Trader
  API has no lots endpoint; positions expose only `averagePrice` and
  `taxLotAverageLongPrice`, and transactions reach back only 60 days.
- **True fossil-fuel look-through** needs full fund holdings from issuer
  files cross-referenced against a fossil company list.

## In scope

- Asset-class allocation policy
- Rebalancing strategy (drift detection to target weights)
- Cash deployment / DCA strategy
- Backtest engine comparing rebalancing policies head to head
- Expense-ratio analysis and correlated-substitute search
- Fossil-fuel exposure as a **sector proxy**, labeled as approximate

## Out of scope

Tactical signal strategies, tax-lot harvesting, true fossil look-through,
cross-account rebalancing, options, and order execution.

## Empirical findings

Established against the live API and yfinance, not from documentation.
These drive the design; do not re-derive them.

### Schwab price history

| Question | Finding |
|---|---|
| Coverage | Equities, ETFs, mutual funds all covered. SPY to 1996, XLK to 1998, mutual funds to 2006. |
| Treasuries | **Empty.** CUSIP symbols return `empty: true`. No history for the FIXED_INCOME sleeve. |
| Split adjusted | **Yes.** AAPL reads 124.81 pre-split in 2020 and 22.77 in 2014, cleanly adjusted. |
| Dividend adjusted | **No.** SPY 2020-03-23 is exactly 222.95, the actual unadjusted close. |
| Rate limit | No throttling at 12 calls in 3.8s. |

### Why dividend adjustment is load-bearing

Price-only return over three years, against current yield:

| Symbol | Price return | Current yield |
|---|---|---|
| SWVXX | 0.0% | 3.69% |
| TIP | 2.1% | 8.76% |
| BGRN | 3.4% | 4.43% |
| SUSC | 2.8% | 4.66% |
| SPY | 75.1% | 0.99% |

A backtest on Schwab prices alone would conclude the fixed-income and
cash sleeve returned approximately nothing. That sleeve is roughly 16%
of the margin account plus the whole CBAIX account.

### yfinance total return

yfinance `auto_adjust=True` recovers the missing return for 16 of 17
holdings: TIP 2.2% -> 13.5%, BGRN 3.4% -> 17.0%, SUSC 3.0% -> 17.4%,
CBAIX 32.4% -> 50.1%.

**SWVXX remains 0.0% in yfinance too.** Money market funds hold NAV at
$1.00 and distribute everything; neither source adjusts them.

### Account tax registration is not available

`securitiesAccount.type` is `CASH` or `MARGIN` -- the margin designation,
not the tax registration. Nothing in the accounts or accountNumbers
payload identifies an account as an IRA, Roth, or taxable brokerage.

This matters more than it first appears. Whether a fund switch is free or
costly depends entirely on registration: selling a 0.95% fund inside a
Roth realizes no gain and triggers no wash-sale rule, while the same
trade in a taxable account may not be worth the tax. Without registration
data, every tax-aware conclusion is a guess.

Registration is therefore **explicit user configuration** in
`portfolio.toml`, declared per account. It is never inferred, and any
account not declared is treated as taxable, which is the conservative
assumption.

### Fund metadata

Expense ratios are available for every holding except SWVXX. Sector
weightings are available; **only top-10 holdings are exposed**, so
holdings-level look-through is not possible from this source.

## Decisions

| Decision | Choice | Reason |
|---|---|---|
| Strategy shape | Pure functions over `PortfolioState` | Backtest and live must run identical code or the backtest proves nothing |
| Order type | Reuse `risk.ProposedOrder` | The seam subsystem 1 pre-cut |
| History source | yfinance adjusted close | Only viable total-return source; price-only is wrong for this portfolio |
| Live prices | Schwab remains authoritative | It is what orders actually fill against |
| Money market funds | Modeled as cash accruing quoted yield | No usable price series exists in either source |
| Backtest output | Fixed policy comparison | A parameter sweep overfits the tested period |
| Rebalancing scope | Per-account | Accounts are 99%/0.6%/0% of value; cross-account trading has tax consequences not modeled here |
| Fossil measurement | GICS sector proxy, labeled | Real look-through needs a holdings pipeline; deferred |
| Substitute universe | Declared in config | Scoring all ETFs needs a universe we do not have |
| Account tax registration | Declared in config, defaults to taxable | The API does not expose it, and guessing wrong inverts the advice |

## Architecture

### The load-bearing idea

```
                 ┌─────────────────────────┐
                 │  rebalance.propose()    │  pure function
                 │  deploy.propose()       │  no I/O, no clock
                 └───────────┬─────────────┘
                             │ PortfolioState -> list[ProposedOrder]
              ┌──────────────┴──────────────┐
              │                             │
      ┌───────▼────────┐           ┌────────▼────────┐
      │   simulate.py  │           │  live (sub. 3)  │
      │ historical     │           │  Schwab client  │
      │ state at t     │           │  current state  │
      └────────────────┘           └────────┬────────┘
                                            │
                                     ┌──────▼──────┐
                                     │  RiskGate   │ <- already built
                                     └─────────────┘
```

Strategies are pure functions over a `PortfolioState` and have no idea
whether that state came from Schwab or from the simulator. They emit
`ProposedOrder`, the type `risk.py` already evaluates.

### Components

| File | Responsibility |
|---|---|
| `portfolio.toml` | Class targets, symbol->class map, cash-equivalent flags, candidate universe, **per-account tax registration** |
| `policy.py` | Load and validate targets; `AllocationPolicy` |
| `yahoo.py` | **Only** module importing yfinance. Raw fetch plus disk cache. |
| `history.py` | Total-return series assembly, cash-equivalent modeling, point-in-time slicing |
| `funds.py` | Expense ratios, sector weights, fossil proxy score |
| `rebalance.py` | Drift to trades. Pure. |
| `deploy.py` | Cash deployment rules. Pure. |
| `simulate.py` | Walk history, call strategies, produce equity curve and trade log |
| `metrics.py` | Return, volatility, max drawdown, turnover |
| `substitutes.py` | Correlated alternatives scored on expense and fossil proxy |

`rebalance.py` and `deploy.py` stay flat files. Two strategies do not
need a package; harvesting can prompt that refactor when it arrives.

### Departures from subsystem 1

**Persistence returns, narrowly.** Subsystem 1 was stateless. Backtesting
cannot be: yfinance is slow, so history and fund metadata are cached to a
gitignored local directory. This caches public market data keyed by
symbol and date, never portfolio state, and can be deleted at any time
without loss.

**A second data source appears.** yfinance is fenced behind `yahoo.py`
exactly as schwab-py is fenced behind `auth.py`. A boundary test enforces
that no other module imports it.

## Strategy definitions

### `PortfolioState`

The single input both strategies take, and the contract the simulator
must reproduce from history:

```
PortfolioState:
    as_of:      date
    holdings:   {symbol: quantity}       # Decimal
    prices:     {symbol: price}          # Decimal, as of as_of
    cash:       Decimal
```

It carries no account identity, no broker types, and no clock. That is
what lets the same function serve the simulator and the live client.

### Rebalancing

`rebalance.propose(state, policy, trigger) -> list[ProposedOrder]`

Compute each class's current weight from `state`, compare against target,
and when `trigger` fires, emit the buys and sells that restore targets.
Within a class holding several symbols, trades are allocated pro rata to
existing weights, so rebalancing never silently changes which funds a
sleeve is expressed through.

Triggers compared by the backtest, fixed rather than swept:

| Policy | Rule |
|---|---|
| `never` | Buy and hold. The baseline every other policy must beat. |
| `annual` | Rebalance on the first trading day of each year |
| `quarterly` | Rebalance on the first trading day of each quarter |
| `band_3` / `band_5` / `band_10` | Rebalance when any class drifts more than 3 / 5 / 10 percentage points from target, checked daily |

### Cash deployment

`deploy.propose(state, policy, min_cash, threshold) -> list[ProposedOrder]`

When cash exceeds `threshold`, deploy the excess above `min_cash` into
the most underweight classes until either the cash is spent or every
class reaches target. Cash held deliberately as a target allocation is
excluded first, so a 5% cash target is never treated as deployable.

Emits nothing when cash is at or below the threshold. Deployment and
rebalancing are independent: a run may produce orders from either, both,
or neither.

## The expense-ratio trap

**Yahoo's adjusted close is already net of expense ratios**, because fund
NAV is computed after fees. The backtest must **not** subtract expense
ratios again; doing so double-counts and systematically understates every
fund.

Expense ratios matter prospectively, in `substitutes.py`: "this fund
correlates 0.98 with that one and costs 0.85pp less per year." That is a
forward-looking comparison, not a historical adjustment.

This is the single easiest way to produce confidently wrong numbers in
this subsystem, so it gets a dedicated test asserting that a simulated
fund's return equals its adjusted-close return exactly.

## Data-quality gates

All three fail closed rather than silently producing a plausible number.

**Short history.** NUKZ begins 2024-01-24. A ten-year backtest including
it would misrepresent the portfolio. `simulate.py` computes the common
date window across all symbols and either truncates to it while reporting
the truncation prominently, or refuses. It never backfills or silently
drops a symbol.

**Point-in-time correctness.** Decisions at date *t* may see only data at
or before *t*. A dedicated test constructs a series where leaking future
data changes the answer and asserts it does not.

**Missing instruments.** A symbol with no history, such as a Treasury
CUSIP, is reported and excluded explicitly, never treated as zero return.

## Cash equivalents

Symbols flagged `cash_equivalent = true` in `portfolio.toml` are modeled
as cash accruing their quoted yield rather than as a price series. The
yield comes from Schwab's quotes endpoint (`fundamental.divYield`).
Flagging is explicit configuration, never inferred from the fund name.

## Fossil-fuel proxy

Computed from GICS sector weightings as reported by yfinance. Every
surface that reports it labels it a proxy.

Stated limitations, carried in the output itself:

- Computed from sector weights, not holdings
- GICS Energy is largely oil and gas but **excludes fossil-fired
  utilities**; NUKZ's 37% utilities weight is nuclear, and the proxy
  cannot distinguish that
- Says nothing about reserves, which is how fund-level fossil screening
  is normally done

It is directionally useful for comparing two funds. It is not a
fossil-free certification.

## Substitute search

For a given holding, `substitutes.py` scores candidates from the declared
universe on:

- Pearson correlation of daily total returns over the common history
  window, which must be at least one year or the candidate is reported as
  insufficiently comparable rather than scored
- Expense ratio difference
- Fossil proxy difference

It reports candidates, never auto-switches.

Tax treatment of a switch depends on the account's declared registration:

- **Tax-advantaged** (Roth, traditional IRA): a switch realizes no gain
  and triggers no wash-sale rule. Reported as free to execute.
- **Taxable** (the default when undeclared): a switch may realize gains.
  This cycle does not model that cost, because doing so needs per-lot
  basis, which is the deferred harvesting work. Substitutes in taxable
  accounts are therefore reported with an explicit "tax cost not
  modeled" caveat rather than a net-benefit number.

## Testing

- Pure strategies: hand-computed golden cases. A 60/40 portfolio where
  one asset doubles must produce exactly the known restoring trades.
- Metrics: series with analytically known return, volatility, and
  drawdown.
- Simulator: synthetic deterministic series only, never live data.
- Expense double-count: a simulated single fund's return must equal its
  adjusted-close return exactly.
- Point-in-time: asserted explicitly as described above.
- Contract-marked, excluded by default: yfinance unadjusted close
  reconciled against Schwab price for recent dates, catching Yahoo
  breaking or a symbol mismatch; plus a fund-metadata smoke test.

The default suite makes no network calls. yfinance responses are cached
as fixtures.

## Risks

| Risk | Mitigation |
|---|---|
| yfinance is an unofficial endpoint and may break | Fenced in `yahoo.py`; contract test detects it; one file to replace |
| Sector proxy read as real fossil exposure | Labeled at every output surface; limitations stated in the output |
| Expense ratios double-counted | Dedicated test asserting simulated return equals adjusted-close return |
| Backtest overfit to the tested period | Fixed small policy set, no parameter sweep |
| Short history silently distorting results | Common-window gate that truncates loudly or refuses |
| Backtest mistaken for a prediction | Reported as historical comparison; no forward projection produced |
