"""The interface every brokerage connector implements, and the neutral
models it speaks in. Nothing in this module knows any broker's wire format.

The contract on `place_order` is the part a contributor can get wrong in a
way that costs money. It is stated on the method, enforced by
tests/brokers/conformance.py, and re-enforced by a boundary test that
forbids a loop in any connector's place_order.
"""
import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol, Sequence, runtime_checkable

from ..models import Account, AccountRef

#: Neutral order statuses. A connector maps its broker's onto these.
ORDER_STATUSES = frozenset(
    {"WORKING", "FILLED", "CANCELED", "REJECTED", "EXPIRED", "REPLACED"}
)

#: How long before expiry the user is told to re-authorize.
REAUTH_WARNING_THRESHOLD = dt.timedelta(hours=36)


@dataclass(frozen=True)
class TokenStatus:
    """Where a broker's credential sits in its life. Schwab's refresh token
    lives exactly 7 days; another broker fills in its own numbers."""

    age: dt.timedelta
    expires_at: dt.datetime
    remaining: dt.timedelta

    @property
    def is_expired(self) -> bool:
        return self.remaining <= dt.timedelta(0)

    @property
    def needs_reauth_soon(self) -> bool:
        return self.remaining <= REAUTH_WARNING_THRESHOLD

    def describe(self) -> str:
        if self.is_expired:
            return "EXPIRED - run `investbot auth`"
        hours = int(self.remaining.total_seconds() // 3600)
        urgency = " - re-authorize soon" if self.needs_reauth_soon else ""
        return f"valid, {hours}h remaining{urgency}"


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


@dataclass(frozen=True)
class MarketHours:
    """The regular session for one day. None from the broker means "not a
    trading day" or "unknown"; both refuse to trade."""
    open: dt.datetime
    close: dt.datetime


@dataclass(frozen=True)
class OrderRecord:
    order_id: int | None
    symbol: str
    side: str
    quantity: Decimal
    #: One of ORDER_STATUSES.
    status: str
    #: None when the broker did not date it; treated as "might be today".
    entered: dt.date | None


@dataclass(frozen=True)
class Trade:
    """One fill, as the broker reports it. `side` is "Buy" or "Sell"."""
    external_id: str | None
    symbol: str
    description: str
    side: str
    quantity: Decimal
    price: Decimal | None
    fees: Decimal | None
    amount: Decimal | None
    trade_date: dt.date


@dataclass(frozen=True)
class PlaceableOrder:
    """A limit order ready to send. No wire format here; the connector
    builds its own from these four fields."""
    symbol: str
    side: str
    shares: int
    limit_price: Decimal

    @property
    def notional(self) -> Decimal:
        return Decimal(self.shares) * self.limit_price


@dataclass(frozen=True)
class Placement:
    order_id: int | None


@runtime_checkable
class Broker(Protocol):
    """One brokerage connection.

    Every method is read-only except `preview_order` and `place_order`,
    which are the ONLY way an order reaches a broker.

    Contract on `place_order`:
      1. Attempt exactly once. No loop, no retry, no "try again on timeout".
      2. Return `Placement` only on an unambiguous success.
      3. Raise `OrderRejectedError` only when the broker unambiguously
         refused and nothing was placed.
      4. Raise `AmbiguousOutcomeError` for anything else -- a timeout, a
         5xx, a dropped connection, an unrecognised response. The order
         may exist. The caller aborts the run and reconciles by hand.
    `preview_order` follows the same rules and may never place.
    """

    def token_status(self) -> TokenStatus: ...
    def accounts(self) -> list[Account]: ...
    def account_refs(self) -> list[AccountRef]: ...
    def quotes(self, symbols: Sequence[str]) -> dict[str, TradableQuote]: ...
    def market_hours(self, day: dt.date) -> MarketHours | None: ...
    def orders(self, account: AccountRef, *, since: dt.date) -> list[OrderRecord]: ...
    def transactions(self, account: AccountRef, *, since: dt.date) -> list[Trade]: ...
    def preview_order(self, account: AccountRef, order: PlaceableOrder) -> None: ...
    def place_order(self, account: AccountRef, order: PlaceableOrder) -> Placement: ...
