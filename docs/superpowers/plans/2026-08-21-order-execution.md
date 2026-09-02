# investbot: Guardrailed Order Execution Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Wire the already-tested risk gate to Schwab's order endpoint behind a dry-run-by-default pipeline that cannot double-execute, cannot place an order without two independent flags, and records everything it does.

**Architecture:** A refuse-only pipeline turns `ProposedOrder` into a Schwab order spec, validates it through `previewOrder`, and — only when armed — POSTs it exactly once. `transport.get_json`'s retry loop is never reused; placement gets a single-shot `post_once` whose ambiguous outcomes abort the entire run.

**Tech Stack:** Python 3.12, uv, httpx (via the authlib session), Pydantic 2, typer, mcp 2.0.0, pytest. Existing: schwab-py confined to `auth.py`.

**Spec:** `docs/superpowers/specs/2026-08-21-order-execution-design.md`

## Global Constraints

- **`transport.get_json` must never be used for placement.** Its retry loop is safe only for idempotent GETs. Placement uses `execute.post_once`, which has no retry path.
- **Exactly one POST attempt, ever.** No idempotency key exists; a retry can double-execute.
- **An ambiguous POST outcome aborts the entire run.** Remaining orders are not placed.
- **Two independent flags to arm:** `execution_enabled = true` in `risk.toml` **and** `live=True` passed at the call site. Neither alone is sufficient.
- **MCP tools may never place an order.** Live execution is CLI-only.
- **No test ever calls the live placement path.** Not behind a guard, not behind a flag, not marked skip.
- **Only `execute.py` may contain `session.post`.** Enforced by a boundary test.
- Money is `Decimal`; account identifiers are redacted to last-4 in every output, log, and error.
- Refusals are values, not exceptions. A run that refuses everything succeeded and placed nothing.

## Verified API facts

Confirmed against the live API, not documentation.

| Fact | Value |
|---|---|
| Place order | `POST /trader/v1/accounts/{hash}/orders` — **no JSON body on success** |
| Order id | `Location` header: `https://api.schwabapi.com/trader/v1/accounts/{hash}/orders/{id}` |
| Preview | `POST /trader/v1/accounts/{hash}/previewOrder` — validates, does not execute |
| Market hours | `GET /marketdata/v1/markets?markets=equity` → `equity.EQ.isOpen` and `equity.EQ.sessionHours.regularMarket[].start/.end` (ISO with offset) |
| Quote freshness | `quote.quoteTime` is **epoch milliseconds** |
| Quote prices | `quote.bidPrice`, `quote.askPrice` — Decimal via our `parse_float` |

`isOpen` means "today is a trading day", **not** "the market is open right now".
Both checks are required.

Order spec shape:

```json
{"session":"NORMAL","duration":"DAY","orderType":"LIMIT","price":"250.00",
 "orderLegCollection":[{"instruction":"BUY","quantity":10,
   "instrument":{"assetType":"EQUITY","symbol":"VTI"}}],
 "orderStrategyType":"SINGLE"}
```

## File Structure

| File | Responsibility |
|---|---|
| `src/investbot/market.py` | Market-hours check; quote freshness and spread validation |
| `src/investbot/orders.py` | Build Schwab order specs; marketable-limit pricing; share rounding |
| `src/investbot/reconcile.py` | Duplicate detection against today's orders |
| `src/investbot/audit.py` | Append-only JSONL record |
| `src/investbot/execute.py` | The pipeline; `post_once`; the only module that may POST |

**Deviation from the spec:** the spec listed four modules and left market hours
and quote validation unhomed. They get `market.py` rather than swelling
`execute.py`, which must stay small enough to audit by eye.

---

### Task 1: Execution limits and error types

**Files:**
- Modify: `src/investbot/risk.py`, `src/investbot/errors.py`, `risk.toml`
- Test: `tests/test_risk.py` (append), `tests/test_execution_errors.py`

**Interfaces:**
- Consumes: `RiskLimits`, `load_limits` (subsystem 1)
- Produces:
  - `RiskLimits.execution_enabled: bool`, `RiskLimits.max_spread_bp: int`
  - `AmbiguousOutcomeError`, `OrderRejectedError`, `MarketClosedError`, `StaleQuoteError` — all under `InvestbotError`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_execution_errors.py
import pytest

from investbot.errors import (
    AmbiguousOutcomeError,
    InvestbotError,
    MarketClosedError,
    OrderRejectedError,
    StaleQuoteError,
)


@pytest.mark.parametrize("cls", [
    AmbiguousOutcomeError, OrderRejectedError, MarketClosedError, StaleQuoteError,
])
def test_execution_errors_descend_from_investbot_error(cls):
    assert issubclass(cls, InvestbotError)


def test_ambiguous_is_not_a_rejection():
    """These must never be caught by the same handler: one is safe, one is not."""
    assert not issubclass(AmbiguousOutcomeError, OrderRejectedError)
    assert not issubclass(OrderRejectedError, AmbiguousOutcomeError)
```

Append to `tests/test_risk.py`:

```python
def test_execution_is_disabled_in_the_shipped_risk_toml():
    """The committed config must never arrive armed."""
    limits = load_limits(Path(__file__).parent.parent / "risk.toml")
    assert limits.execution_enabled is False


def test_shipped_risk_toml_declares_a_spread_guard():
    limits = load_limits(Path(__file__).parent.parent / "risk.toml")
    assert limits.max_spread_bp == 25


def test_execution_enabled_defaults_to_false_when_absent(tmp_path):
    """A config that forgets the key must not arm execution."""
    path = tmp_path / "risk.toml"
    path.write_text(
        'allowed_symbols = ["VTI"]\n'
        'allowed_asset_types = ["EQUITY"]\n'
        'max_order_value = "1000"\n'
        'max_position_pct = "0.05"\n'
        "max_orders_per_day = 2\n"
        "allow_options = false\n"
        "allow_margin = false\n"
        "allow_short = false\n"
    )
    limits = load_limits(path)
    assert limits.execution_enabled is False
    assert limits.max_spread_bp == 25
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_execution_errors.py tests/test_risk.py -v`
Expected: FAIL — `ImportError: cannot import name 'AmbiguousOutcomeError'`

- [ ] **Step 3: Add the error types**

Append to `src/investbot/errors.py`:

```python
class OrderRejectedError(InvestbotError):
    """Schwab cleanly refused the order. Nothing was placed; safe to continue."""


class AmbiguousOutcomeError(InvestbotError):
    """An order POST whose outcome is unknown.

    Never retried and never followed by another order: without an idempotency
    key, a retry can double-execute. The run must abort so the next run
    reconciles against Schwab, which is the authoritative record.
    """


class MarketClosedError(InvestbotError):
    """Outside regular hours; a marketable limit price would be stale by open."""


class StaleQuoteError(InvestbotError):
    """The quote is too old or missing a side to price a marketable limit."""
```

- [ ] **Step 4: Extend `RiskLimits`**

In `src/investbot/risk.py`, add two fields to the `RiskLimits` dataclass, after
`allow_short`:

```python
    #: Master switch. One of the two independent flags required to place an
    #: order; the other is passed at the call site. Defaults false everywhere.
    execution_enabled: bool = False
    #: Refuse any symbol whose bid/ask spread exceeds this, in basis points.
    max_spread_bp: int = 25
```

And in `load_limits`, add to the constructor call:

```python
        execution_enabled=bool(data.get("execution_enabled", False)),
        max_spread_bp=int(data.get("max_spread_bp", 25)),
```

- [ ] **Step 5: Add the settings to `risk.toml`**

Append to `risk.toml`, **before** any `[table]` header (there are none today,
but bare keys must precede tables if any are added later):

```toml
# MASTER SWITCH for order placement. Even set true, every command also
# requires an explicit --live flag; neither alone arms execution.
execution_enabled = false

# Refuse to trade any symbol whose bid/ask spread exceeds this, in basis
# points. At 25, this blocks NUKZ (59bp today) and allows ETHO (18bp).
max_spread_bp = 25
```

- [ ] **Step 6: Run to verify passing**

Run: `uv run pytest tests/test_execution_errors.py tests/test_risk.py -v`
Expected: all pass

- [ ] **Step 7: Commit**

```bash
git add src/investbot/errors.py src/investbot/risk.py risk.toml \
        tests/test_execution_errors.py tests/test_risk.py
git commit -m "feat: execution limits and error types"
```

---

### Task 2: Audit log

**Files:**
- Create: `src/investbot/audit.py`
- Test: `tests/test_audit.py`

**Interfaces:**
- Consumes: `redact_account` (subsystem 1)
- Produces:
  - `DEFAULT_AUDIT_PATH = Path("~/.investbot/audit.jsonl")`
  - `AuditLog(path)` with `.record(event: str, **fields) -> dict` and `.read() -> list[dict]`
  - `new_run_id() -> str`

Every record carries `run_id`, `event`, and `at` (UTC ISO). The file is
append-only and mode `0600`. Account identifiers are redacted on the way in, so
an unredacted value cannot reach disk even by mistake.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_audit.py
import json
import stat

import pytest

from investbot.audit import AuditLog, new_run_id


def test_record_appends_one_json_object_per_line(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.record("proposal", symbol="VTI", side="BUY")
    log.record("placed", symbol="VTI", order_id=123)
    lines = (tmp_path / "audit.jsonl").read_text().strip().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["event"] == "proposal"
    assert json.loads(lines[1])["order_id"] == 123


def test_every_record_carries_run_id_and_timestamp(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    record = log.record("proposal", symbol="VTI")
    assert record["run_id"]
    assert record["at"].endswith("+00:00")


def test_run_id_is_stable_within_one_log_and_differs_between_logs(tmp_path):
    first = AuditLog(tmp_path / "a.jsonl")
    second = AuditLog(tmp_path / "b.jsonl")
    a1 = first.record("x")["run_id"]
    a2 = first.record("y")["run_id"]
    b1 = second.record("x")["run_id"]
    assert a1 == a2
    assert a1 != b1


def test_account_numbers_are_redacted_before_they_reach_disk(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.record("placed", account="123456789", account_hash="ABCDEF0123456789")
    text = (tmp_path / "audit.jsonl").read_text()
    assert "123456789" not in text
    assert "ABCDEF0123456789" not in text
    assert "****6789" in text


def test_file_is_created_mode_0600(tmp_path):
    path = tmp_path / "audit.jsonl"
    AuditLog(path).record("x")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_parent_directory_is_created(tmp_path):
    log = AuditLog(tmp_path / "nested" / "deep" / "audit.jsonl")
    log.record("x")
    assert (tmp_path / "nested" / "deep" / "audit.jsonl").exists()


def test_existing_log_is_appended_not_truncated(tmp_path):
    path = tmp_path / "audit.jsonl"
    AuditLog(path).record("first")
    AuditLog(path).record("second")
    assert len(path.read_text().strip().splitlines()) == 2


def test_decimal_values_serialize(tmp_path):
    from decimal import Decimal

    log = AuditLog(tmp_path / "audit.jsonl")
    log.record("proposal", quantity=Decimal("10.5"), price=Decimal("250.25"))
    record = log.read()[0]
    assert record["quantity"] == "10.5"


def test_read_returns_records_in_order(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    for i in range(3):
        log.record("step", index=i)
    assert [r["index"] for r in log.read()] == [0, 1, 2]


def test_read_of_a_missing_file_is_empty(tmp_path):
    assert AuditLog(tmp_path / "nope.jsonl").read() == []
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_audit.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.audit'`

