from datetime import date
from decimal import Decimal

from investbot.ledger import CONFIDENCE_EXACT, Lot
from investbot.tlh import offset_plan

AS_OF = date(2026, 8, 23)


def lot(symbol="XLK", quantity="250", cost="165.00", opened=date(2026, 5, 5)):
    return Lot("6789", symbol, opened, Decimal(quantity), Decimal(cost),
               CONFIDENCE_EXACT, "lot_export")


PRICES = {"XLK": Decimal("183.00")}


def test_a_gain_lot_is_reported():
    plan = offset_plan(lots=[lot()], prices=PRICES, as_of=AS_OF,
                       budget=Decimal("10000"))
    (row,) = plan.lots
    assert row.gain == Decimal("4500.00")
    assert row.holding_period == "short"


def test_losing_lots_are_excluded():
    """The loss side is harvest's job; this reports only what can absorb it."""
    plan = offset_plan(lots=[lot(cost="200")], prices=PRICES, as_of=AS_OF,
                       budget=Decimal("10000"))
    assert plan.lots == ()


def test_lots_rank_by_dollars_moved_per_dollar_of_gain():
    """Selling the highest-basis lot frees the most capital per unit of
    taxable gain, which is what makes a rebalance cheap."""
    cheap = lot(cost="165.00")            # ~9.8% gain
    dear = lot(cost="130.00", quantity="200", opened=date(2025, 8, 4))
    plan = offset_plan(lots=[dear, cheap], prices=PRICES, as_of=AS_OF,
                       budget=Decimal("100000"))
    assert [row.cost_per_share for row in plan.lots] == [
        Decimal("165.00"), Decimal("130.00")
    ]


def test_cumulative_gain_tracks_the_budget():
    plan = offset_plan(
        lots=[lot(), lot(quantity="200", cost="130.00", opened=date(2025, 8, 4))],
        prices=PRICES, as_of=AS_OF, budget=Decimal("5000"),
    )
    assert plan.lots[0].fits_in_budget
    assert not plan.lots[1].fits_in_budget


def test_capacity_is_what_the_budget_leaves_unused():
    plan = offset_plan(lots=[lot()], prices=PRICES, as_of=AS_OF,
                       budget=Decimal("10000"))
    assert plan.absorbed == Decimal("4500.00")
    assert plan.remaining_budget == Decimal("5500.00")


def test_proceeds_freed_is_the_point():
    """The number that matters for rebalancing is how much capital moves,
    not how much gain is realised."""
    plan = offset_plan(lots=[lot()], prices=PRICES, as_of=AS_OF,
                       budget=Decimal("10000"))
    assert plan.proceeds_freed == Decimal("250") * Decimal("183.00")


def test_a_zero_budget_absorbs_nothing():
    plan = offset_plan(lots=[lot()], prices=PRICES, as_of=AS_OF,
                       budget=Decimal("0"))
    assert plan.absorbed == Decimal("0")
    assert not plan.lots[0].fits_in_budget


def test_unverified_basis_is_excluded():
    from investbot.ledger import CONFIDENCE_UNKNOWN

    bad = Lot("6789", "XLK", None, Decimal("250"), Decimal("100"),
              CONFIDENCE_UNKNOWN, "positions_export")
    plan = offset_plan(lots=[bad], prices=PRICES, as_of=AS_OF,
                       budget=Decimal("10000"))
    assert plan.lots == ()
