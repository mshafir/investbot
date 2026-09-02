from datetime import date
from decimal import Decimal

import pytest

from investbot.washsale import (
    WASH_SALE_DAYS,
    Acquisition,
    evaluate,
    window,
)

SALE = date(2026, 8, 23)


def acq(day_offset, quantity="100", symbol="ICLN", account="6789", tax_advantaged=False):
    return Acquisition(
        account=account,
        symbol=symbol,
        date=date.fromordinal(SALE.toordinal() + day_offset),
        quantity=Decimal(quantity),
        is_tax_advantaged=tax_advantaged,
    )


def run(acquisitions, *, quantity="1000", loss="-5000", symbol="ICLN"):
    return evaluate(
        symbol=symbol,
        sale_date=SALE,
        sale_quantity=Decimal(quantity),
        loss=Decimal(loss),
        acquisitions=acquisitions,
    )


def test_window_spans_61_days_centred_on_the_sale():
    start, end = window(SALE)
    assert (SALE - start).days == WASH_SALE_DAYS
    assert (end - SALE).days == WASH_SALE_DAYS
    assert (end - start).days == 61 - 1


def test_no_acquisitions_is_not_a_wash_sale():
    result = run([])
    assert not result.is_wash_sale
    assert result.disallowed_loss == Decimal("0")


@pytest.mark.parametrize("offset", [-30, -1, 0, 1, 30])
def test_acquisition_inside_the_window_triggers(offset):
    assert run([acq(offset)]).is_wash_sale


@pytest.mark.parametrize("offset", [-31, 31, -365, 400])
def test_acquisition_outside_the_window_does_not_trigger(offset):
    assert not run([acq(offset)]).is_wash_sale


def test_a_gain_is_never_a_wash_sale():
    """The rule applies only to losses. Selling into a gain inside the
    window is an ordinary taxable gain."""
    result = run([acq(-5)], loss="4000")
    assert not result.is_wash_sale
    assert result.disallowed_loss == Decimal("0")


def test_different_symbol_is_ignored():
    assert not run([acq(-5, symbol="GRID")]).is_wash_sale


def test_disallowance_is_proportional_to_shares_reacquired():
    """Sell 1000 at a $5000 loss, reacquire 300: 30% of the loss is
    disallowed, not all of it."""
    result = run([acq(-5, quantity="300")], quantity="1000", loss="-5000")
    assert result.disallowed_quantity == Decimal("300")
    assert result.disallowed_loss == Decimal("-1500")
    assert result.allowed_loss == Decimal("-3500")


def test_reacquiring_more_than_sold_disallows_the_whole_loss_and_no_more():
    result = run([acq(-5, quantity="4000")], quantity="1000", loss="-5000")
    assert result.disallowed_quantity == Decimal("1000")
    assert result.disallowed_loss == Decimal("-5000")
    assert result.allowed_loss == Decimal("0")


def test_drip_sized_reacquisition_disallows_a_drip_sized_slice():
    """A bond ETF reinvests a few shares against a ~1000-share position."""
    result = run(
        [acq(-17, quantity="3.5")],
        quantity="1000.1234",
        loss="-4000.00",
    )
    assert result.is_wash_sale
    assert result.disallowed_loss.copy_abs() < Decimal("16")


def test_acquisitions_inside_the_window_accumulate():
    result = run(
        [acq(-20, quantity="100"), acq(-5, quantity="150"), acq(40, quantity="500")],
        quantity="1000",
        loss="-5000",
    )
    assert result.disallowed_quantity == Decimal("250")


def test_ira_replacement_is_permanently_disallowed():
    """Rev. Rul. 2008-5: an IRA replacement destroys the loss outright.
    No basis adjustment is available, unlike a taxable wash sale."""
    result = run([acq(-5, account="4321", tax_advantaged=True)])
    assert result.is_wash_sale
    assert result.permanently_disallowed


def test_taxable_replacement_defers_rather_than_destroys():
    result = run([acq(-5)])
    assert result.is_wash_sale
    assert not result.permanently_disallowed


def test_triggering_acquisitions_are_reported():
    """A blocked candidate has to say what blocked it."""
    inside, outside = acq(-5), acq(-90)
    result = run([inside, outside])
    assert result.triggering == (inside,)