- [ ] **Step 3: Implement `audit.py`**

```python
# src/investbot/audit.py
"""Append-only record of every execution decision.

Subsystem 1 was deliberately stateless. This reintroduces persistence for one
narrow reason: when real money moves, the record has to outlive the process.
Records are written before and after each POST, so an interrupted run leaves
evidence of exactly where it stopped.
"""
import datetime as dt
import json
import os
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

from .redact import redact_account

DEFAULT_AUDIT_PATH = Path("~/.investbot/audit.jsonl")

#: Fields whose values are account identifiers, redacted on the way in so an
#: unredacted value cannot reach disk even by mistake.
SENSITIVE_FIELDS = frozenset({"account", "account_hash", "account_number"})

UTC = dt.timezone.utc


def new_run_id() -> str:
    return uuid.uuid4().hex[:12]


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


class AuditLog:
    """One instance per run. Its run_id ties a run's records together."""

    def __init__(self, path: Path = DEFAULT_AUDIT_PATH, run_id: str | None = None):
        self.path = Path(path).expanduser()
        self.run_id = run_id or new_run_id()

    def record(self, event: str, **fields) -> dict:
        """Append one event. Returns the record as written."""
        payload = {
            "at": dt.datetime.now(UTC).isoformat(),
            "run_id": self.run_id,
            "event": event,
        }
        for key, value in fields.items():
            payload[key] = (
                redact_account(value) if key in SENSITIVE_FIELDS else _jsonable(value)
            )

        self.path.parent.mkdir(parents=True, exist_ok=True)
        existed = self.path.exists()
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload) + "\n")
        if not existed:
            os.chmod(self.path, 0o600)
        return payload

    def read(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [
            json.loads(line)
            for line in self.path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
```

- [ ] **Step 4: Run to verify passing**

Run: `uv run pytest tests/test_audit.py -v`
Expected: 10 passed

- [ ] **Step 5: Commit**

```bash
git add src/investbot/audit.py tests/test_audit.py
git commit -m "feat: append-only execution audit log"
```

---

### Task 3: Market hours and quote validation

**Files:**
- Create: `src/investbot/market.py`
- Test: `tests/test_market.py`

**Interfaces:**
- Consumes: `get_json` (subsystem 1), `MarketClosedError` / `StaleQuoteError` (Task 1)
- Produces:
  - `MAX_QUOTE_AGE = timedelta(seconds=60)`
  - `TradableQuote` frozen dataclass: `.symbol`, `.bid: Decimal`, `.ask: Decimal`, `.quote_time: datetime`, `.spread_bp: Decimal`, `.mid: Decimal`
  - `regular_session(payload, now) -> tuple[datetime, datetime] | None`
  - `assert_market_open(payload, now=None) -> None` — raises `MarketClosedError`
  - `tradable_quote(symbol, entry, now=None) -> TradableQuote` — raises `StaleQuoteError`

`isOpen` alone is insufficient: it means "today is a trading day". Both it and
the regular-session window are checked.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_market.py
import datetime as dt
from decimal import Decimal

import pytest

from investbot.errors import MarketClosedError, StaleQuoteError
from investbot.market import assert_market_open, tradable_quote

EASTERN = dt.timezone(dt.timedelta(hours=-4))


def hours(is_open=True, day="2026-08-21"):
    return {
        "equity": {
            "EQ": {
                "date": day,
                "isOpen": is_open,
                "sessionHours": {
                    "preMarket": [
                        {"start": f"{day}T07:00:00-04:00", "end": f"{day}T09:30:00-04:00"}
                    ],
                    "regularMarket": [
                        {"start": f"{day}T09:30:00-04:00", "end": f"{day}T16:00:00-04:00"}
                    ],
                },
            }
        }
    }


def at(hour, minute=0):
    return dt.datetime(2026, 8, 21, hour, minute, tzinfo=EASTERN)


def test_open_during_the_regular_session():
    assert_market_open(hours(), now=at(11))


def test_closed_before_the_open():
    with pytest.raises(MarketClosedError):
        assert_market_open(hours(), now=at(9, 0))


def test_premarket_is_not_open():
    """Extended hours are never used: the limit price would be stale by open."""
    with pytest.raises(MarketClosedError):
        assert_market_open(hours(), now=at(8, 30))


def test_closed_after_the_close():
    with pytest.raises(MarketClosedError):
        assert_market_open(hours(), now=at(16, 30))


def test_holiday_is_closed_even_inside_normal_session_hours():
    with pytest.raises(MarketClosedError):
        assert_market_open(hours(is_open=False), now=at(11))


def test_missing_session_data_is_treated_as_closed():
    """Fail closed: never assume the market is open."""
    with pytest.raises(MarketClosedError):
        assert_market_open({"equity": {"EQ": {"isOpen": True}}}, now=at(11))


def test_malformed_payload_is_treated_as_closed():
    with pytest.raises(MarketClosedError):
        assert_market_open({}, now=at(11))


def quote_entry(bid="100.00", ask="100.10", age_seconds=1):
    when = dt.datetime(2026, 8, 21, 15, 0, tzinfo=dt.timezone.utc)
    ts = int((when - dt.timedelta(seconds=age_seconds)).timestamp() * 1000)
    return {"quote": {"bidPrice": Decimal(bid), "askPrice": Decimal(ask),
                      "quoteTime": ts}}


NOW = dt.datetime(2026, 8, 21, 15, 0, tzinfo=dt.timezone.utc)


def test_fresh_quote_is_tradable():
    quote = tradable_quote("VTI", quote_entry(), now=NOW)
    assert quote.bid == Decimal("100.00")
    assert quote.ask == Decimal("100.10")


def test_spread_is_computed_in_basis_points():
    """100.00/100.10 -> 0.10 over a 100.05 mid -> ~9.995 bp."""
    quote = tradable_quote("VTI", quote_entry(), now=NOW)
    assert quote.spread_bp == pytest.approx(Decimal("9.995"), abs=Decimal("0.01"))


def test_mid_is_the_average_of_bid_and_ask():
    assert tradable_quote("VTI", quote_entry(), now=NOW).mid == Decimal("100.05")


def test_quote_older_than_sixty_seconds_is_refused():
    with pytest.raises(StaleQuoteError):
        tradable_quote("VTI", quote_entry(age_seconds=61), now=NOW)


def test_quote_at_exactly_sixty_seconds_is_accepted():
    assert tradable_quote("VTI", quote_entry(age_seconds=60), now=NOW)


def test_missing_bid_is_refused():
    entry = quote_entry()
    del entry["quote"]["bidPrice"]
    with pytest.raises(StaleQuoteError):
        tradable_quote("VTI", entry, now=NOW)


def test_zero_ask_is_refused():
    with pytest.raises(StaleQuoteError):
        tradable_quote("VTI", quote_entry(ask="0"), now=NOW)


def test_crossed_market_is_refused():
    """bid above ask means the book is broken; never trade into it."""
    with pytest.raises(StaleQuoteError):
        tradable_quote("VTI", quote_entry(bid="101.00", ask="100.00"), now=NOW)


def test_mutual_fund_entry_with_no_quote_time_is_refused():
    with pytest.raises(StaleQuoteError):
        tradable_quote("CBAIX", {"quote": {"bidPrice": Decimal("0"),
                                           "askPrice": Decimal("0")}}, now=NOW)
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_market.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.market'`

- [ ] **Step 3: Implement `market.py`**

