from decimal import Decimal

from investbot.analytics import (
    allocation_by_asset_type,
    allocation_by_symbol,
    cash_drag,
    concentration,
    largest_movers,
    total_market_value,
)
from investbot.models import Account, Balances, Instrument, Position


def pos(symbol, value, asset_type="EQUITY", day_pl="0", qty="1"):
    return Position(
        instrument=Instrument(symbol=symbol, assetType=asset_type),
        longQuantity=Decimal(qty),
        shortQuantity=Decimal("0"),
        averagePrice=Decimal("1"),
        marketValue=Decimal(value),
        currentDayProfitLoss=Decimal(day_pl),
        longOpenProfitLoss=Decimal("0"),
    )


def acct(cash="0", liq="0", positions=None):
    return Account(
        account_number="123456789",
        account_type="MARGIN",
        balances=Balances(cashBalance=Decimal(cash), liquidationValue=Decimal(liq)),
        positions=positions or [],
    )


def test_total_market_value_sums_positions():
    assert total_market_value([pos("A", "100"), pos("B", "50")]) == Decimal("150")


def test_total_market_value_of_empty_is_zero():
    assert total_market_value([]) == Decimal("0")


def test_allocation_by_symbol_returns_fractions():
    alloc = allocation_by_symbol([pos("A", "75"), pos("B", "25")])
    assert alloc["A"] == Decimal("0.75")
    assert alloc["B"] == Decimal("0.25")


def test_allocation_sums_duplicate_symbols():
    alloc = allocation_by_symbol([pos("A", "50"), pos("A", "50")])
    assert alloc["A"] == Decimal("1")


def test_allocation_of_empty_is_empty_dict():
    assert allocation_by_symbol([]) == {}


def test_allocation_with_zero_total_does_not_divide_by_zero():
    assert allocation_by_symbol([pos("A", "0")]) == {"A": Decimal("0")}


def test_allocation_by_asset_type_groups_correctly():
    alloc = allocation_by_asset_type(
        [pos("A", "50"), pos("B", "25", asset_type="OPTION"), pos("C", "25")]
    )
    assert alloc["EQUITY"] == Decimal("0.75")
    assert alloc["OPTION"] == Decimal("0.25")


def test_allocation_handles_schwab_real_asset_types():
    alloc = allocation_by_asset_type(
        [
            pos("A", "50", asset_type="COLLECTIVE_INVESTMENT"),
            pos("B", "50", asset_type="FIXED_INCOME"),
        ]
    )
    assert alloc["COLLECTIVE_INVESTMENT"] == Decimal("0.5")
    assert alloc["FIXED_INCOME"] == Decimal("0.5")


def test_concentration_is_share_held_by_top_n():
    positions = [pos("A", "50"), pos("B", "30"), pos("C", "20")]
    assert concentration(positions, top_n=2) == Decimal("0.8")


def test_concentration_of_empty_is_zero():
    assert concentration([]) == Decimal("0")


def test_concentration_top_n_larger_than_portfolio_is_one():
    assert concentration([pos("A", "10")], top_n=5) == Decimal("1")


def test_largest_movers_sorted_by_absolute_day_pl():
    positions = [pos("A", "10", day_pl="-90"), pos("B", "10", day_pl="40")]
    movers = largest_movers(positions, limit=2)
    assert [m.symbol for m in movers] == ["A", "B"]


def test_largest_movers_respects_limit():
    positions = [pos(s, "10", day_pl=str(i)) for i, s in enumerate("ABCDEFG")]
    assert len(largest_movers(positions, limit=3)) == 3


def test_cash_drag_is_cash_over_liquidation_value():
    assert cash_drag(acct(cash="25", liq="100")) == Decimal("0.25")


def test_cash_drag_with_zero_liquidation_value_is_zero():
    assert cash_drag(acct(cash="0", liq="0")) == Decimal("0")


def test_negative_cash_balance_yields_negative_drag():
    assert cash_drag(acct(cash="-50", liq="100")) == Decimal("-0.5")


def test_analytics_run_against_the_real_fixture():
    """End-to-end sanity: every function works on a real captured portfolio."""
    import json
    from decimal import Decimal as D
    from pathlib import Path

    from investbot.brokers.schwab.parse import parse_accounts

    payload = json.loads(
        (Path(__file__).parent / "fixtures" / "accounts_with_positions.json").read_text(),
        parse_float=D,
    )
    for account in parse_accounts(payload):
        alloc = allocation_by_symbol(account.positions)
        if account.positions:
            assert sum(alloc.values()) == D("1") or total_market_value(
                account.positions
            ) == D("0")
        assert concentration(account.positions) <= D("1")
        assert isinstance(cash_drag(account), D)
