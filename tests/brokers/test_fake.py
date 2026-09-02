"""FakeBroker is the second implementation of Broker. It exists so the
interface is never shaped by Schwab alone, and so every test in the suite
runs against a broker that is deterministic and offline."""
import datetime as dt
from decimal import Decimal

import pytest

from investbot.brokers.fake import FakeBroker
from investbot.brokers.protocol import (
    Broker, MarketHours, OrderRecord, PlaceableOrder, Placement, Trade, TradableQuote,
)
from investbot.errors import AmbiguousOutcomeError, OrderRejectedError
from investbot.models import AccountRef

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 9, 2, 15, 0, tzinfo=UTC)
REF = AccountRef(accountNumber="123456789", hashValue="HASH")
ORDER = PlaceableOrder("TIP", "BUY", 3, Decimal("106.83"))
QUOTE = TradableQuote("TIP", Decimal("106.80"), Decimal("106.83"), NOW)


def test_fake_broker_satisfies_the_protocol():
    assert isinstance(FakeBroker(), Broker)


def test_place_records_what_it_was_asked_and_returns_sequential_ids():
    b = FakeBroker(refs=[REF])
    assert b.place_order(REF, ORDER) == Placement(1)
    assert b.place_order(REF, ORDER) == Placement(2)
    assert b.placements == [(REF, ORDER), (REF, ORDER)]


def test_preview_never_records_a_placement():
    b = FakeBroker(refs=[REF])
    b.preview_order(REF, ORDER)
    assert b.placements == [] and b.previews == [(REF, ORDER)]


def test_rejected_and_ambiguous_outcomes_raise_the_right_errors():
    with pytest.raises(OrderRejectedError):
        FakeBroker(place_outcome="rejected").place_order(REF, ORDER)
    with pytest.raises(AmbiguousOutcomeError):
        FakeBroker(place_outcome="ambiguous").place_order(REF, ORDER)


def test_a_rejected_preview_is_a_rejection_too():
    with pytest.raises(OrderRejectedError):
        FakeBroker(place_outcome="rejected").preview_order(REF, ORDER)


def test_an_ambiguous_broker_records_no_placement():
    """It does not know whether the order exists; neither may the test."""
    b = FakeBroker(place_outcome="ambiguous")
    with pytest.raises(AmbiguousOutcomeError):
        b.place_order(REF, ORDER)
    assert b.placements == []


def test_quotes_return_only_symbols_it_has():
    b = FakeBroker(quotes={"TIP": QUOTE})
    assert b.quotes(["TIP", "VSGX"]) == {"TIP": QUOTE}
    assert b.quotes([]) == {}


def test_hours_default_to_a_regular_session_around_now():
    """A fresh FakeBroker is open for business, so a test that does not
    care about hours does not have to set them."""
    h = FakeBroker(now=NOW).market_hours(NOW.date())
    assert h.open <= NOW <= h.close


def test_explicit_hours_win_and_none_means_closed():
    closed = MarketHours(NOW + dt.timedelta(hours=1), NOW + dt.timedelta(hours=2))
    assert FakeBroker(hours=closed).market_hours(NOW.date()) == closed
    assert FakeBroker(closed_day=True).market_hours(NOW.date()) is None


def test_orders_and_transactions_filter_by_since():
    old = OrderRecord(1, "TIP", "BUY", Decimal("1"), "FILLED", NOW.date() - dt.timedelta(days=3))
    new = OrderRecord(2, "TIP", "BUY", Decimal("1"), "WORKING", NOW.date())
    undated = OrderRecord(3, "TIP", "SELL", Decimal("1"), "WORKING", None)
    b = FakeBroker(orders=[old, new, undated])
    assert b.orders(REF, since=NOW.date()) == [new, undated]

    t_old = Trade("a", "TIP", "", "Buy", Decimal("1"), Decimal("1"), None, None,
                  NOW.date() - dt.timedelta(days=3))
    t_new = Trade("b", "TIP", "", "Sell", Decimal("1"), Decimal("1"), None, None, NOW.date())
    b = FakeBroker(trades=[t_old, t_new])
    assert b.transactions(REF, since=NOW.date()) == [t_new]


def test_accounts_and_refs_and_token_are_what_it_was_given():
    b = FakeBroker(refs=[REF], now=NOW)
    assert b.accounts() == [] and b.account_refs() == [REF]
    assert not b.token_status().is_expired


def test_from_settings_builds_an_empty_broker():
    assert FakeBroker.from_settings(object()).accounts() == []
