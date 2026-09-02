import datetime as dt
from decimal import Decimal

from investbot.brokers.protocol import OrderRecord
from investbot.reconcile import is_duplicate, placed_today

TODAY = dt.date(2026, 8, 21)


def order(symbol="VTI", side="BUY", status="FILLED", entered=TODAY, quantity="10"):
    return OrderRecord(1, symbol, side, Decimal(quantity), status, entered)


def test_finds_a_filled_order_from_today():
    assert placed_today([order()], TODAY) == {("VTI", "BUY")}


def test_working_orders_count_as_placed():
    assert placed_today([order(status="WORKING")], TODAY) == {("VTI", "BUY")}


def test_canceled_orders_do_not_count():
    assert placed_today([order(status="CANCELED")], TODAY) == set()


def test_rejected_orders_do_not_count():
    assert placed_today([order(status="REJECTED")], TODAY) == set()


def test_orders_from_a_previous_day_do_not_count():
    assert placed_today([order(entered=TODAY - dt.timedelta(days=1))], TODAY) == set()


def test_quantity_is_ignored_when_matching():
    """A partial repeat of a rebalance is still a repeat."""
    assert is_duplicate("VTI", "BUY", [order(quantity="999")], TODAY)


def test_the_opposite_side_is_not_a_duplicate():
    assert not is_duplicate("VTI", "SELL", [order(side="BUY")], TODAY)


def test_a_different_symbol_is_not_a_duplicate():
    assert not is_duplicate("BND", "BUY", [order(symbol="VTI")], TODAY)


def test_empty_order_list_has_no_duplicates():
    assert not is_duplicate("VTI", "BUY", [], TODAY)


def test_every_leg_of_a_multi_leg_order_counts():
    """The connector emits one record per leg; each is its own duplicate."""
    legs = [order(symbol="VTI", side="BUY"), order(symbol="BND", side="SELL")]
    assert placed_today(legs, TODAY) == {("VTI", "BUY"), ("BND", "SELL")}


def test_an_undated_order_fails_closed_as_today():
    """An undateable order is assumed to be a possible duplicate."""
    assert is_duplicate("VTI", "BUY", [order(entered=None)], TODAY)
