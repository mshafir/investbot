from datetime import date
from decimal import Decimal

from investbot.ledger import CONFIDENCE_EXACT, Lot
from investbot.tlh import harvest_candidates, size_harvest

AS_OF = date(2026, 8, 24)


def lot(symbol, quantity, cost, opened=date(2026, 5, 5)):
    return Lot("6789", symbol, opened, Decimal(quantity), Decimal(cost),
               CONFIDENCE_EXACT, "lot_export")


def candidates(lots, prices):
    return harvest_candidates(
        lots=lots, prices=prices, as_of=AS_OF, acquisitions=[]
    ).candidates


def size(lots, prices, target, **kw):
    """`target` is passed as a positive magnitude for readability and
    negated here: losses are negative throughout the codebase."""
    return size_harvest(
        candidates=candidates(lots, prices), prices=prices,
        loss_target=-Decimal(target), **kw,
    )


def test_a_target_below_the_available_loss_sells_only_part():
    """The whole point: stop selling once the loss you need is realised."""
    result = size([lot("ICLN", "1000", "20.00")], {"ICLN": Decimal("17.40")},
                  "2000")
    (sale,) = result.sales
    assert sale.quantity < Decimal("1000")
    assert result.loss_captured <= Decimal("-2000")
    assert result.loss_captured > Decimal("-2100")


def test_a_target_above_the_available_loss_sells_everything():
    result = size([lot("ICLN", "1000", "20.00")], {"ICLN": Decimal("17.40")},
                  "999999")
    (sale,) = result.sales
    assert sale.quantity == Decimal("1000")
    assert result.unreachable > Decimal("0")


def test_a_zero_target_sells_nothing():
    result = size([lot("ICLN", "1000", "20.00")], {"ICLN": Decimal("17.40")},
                  "0")
    assert result.sales == ()


def test_the_worst_lots_are_sold_first():
    """Selling the highest-basis lot first captures the most loss per dollar
    of position liquidated, which is what keeps the sleeve intact."""
    lots = [lot("BGRN", "100", "60.00"), lot("BGRN", "100", "48.00")]
    result = size(lots, {"BGRN": Decimal("46.00")}, "1200")
    (sale,) = result.sales
    # $14/share of loss on the dear lot vs $2 on the cheap one: the target is
    # met almost entirely from the dear one.
    assert sale.quantity <= Decimal("110")


def test_short_term_losses_are_taken_before_long_term():
    """Short-term losses offset ordinary-rate gains, so they are worth more
    per dollar realised."""
    lots = [
        lot("ICLN", "1000", "22.00", opened=date(2026, 5, 5)),   # short
        lot("TIP", "1000", "115.00", opened=date(2022, 6, 21)),  # long
    ]
    prices = {"ICLN": Decimal("17.40"), "TIP": Decimal("108.00")}
    result = size(lots, prices, "3000")
    assert result.sales[0].symbol == "ICLN"


def test_class_room_caps_what_a_sleeve_can_give_up():
    """Harvesting must not gut an asset class to chase a loss."""
    result = size(
        [lot("ICLN", "1000", "20.00")], {"ICLN": Decimal("17.40")}, "99999",
        class_of={"ICLN": "thematic"},
        class_room={"thematic": Decimal("10000")},
    )
    (sale,) = result.sales
    assert sale.notional <= Decimal("10000")
    assert sale.limited_by == "class room"


def test_class_room_is_shared_across_symbols_in_that_class():
    lots = [lot("ICLN", "1000", "22.00"), lot("GRID", "400", "190.00")]
    prices = {"ICLN": Decimal("17.40"), "GRID": Decimal("177.80")}
    result = size(lots, prices, "99999", class_of={"ICLN": "thematic",
                                                   "GRID": "thematic"},
                  class_room={"thematic": Decimal("20000")})
    assert sum(s.notional for s in result.sales) <= Decimal("20000")


def test_a_class_with_no_room_yields_no_sale():
    result = size(
        [lot("ICLN", "1000", "20.00")], {"ICLN": Decimal("17.40")}, "99999",
        class_of={"ICLN": "thematic"}, class_room={"thematic": Decimal("0")},
    )
    assert result.sales == ()


def test_unreachable_reports_loss_left_on_the_table():
    result = size(
        [lot("ICLN", "1000", "20.00")], {"ICLN": Decimal("17.40")}, "99999",
        class_of={"ICLN": "thematic"}, class_room={"thematic": Decimal("0")},
    )
    assert result.unreachable > Decimal("6000")


def test_fraction_reports_how_much_of_the_position_goes():
    result = size([lot("ICLN", "1000", "20.00")], {"ICLN": Decimal("17.40")},
                  "999999")
    (sale,) = result.sales
    assert sale.fraction == Decimal("1")
