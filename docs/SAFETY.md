# The safety model

investbot places real orders with real money. Its safety does not come from
any one check. It comes from layers, each of which catches something
specific, arranged so that a mistake has to get past all of them. This
document lists the layers in the order an order meets them, says what each
one is for, and -- where there is one -- names the mistake it actually
caught.

Read it before you edit `risk.toml`. Several of these layers look like
inconveniences until you know what they are standing in front of.

## The shape of it

```
   you write orders.toml
          │
          ▼
   ┌─ parser ──────────────────┐  refuses ambiguity
   │                           │
   ▼                           │
   --max-orders  (per run)     │
   ▼                           │
   allowlist                   │
   asset type                  │
   quote present & fresh       │  each stage may only REFUSE
   spread guard                │
   whole-share rounding        │
   explicit-limit check        │
   risk gate (5 caps)          │
   same-day duplicate          │
   ▼                           │
   broker.preview_order  (the broker validates, places nothing)
   ▼
   armed?  =  execution_enabled  AND  --live
   ▼
   broker.place_order  (exactly one attempt; the connector's contract)
   ▼
   audit log
```

The pipeline lives in `execute.py::execute_orders`. Every stage may only
refuse; none may modify an order. That is what makes the list below
auditable: an order that reaches the broker is the order you wrote, or it
was refused, with the reason recorded. The pipeline reaches the broker only
through `brokers.protocol.Broker`; which connector that is comes from
config, and a boundary test keeps `execute.py` from naming one.

## The layers

### 0. Two things that are not layers but make the layers mean something

**Write verbs exist only under `brokers/`.** A test greps every other
source file for them. There is exactly one directory to look in for the
code that sends an order, and inside it exactly one function per
connector -- `place_order` -- that a second test scans for a loop and a
conformance suite counts attempts against. See
[CONNECTORS.md](CONNECTORS.md) for the contract a connector signs.

**Only `investbot place` may arm.** `execute` -- the command that runs the
rebalancing strategy -- has no `--live` flag and passes `live=False`
unconditionally. A test asserts it cannot grow one. Its proposals are bulk
strategy output that nobody read line by line, and the strategy has no
notion of a wash-sale window. On 2026-09-02 a dry run of it proposed
buying two symbols that had been sold at a loss nine days earlier. The
MCP server exposes neither command and a test asserts it never passes
`live=True`.

### 1. The orders file

`orders.toml` is the only input that reaches `/orders`. You write it. It
names a symbol, a side, and a dollar amount. Share counts are derived from
a live quote at run time, because a count written into a file is stale by
the time the file is armed.

The parser refuses rather than accommodates:

- **Money must be a quoted string.** TOML reads a bare `322.45` as a
  float, and `Decimal(float)` is banned repo-wide. Silently absorbing the
  rounding at the one place it becomes dollars is worse than making you
  add two quotes.
- **`side` must be exactly `BUY` or `SELL`.** Case is not normalised. A
  lowercase `buy` is a typo in a file whose purpose is to be read
  carefully.
- **Unknown keys are refused.** A misspelled `limt = "54.20"` would
  otherwise be silently ignored and the order placed without the limit
  you thought you had written.
- **An empty file places nothing** and exits non-zero before any network
  call.

### 2. `--max-orders`

A per-run cap, default **1**. The first live run of a session places one
order -- the smallest in the file, if you put it first -- and you look at
the fill before placing the rest. The batch is placed by asking for it.

### 3. The allowlist

`allowed_symbols` in `risk.toml`. **An empty list permits nothing.** A
symbol becomes tradable by a deliberate edit, never by being held.

This is also where policy decisions that the code cannot express get
enforced. A symbol carrying a large gain that the band-less rebalancer
keeps proposing to trim; a symbol inside a wash-sale window; a symbol you
sold and do not want bought back. Each is documented in the file next to
its absence, with the date it can come back. An absence with no reason
next to it reads as an oversight and gets "fixed."

### 4. Asset type

Mutual funds execute at next NAV and take no limit price. An order for one
is routed to `manual` -- reported, never placed. Anything that is not an
equity or ETF is refused.

### 5. Quote present and fresh

No quote, no order. A quote older than `max_quote_age_s` is refused.

Know what this one is and is not. Schwab's `quoteTime` records when the
quote last *changed*, not when the market was last heard from, so a thinly
traded fund reads as stale simply for being quiet. At 60 seconds this guard
refused a green-bond ETF all afternoon -- 270 seconds and climbing, with a
2.1 basis-point spread and nothing wrong with it. It is now 600 seconds.

The exposure a freshness guard imagines belongs to market orders. Against a
limit order, a stale quote can only cause a **non-fill**, never a bad fill.
The spread guard is what protects the price.

### 6. The spread guard

A symbol whose bid/ask spread exceeds `max_spread_bp` is refused. This is
the layer that actually protects execution price on a thin name. It
refused NUKZ at 25.2bp against a 25bp limit on 2026-09-02, correctly.

### 7. Whole shares, rounded down

A notional that does not divide into whole shares rounds **down**. Trading
less than asked is the conservative direction. An order that rounds to zero
shares is refused.

### 8. Limit price

Every order is a `LIMIT` order. There is no code path that sends `MARKET`.

By default the limit is **marketable**: buy at the ask, sell at the bid. It
crosses the spread so it fills like a market order in normal conditions,
but it can never fill at an absurd price if the book thins or the market
gaps.

