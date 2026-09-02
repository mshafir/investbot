import datetime as dt
from decimal import Decimal

import pytest

from investbot.market import TradableQuote
from investbot.orders import build, is_placeable_asset_type, limit_price_for, whole_shares
from investbot.risk import ProposedOrder

NOW = dt.datetime(2026, 8, 21, 15, 0, tzinfo=dt.timezone.utc)


def quote(bid="100.00", ask="100.10"):
    return TradableQuote("VTI", Decimal(bid), Decimal(ask), NOW)


def order(side="BUY", quantity="10.7", price="100.05", asset_type="EQUITY"):
    return ProposedOrder(symbol="VTI", side=side, quantity=Decimal(quantity),
                         estimated_price=Decimal(price), asset_type=asset_type)


def test_buy_prices_at_the_ask():
    assert limit_price_for("BUY", quote()) == Decimal("100.10")


def test_sell_prices_at_the_bid():
    assert limit_price_for("SELL", quote()) == Decimal("100.00")


def test_unknown_side_is_rejected():
    with pytest.raises(ValueError):
        limit_price_for("TELEPORT", quote())


def test_shares_round_down():
    assert whole_shares(Decimal("10.9")) == 10
    assert whole_shares(Decimal("10.0")) == 10


def test_fractional_under_one_share_rounds_to_zero():
    """Dropped by the caller rather than rounded up to one."""
    assert whole_shares(Decimal("0.94")) == 0


def test_equity_and_collective_investment_are_placeable():
    assert is_placeable_asset_type("EQUITY")
    assert is_placeable_asset_type("COLLECTIVE_INVESTMENT")


def test_mutual_funds_are_not_placeable():
    assert not is_placeable_asset_type("MUTUAL_FUND")


def test_unknown_asset_type_is_not_placeable():
    """Fail closed: an unrecognized type is never placed."""
    assert not is_placeable_asset_type("CRYPTO_FUTURE")


def test_build_produces_the_schwab_order_shape():
    assert build(order(), quote()).spec == {
        "session": "NORMAL",
        "duration": "DAY",
        "orderType": "LIMIT",
        "price": "100.10",
        "orderLegCollection": [{
            "instruction": "BUY",
            "quantity": 10,
            "instrument": {"assetType": "EQUITY", "symbol": "VTI"},
        }],
        "orderStrategyType": "SINGLE",
    }


def test_build_uses_the_ask_for_a_buy_not_the_estimated_price():
    """The estimate came from stale strategy state; the quote is authoritative."""
    assert build(order(price="99.00"), quote()).limit_price == Decimal("100.10")


def test_build_rounds_quantity_down_to_whole_shares():
    assert build(order(quantity="10.7"), quote()).shares == 10


def test_build_notional_uses_rounded_shares_and_limit_price():
    assert build(order(quantity="10.7"), quote()).notional == Decimal("1001.00")


def test_build_refuses_a_zero_share_order():
    with pytest.raises(ValueError, match="zero"):
        build(order(quantity="0.4"), quote())


def test_build_refuses_a_mutual_fund():
    with pytest.raises(ValueError, match="MUTUAL_FUND"):
        build(order(asset_type="MUTUAL_FUND"), quote())


def test_limit_price_is_serialized_as_a_string_not_a_float():
    """A float price would reintroduce binary rounding into an order."""
    assert isinstance(build(order(), quote()).spec["price"], str)


def test_sell_order_shape():
    placeable = build(order(side="SELL"), quote())
    assert placeable.spec["orderLegCollection"][0]["instruction"] == "SELL"
    assert placeable.spec["price"] == "100.00"


# --- explicit limit prices from the orders file --------------------------


def test_an_explicit_limit_overrides_the_marketable_price():
    placeable = build(order(side="BUY"), quote(), limit=Decimal("99.50"))
    assert placeable.limit_price == Decimal("99.50")
    assert placeable.spec["price"] == "99.50"


def test_omitting_the_limit_keeps_the_marketable_price():
    assert build(order(side="BUY"), quote()).limit_price == Decimal("100.10")


def test_an_explicit_limit_is_still_sent_as_a_limit_order():
    """There is no market-order path in this module and adding an explicit
    price must not create one."""
    assert build(order(), quote(), limit=Decimal("99.50")).spec["orderType"] == "LIMIT"


def test_a_buy_limit_above_the_ask_is_refused():
    """An explicit limit may only IMPROVE on the marketable price.

    Paying more than the current offer is strictly worse than crossing the
    spread, so a BUY limit above the ask is never what the author meant --
    it is a misplaced decimal. 542.00 instead of 54.20 is a 10x overpay
    that every other guard in the pipeline would wave through.
    """
    with pytest.raises(ValueError, match="above the ask"):
        build(order(side="BUY"), quote(), limit=Decimal("542.00"))


def test_a_sell_limit_below_the_bid_is_refused():
    with pytest.raises(ValueError, match="below the bid"):
        build(order(side="SELL"), quote(), limit=Decimal("5.42"))


def test_a_buy_limit_exactly_at_the_ask_is_allowed():
    """The boundary is the marketable price itself, which is permitted."""
    assert build(order(side="BUY"), quote(),
                 limit=Decimal("100.10")).limit_price == Decimal("100.10")


def test_a_sell_limit_exactly_at_the_bid_is_allowed():
    assert build(order(side="SELL"), quote(),
                 limit=Decimal("100.00")).limit_price == Decimal("100.00")