```python
# src/investbot/market.py
"""Market-hours and quote-freshness gates.

Both fail closed. A missing or malformed response means "do not trade", never
"assume it is fine".
"""
import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from .errors import MarketClosedError, StaleQuoteError

UTC = dt.timezone.utc

#: A marketable limit priced off a stale quote is not marketable.
MAX_QUOTE_AGE = dt.timedelta(seconds=60)

MARKET_HOURS_PATH = "/marketdata/v1/markets"


@dataclass(frozen=True)
class TradableQuote:
    symbol: str
    bid: Decimal
    ask: Decimal
    quote_time: dt.datetime

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / Decimal("2")

    @property
    def spread_bp(self) -> Decimal:
        return (self.ask - self.bid) / self.mid * Decimal("10000")


def regular_session(payload) -> tuple[dt.datetime, dt.datetime] | None:
    """The regular-session window, or None if the payload does not carry one."""
    try:
        equity = payload["equity"]["EQ"]
        window = equity["sessionHours"]["regularMarket"][0]
        return (
            dt.datetime.fromisoformat(window["start"]),
            dt.datetime.fromisoformat(window["end"]),
        )
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def assert_market_open(payload, now: dt.datetime | None = None) -> None:
    """Raise MarketClosedError unless the regular session is open right now.

    ``isOpen`` alone is not enough: it means today is a trading day, not that
    the market is open at this moment.
    """
    now = now or dt.datetime.now(UTC)

    try:
        is_trading_day = bool(payload["equity"]["EQ"]["isOpen"])
    except (KeyError, TypeError):
        raise MarketClosedError("Market hours unavailable; refusing to trade.")

    if not is_trading_day:
        raise MarketClosedError("Not a trading day.")

    window = regular_session(payload)
    if window is None:
        raise MarketClosedError(
            "Market hours response carried no regular session; refusing to trade."
        )

    start, end = window
    if not (start <= now <= end):
        raise MarketClosedError(
            f"Outside the regular session ({start.isoformat()} to {end.isoformat()})."
        )


def tradable_quote(symbol: str, entry: dict, now: dt.datetime | None = None) -> TradableQuote:
    """Validate a quote entry for marketable-limit pricing, or refuse."""
    now = now or dt.datetime.now(UTC)
    quote = (entry or {}).get("quote") or {}

    raw_time = quote.get("quoteTime")
    if raw_time is None:
        raise StaleQuoteError(f"{symbol}: quote carries no timestamp.")
    # quoteTime is epoch milliseconds.
    quote_time = dt.datetime.fromtimestamp(int(raw_time) / 1000, tz=UTC)

    age = now - quote_time
    if age > MAX_QUOTE_AGE:
        raise StaleQuoteError(f"{symbol}: quote is {age.total_seconds():.0f}s old.")

    bid, ask = quote.get("bidPrice"), quote.get("askPrice")
    if bid is None or ask is None:
        raise StaleQuoteError(f"{symbol}: quote is missing a bid or ask.")

    bid, ask = Decimal(str(bid)), Decimal(str(ask))
    if bid <= 0 or ask <= 0:
        raise StaleQuoteError(f"{symbol}: non-positive bid or ask ({bid}/{ask}).")
    if bid > ask:
        raise StaleQuoteError(f"{symbol}: crossed market, bid {bid} above ask {ask}.")

    return TradableQuote(symbol=symbol, bid=bid, ask=ask, quote_time=quote_time)
```

- [ ] **Step 4: Run to verify passing**

Run: `uv run pytest tests/test_market.py -v`
Expected: 17 passed

- [ ] **Step 5: Commit**

```bash
git add src/investbot/market.py tests/test_market.py
git commit -m "feat: market hours and quote validation gates"
```

---

### Task 4: Order spec construction

**Files:**
- Create: `src/investbot/orders.py`
- Test: `tests/test_orders.py`

**Interfaces:**
- Consumes: `ProposedOrder` (subsystem 1), `TradableQuote` (Task 3)
- Produces:
  - `MUTUAL_FUND_TYPES = frozenset({"MUTUAL_FUND"})`
  - `PlaceableOrder` frozen dataclass: `.symbol`, `.side`, `.shares: int`, `.limit_price: Decimal`, `.spec: dict`, `.notional: Decimal`
  - `limit_price_for(side, quote) -> Decimal`
  - `whole_shares(quantity) -> int`
  - `is_placeable_asset_type(asset_type) -> bool`
  - `build(order, quote) -> PlaceableOrder`

Marketable limit: buys price at the ask, sells at the bid. Rounding is always
down, which trades less than the model asked for in both directions.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_orders.py
import datetime as dt
from decimal import Decimal

import pytest

from investbot.market import TradableQuote
from investbot.orders import (
    build,
    is_placeable_asset_type,
    limit_price_for,
    whole_shares,
)
from investbot.risk import ProposedOrder

NOW = dt.datetime(2026, 8, 21, 15, 0, tzinfo=dt.timezone.utc)


def quote(bid="100.00", ask="100.10"):
    return TradableQuote("VTI", Decimal(bid), Decimal(ask), NOW)


def order(side="BUY", quantity="10.7", price="100.05", asset_type="EQUITY"):
    return ProposedOrder(symbol="VTI", side=side, quantity=Decimal(quantity),
                         estimated_price=Decimal(price), asset_type=asset_type)


def test_buy_prices_at_the_ask():
    assert limit_price_for("BUY", quote()) == Decimal("100.10")


def test_sell_prices_at_the_bid():
    assert limit_price_for("SELL", quote()) == Decimal("100.00")


def test_unknown_side_is_rejected():
    with pytest.raises(ValueError):
        limit_price_for("TELEPORT", quote())


def test_shares_round_down():
    assert whole_shares(Decimal("10.9")) == 10
    assert whole_shares(Decimal("10.0")) == 10


def test_fractional_under_one_share_rounds_to_zero():
    """Dropped by the caller rather than rounded up to one."""
    assert whole_shares(Decimal("0.94")) == 0


def test_equity_and_collective_investment_are_placeable():
    assert is_placeable_asset_type("EQUITY")
    assert is_placeable_asset_type("COLLECTIVE_INVESTMENT")


def test_mutual_funds_are_not_placeable():
    assert not is_placeable_asset_type("MUTUAL_FUND")


def test_unknown_asset_type_is_not_placeable():
    """Fail closed: an unrecognized type is never placed."""
    assert not is_placeable_asset_type("CRYPTO_FUTURE")


def test_build_produces_the_schwab_order_shape():
    placeable = build(order(), quote())
    assert placeable.spec == {
        "session": "NORMAL",
        "duration": "DAY",
        "orderType": "LIMIT",
        "price": "100.10",
        "orderLegCollection": [
            {
                "instruction": "BUY",
                "quantity": 10,
                "instrument": {"assetType": "EQUITY", "symbol": "VTI"},
            }
        ],
        "orderStrategyType": "SINGLE",
    }


def test_build_uses_the_ask_for_a_buy_not_the_estimated_price():
    """The estimate came from stale strategy state; the quote is authoritative."""
    assert build(order(price="99.00"), quote()).limit_price == Decimal("100.10")


def test_build_rounds_quantity_down_to_whole_shares():
    assert build(order(quantity="10.7"), quote()).shares == 10


def test_build_notional_uses_rounded_shares_and_limit_price():
    placeable = build(order(quantity="10.7"), quote())
    assert placeable.notional == Decimal("1001.00")


def test_build_refuses_a_zero_share_order():
    with pytest.raises(ValueError, match="zero"):
        build(order(quantity="0.4"), quote())


def test_build_refuses_a_mutual_fund():
    with pytest.raises(ValueError, match="MUTUAL_FUND"):
        build(order(asset_type="MUTUAL_FUND"), quote())


def test_limit_price_is_serialized_as_a_string_not_a_float():
    """A float price would reintroduce binary rounding into an order."""
    assert isinstance(build(order(), quote()).spec["price"], str)


def test_sell_order_shape():
    placeable = build(order(side="SELL"), quote())
    assert placeable.spec["orderLegCollection"][0]["instruction"] == "SELL"
    assert placeable.spec["price"] == "100.00"
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_orders.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.orders'`

- [ ] **Step 3: Implement `orders.py`**

```python
# src/investbot/orders.py
"""Turn a ProposedOrder into a Schwab order spec.

Marketable limit pricing: buys at the ask, sells at the bid. In normal
conditions this fills like a market order, but it can never execute at an
absurd price if the book is thin or the market gaps.
"""
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from .market import TradableQuote
from .risk import ProposedOrder

#: Asset types this subsystem is willing to place. Mutual funds execute at
#: next NAV with no limit price and are deliberately excluded.
PLACEABLE_ASSET_TYPES = frozenset({"EQUITY", "COLLECTIVE_INVESTMENT", "ETF"})

MUTUAL_FUND_TYPES = frozenset({"MUTUAL_FUND"})


@dataclass(frozen=True)
class PlaceableOrder:
    symbol: str
    side: str
    shares: int
    limit_price: Decimal
    spec: dict

    @property
    def notional(self) -> Decimal:
        return Decimal(self.shares) * self.limit_price


def limit_price_for(side: str, quote: TradableQuote) -> Decimal:
    """Marketable limit: cross the spread, but no further."""
    if side == "BUY":
        return quote.ask
    if side == "SELL":
        return quote.bid
    raise ValueError(f"Cannot price an order with side {side!r}.")


def whole_shares(quantity: Decimal) -> int:
    """Round down. Trading less than asked is the conservative direction."""
    return int(quantity.to_integral_value(rounding=ROUND_DOWN))


def is_placeable_asset_type(asset_type: str) -> bool:
    return asset_type in PLACEABLE_ASSET_TYPES


def build(order: ProposedOrder, quote: TradableQuote) -> PlaceableOrder:
    """Construct the Schwab order spec, or raise ValueError explaining why not."""
    if not is_placeable_asset_type(order.asset_type):
        raise ValueError(
            f"{order.symbol}: asset type {order.asset_type} is not placeable "
            "by this subsystem."
        )

    shares = whole_shares(order.quantity)
    if shares <= 0:
        raise ValueError(
            f"{order.symbol}: rounds to zero whole shares from {order.quantity}."
        )

    price = limit_price_for(order.side, quote)

    spec = {
        "session": "NORMAL",
        "duration": "DAY",
        "orderType": "LIMIT",
        # A string, not a float: a float price reintroduces binary rounding.
        "price": str(price),
        "orderLegCollection": [
            {
                "instruction": order.side,
                "quantity": shares,
                "instrument": {
                    "assetType": "EQUITY",
                    "symbol": order.symbol,
                },
            }
        ],
        "orderStrategyType": "SINGLE",
    }

    return PlaceableOrder(
        symbol=order.symbol,
        side=order.side,
        shares=shares,
        limit_price=price,
        spec=spec,
    )
```

- [ ] **Step 4: Run to verify passing**

Run: `uv run pytest tests/test_orders.py -v`
Expected: 16 passed

- [ ] **Step 5: Commit**

```bash
git add src/investbot/orders.py tests/test_orders.py
git commit -m "feat: marketable-limit order spec construction"
```

---

### Task 5: Duplicate reconciliation

**Files:**
- Create: `src/investbot/reconcile.py`
- Test: `tests/test_reconcile.py`

