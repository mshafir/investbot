import datetime as dt
from decimal import Decimal

import pytest

from investbot.errors import InvestbotError
from investbot.models import Account, Balances, Instrument, Position
from investbot.policy import AllocationPolicy, AssetClass
from investbot.state import PortfolioState, state_from_account

TODAY = dt.date(2026, 8, 21)

POLICY = AllocationPolicy(
    classes=(
        AssetClass("equity", Decimal("0.6"), ("VTI", "SUSL")),
        AssetClass("bonds", Decimal("0.4"), ("BND",)),
    ),
    registrations={},
    cash_equivalents=frozenset(),
    cash_yields={},
    candidates=(),
    min_order_value=Decimal("50"),
)


def state(holdings, prices, cash="0"):
    return PortfolioState(
        as_of=TODAY,
        holdings={k: Decimal(v) for k, v in holdings.items()},
        prices={k: Decimal(v) for k, v in prices.items()},
        cash=Decimal(cash),
    )


def test_total_value_includes_cash():
    assert state({"VTI": "10"}, {"VTI": "100"}, cash="500").total_value() == Decimal("1500")


def test_total_value_of_empty_portfolio_is_cash():
    assert state({}, {}, cash="250").total_value() == Decimal("250")


def test_value_of_missing_symbol_is_zero():
    assert state({"VTI": "1"}, {"VTI": "10"}).value_of("BND") == Decimal("0")


def test_class_values_group_holdings():
    s = state({"VTI": "10", "SUSL": "5", "BND": "20"},
              {"VTI": "100", "SUSL": "200", "BND": "50"})
    values = s.class_values(POLICY)
    assert values["equity"] == Decimal("2000")
    assert values["bonds"] == Decimal("1000")


def test_class_weights_are_fractions_of_total_including_cash():
    weights = state({"VTI": "10"}, {"VTI": "100"}, cash="1000").class_weights(POLICY)
    assert weights["equity"] == Decimal("0.5")
    assert weights["bonds"] == Decimal("0")


def test_class_weights_of_empty_portfolio_are_zero_not_error():
    assert state({}, {}, cash="0").class_weights(POLICY) == {
        "equity": Decimal("0"), "bonds": Decimal("0")
    }


def test_symbols_outside_the_policy_are_excluded_from_classes():
    s = state({"VTI": "10", "GME": "100"}, {"VTI": "100", "GME": "10"})
    assert s.total_value() == Decimal("2000")
    assert s.class_values(POLICY)["equity"] == Decimal("1000")


def test_state_from_account_derives_price_from_market_value():
    account = Account(
        account_number="123456789",
        account_type="MARGIN",
        balances=Balances(cashBalance=Decimal("500"), liquidationValue=Decimal("1500")),
        positions=[
            Position(
                instrument=Instrument(symbol="VTI", assetType="COLLECTIVE_INVESTMENT"),
                longQuantity=Decimal("10"), shortQuantity=Decimal("0"),
                averagePrice=Decimal("90"), marketValue=Decimal("1000"),
                currentDayProfitLoss=Decimal("0"), longOpenProfitLoss=Decimal("0"),
            )
        ],
    )
    s = state_from_account(account, as_of=TODAY)
    assert s.holdings["VTI"] == Decimal("10")
    assert s.prices["VTI"] == Decimal("100")
    assert s.cash == Decimal("500")


def test_state_from_account_is_internally_consistent():
    """quantity * price must equal the marketValue Schwab reported."""
    account = Account(
        account_number="1", account_type="MARGIN",
        balances=Balances(cashBalance=Decimal("0")),
        positions=[
            Position(
                instrument=Instrument(symbol="X", assetType="EQUITY"),
                longQuantity=Decimal("1000.5"), shortQuantity=Decimal("0"),
                averagePrice=Decimal("50.1234567890"), marketValue=Decimal("80040.00"),
                currentDayProfitLoss=Decimal("0"), longOpenProfitLoss=Decimal("0"),
            )
        ],
    )
    assert state_from_account(account, as_of=TODAY).value_of("X") == Decimal("80040.00")


