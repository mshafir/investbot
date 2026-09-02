"""An in-memory Broker. Deterministic, offline, and the second
implementation of the interface -- see the spec on why that matters.

Every test in the suite that needs a broker uses this one. It records what
it was asked to place so a test can assert on it, and it can be told to
refuse or to fail ambiguously so the caller's handling of both is tested
against the same object the Schwab connector is measured by.
"""
import datetime as dt
import itertools
from typing import Sequence

from ..errors import AmbiguousOutcomeError, OrderRejectedError
from ..models import Account, AccountRef
from .protocol import (
    MarketHours,
    OrderRecord,
    PlaceableOrder,
    Placement,
    TokenStatus,
    Trade,
    TradableQuote,
)

UTC = dt.timezone.utc


class FakeBroker:
    def __init__(
        self,
        *,
        accounts: Sequence[Account] = (),
        refs: Sequence[AccountRef] = (),
        quotes: dict[str, TradableQuote] | None = None,
        hours: MarketHours | None = None,
        closed_day: bool = False,
        orders: Sequence[OrderRecord] = (),
        trades: Sequence[Trade] = (),
        place_outcome: str = "placed",
        now: dt.datetime | None = None,
    ):
        self._accounts, self._refs = list(accounts), list(refs)
        self._quotes = dict(quotes or {})
        self._now = now or dt.datetime.now(UTC)
        self._hours, self._closed_day = hours, closed_day
        self._orders, self._trades = list(orders), list(trades)
        self._outcome = place_outcome
        self._ids = itertools.count(1)
        #: What place_order was asked to do, in order. Only successful
        #: placements land here; an ambiguous one records nothing, because
        #: the broker does not know either.
        self.placements: list[tuple[AccountRef, PlaceableOrder]] = []
        self.previews: list[tuple[AccountRef, PlaceableOrder]] = []

    @classmethod
    def from_settings(cls, settings) -> "FakeBroker":
        return cls()

    @classmethod
    def authorize(cls, settings, manual: bool = False) -> "FakeBroker":
        return cls()

    def token_status(self) -> TokenStatus:
        return TokenStatus(
            age=dt.timedelta(days=1),
            expires_at=self._now + dt.timedelta(days=6),
            remaining=dt.timedelta(days=6),
        )

    def accounts(self) -> list[Account]:
        return list(self._accounts)

    def account_refs(self) -> list[AccountRef]:
        return list(self._refs)

    def quotes(self, symbols: Sequence[str]) -> dict[str, TradableQuote]:
        return {s: self._quotes[s] for s in symbols if s in self._quotes}

    def market_hours(self, day: dt.date) -> MarketHours | None:
        if self._closed_day:
            return None
        if self._hours is not None:
            return self._hours
        # A regular US session, 09:30-16:00 Eastern, expressed in UTC on a
        # summer day. Tests that care about the boundary pass `hours`.
        start = dt.datetime.combine(day, dt.time(13, 30), tzinfo=UTC)
        return MarketHours(open=start, close=start + dt.timedelta(hours=6, minutes=30))

    def orders(self, account: AccountRef, *, since: dt.date) -> list[OrderRecord]:
        return [o for o in self._orders if o.entered is None or o.entered >= since]

    def transactions(self, account: AccountRef, *, since: dt.date) -> list[Trade]:
        return [t for t in self._trades if t.trade_date >= since]

    def preview_order(self, account: AccountRef, order: PlaceableOrder) -> None:
        self.previews.append((account, order))
        if self._outcome == "rejected":
            raise OrderRejectedError("fake: preview rejected")

    def place_order(self, account: AccountRef, order: PlaceableOrder) -> Placement:
        if self._outcome == "rejected":
            raise OrderRejectedError("fake: rejected")
        if self._outcome == "ambiguous":
            raise AmbiguousOutcomeError("fake: ambiguous")
        self.placements.append((account, order))
        return Placement(order_id=next(self._ids))