**Interfaces:**
- Consumes: nothing (pure over order payloads)
- Produces:
  - `DEAD_STATUSES = frozenset({"CANCELED", "REJECTED", "EXPIRED"})`
  - `placed_today(orders, today) -> set[tuple[str, str]]`
  - `is_duplicate(symbol, side, orders, today) -> bool`

Quantity is deliberately ignored: a partial repeat of a rebalance is still a
repeat.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_reconcile.py
import datetime as dt

from investbot.reconcile import is_duplicate, placed_today

TODAY = dt.date(2026, 8, 21)


def order(symbol="VTI", instruction="BUY", status="FILLED",
          entered="2026-08-21T10:00:00+0000", quantity=10):
    return {
        "status": status,
        "enteredTime": entered,
        "orderLegCollection": [
            {"instruction": instruction, "quantity": quantity,
             "instrument": {"symbol": symbol}}
        ],
    }


def test_finds_a_filled_order_from_today():
    assert placed_today([order()], TODAY) == {("VTI", "BUY")}


def test_working_orders_count_as_placed():
    assert placed_today([order(status="WORKING")], TODAY) == {("VTI", "BUY")}


def test_canceled_orders_do_not_count():
    assert placed_today([order(status="CANCELED")], TODAY) == set()


def test_rejected_orders_do_not_count():
    assert placed_today([order(status="REJECTED")], TODAY) == set()


def test_orders_from_a_previous_day_do_not_count():
    assert placed_today(
        [order(entered="2026-08-20T10:00:00+0000")], TODAY
    ) == set()


def test_quantity_is_ignored_when_matching():
    """A partial repeat of a rebalance is still a repeat."""
    assert is_duplicate("VTI", "BUY", [order(quantity=999)], TODAY)


def test_the_opposite_side_is_not_a_duplicate():
    assert not is_duplicate("VTI", "SELL", [order(instruction="BUY")], TODAY)


def test_a_different_symbol_is_not_a_duplicate():
    assert not is_duplicate("BND", "BUY", [order(symbol="VTI")], TODAY)


def test_empty_order_list_has_no_duplicates():
    assert not is_duplicate("VTI", "BUY", [], TODAY)


def test_multi_leg_orders_contribute_every_leg():
    multi = {
        "status": "FILLED",
        "enteredTime": "2026-08-21T10:00:00+0000",
        "orderLegCollection": [
            {"instruction": "BUY", "instrument": {"symbol": "VTI"}},
            {"instruction": "SELL", "instrument": {"symbol": "BND"}},
        ],
    }
    assert placed_today([multi], TODAY) == {("VTI", "BUY"), ("BND", "SELL")}


def test_malformed_orders_are_skipped_not_fatal():
    """A payload we cannot parse must not crash reconciliation."""
    assert placed_today([{"nonsense": True}, order()], TODAY) == {("VTI", "BUY")}


def test_missing_entered_time_is_treated_as_today():
    """Fail closed: an undateable order is assumed to be a possible duplicate."""
    entry = order()
    del entry["enteredTime"]
    assert is_duplicate("VTI", "BUY", [entry], TODAY)
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_reconcile.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.reconcile'`

- [ ] **Step 3: Implement `reconcile.py`**

```python
# src/investbot/reconcile.py
"""Duplicate detection against Schwab's own order record.

There is no idempotency key, so Schwab's order list is the authoritative
answer to "did we already place this?" -- and it survives our process dying,
which is why no local write-ahead journal is needed for correctness.
"""
import datetime as dt

#: Statuses that mean the order will never execute, so it is not a duplicate.
DEAD_STATUSES = frozenset({"CANCELED", "REJECTED", "EXPIRED", "REPLACED"})


def _entered_date(entry: dict) -> dt.date | None:
    raw = entry.get("enteredTime")
    if not raw:
        return None
    try:
        return dt.datetime.strptime(raw[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def placed_today(orders, today: dt.date) -> set[tuple[str, str]]:
    """Every (symbol, side) with a live order entered today."""
    found: set[tuple[str, str]] = set()
    for entry in orders or []:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("status", "")).upper() in DEAD_STATUSES:
            continue

        entered = _entered_date(entry)
        # Fail closed: an order we cannot date might be from today.
        if entered is not None and entered != today:
            continue

        for leg in entry.get("orderLegCollection") or []:
            try:
                symbol = leg["instrument"]["symbol"]
                instruction = leg["instruction"]
            except (KeyError, TypeError):
                continue
            found.add((symbol, instruction))
    return found


def is_duplicate(symbol: str, side: str, orders, today: dt.date) -> bool:
    """Whether an order for this symbol and side was already placed today."""
    return (symbol, side) in placed_today(orders, today)
```

- [ ] **Step 4: Run to verify passing**

Run: `uv run pytest tests/test_reconcile.py -v`
Expected: 12 passed

- [ ] **Step 5: Commit**

```bash
git add src/investbot/reconcile.py tests/test_reconcile.py
git commit -m "feat: duplicate order reconciliation"
```

---

### Task 6: `post_once` and the arming logic

**Files:**
- Create: `src/investbot/execute.py`
- Test: `tests/test_post_once.py`

**Interfaces:**
- Consumes: errors (Task 1)
- Produces:
  - `is_armed(limits, live) -> bool`
  - `post_once(session, path, payload, *, timeout=30.0) -> httpx.Response`
  - `extract_order_id(response) -> int | None`

**This is the most safety-critical code in the project.** It is deliberately
its own task so it can be reviewed in isolation before anything calls it.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_post_once.py
from decimal import Decimal

import pytest

from investbot.errors import AmbiguousOutcomeError, OrderRejectedError
from investbot.execute import extract_order_id, is_armed, post_once
from investbot.risk import RiskLimits


def limits(execution_enabled):
    return RiskLimits(
        allowed_symbols=frozenset({"VTI"}),
        allowed_asset_types=frozenset({"EQUITY"}),
        max_order_value=Decimal("5000"),
        max_position_pct=Decimal("1"),
        max_orders_per_day=5,
        allow_options=False,
        allow_margin=False,
        allow_short=False,
        execution_enabled=execution_enabled,
        max_spread_bp=25,
    )


@pytest.mark.parametrize("enabled,live,expected", [
    (False, False, False),
    (True, False, False),
    (False, True, False),
    (True, True, True),
])
def test_both_flags_are_required_to_arm(enabled, live, expected):
    """Neither flag alone may arm execution."""
    assert is_armed(limits(enabled), live) is expected


class Response:
    def __init__(self, status_code, headers=None):
        self.status_code = status_code
        self.headers = headers or {}


class CountingSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    def post(self, url, json=None, timeout=None):
        self.calls += 1
        if self.calls > 1:
            raise AssertionError("post_once retried -- this can double-execute")
        result = self._responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def test_successful_post_returns_the_response():
    session = CountingSession([Response(201)])
    assert post_once(session, "/x", {}).status_code == 201
    assert session.calls == 1


def test_a_network_error_is_ambiguous_and_never_retried():
    session = CountingSession([ConnectionError("connection reset")])
    with pytest.raises(AmbiguousOutcomeError):
        post_once(session, "/x", {})
    assert session.calls == 1


def test_a_timeout_is_ambiguous():
    session = CountingSession([TimeoutError("read timeout")])
    with pytest.raises(AmbiguousOutcomeError):
        post_once(session, "/x", {})


def test_a_500_is_ambiguous_not_a_rejection():
    """Schwab may have accepted the order before failing to respond."""
    session = CountingSession([Response(500)])
    with pytest.raises(AmbiguousOutcomeError):
        post_once(session, "/x", {})


def test_a_408_is_ambiguous():
    with pytest.raises(AmbiguousOutcomeError):
        post_once(CountingSession([Response(408)]), "/x", {})


def test_a_400_is_a_clean_rejection():
    """A validation failure means nothing was placed; the run may continue."""
    with pytest.raises(OrderRejectedError):
        post_once(CountingSession([Response(400)]), "/x", {})


def test_a_401_is_a_clean_rejection():
    with pytest.raises(OrderRejectedError):
        post_once(CountingSession([Response(401)]), "/x", {})


def test_error_messages_redact_the_account_hash():
    session = CountingSession([Response(400)])
    path = "/trader/v1/accounts/ABCDEF0123456789ABCDEF/orders"
    with pytest.raises(OrderRejectedError) as excinfo:
        post_once(session, path, {})
    assert "ABCDEF0123456789ABCDEF" not in str(excinfo.value)


def test_order_id_is_read_from_the_location_header():
    response = Response(201, headers={
        "Location": "https://api.schwabapi.com/trader/v1/accounts/HASH/orders/98765"
    })
    assert extract_order_id(response) == 98765


def test_missing_location_header_yields_none():
    assert extract_order_id(Response(201)) is None


def test_unparseable_location_yields_none():
    assert extract_order_id(Response(201, headers={"Location": "nonsense"})) is None
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_post_once.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.execute'`

- [ ] **Step 3: Implement the placement primitive**

