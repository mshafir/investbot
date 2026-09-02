# investbot: Guardrailed Order Execution

**Date:** 2026-08-21
**Status:** Approved
**Scope:** Subsystem 3 of 3

## Context

Subsystems 1 and 2 shipped read-only inspection and strategy backtesting.
This spec covers the only subsystem that spends money.

The risk gate (`risk.py`) was built and exhaustively tested in subsystem 1
and has been sitting unwired ever since, precisely so that order placement
could not be added without a tested brake already in front of it. This is
the cycle that wires it.

## Constraints discovered in the API

Read from the API surface, not from documentation prose.

| Fact | Consequence |
|---|---|
| **No paper trading.** Schwab has no sandbox. | The first order this code places is real. There is no rehearsal but `previewOrder`. |
| **No idempotency key.** `place_order` is a bare POST. | A timed-out POST has an unknowable outcome. Retrying can double-execute. |
| **Success returns no JSON body.** | The order id arrives only in the `Location` header. |
| `previewOrder` validates without executing. | The only safe way to exercise the real order path. |

Order spec shape:

```json
{"session":"NORMAL","duration":"DAY","orderType":"LIMIT","price":"250.00",
 "orderLegCollection":[{"instruction":"BUY","quantity":10,
   "instrument":{"assetType":"EQUITY","symbol":"VTI"}}],
 "orderStrategyType":"SINGLE"}
```

### Measured liquidity

Spreads and volume from the live quotes endpoint, which drove the order-type
decision:

| Symbol | Spread | Avg volume |
|---|---|---|
| NUKZ | **59.1 bp** | 73,255 |
| ETHO | 18.2 bp | **642** |
| ESML | 7.2 bp | 59,642 |
| ICLN | 5.7 bp | 8,397,975 |
| XLK | 0.5 bp | 4,371,041 |

NUKZ costs 0.59% to cross the spread, more than half its annual expense
ratio, on every trade. ETHO trades 642 shares a day against a position worth
roughly $110,000.

CBAIX and SWVXX are mutual funds: no bid/ask, execution at next NAV, and a
different asset type. They cannot take limit orders.

## Decisions

| Decision | Choice | Reason |
|---|---|---|
| Rollout | Dry-run default; live requires two independent flags | No sandbox exists; a single mistake must not arm execution |
| Duplicate prevention | Reconcile before placing; never retry a POST | Schwab's order list is the authoritative record and survives our process dying |
| Order type | Marketable limit plus a max-spread guard | Fills like a market order normally, but can never execute at an absurd price |
| Mutual funds | Reported, never placed | A second order path with different semantics on the riskiest subsystem |
| Live execution surface | CLI only; MCP tools can never place | MCP tools can be called speculatively by a model mid-conversation |
| Ambiguous POST | Abort the entire run | A half-executed rebalance with unknown state is not recoverable |
| Persistence | Append-only audit log | When money moves, the record must survive the process |

## Architecture

### The pipeline

Every stage can only refuse or narrow. None can escalate.

```
ProposedOrder (from rebalance.py / deploy.py)
   |
resolve quote ------------> refuse if missing or stale
   |
spread guard -------------> refuse if spread > max_spread_bp
   |
asset-type routing -------> MUTUAL_FUND -> report only, never placed
   |
whole-share rounding -----> always rounds DOWN (trade less, both directions)
   |
RiskGate.evaluate --------> refuse with reasons   [built in subsystem 1]
   |
duplicate check ----------> skip if today already has this symbol+side
   |
previewOrder -------------> refuse if Schwab rejects
   |
live? --no--> log "WOULD PLACE: ..." and stop
   |yes
   |
POST once, no retry ------> ambiguous? ABORT ENTIRE RUN
   |
order id from Location header -> audit log
```

Rounding down is conservative in both directions: a smaller buy leaves the
class underweight, a smaller sell leaves it overweight, and both mean less
trading than the model asked for.

### Components

| File | Responsibility |
|---|---|
| `orders.py` | Build Schwab order specs; marketable-limit pricing; asset-type routing |
| `reconcile.py` | Duplicate detection against today's orders; post-hoc reconciliation |
| `execute.py` | The pipeline; the only module permitted to POST |
| `audit.py` | Append-only JSONL record of every decision and action |

### Safety properties

**`transport.get_json` is never reused for placement.** Its retry loop is safe
only because it wraps idempotent GETs. Order placement gets its own
single-shot `post_once()` with no retry path, and a test asserts the session
is called exactly once.

**Two independent flags, neither sufficient.** `execution.enabled = true` in
config **and** `--live` on the command. A stray config edit cannot arm
execution; neither can a stray command.

**Live execution is CLI only.** MCP tools expose preview and dry-run and can
never place an order. MCP tools can be invoked speculatively by a model
mid-conversation; a shell command carrying `--live` is deliberate and lands
in shell history. Scheduled runs still execute unattended by invoking the CLI.

