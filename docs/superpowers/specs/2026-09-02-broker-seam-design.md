# Broker seam — design

**Status:** approved 2026-09-02. Reverses the "decided against" entry in
ROADMAP.md, which was right for a private tool and wrong for a public one
with contributors.

## Goal

Every module that talks to Schwab moves behind one interface, so a
contributor can implement another brokerage without touching the
strategies, the ledger, the tax logic, or — critically — the safety
invariants, which they must not be able to route around.

## What this is not

- **Not an abstraction of the CSV export importers.** Positions, transactions,
  lot-details and realized-gains exports are Schwab's file formats. Another
  broker's exports need their own importers, and no broker exposes lot-level
  basis through a live API. They move under `brokers/schwab/` to make the
  boundary honest, and stay Schwab-shaped.
- **Not a new asset-type vocabulary.** Schwab's `EQUITY`, `COLLECTIVE_INVESTMENT`,
  `FIXED_INCOME`, `MUTUAL_FUND`, `OPTION` become investbot's vocabulary.
  A connector maps its broker's types onto these. Inventing a neutral enum
  buys nothing today and forces a mapping table nobody has data for.
- **Not multi-broker in one portfolio.** One broker per installation,
  selected by config. Aggregating across brokers is a different project.

## The interface

`src/investbot/brokers/protocol.py`:

```python
class Broker(Protocol):
    """One brokerage connection. Every method is read-only except the two
    order methods, which are the ONLY way an order reaches a broker."""

    def token_status(self) -> TokenStatus: ...
    def accounts(self) -> list[Account]: ...
    def account_refs(self) -> list[AccountRef]: ...
    def quotes(self, symbols: Sequence[str]) -> dict[str, TradableQuote]: ...
    def market_hours(self, day: dt.date) -> MarketHours | None: ...
    def orders(self, account: AccountRef, *, since: dt.date) -> list[OrderRecord]: ...
    def transactions(self, account: AccountRef, *, since: dt.date) -> list[Trade]: ...
    def preview_order(self, account: AccountRef, order: PlaceableOrder) -> None: ...
    def place_order(self, account: AccountRef, order: PlaceableOrder) -> Placement: ...
```

Neutral models the interface speaks in (all frozen dataclasses or the
existing pydantic models, all `Decimal` for money):

| model | fields | replaces |
|---|---|---|
| `Account`, `AccountRef`, `Position`, `Balances`, `Instrument` | unchanged, in `models.py` | — (already neutral; Schwab aliases are how one connector parses into them) |
| `TradableQuote` | `symbol, bid, ask, quote_time` | raw quote dict + `market.tradable_quote(entry)` |
| `MarketHours` | `open: datetime, close: datetime` | raw hours dict + `market.regular_session(payload)` |
| `OrderRecord` | `order_id, symbol, side, quantity, status, entered: date` | raw order dict in `reconcile.py` |
| `Trade` | `external_id, symbol, side, quantity, price, fees, trade_date` | raw transaction dict in `sync.trades_from_transactions` |
| `PlaceableOrder` | `symbol, side, shares, limit_price` (no `spec`) | same, minus the Schwab JSON |
| `Placement` | `order_id: int \| None` | `extract_order_id(response)` |

`OrderRecord.status` uses the neutral set `{"WORKING", "FILLED", "CANCELED",
"REJECTED", "EXPIRED", "REPLACED"}`; a connector maps onto it.

## The contract on `place_order`

This is the part a contributor can get wrong in a way that costs money.

1. **Attempt exactly once.** No loop, no retry, no "try again on timeout".
2. **Return `Placement` only on an unambiguous success.**
3. **Raise `OrderRejectedError` only when the broker unambiguously refused**
   and nothing was placed.
4. **Raise `AmbiguousOutcomeError` for anything else** — a timeout, a 5xx,
   a dropped connection, an unrecognised response. The order may exist.
5. `preview_order` follows the same rules; it may never place.

`execute.py` keeps owning what happens next: one call per proposal, an
`AmbiguousOutcomeError` aborts the whole run, the audit log records
`placing` before and `placed` after. A connector cannot change that.

Enforced three ways, because a Protocol cannot enforce behaviour:

- **Boundary test:** every `brokers/*/` module whose name contains `order`
  is scanned; the function named `place_order` may contain no `for`, `while`
  or retry-helper call. Only files under `brokers/` may contain a write verb.
