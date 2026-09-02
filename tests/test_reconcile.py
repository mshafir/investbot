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
    assert placed_today([order(entered="2026-08-20T10:00:00+0000")], TODAY) == set()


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
        "status": "FILLED", "enteredTime": "2026-08-21T10:00:00+0000",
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