**Ambiguity aborts the run.** If one POST's outcome is unknown, remaining
orders are not placed.

## Marketable limit pricing

Buys price at the ask, sells at the bid, as `LIMIT` orders with
`duration: DAY`. In normal conditions this fills immediately like a market
order. If the book is thin or the market gaps, it simply does not fill.

An unfilled order is an acceptable outcome: the DAY order expires, the next
run reconciles, and a partially completed rebalance is still closer to target
than none.

`max_spread_bp` in `risk.toml` refuses any symbol whose current spread
exceeds the threshold. At a setting of 25 bp this blocks NUKZ today.

## Precise definitions

The pipeline stages above are only as safe as their thresholds, so each is
pinned here rather than left to the implementer.

**Stale quote.** A quote whose `quoteTime` is more than **60 seconds** old, or
which is missing `bidPrice` or `askPrice`, or where either is zero or
negative. Refused, not worked around.

**Market hours.** Regular session only, determined from
`/marketdata/v1/markets` for the `equity` market on the current date. If that
call fails, the run refuses rather than assuming the market is open. Extended
hours are never used: a marketable limit priced off an extended-hours book is
not marketable at the open.

**Duplicate match.** Same symbol and same side, in any status other than
`CANCELED` or `REJECTED`, entered on the current calendar date in the target
account. Quantity is deliberately ignored: a partial repeat of a rebalance is
still a repeat.

**Whole-share rounding.** `int(quantity)`. If the result is zero, the order is
dropped, not rounded up to one.

**Refusals do not stop the run.** A refused order is recorded and the pipeline
moves to the next one. Only `AmbiguousOutcomeError` and `MarketClosedError`
halt everything.

**Configuration split.** `execution.enabled` lives in `risk.toml` alongside
the other brakes, not in `.env`. `.env` holds credentials; `risk.toml` holds
limits, and arming execution is a limit. `max_spread_bp` defaults to `25`.

## Audit log

Append-only JSONL at `~/.investbot/audit.jsonl`, mode `0600`, outside the
repository like the token file. One record per event: proposal, refusal with
reasons, preview result, would-place, placed with order id, ambiguity, abort.
Account identifiers are redacted to last four; tokens never appear.

Records are written both before and after each POST, so an interrupted run
leaves evidence of exactly where it stopped.

This deliberately reintroduces persistence, which subsystem 1 removed. The
justification is narrow and specific: when real money moves, the record must
outlive the process.

## Error handling

A refusal is not an error. `OrderRefusal` is a returned value carrying
reasons, and a run that refuses every order is a successful run that placed
nothing.

Two conditions are fatal and stop the run:

- **`AmbiguousOutcomeError`** — a POST whose outcome is unknown. Never
  retried, never followed by another order.
- **`MarketClosedError`** — outside regular hours a marketable limit price is
  stale by the open, so the order is refused rather than queued.

## Testing

There is no sandbox, so the test strategy carries unusual weight.

Everything is unit-tested against fake sessions. Three tests carry the load:

- **`post_once` is called exactly once and never retried.** A fake session
  counts calls and fails on the second.
- **Dry-run never touches `session.post`.** A fake session whose `post` fails
  the test if called at all, exercised through the full pipeline with both
  flags off, each flag on alone, and only then both on.
- **A boundary test that only `execute.py` may contain `session.post`**,
  extending the subsystem 1 guard that currently forbids write verbs anywhere.

One contract test provides the only real integration signal: `previewOrder`
against the live account with a one-share order on a liquid ETF. Preview
validates without executing, and it is the only way to catch Schwab changing
the order schema. Marked `contract` and excluded from the default suite.

**No test ever calls `place_order`.** Not behind a guard, not behind a flag,
not marked skip.

## First live order

`--max-orders N` caps how many orders a single run may place, independent of
the daily cap in `risk.toml`.

The first live run should be `--live --max-orders 1` against a liquid symbol,
watched to fill, with the audit log reconciled against Schwab's own order
record before the cap is raised.

## Out of scope for v1

Mutual fund orders (reported, never placed), order cancellation and
replacement (DAY orders expire unaided), options, short selling, and any
cross-account coordination.

## Risks

| Risk | Mitigation |
|---|---|
| Double execution after a timeout | Never retry a POST; reconcile before placing; abort the run on ambiguity |
| A bug places an unintended order | Two independent arming flags; risk gate; `--max-orders`; dry-run default |
| Model places an order speculatively | MCP surface cannot place at all; live is CLI only |
| Bad fill on an illiquid name | Marketable limit rather than market; `max_spread_bp` guard |
| Schwab changes the order schema | `previewOrder` contract test |
| No sandbox means untested code paths | Preview exercises the real path; the POST itself is the only untested line, and it is one line |