```python
# src/investbot/execute.py
"""Order execution. The only module permitted to POST.

Two rules govern everything here:

  1. Exactly one POST attempt, ever. Schwab provides no idempotency key, so a
     retry can double-execute. transport.get_json's retry loop must never be
     reused for placement.
  2. An outcome that is not a clean success or a clean rejection is
     AMBIGUOUS, and an ambiguous outcome aborts the entire run.
"""
import re

from .errors import AmbiguousOutcomeError, OrderRejectedError
from .transport import BASE_URL, safe_path

#: Statuses where Schwab clearly refused before doing anything. Safe to
#: continue the run: nothing was placed.
_CLEAN_REJECTION = range(400, 500)

#: Timeouts are the dangerous case -- the order may exist.
_AMBIGUOUS_CLIENT_STATUSES = frozenset({408, 425})

_ORDER_LOCATION = re.compile(r"/accounts/\w+/orders/(\d+)")


def is_armed(limits, live: bool) -> bool:
    """Both flags are required. Neither alone may arm execution."""
    return bool(getattr(limits, "execution_enabled", False)) and bool(live)


def post_once(session, path: str, payload: dict, *, timeout: float = 30.0):
    """POST exactly once. Never retried, under any circumstance.

    Raises OrderRejectedError when Schwab cleanly refused (nothing placed) and
    AmbiguousOutcomeError when the outcome cannot be determined.
    """
    try:
        response = session.post(BASE_URL + path, json=payload, timeout=timeout)
    except Exception as exc:
        raise AmbiguousOutcomeError(
            f"Order POST to {safe_path(path)} failed without a response "
            f"({type(exc).__name__}: {exc}). The order MAY have been placed. "
            "Not retrying; reconcile against Schwab before acting."
        ) from exc

    status = response.status_code

    if status in (200, 201):
        return response

    if status in _AMBIGUOUS_CLIENT_STATUSES or status >= 500:
        raise AmbiguousOutcomeError(
            f"Order POST to {safe_path(path)} returned {status}. The order MAY "
            "have been placed. Not retrying; reconcile against Schwab."
        )

    if status in _CLEAN_REJECTION:
        raise OrderRejectedError(
            f"Schwab refused the order at {safe_path(path)} with {status}. "
            "Nothing was placed."
        )

    raise AmbiguousOutcomeError(
        f"Order POST to {safe_path(path)} returned unexpected status {status}."
    )


def extract_order_id(response) -> int | None:
    """Read the order id from the Location header.

    A successful placement carries no JSON body; the id is only in the header.
    """
    location = (getattr(response, "headers", None) or {}).get("Location")
    if not location:
        return None
    match = _ORDER_LOCATION.search(location)
    return int(match.group(1)) if match else None
```

- [ ] **Step 4: Run to verify passing**

Run: `uv run pytest tests/test_post_once.py -v`
Expected: 15 passed

- [ ] **Step 5: Prove the no-retry test can fail**

Temporarily wrap the `session.post` call in a two-attempt loop, confirm
`test_a_network_error_is_ambiguous_and_never_retried` fails, then revert. A
guard that cannot fail is worthless, and this is the guard that stops a
double-execution.

- [ ] **Step 6: Commit**

```bash
git add src/investbot/execute.py tests/test_post_once.py
git commit -m "feat: single-shot order POST with ambiguity detection"
```

---

### Task 7: The execution pipeline

**Files:**
- Modify: `src/investbot/execute.py`
- Test: `tests/test_execute_pipeline.py`

**Interfaces:**
- Consumes: everything above, plus `RiskGate` (subsystem 1) and `InvestbotClient`
- Produces:
  - `Outcome` frozen dataclass: `.symbol`, `.side`, `.status: str`, `.detail: str`, `.order_id: int | None`, `.notional: Decimal | None`
  - `ExecutionReport` frozen dataclass: `.outcomes: tuple[Outcome, ...]`, `.aborted: bool`, `.abort_reason: str | None`, `.armed: bool`; plus `.placed`, `.refused`, `.manual` properties
  - `execute_orders(proposals, *, client, account, account_hash, limits, quotes, market_hours, open_orders, live, max_orders, audit, now=None) -> ExecutionReport`

**Risk gate wiring** — flagged during spec review as unaccounted work.
`RiskGate.evaluate` needs three values the pipeline must supply from live
state: `portfolio_value` from `account.balances.liquidation_value`,
`existing_position_value` from the matching position's `market_value` (zero if
not held), and `orders_today` from `len(placed_today(open_orders, today))`.

Dependencies are injected rather than fetched inside, so every test runs
offline.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_execute_pipeline.py
import datetime as dt
from decimal import Decimal

import pytest

from investbot.audit import AuditLog
from investbot.execute import execute_orders
from investbot.models import Account, Balances, Instrument, Position
from investbot.risk import ProposedOrder, RiskLimits

NOW = dt.datetime(2026, 8, 21, 15, 0, tzinfo=dt.timezone.utc)
EASTERN = dt.timezone(dt.timedelta(hours=-4))

OPEN_HOURS = {
    "equity": {"EQ": {"isOpen": True, "sessionHours": {"regularMarket": [
        {"start": "2026-08-21T09:30:00-04:00", "end": "2026-08-21T16:00:00-04:00"}
    ]}}}
}
CLOSED_HOURS = {"equity": {"EQ": {"isOpen": False, "sessionHours": {"regularMarket": [
    {"start": "2026-08-21T09:30:00-04:00", "end": "2026-08-21T16:00:00-04:00"}
]}}}}


def quotes(symbol="VTI", bid="100.00", ask="100.10", age=1):
    ts = int((NOW - dt.timedelta(seconds=age)).timestamp() * 1000)
    return {symbol: {"quote": {"bidPrice": Decimal(bid), "askPrice": Decimal(ask),
                               "quoteTime": ts}}}


def limits(**overrides):
    base = dict(
        allowed_symbols=frozenset({"VTI"}),
        allowed_asset_types=frozenset({"EQUITY", "COLLECTIVE_INVESTMENT"}),
        max_order_value=Decimal("50000"),
        max_position_pct=Decimal("1"),
        max_orders_per_day=5,
        allow_options=False,
        allow_margin=False,
        allow_short=False,
        execution_enabled=False,
        max_spread_bp=25,
    )
    base.update(overrides)
    return RiskLimits(**base)


def account(cash="100000", liquidation="1000000", positions=None):
    return Account(
        account_number="123456789",
        account_type="MARGIN",
        balances=Balances(cashBalance=Decimal(cash),
                          liquidationValue=Decimal(liquidation)),
        positions=positions or [],
    )


def order(symbol="VTI", side="BUY", quantity="10", asset_type="EQUITY"):
    return ProposedOrder(symbol=symbol, side=side, quantity=Decimal(quantity),
                         estimated_price=Decimal("100"), asset_type=asset_type)


class Session:
    """Fails the test if post is ever called."""

    def __init__(self):
        self.posts = []

    def post(self, url, json=None, timeout=None):
        self.posts.append((url, json))
        raise AssertionError("session.post called when it must not have been")


def run(proposals, *, tmp_path, session=None, live=False, lim=None,
        open_orders=None, hours=None, acct=None, max_orders=10, quote_map=None):
    return execute_orders(
        proposals,
        session=session or Session(),
        account=acct or account(),
        account_hash="HASH",
        limits=lim or limits(),
        quotes=quote_map if quote_map is not None else quotes(),
        market_hours=hours or OPEN_HOURS,
        open_orders=open_orders or [],
        live=live,
        max_orders=max_orders,
        audit=AuditLog(tmp_path / "audit.jsonl"),
        now=NOW,
    )


def test_dry_run_never_posts(tmp_path):
    session = Session()
    report = run([order()], tmp_path=tmp_path, session=session)
    assert session.posts == []
    assert not report.armed


def test_config_enabled_alone_never_posts(tmp_path):
    session = Session()
    run([order()], tmp_path=tmp_path, session=session,
        lim=limits(execution_enabled=True), live=False)
    assert session.posts == []


def test_live_flag_alone_never_posts(tmp_path):
    session = Session()
    run([order()], tmp_path=tmp_path, session=session,
        lim=limits(execution_enabled=False), live=True)
    assert session.posts == []


def test_dry_run_reports_what_it_would_place(tmp_path):
    report = run([order()], tmp_path=tmp_path)
    assert [o.status for o in report.outcomes] == ["would_place"]
    assert report.outcomes[0].notional == Decimal("1001.00")


def test_market_closed_refuses_everything(tmp_path):
    report = run([order()], tmp_path=tmp_path, hours=CLOSED_HOURS)
    assert report.aborted
    assert "trading day" in report.abort_reason.lower()


def test_wide_spread_is_refused(tmp_path):
    """NUKZ at 59bp against a 25bp guard."""
    report = run([order()], tmp_path=tmp_path,
                 quote_map=quotes(bid="100.00", ask="100.60"))
    assert report.outcomes[0].status == "refused"
    assert "spread" in report.outcomes[0].detail.lower()


def test_stale_quote_is_refused(tmp_path):
    report = run([order()], tmp_path=tmp_path, quote_map=quotes(age=120))
    assert report.outcomes[0].status == "refused"


def test_missing_quote_is_refused(tmp_path):
    report = run([order()], tmp_path=tmp_path, quote_map={})
    assert report.outcomes[0].status == "refused"


def test_mutual_fund_is_reported_for_manual_handling(tmp_path):
    report = run([order(symbol="CBAIX", asset_type="MUTUAL_FUND")],
                 tmp_path=tmp_path,
                 quote_map=quotes(symbol="CBAIX"),
                 lim=limits(allowed_symbols=frozenset({"CBAIX"})))
    assert report.outcomes[0].status == "manual"
    assert report.manual


def test_symbol_off_the_allowlist_is_refused_by_the_risk_gate(tmp_path):
    report = run([order(symbol="TSLA")], tmp_path=tmp_path,
                 quote_map=quotes(symbol="TSLA"))
    assert report.outcomes[0].status == "refused"
    assert "allowlist" in report.outcomes[0].detail


def test_risk_gate_receives_the_existing_position_value(tmp_path):
    """A position already at the cap must be refused."""
    held = Position(
        instrument=Instrument(symbol="VTI", assetType="EQUITY"),
        longQuantity=Decimal("1000"), shortQuantity=Decimal("0"),
        averagePrice=Decimal("100"), marketValue=Decimal("100000"),
        currentDayProfitLoss=Decimal("0"), longOpenProfitLoss=Decimal("0"),
    )
    report = run([order()], tmp_path=tmp_path,
                 acct=account(positions=[held]),
                 lim=limits(max_position_pct=Decimal("0.01")))
    assert report.outcomes[0].status == "refused"
    assert "position" in report.outcomes[0].detail


def test_duplicate_order_is_skipped(tmp_path):
    existing = [{
        "status": "WORKING", "enteredTime": "2026-08-21T10:00:00+0000",
        "orderLegCollection": [
            {"instruction": "BUY", "instrument": {"symbol": "VTI"}}
        ],
    }]
    report = run([order()], tmp_path=tmp_path, open_orders=existing)
    assert report.outcomes[0].status == "duplicate"


def test_max_orders_caps_a_single_run(tmp_path):
    proposals = [order(), order(symbol="VTI", side="SELL")]
    report = run(proposals, tmp_path=tmp_path, max_orders=1)
    statuses = [o.status for o in report.outcomes]
    assert statuses.count("would_place") == 1
    assert "capped" in statuses


