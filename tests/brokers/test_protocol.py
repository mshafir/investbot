"""The neutral models every connector speaks in."""
import datetime as dt
from dataclasses import FrozenInstanceError
from decimal import Decimal

import pytest

from investbot.brokers.protocol import (
    ORDER_STATUSES,
    Broker,
    MarketHours,
    OrderRecord,
    PlaceableOrder,
    Placement,
    TokenStatus,
    Trade,
    TradableQuote,
)

NOW = dt.datetime(2026, 9, 2, 15, 0, tzinfo=dt.timezone.utc)


def test_tradable_quote_mid_and_spread():
    q = TradableQuote("VTI", Decimal("100.00"), Decimal("100.10"), NOW)
    assert q.mid == Decimal("100.05")
    assert q.spread_bp.quantize(Decimal("0.01")) == Decimal("9.995").quantize(Decimal("0.01"))


def test_models_are_frozen():
    q = TradableQuote("VTI", Decimal("1"), Decimal("2"), NOW)
    with pytest.raises(FrozenInstanceError):
        q.bid = Decimal("3")


def test_placeable_notional_is_decimal():
    o = PlaceableOrder("VTI", "BUY", 3, Decimal("106.83"))
    assert o.notional == Decimal("320.49")
    assert isinstance(o.notional, Decimal)


def test_order_record_status_vocabulary_is_closed():
    assert "FILLED" in ORDER_STATUSES
    assert "PENDING_ACTIVATION" not in ORDER_STATUSES  # Schwab's; a connector maps it


def test_placement_may_carry_no_id():
    """Schwab returns the id only in a header; a broker that returns none
    is still a placement, and the caller reconciles later."""
    assert Placement(order_id=None).order_id is None


def test_market_hours_and_trade_are_frozen_dataclasses():
    h = MarketHours(NOW, NOW + dt.timedelta(hours=6))
    t = Trade("1", "VTI", "", "Buy", Decimal("1"), Decimal("1"), None, None, NOW.date())
    r = OrderRecord(1, "VTI", "BUY", Decimal("1"), "FILLED", NOW.date())
    for model in (h, t, r):
        with pytest.raises(FrozenInstanceError):
            model.symbol = "X"  # type: ignore[misc]


def test_token_status_lives_in_the_protocol_not_a_connector():
    """A Broker returns it, so the Protocol must own it."""
    status = TokenStatus(
        age=dt.timedelta(days=1), expires_at=NOW + dt.timedelta(days=6),
        remaining=dt.timedelta(days=6),
    )
    assert not status.is_expired and not status.needs_reauth_soon


def test_the_protocol_is_runtime_checkable():
    class Nope:
        pass

    assert not isinstance(Nope(), Broker)
