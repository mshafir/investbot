from decimal import Decimal
from types import SimpleNamespace

from investbot.cli import live_quantities
from investbot.models import Account, Balances, Instrument, Position


def position(symbol, quantity):
    return Position(
        instrument=Instrument(symbol=symbol, assetType="COLLECTIVE_INVESTMENT"),
        longQuantity=Decimal(quantity), shortQuantity=Decimal("0"),
        averagePrice=Decimal("100"),
        marketValue=Decimal(quantity) * Decimal("100"),
        currentDayProfitLoss=Decimal("0"), longOpenProfitLoss=Decimal("0"),
    )


def account(number, *positions):
    return Account(
        account_number=number, account_type="CASH",
        balances=Balances(cashBalance=Decimal("0"), liquidationValue=Decimal("1")),
        positions=list(positions),
    )


def test_a_symbol_held_in_two_accounts_is_summed():
    """Overwriting instead of summing made the ledger look wrong when it was
    right: a small Roth position vanished behind the large taxable one."""
    accounts = [account("111", position("SUSL", "50")),
                account("222", position("SUSL", "1000.1234"))]
    assert live_quantities(accounts) == {"SUSL": Decimal("1050.1234")}


def test_order_of_accounts_does_not_matter():
    a = account("111", position("SUSL", "50"))
    b = account("222", position("SUSL", "1000.1234"))
    assert live_quantities([a, b]) == live_quantities([b, a])


def test_distinct_symbols_are_kept_apart():
    accounts = [account("111", position("SUSL", "10"), position("ESGD", "20"))]
    assert live_quantities(accounts) == {"SUSL": Decimal("10"),
                                         "ESGD": Decimal("20")}


def test_zero_quantity_positions_are_excluded():
    accounts = [account("111", position("SUSL", "0"))]
    assert live_quantities(accounts) == {}