def test_every_outcome_is_audited(tmp_path):
    run([order()], tmp_path=tmp_path)
    events = {r["event"] for r in AuditLog(tmp_path / "audit.jsonl").read()}
    assert "run_start" in events
    assert "would_place" in events
    assert "run_end" in events


def test_audit_never_contains_the_account_number(tmp_path):
    run([order()], tmp_path=tmp_path)
    text = (tmp_path / "audit.jsonl").read_text()
    assert "123456789" not in text


def test_empty_proposal_list_is_a_successful_no_op(tmp_path):
    report = run([], tmp_path=tmp_path)
    assert report.outcomes == ()
    assert not report.aborted
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_execute_pipeline.py -v`
Expected: FAIL — `ImportError: cannot import name 'execute_orders'`

- [ ] **Step 3: Implement the pipeline**

Append to `src/investbot/execute.py`:

```python
import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal

from .errors import MarketClosedError, StaleQuoteError
from .market import assert_market_open, tradable_quote
from .orders import MUTUAL_FUND_TYPES, build, is_placeable_asset_type
from .reconcile import is_duplicate, placed_today
from .risk import RiskGate

PREVIEW_PATH = "/trader/v1/accounts/{}/previewOrder"
ORDERS_PATH = "/trader/v1/accounts/{}/orders"

ZERO = Decimal("0")


@dataclass(frozen=True)
class Outcome:
    symbol: str
    side: str
    #: would_place | placed | refused | duplicate | manual | capped
    status: str
    detail: str = ""
    order_id: int | None = None
    notional: Decimal | None = None


@dataclass(frozen=True)
class ExecutionReport:
    outcomes: tuple[Outcome, ...] = ()
    aborted: bool = False
    abort_reason: str | None = None
    armed: bool = False

    @property
    def placed(self) -> tuple[Outcome, ...]:
        return tuple(o for o in self.outcomes if o.status == "placed")

    @property
    def refused(self) -> tuple[Outcome, ...]:
        return tuple(o for o in self.outcomes if o.status == "refused")

    @property
    def manual(self) -> tuple[Outcome, ...]:
        return tuple(o for o in self.outcomes if o.status == "manual")


def _position_value(account, symbol: str) -> Decimal:
    for position in account.positions:
        if position.symbol == symbol:
            return position.market_value
    return ZERO


def execute_orders(
    proposals,
    *,
    session,
    account,
    account_hash: str,
    limits,
    quotes: dict,
    market_hours: dict,
    open_orders,
    live: bool,
    max_orders: int,
    audit,
    now: dt.datetime | None = None,
) -> ExecutionReport:
    """Run proposals through the pipeline. Every stage may only refuse.

    Dependencies are injected rather than fetched so the whole pipeline is
    testable without a network.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    today = now.date()
    armed = is_armed(limits, live)

    audit.record(
        "run_start",
        account=account.account_number,
        armed=armed,
        proposals=len(proposals),
        max_orders=max_orders,
    )

    try:
        assert_market_open(market_hours, now=now)
    except MarketClosedError as exc:
        audit.record("aborted", reason=str(exc))
        return ExecutionReport(aborted=True, abort_reason=str(exc), armed=armed)

    gate = RiskGate(limits)
    outcomes: list[Outcome] = []
    orders_today = len(placed_today(open_orders, today))
    accepted = 0

    for proposal in proposals:
        symbol, side = proposal.symbol, proposal.side

        def note(status: str, detail: str = "", **extra) -> None:
            outcome = Outcome(symbol=symbol, side=side, status=status,
                              detail=detail, **extra)
            outcomes.append(outcome)
            audit.record(status, symbol=symbol, side=side, detail=detail, **extra)

        if accepted >= max_orders:
            note("capped", f"run limit of {max_orders} orders reached")
            continue

        if proposal.asset_type in MUTUAL_FUND_TYPES:
            note("manual",
                 "mutual fund: place manually, executes at next NAV")
            continue

        if not is_placeable_asset_type(proposal.asset_type):
            note("refused", f"asset type {proposal.asset_type} is not placeable")
            continue

        entry = quotes.get(symbol)
        if entry is None:
            note("refused", "no quote available")
            continue

        try:
            quote = tradable_quote(symbol, entry, now=now)
        except StaleQuoteError as exc:
            note("refused", str(exc))
            continue

        if quote.spread_bp > Decimal(limits.max_spread_bp):
            note("refused",
                 f"spread {quote.spread_bp:.1f}bp exceeds "
                 f"{limits.max_spread_bp}bp guard")
            continue

        try:
            placeable = build(proposal, quote)
        except ValueError as exc:
            note("refused", str(exc))
            continue

        decision = gate.evaluate(
            proposal,
            portfolio_value=account.balances.liquidation_value,
            existing_position_value=_position_value(account, symbol),
            orders_today=orders_today,
        )
        if not decision.allowed:
            note("refused", "; ".join(decision.reasons))
            continue

        if is_duplicate(symbol, side, open_orders, today):
            note("duplicate", "an order for this symbol and side exists today")
            continue

        try:
            post_once(session, PREVIEW_PATH.format(account_hash), placeable.spec)
        except OrderRejectedError as exc:
            note("refused", f"preview rejected: {exc}")
            continue
        except AmbiguousOutcomeError as exc:
            # A preview cannot place an order, but an ambiguous response means
            # we no longer understand the connection. Stop rather than guess.
            audit.record("aborted", reason=str(exc))
            return ExecutionReport(tuple(outcomes), True, str(exc), armed)

        if not armed:
            note("would_place",
                 f"{side} {placeable.shares} @ {placeable.limit_price}",
                 notional=placeable.notional)
            accepted += 1
            orders_today += 1
            continue

        audit.record("placing", symbol=symbol, side=side,
                     shares=placeable.shares, limit_price=placeable.limit_price)
        try:
            response = post_once(session, ORDERS_PATH.format(account_hash),
                                 placeable.spec)
        except OrderRejectedError as exc:
            note("refused", f"rejected: {exc}")
            continue
        except AmbiguousOutcomeError as exc:
            audit.record("aborted", reason=str(exc))
            return ExecutionReport(tuple(outcomes), True, str(exc), armed)

        order_id = extract_order_id(response)
        note("placed", f"{side} {placeable.shares} @ {placeable.limit_price}",
             order_id=order_id, notional=placeable.notional)
        accepted += 1
        orders_today += 1

    audit.record("run_end", placed=sum(1 for o in outcomes if o.status == "placed"),
                 outcomes=len(outcomes))
    return ExecutionReport(tuple(outcomes), False, None, armed)
```

- [ ] **Step 4: Run to verify passing**

Run: `uv run pytest tests/test_execute_pipeline.py -v`
Expected: 17 passed

- [ ] **Step 5: Prove the dry-run guard can fail**

Temporarily change `if not armed:` to `if False:`, confirm the three
flag-combination tests fail, then revert. These are the tests that stand
between a config mistake and a real trade.

- [ ] **Step 6: Commit**

```bash
git add src/investbot/execute.py tests/test_execute_pipeline.py
git commit -m "feat: execution pipeline with risk gate wiring"
```

---

### Task 8: CLI execute command

**Files:**
- Modify: `src/investbot/cli.py`
- Test: `tests/test_cli_execute.py`

**Interfaces:**
- Consumes: `execute_orders`, `rebalance.propose`, `deploy.propose`
- Produces: CLI commands `execute` and `orders`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_cli_execute.py
from decimal import Decimal
from types import SimpleNamespace

from typer.testing import CliRunner

from investbot import cli
from investbot.execute import ExecutionReport, Outcome

runner = CliRunner()


def patch(monkeypatch, report=None, captured=None):
    def fake_execute(proposals, **kwargs):
        if captured is not None:
            captured.update(kwargs)
        return report or ExecutionReport(
            outcomes=(Outcome("VTI", "BUY", "would_place", "BUY 10 @ 100.10",
                              notional=Decimal("1001.00")),),
            armed=kwargs.get("live", False),
        )

    monkeypatch.setattr(cli, "execute_orders", fake_execute)
    monkeypatch.setattr(cli, "load_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(cli, "_execution_inputs", lambda *a, **kw: {
        "session": object(), "account": SimpleNamespace(
            account_number="123456789", display_number="****6789"),
        "account_hash": "HASH", "quotes": {}, "market_hours": {},
        "open_orders": [], "proposals": [],
    })


def test_execute_defaults_to_dry_run(monkeypatch):
    captured = {}
    patch(monkeypatch, captured=captured)
    result = runner.invoke(cli.app, ["execute"])
    assert result.exit_code == 0
    assert captured["live"] is False


def test_live_flag_is_passed_through(monkeypatch):
    captured = {}
    patch(monkeypatch, captured=captured)
    runner.invoke(cli.app, ["execute", "--live"])
    assert captured["live"] is True


def test_dry_run_output_says_it_placed_nothing(monkeypatch):
    patch(monkeypatch)
    result = runner.invoke(cli.app, ["execute"])
    assert "DRY RUN" in result.stdout
    assert "nothing was placed" in result.stdout.lower()


def test_max_orders_defaults_to_one(monkeypatch):
    """The first live run must be small unless deliberately widened."""
    captured = {}
    patch(monkeypatch, captured=captured)
    runner.invoke(cli.app, ["execute"])
    assert captured["max_orders"] == 1


def test_max_orders_is_overridable(monkeypatch):
    captured = {}
    patch(monkeypatch, captured=captured)
    runner.invoke(cli.app, ["execute", "--max-orders", "5"])
    assert captured["max_orders"] == 5


def test_aborted_run_exits_nonzero(monkeypatch):
    patch(monkeypatch, report=ExecutionReport(
        aborted=True, abort_reason="Not a trading day."))
    result = runner.invoke(cli.app, ["execute"])
    assert result.exit_code == 1
    assert "ABORTED" in result.stdout


def test_output_redacts_the_account_number(monkeypatch):
    patch(monkeypatch)
    assert "123456789" not in runner.invoke(cli.app, ["execute"]).stdout
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_cli_execute.py -v`
Expected: FAIL — no such command `execute`

- [ ] **Step 3: Add the commands**

Add to the imports in `src/investbot/cli.py`:

```python
from . import deploy
from .audit import DEFAULT_AUDIT_PATH, AuditLog
from .execute import execute_orders
from .market import MARKET_HOURS_PATH
from .risk import load_limits
```

Append:

```python
def _execution_inputs(policy, policy_path: str) -> dict:
    """Gather everything the pipeline needs, in one place, before any decision.

    Fetching up front keeps execute_orders free of I/O and therefore testable.
    """
    import datetime as _date

    from .auth import load_client, session_of
    from .transport import get_json

    settings = _settings()
    schwab = load_client(settings)
    session = session_of(schwab)

    accounts = _client().get_accounts()
    refs = _client().get_account_refs()
    hash_by_last_four = {r.account_number[-4:]: r.hash_value for r in refs}

    account = max(accounts, key=lambda a: a.balances.liquidation_value)
    account_hash = hash_by_last_four.get(account.account_number[-4:])
    if account_hash is None:
        typer.echo("Could not resolve the account hash for the target account.")
        raise typer.Exit(1)

    state = state_from_account(account, as_of=_date.date.today())
    proposals = rebalance.propose(state, policy)

    symbols = sorted({p.symbol for p in proposals})
    quotes = (
        get_json(session, "/marketdata/v1/quotes", {"symbols": ",".join(symbols)})
        if symbols else {}
    )
    return {
        "session": session,
        "account": account,
        "account_hash": account_hash,
        "quotes": quotes,
        "market_hours": get_json(session, MARKET_HOURS_PATH, {"markets": "equity"}),
        "open_orders": _client().get_orders(account_hash),
        "proposals": proposals,
    }


@app.command()
def execute(
    live: bool = typer.Option(
        False, "--live",
        help="Actually place orders. Also requires execution_enabled in risk.toml.",
    ),
    max_orders: int = typer.Option(
        1, "--max-orders", help="Cap orders placed in this run."
    ),
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
    risk_path: str = typer.Option("risk.toml", "--risk"),
) -> None:
    """Run the rebalancing strategy and place orders. Dry-run unless --live."""
    policy = _load_policy(policy_path)
    limits = load_limits(Path(risk_path))
    inputs = _execution_inputs(policy, policy_path)
    proposals = inputs.pop("proposals")

    audit = AuditLog(DEFAULT_AUDIT_PATH)
    report = execute_orders(
        proposals,
        limits=limits,
        live=live,
        max_orders=max_orders,
        audit=audit,
        **inputs,
    )

    if report.aborted:
        typer.echo(f"\nABORTED: {report.abort_reason}")
        typer.echo(f"Audit log: {audit.path}")
        raise typer.Exit(1)

    header = "LIVE" if report.armed else "DRY RUN"
    typer.echo(f"\n{header} - account {inputs['account'].display_number}")
    if not report.outcomes:
        typer.echo("  No proposed orders.")
    for outcome in report.outcomes:
        line = f"  {outcome.status.upper():<12}{outcome.symbol:<8}{outcome.detail}"
        if outcome.order_id:
            line += f"  [order {outcome.order_id}]"
        typer.echo(line)

    if not report.armed:
        typer.echo("\nDRY RUN: nothing was placed.")
        typer.echo("To place orders, set execution_enabled = true in risk.toml "
                   "AND pass --live.")
    typer.echo(f"Audit log: {audit.path}")


@app.command()
def orders(risk_path: str = typer.Option("risk.toml", "--risk")) -> None:
    """Show today's orders as Schwab records them."""
    client = _client()
    for ref in client.get_account_refs():
        found = client.get_orders(ref.hash_value)
        typer.echo(f"\nAccount {ref.account_number}")
        if not found:
            typer.echo("  (no orders in the last 59 days)")
            continue
        for entry in found[:20]:
            legs = entry.get("orderLegCollection") or [{}]
            leg = legs[0]
            symbol = (leg.get("instrument") or {}).get("symbol", "?")
            typer.echo(
                f"  {entry.get('enteredTime', '?')[:10]}  "
                f"{entry.get('status', '?'):<12}{leg.get('instruction', '?'):<6}"
                f"{symbol:<8}{leg.get('quantity', '?')}"
            )
