import json
from decimal import Decimal
from pathlib import Path

import pytest

from investbot.errors import ParseError
from investbot.brokers.schwab.parse import (
    parse_account_numbers,
    parse_accounts,
    parse_quotes,
)
from investbot.models import (
    Account,
    Instrument,
    Position,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(), parse_float=Decimal)


def test_parses_real_accounts_fixture():
    accounts = parse_accounts(load_fixture("accounts_with_positions"))
    assert accounts
    assert all(isinstance(a, Account) for a in accounts)


def test_all_money_fields_are_decimal():
    for account in parse_accounts(load_fixture("accounts_with_positions")):
        assert isinstance(account.balances.liquidation_value, Decimal)
        for position in account.positions:
            assert isinstance(position.market_value, Decimal)
            assert isinstance(position.average_price, Decimal)


def test_parses_schwab_real_asset_types():
    """Schwab returns COLLECTIVE_INVESTMENT / FIXED_INCOME / MUTUAL_FUND."""
    accounts = parse_accounts(load_fixture("accounts_with_positions"))
    seen = {p.instrument.asset_type for a in accounts for p in a.positions}
    assert "COLLECTIVE_INVESTMENT" in seen
    assert seen <= {
        "EQUITY", "COLLECTIVE_INVESTMENT", "FIXED_INCOME",
        "MUTUAL_FUND", "OPTION", "CASH_EQUIVALENT", "CURRENCY", "INDEX",
    }


def test_account_with_no_positions_parses_to_empty_list():
    accounts = parse_accounts(load_fixture("accounts_with_positions"))
    empty = [a for a in accounts if not a.positions]
    assert empty, "fixture should contain an account with no positions"
    assert empty[0].positions == []


def test_position_quantity_is_signed_net():
    """Long minus short, so a short position reads negative."""
    short = Position(
        instrument=Instrument(symbol="X", assetType="EQUITY"),
        longQuantity=Decimal("0"),
        shortQuantity=Decimal("5"),
        averagePrice=Decimal("10"),
        marketValue=Decimal("-50"),
        currentDayProfitLoss=Decimal("0"),
        longOpenProfitLoss=Decimal("0"),
    )
    assert short.quantity == Decimal("-5")


def test_unrealized_pl_is_market_value_minus_cost_basis():
    p = Position(
        instrument=Instrument(symbol="X", assetType="EQUITY"),
        longQuantity=Decimal("10"),
        shortQuantity=Decimal("0"),
        averagePrice=Decimal("100"),
        marketValue=Decimal("1200"),
        currentDayProfitLoss=Decimal("0"),
        longOpenProfitLoss=Decimal("0"),
    )
    assert p.cost_basis == Decimal("1000")
    assert p.unrealized_pl == Decimal("200")


def test_account_number_is_redacted_for_display():
    accounts = parse_accounts(load_fixture("accounts_with_positions"))
    assert accounts[0].display_number.startswith("****")


def test_parses_account_numbers_fixture():
    refs = parse_account_numbers(load_fixture("account_numbers"))
    assert refs
    assert all(r.hash_value for r in refs)


def test_parses_quotes_fixture():
    quotes = parse_quotes(load_fixture("quotes"))
    assert quotes
    assert all(isinstance(q.last_price, Decimal) for q in quotes)


def test_quotes_ignores_error_entries():
    """Schwab returns an 'errors' entry for unquotable symbols."""
    payload = {
        "AAA": {"quote": {"lastPrice": Decimal("10")}},
        "errors": {"invalidSymbols": ["BBB"]},
    }
    quotes = parse_quotes(payload)
    assert [q.symbol for q in quotes] == ["AAA"]


def test_malformed_payload_fails_closed():
    with pytest.raises(ParseError):
        parse_accounts([{"unexpected": "shape"}])


def test_malformed_quotes_fail_closed():
    with pytest.raises(ParseError):
        parse_quotes("not a mapping")


def test_account_ref_exposes_a_redacted_display_number():
    """AccountRef had no safe accessor, so callers reached for the raw number."""
    from investbot.models import AccountRef

    ref = AccountRef(accountNumber="53986789", hashValue="ABCDEF0123456789")
    assert ref.display_number == "****6789"
    assert ref.display_hash == "****6789"


def test_fixed_income_cost_basis_is_refused_not_guessed():
    """Schwab reports bond quantity in $1,000 units but averagePrice per
    $100 of face, so quantity * averagePrice understates basis by ~10x.
    Verified against the web export: the API implied roughly $10,500 of
    basis on a note whose real basis was roughly $105,000. A number that
    wrong is worse than no number."""
    p = Position(
        instrument=Instrument(symbol="91282CMM0", assetType="FIXED_INCOME"),
        longQuantity=Decimal("100"), shortQuantity=Decimal("0"),
        averagePrice=Decimal("105.00"), marketValue=Decimal("99500.00"),
        currentDayProfitLoss=Decimal("0"), longOpenProfitLoss=Decimal("0"),
    )
    assert p.cost_basis is None
    assert p.unrealized_pl is None


def test_equity_cost_basis_is_unaffected():
    p = Position(
        instrument=Instrument(symbol="VTI", assetType="COLLECTIVE_INVESTMENT"),
        longQuantity=Decimal("100"), shortQuantity=Decimal("0"),
        averagePrice=Decimal("10"), marketValue=Decimal("1200"),
        currentDayProfitLoss=Decimal("0"), longOpenProfitLoss=Decimal("0"),
    )
    assert p.cost_basis == Decimal("1000")
    assert p.unrealized_pl == Decimal("200")