def test_state_from_account_skips_zero_quantity_positions():
    account = Account(
        account_number="1", account_type="CASH",
        balances=Balances(cashBalance=Decimal("100")),
        positions=[
            Position(
                instrument=Instrument(symbol="X", assetType="EQUITY"),
                longQuantity=Decimal("0"), shortQuantity=Decimal("0"),
                averagePrice=Decimal("0"), marketValue=Decimal("0"),
                currentDayProfitLoss=Decimal("0"), longOpenProfitLoss=Decimal("0"),
            )
        ],
    )
    assert "X" not in state_from_account(account, as_of=TODAY).holdings


CASH_POLICY = AllocationPolicy(
    classes=(
        AssetClass("equity", Decimal("0.8"), ("VTI",)),
        AssetClass("cash", Decimal("0.2"), ("MMF",)),
    ),
    registrations={},
    cash_equivalents=frozenset({"MMF"}),
    cash_yields={"MMF": 0.04},
    candidates=(),
    min_order_value=Decimal("50"),
)


def test_settled_cash_counts_toward_the_cash_class():
    """Cash sitting in the account IS cash exposure, not unallocated."""
    s = state({"VTI": "80"}, {"VTI": "10"}, cash="200")
    assert s.class_values(CASH_POLICY)["cash"] == Decimal("200")


def test_settled_cash_and_money_market_are_summed():
    s = state({"VTI": "80", "MMF": "100"}, {"VTI": "10", "MMF": "1"}, cash="100")
    assert s.class_values(CASH_POLICY)["cash"] == Decimal("200")


def test_class_weights_sum_to_one_when_everything_is_mapped():
    """Otherwise every class reads underweight and drift inverts."""
    s = state({"VTI": "80"}, {"VTI": "10"}, cash="200")
    assert sum(s.class_weights(CASH_POLICY).values()) == Decimal("1")


def test_cash_class_weight_reflects_true_cash_exposure():
    s = state({"VTI": "80"}, {"VTI": "10"}, cash="200")
    assert s.class_weights(CASH_POLICY)["cash"] == Decimal("0.2")


def test_without_a_cash_class_settled_cash_stays_unallocated():
    """No cash class declared means no place to put it; do not invent one."""
    s = state({"VTI": "80"}, {"VTI": "10"}, cash="200")
    assert sum(s.class_values(POLICY).values()) == Decimal("800")


def _state():
    return PortfolioState(
        as_of=dt.date(2026, 8, 24),
        holdings={"ICLN": Decimal("1000"), "SUSL": Decimal("100")},
        prices={"ICLN": Decimal("17.50"), "SUSL": Decimal("137.00")},
        cash=Decimal("1000"),
    )


def test_after_reduces_the_holding_and_credits_the_cash():
    after = _state().after({"ICLN": Decimal("-640")})
    assert after.holdings["ICLN"] == Decimal("360")
    assert after.cash == Decimal("1000") + Decimal("640") * Decimal("17.50")


def test_a_sale_does_not_change_total_value():
    """Selling changes what the portfolio is made of, never what it is
    worth. If this drifts, the post-harvest rebalance is sizing against a
    portfolio that does not exist."""
    before = _state()
    after = before.after({"ICLN": Decimal("-640")})
    assert after.total_value() == before.total_value()


def test_selling_the_whole_position_drops_the_symbol():
    """A zero-quantity holding lingering in state reads as a position that
    is merely tiny, and rebalancing will try to trade it."""
    after = _state().after({"ICLN": Decimal("-1000")})
    assert "ICLN" not in after.holdings


def test_selling_more_than_held_raises():
    with pytest.raises(InvestbotError, match="more"):
        _state().after({"ICLN": Decimal("-2000")})


def test_buying_debits_cash_and_adds_shares():
    after = _state().after({"SUSL": Decimal("2")})
    assert after.holdings["SUSL"] == Decimal("102")
    assert after.cash == Decimal("1000") - Decimal("274")


def test_an_unknown_symbol_needs_a_price():
    with pytest.raises(InvestbotError, match="price"):
        _state().after({"VTI": Decimal("10")})


def test_the_original_state_is_untouched():
    before = _state()
    before.after({"ICLN": Decimal("-640")})
    assert before.holdings["ICLN"] == Decimal("1000")
    assert before.cash == Decimal("1000")


def test_no_deltas_returns_an_equivalent_state():
    before = _state()
    after = before.after({})
    assert after.holdings == before.holdings
    assert after.cash == before.cash