```

- [ ] **Step 4: Run to verify passing**

Run: `uv run pytest tests/test_cli_execute.py -v`
Expected: 7 passed

- [ ] **Step 5: Verify the dry run against the live account**

```bash
uv run investbot execute
```

Expected: a `DRY RUN` report. Confirm `execution_enabled = false` in
`risk.toml`, confirm no order appears in `uv run investbot orders`, and read
`~/.investbot/audit.jsonl` to confirm it recorded the run.

- [ ] **Step 6: Commit**

```bash
git add src/investbot/cli.py tests/test_cli_execute.py
git commit -m "feat: execute and orders CLI commands"
```

---

### Task 9: MCP preview tool

**Files:**
- Modify: `src/investbot/mcp_server.py`
- Test: `tests/test_mcp_execute.py`

**Interfaces:**
- Consumes: `execute_orders`
- Produces: MCP tool `preview_orders` — **dry-run only, structurally incapable of placing**

- [ ] **Step 1: Write the failing test**

```python
# tests/test_mcp_execute.py
import asyncio
import inspect
import json

from investbot import mcp_server


def test_preview_orders_tool_is_registered():
    names = {t.name for t in asyncio.run(mcp_server.server.list_tools())}
    assert "preview_orders" in names


def test_no_mcp_tool_accepts_a_live_parameter():
    """A model must not be able to arm execution through a tool call."""
    for name in dir(mcp_server):
        attribute = getattr(mcp_server, name)
        if not callable(attribute) or name.startswith("_"):
            continue
        try:
            parameters = inspect.signature(attribute).parameters
        except (TypeError, ValueError):
            continue
        assert "live" not in parameters, f"{name} exposes a live parameter"


def test_preview_orders_hardcodes_dry_run(monkeypatch):
    captured = {}

    def fake_execute(proposals, **kwargs):
        captured.update(kwargs)
        from investbot.execute import ExecutionReport

        return ExecutionReport(armed=False)

    monkeypatch.setattr(mcp_server, "execute_orders", fake_execute)
    monkeypatch.setattr(mcp_server, "_execution_inputs", lambda *a, **kw: {
        "session": object(), "account": type("A", (), {
            "account_number": "123456789", "display_number": "****6789"})(),
        "account_hash": "HASH", "quotes": {}, "market_hours": {},
        "open_orders": [], "proposals": [],
    })
    monkeypatch.setattr(mcp_server, "_policy", lambda: None)
    monkeypatch.setattr(mcp_server, "_limits", lambda: None)

    mcp_server.preview_orders()
    assert captured["live"] is False
    assert captured["max_orders"] == 0


def test_preview_result_is_json_serializable(monkeypatch):
    from investbot.execute import ExecutionReport, Outcome

    monkeypatch.setattr(mcp_server, "execute_orders", lambda p, **kw: ExecutionReport(
        outcomes=(Outcome("VTI", "BUY", "would_place", "BUY 10 @ 100.10"),)))
    monkeypatch.setattr(mcp_server, "_execution_inputs", lambda *a, **kw: {
        "session": object(), "account": type("A", (), {
            "account_number": "123456789", "display_number": "****6789"})(),
        "account_hash": "HASH", "quotes": {}, "market_hours": {},
        "open_orders": [], "proposals": [],
    })
    monkeypatch.setattr(mcp_server, "_policy", lambda: None)
    monkeypatch.setattr(mcp_server, "_limits", lambda: None)
    json.dumps(mcp_server.preview_orders())
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_mcp_execute.py -v`
Expected: FAIL — `preview_orders` not registered

- [ ] **Step 3: Add the tool**

Add to `src/investbot/mcp_server.py` imports:

```python
from .cli import _execution_inputs
from .execute import execute_orders
from .risk import load_limits
```

Append:

```python
def _limits():
    return load_limits(Path("risk.toml"))


@server.tool()
def preview_orders() -> dict:
    """Show the orders rebalancing would place. NEVER places anything.

    This tool is structurally incapable of executing: it passes live=False and
    max_orders=0 unconditionally, and takes no parameter that could change
    that. Placing orders requires the CLI with an explicit --live flag.
    """

    def run():
        inputs = _execution_inputs(_policy(), "portfolio.toml")
        proposals = inputs.pop("proposals")
        report = execute_orders(
            proposals,
            limits=_limits(),
            live=False,
            max_orders=0,
            audit=AuditLog(DEFAULT_AUDIT_PATH),
            **inputs,
        )
        return {
            "dry_run": True,
            "aborted": report.aborted,
            "abort_reason": report.abort_reason,
            "outcomes": [
                {
                    "symbol": o.symbol,
                    "side": o.side,
                    "status": o.status,
                    "detail": o.detail,
                    "notional": _f(o.notional) if o.notional is not None else None,
                }
                for o in report.outcomes
            ],
            "note": (
                "Preview only. Placing orders requires "
                "`investbot execute --live` with execution_enabled in risk.toml."
            ),
        }

    return _handle(run)
```

Also add to the imports: `from .audit import DEFAULT_AUDIT_PATH, AuditLog`.

- [ ] **Step 4: Run to verify passing**

Run: `uv run pytest tests/test_mcp_execute.py -v`
Expected: 4 passed

- [ ] **Step 5: Commit**

```bash
git add src/investbot/mcp_server.py tests/test_mcp_execute.py
git commit -m "feat: MCP preview_orders tool, dry-run only"
```

---

### Task 10: Boundary tests, contract test, and docs

**Files:**
- Modify: `tests/test_boundaries.py`, `README.md`, `CLAUDE.md`
- Create: `tests/contract/test_live_preview.py`

- [ ] **Step 1: Extend the boundary tests**

Append to `tests/test_boundaries.py`:

```python
def test_only_execute_may_post():
    """Placement is confined to one auditable file."""
    offenders = []
    for path in SRC.glob("*.py"):
        if path.name == "execute.py":
            continue
        text = path.read_text()
        for verb in ("session.post", ".post(", "session.put", "session.delete"):
            if verb in text:
                offenders.append(f"{path.name}:{verb}")
    assert offenders == [], f"write verbs outside execute.py: {offenders}"