You may name an explicit `limit` in the orders file. It may only
**improve** on the marketable price. A BUY limit above the ask, or a SELL
limit below the bid, is refused as a misplaced decimal: `542.00` instead of
`54.20` is a 10x overpay that every other layer would wave through. An
explicit limit also sizes the order, so the notional still means what it
says.

Orders are `DAY`. They expire at the close rather than resting overnight.

### 9. The risk gate

Five caps, all in `risk.toml`, all evaluated together so every violation
is reported rather than just the first:

- **`max_order_value`** -- the most one order may be worth. A blast-radius
  cap on a fat finger. Set it above your largest intended order; too low
  and orders split, and the splits spend the daily cap instead.
- **`max_position_pct`** -- no position may exceed this fraction of the
  portfolio *after* the order. This is a fat-finger brake, **not** an
  allocation policy. It must sit above the largest class target in
  `portfolio.toml`, or every buy into your biggest sleeve is refused. It
  shipped at 3% against a 33% class target and did exactly that. A
  cross-file test now derives the floor from the policy.
- **`max_orders_per_day`** -- counted against orders Schwab reports for
  today, not just this run. The backstop behind `--max-orders`.
- **cash balance** -- unless `allow_margin` is true, a BUY may not exceed
  the account's trade-date cash balance less the buys already accepted in
  this run. That balance includes sales filled earlier today: Schwab gives
  a margin account no settled-cash figure, and those proceeds settle T+1,
  the same day as the buy, so no debit arises. Sells in the same run are
  not added back. (Described as "settled cash" until 2026-12-09, which it
  never was.) The gate had no
  cash check until 2026-09-03, when a dry run of a $60,000 deployment
  drafted before the wire had posted showed that on a margin account every
  line would have filled as a debit.
- **`allowed_asset_types`**, plus `allow_options`, `allow_short` -- all
  off by default.

### 10. Same-day duplicate

An order for the same symbol and side as one the broker already shows for
**today** is refused. The multi-day case is the ledger's `placements`
table: `place` records every accepted order and refuses one with an
unsettled placement, and `investbot sync` settles them and clears the
filled lines from `orders.toml`.

### 11. `previewOrder`

Before anything is armed, the exact order spec is POSTed to Schwab's
`previewOrder` endpoint, which validates it and places nothing. A rejection
here is reported as a refusal. This is the only order-path call the
contract tests are permitted to make.

### 12. Arming: two flags

An order is placed only if **both** are true:

- `execution_enabled = true` in `risk.toml`
- `--live` on the command line

Neither alone does anything. The config file arriving armed is guarded by a
test on the committed example; the local file is armed on purpose while
trading, and that is your call.

### 13. `place_order`: the connector's contract

Schwab has no idempotency key, and most brokers do not. A retried POST can
double-execute. So every connector's `place_order`:

- attempts **exactly once** -- a test scans every connector for a loop
- never uses the retrying GET helper -- the same test asserts it is absent
- returns `Placement` only on an unambiguous success
- raises `OrderRejectedError` only when the broker unambiguously refused
  and nothing was placed
- raises `AmbiguousOutcomeError` for everything else: a timeout, a 5xx, a
  dropped connection, an unrecognised response. The order may exist.

`execute.py` owns what happens next and a connector cannot change it: a
rejection is recorded and the run continues; an ambiguous outcome **aborts
the entire run**. Never place another order after one whose result is
unknown. Reconcile against the broker first.

For Schwab (`brokers/schwab/orders.py::post_once`): a clean 4xx is a
refusal; 408 and 425 are ambiguous because the request may have been
processed; a 200/201 is a placement and the order id is in the `Location`
header, because Schwab returns no body. The status-code split lives once,
in `brokers/http.py::classify`, so a second HTTP connector cannot re-derive
it differently. `tests/brokers/test_conformance.py` runs the same four
cases against every registered connector, including the fake.

### 14. The audit log

Every stage writes to `~/.investbot/audit.jsonl`: run start, each
refusal with its reason, each `placing` before the POST and each `placed`
after it with the order id, and any abort. It is append-only and exists so
the ambiguous-outcome case has something to reconcile from.

### 15. Redaction

Account numbers and hashes are cut to their last four at every output
boundary -- CLI, logs, MCP responses, and exception messages. MCP output
lands in agent transcripts. Error messages leaked a full number once;
`brokers/schwab/transport.py::safe_path` exists because of it.

## What the layers do not do

Be honest about the gaps, because a layer you think exists and does not is
worse than no layer.

- **They do not check your judgment.** If `orders.toml` says sell
  everything, and everything is on the allowlist and under the caps, it
  sells everything. The allowlist and caps bound the blast radius; they
  do not evaluate the trade.
- **`max_position_pct` does not govern concentration.** Your policy does.
  The cap has to sit above your largest intended position, which means it
  only catches a runaway in a *small* one.
- **The duplicate check is same-day.** See layer 10.
- **Nothing checks the tax consequences of an order.** `plan` and
  `harvest` do; `place` does not. The translation from plan to orders is
  where that judgment is applied, and it is manual. See
  [JUDGMENT.md](JUDGMENT.md).
- **The first real POST is untested by construction.** Schwab has no paper
  trading. `previewOrder` exercises everything up to that line.
- **Nothing watches the clock for you.** The 7-day token, a wash-sale
  window clearing, a deferred order coming due: `investbot token` and the
  dates you wrote in `risk.toml` are what you have.
