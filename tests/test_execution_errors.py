import pytest

from investbot.errors import (
    AmbiguousOutcomeError,
    InvestbotError,
    MarketClosedError,
    OrderRejectedError,
    StaleQuoteError,
)


@pytest.mark.parametrize("cls", [
    AmbiguousOutcomeError, OrderRejectedError, MarketClosedError, StaleQuoteError,
])
def test_execution_errors_descend_from_investbot_error(cls):
    assert issubclass(cls, InvestbotError)


def test_ambiguous_is_not_a_rejection():
    """These must never be caught by the same handler: one is safe, one is not."""
    assert not issubclass(AmbiguousOutcomeError, OrderRejectedError)
    assert not issubclass(OrderRejectedError, AmbiguousOutcomeError)