def test_execute_does_not_import_the_retrying_transport_helper():
    """get_json retries; retrying a placement can double-execute."""
    text = (SRC / "execute.py").read_text()
    assert "get_json" not in text, (
        "execute.py references get_json, whose retry loop must never wrap a POST"
    )


def test_post_once_has_no_loop():
    """A loop around the POST is how a double-execution gets written."""
    import re

    text = (SRC / "execute.py").read_text()
    start = text.index("def post_once(")
    end = text.index("def extract_order_id(")
    body = text[start:end]
    assert not re.search(r"^\s+(for|while)\s", body, re.MULTILINE), (
        "post_once contains a loop; it must attempt exactly once"
    )


def test_mcp_server_never_passes_live_true():
    text = (SRC / "mcp_server.py").read_text()
    assert "live=True" not in text, "MCP tools must never arm execution"
```

- [ ] **Step 2: Verify each guard actually fails**

For each of the four, introduce the violation, confirm the test fails, revert:

```bash
cp src/investbot/execute.py /tmp/ex.bak
echo "session.post('x')" >> src/investbot/metrics.py      # only-execute-may-post
echo "from .transport import get_json" >> src/investbot/execute.py  # retry helper
echo "live=True" >> src/investbot/mcp_server.py           # mcp arming
uv run pytest tests/test_boundaries.py -q                 # expect 3 failures
```

Revert every change and confirm the suite is green again. **A guard that
cannot fail is worthless, and these are the guards that stand between a bug
and real money.**

- [ ] **Step 3: Write the contract test**

```python
# tests/contract/test_live_preview.py
"""Live previewOrder against the real account. Deselected by default.

    uv run pytest -m contract -v

previewOrder validates an order without executing it, which makes it the only
way to exercise the real order path safely. This is the tripwire for Schwab
changing the order schema.

This file never calls place_order.
"""
import datetime as dt
from decimal import Decimal

import pytest

from investbot.auth import load_client, session_of
from investbot.client import InvestbotClient
from investbot.config import load_settings
from investbot.errors import OrderRejectedError
from investbot.execute import post_once
from investbot.market import tradable_quote
from investbot.orders import build
from investbot.risk import ProposedOrder
from investbot.transport import get_json

pytestmark = pytest.mark.contract

LIQUID = "SPY"


@pytest.fixture(scope="module")
def session():
    return session_of(load_client(load_settings()))


@pytest.fixture(scope="module")
def account_hash():
    refs = InvestbotClient.from_settings(load_settings()).get_account_refs()
    return refs[0].hash_value


def test_preview_accepts_our_order_shape(session, account_hash):
    """Fails if Schwab changed the order schema under us."""
    quotes = get_json(session, "/marketdata/v1/quotes", {"symbols": LIQUID})
    entry = quotes.get(LIQUID)
    if entry is None:
        pytest.skip("No quote available.")

    try:
        quote = tradable_quote(LIQUID, entry)
    except Exception:
        pytest.skip("Market closed or quote stale; preview needs a live quote.")

    placeable = build(
        ProposedOrder(symbol=LIQUID, side="BUY", quantity=Decimal("1"),
                      estimated_price=quote.ask, asset_type="EQUITY"),
        quote,
    )

    # previewOrder validates without executing. This places nothing.
    response = post_once(
        session, f"/trader/v1/accounts/{account_hash}/previewOrder", placeable.spec
    )
    assert response.status_code in (200, 201)


def test_preview_rejects_a_malformed_order(session, account_hash):
    """Confirms rejections surface as OrderRejectedError, not as success."""
    with pytest.raises(OrderRejectedError):
        post_once(
            session,
            f"/trader/v1/accounts/{account_hash}/previewOrder",
            {"orderStrategyType": "SINGLE"},
        )


def test_market_hours_endpoint_still_has_the_expected_shape(session):
    from investbot.market import MARKET_HOURS_PATH, regular_session

    payload = get_json(session, MARKET_HOURS_PATH, {"markets": "equity"})
    assert "equity" in payload
    assert "isOpen" in payload["equity"]["EQ"]
    # regular_session returns None on a shape change, which would silently
    # make assert_market_open refuse everything.
    if payload["equity"]["EQ"]["isOpen"]:
        assert regular_session(payload) is not None


def test_quote_time_is_still_epoch_milliseconds(session):
    """If this became seconds, every quote would read as decades stale."""
    quotes = get_json(session, "/marketdata/v1/quotes", {"symbols": LIQUID})
    raw = quotes[LIQUID]["quote"]["quoteTime"]
    parsed = dt.datetime.fromtimestamp(int(raw) / 1000, tz=dt.timezone.utc)
    assert abs((dt.datetime.now(dt.timezone.utc) - parsed).days) < 7
```

- [ ] **Step 4: Run both suites**

```bash
uv run pytest -q               # offline, green, no network
uv run pytest -m contract -q   # live; previews only, places nothing
```

Then confirm nothing was placed: `uv run investbot orders`.

- [ ] **Step 5: Update `README.md`**

Add before `## Scope`:

````markdown
## Order execution

**Dry-run by default.** Placing an order requires two independent flags:
`execution_enabled = true` in `risk.toml` **and** `--live` on the command.
Neither alone arms it.

```bash
uv run investbot execute                      # dry run: reports, places nothing
uv run investbot execute --live               # places, capped at 1 order
uv run investbot execute --live --max-orders 5
uv run investbot orders                       # what Schwab actually recorded
```

Every run appends to `~/.investbot/audit.jsonl` (mode 0600, outside the repo).

### What the pipeline refuses

Each stage can only refuse, never escalate: a stale or missing quote, a spread
wider than `max_spread_bp` (25 by default, which blocks NUKZ at 59bp), a
mutual fund (reported for manual entry), an order rounding to zero whole
shares, anything the risk gate rejects, and any symbol/side already ordered
today.

Orders are marketable limits — buy at the ask, sell at the bid, `DAY`
duration. They fill like market orders in normal conditions but can never
execute at an absurd price. An unfilled order expires and the next run
reconciles.

### Why there is no retry

Schwab provides no idempotency key, so a retried POST can place a second
order. `post_once` attempts exactly once. Any outcome that is not a clean
success or a clean rejection is treated as ambiguous: the run aborts
immediately without placing anything further, and the next run reconciles
against Schwab, which is the authoritative record.

### The MCP tools cannot place orders

`preview_orders` passes `live=False` and `max_orders=0` unconditionally and
takes no parameter that could change that. Live execution is CLI-only.

### First live order

```bash
# 1. set execution_enabled = true in risk.toml
uv run investbot execute --live --max-orders 1
uv run investbot orders        # confirm against Schwab
cat ~/.investbot/audit.jsonl   # confirm the record matches
```
````

- [ ] **Step 6: Update `CLAUDE.md`**

Add under **Non-negotiables**:

```markdown
- **Only `execute.py` may POST.** Enforced by a boundary test.
- **`post_once` attempts exactly once and contains no loop.** Schwab has no
  idempotency key; a retry can double-execute. Never wrap it in `get_json`,
  whose retry loop is safe only for GETs.
- **An ambiguous POST outcome aborts the whole run.** Never place another
  order after one whose result is unknown.
- **Two independent flags arm execution:** `execution_enabled` in `risk.toml`
  and `--live` at the call site. MCP tools may never pass `live=True`.
- **No test ever calls `place_order`** — not behind a guard, not behind a
  flag, not marked skip. `previewOrder` is the only live order-path exercise.
```

- [ ] **Step 7: Commit**

```bash
git add tests/test_boundaries.py tests/contract/test_live_preview.py \
        README.md CLAUDE.md
git commit -m "feat: execution boundary tests, preview contract test, docs"
```

---

## Self-Review

**Spec coverage:**

| Spec requirement | Task |
|---|---|
| `execution_enabled`, `max_spread_bp` in risk.toml | 1 |
| Execution error types, ambiguous ≠ rejected | 1 |
| Append-only audit log, 0600, redacted | 2 |
| Stale quote: 60s, missing/zero/crossed | 3 |
| Market hours: isOpen AND regular session | 3 |
| Marketable limit pricing | 4 |
| Whole-share rounding down; zero drops | 4 |
| Mutual funds reported, never placed | 4, 7 |
| Duplicate match on symbol+side, quantity ignored | 5 |
| Dead statuses excluded | 5 |
| `post_once`, exactly one attempt | 6, enforced in 10 |
| Two independent arming flags | 6, 7, enforced in 10 |
| Order id from Location header | 6 |
| Risk gate wiring (portfolio/position/orders-today) | 7 |
| Ambiguity aborts the run | 6, 7 |
| `--max-orders` cap | 7, 8 |
| CLI-only live execution | 8, enforced in 10 |
| MCP cannot place | 9, enforced in 10 |
| previewOrder contract test | 10 |
| No test calls place_order | 10 (grep-enforced by review) |

No gaps.

**Deviation from the spec:** the spec named four modules and left market hours
and quote validation unhomed; they get `market.py` so `execute.py` stays small
enough to audit by eye.

**Judgment call worth flagging at execution time:** `_execution_inputs` picks
the account with the largest liquidation value, which is the taxable
account today.
That is implicit, and a multi-account execution story is genuinely out of
scope for v1 — but it means `investbot execute` silently targets one account.
The dry-run output names the account, so it is visible rather than hidden.

**Type consistency check:** `RiskLimits` gains `execution_enabled` and
`max_spread_bp` in Task 1 and both are used in Tasks 6 and 7.
`TradableQuote(symbol, bid, ask, quote_time)` is constructed in Task 3 and
consumed in Task 4. `PlaceableOrder.notional` is defined in Task 4 and used in
Tasks 7 and 8. `ExecutionReport.armed` is set in Task 7 and read in Task 8.
`Outcome.status` values are the same six strings in Tasks 7, 8, and 9.
