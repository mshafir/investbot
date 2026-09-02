from decimal import Decimal

from investbot.brokers.schwab.exports import ANNUAL_CAPITAL_LOSS_DEDUCTION, loss_target_for

D = Decimal


def test_a_realized_gain_needs_offsetting_plus_the_allowance():
    assert loss_target_for(D("10851.29")) == D("-13851.29")


def test_losses_already_banked_reduce_what_is_still_worth_taking():
    """Having realised -2,965 of a -3,000 allowance leaves 34 of headroom,
    not another 3,000. Harvesting to the full allowance again would sell
    real holdings to manufacture a loss that only carries forward."""
    assert loss_target_for(D("-2965.63")) == D("-34.37")


def test_once_the_allowance_is_used_no_further_loss_is_worth_taking():
    assert loss_target_for(D("-3000")) == D("0")


def test_being_past_the_allowance_does_not_invert_the_target():
    """A target above zero would read as 'harvest gains', which is nonsense."""
    assert loss_target_for(D("-25000")) == D("0")


def test_a_flat_year_targets_exactly_the_allowance():
    assert loss_target_for(D("0")) == -ANNUAL_CAPITAL_LOSS_DEDUCTION