- **Conformance suite:** `tests/brokers/conformance.py` is a set of tests
  parametrised over every registered connector, run against a counting fake
  transport injected by the connector's test hook. It asserts one call per
  `place_order`, `AmbiguousOutcomeError` on timeout, `OrderRejectedError` on
  a clean refusal, and that `preview_order` never hits the placement path.
  A connector is registered by adding it to the parametrisation; a PR that
  adds a connector without conformance coverage fails.
- **Shared classifier:** HTTP-based connectors get
  `brokers/http.py::classify(status) -> "placed" | "rejected" | "ambiguous"`,
  the tested status-code logic lifted from today's `post_once`, so they do
  not re-derive which codes are ambiguous.

## Package layout

```
src/investbot/brokers/
  __init__.py      load_broker(settings) -> Broker; REGISTRY
  protocol.py      Broker Protocol; TradableQuote, MarketHours, OrderRecord,
                   Trade, PlaceableOrder, Placement; ORDER_STATUSES
  http.py          classify(status); the one place ambiguous codes are listed
  fake.py          FakeBroker — in-memory, deterministic, the second
                   implementation and the test suite's only broker
  schwab/
    __init__.py    SchwabBroker
    auth.py        moved from investbot/auth.py; still the only schwab-py import
    transport.py   moved from investbot/transport.py; GETs with retry
    parse.py       parse_accounts, parse_account_numbers, parse_quotes,
                   parse_hours, parse_orders, parse_transactions — every
                   Schwab wire-format detail
    orders.py      to_spec(PlaceableOrder) -> dict; preview/place via one
                   POST each; Location-header id extraction
    exports.py     moved from investbot/imports.py; the CSV importers
```

Selection: `Settings.broker: str = "schwab"`. `load_broker` looks the name
up in `brokers.REGISTRY: dict[str, Callable[[Settings], Broker]]`. A
contributor adds one line. Entry points are the upgrade path if third-party
connector packages appear; not built now.

## What changes in the callers

| today | after |
|---|---|
| `execute_orders(proposals, session=, account=, account_hash=, quotes=, market_hours=, open_orders=, ...)` | `execute_orders(proposals, broker=, account=, account_ref=, now=, ...)` — it fetches what it needs |
| `cli._client() -> InvestbotClient` | `cli._broker() -> Broker` |
| `market.tradable_quote(symbol, entry, now, max_age)` | `market.validate_quote(quote: TradableQuote, now, max_age)`; parsing is the connector's |
| `market.assert_market_open(payload, now)` | `market.assert_market_open(hours: MarketHours \| None, now)` |
| `reconcile.placed_today(orders: list[dict], today)` | `reconcile.placed_today(orders: list[OrderRecord], today)` |
| `sync.trades_from_transactions(payload, account)` | gone; `broker.transactions()` returns `Trade`s and `sync` consumes them |
| `orders.build(...) -> PlaceableOrder(with .spec)` | `orders.build(...) -> PlaceableOrder` (no spec); `brokers/schwab/orders.to_spec` builds the JSON |
| `post_once(session, path, payload)` | private to `brokers/schwab/orders.py`; the invariants live in the contract above |

## Boundary tests, rewritten

| invariant | test |
|---|---|
| schwab-py imported only in `brokers/schwab/auth.py` | path changes |
| write verbs only under `brokers/` | replaces "only execute.py may POST" |
| no loop in any connector's `place_order` | replaces "post_once has no loop" |
| `execute.py` imports `brokers.protocol` only, never a connector | new |
| `cli/` and `mcp_server.py` never import `brokers.schwab`; they call `load_broker` | new — selection stays config-driven |
| MCP never passes `live=True` | unchanged |
| every registered connector appears in the conformance parametrisation | new |
| nothing outside `brokers/schwab/` contains a Schwab wire field name (`longQuantity`, `assetType`, `quoteTime`, `orderLegCollection`, `transferItems`, `enteredTime`) | new; the honesty check |

## Risks

- **An interface with one real implementation.** Mitigated by `FakeBroker`
  being a full second implementation used by every test, and by the four
  roadmap items landing against the seam immediately after.
- **The move is large.** Mitigated by doing `cli.py` split first so the seam
  diff is reviewable, and by every task in the plan being a `git mv` plus
  import updates before any behaviour changes.
- **`FakeBroker` drifting from real broker behaviour.** Mitigated by the
  conformance suite running against both.
