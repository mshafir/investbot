"""The orders file is the only way an order reaches Schwab.

It is read by a human before it is armed, so the parser's job is to refuse
anything ambiguous rather than to be accommodating. Every rejection here is
a mistake that would otherwise have been placed.
"""
from decimal import Decimal

import pytest

from investbot.orderfile import OrderRequest, load_orders, parse_orders


def test_parses_a_minimal_order():
    orders = parse_orders('[[order]]\nsymbol="VSGX"\nside="BUY"\nnotional="9000"\n')
    assert orders == [OrderRequest(symbol="VSGX", side="BUY",
                                   notional=Decimal("9000"))]


def test_notional_is_decimal_not_float():
    """Money is Decimal everywhere in this repo. A float notional would
    reintroduce binary rounding at the one place it costs real money."""
    order = parse_orders(
        '[[order]]\nsymbol="TIP"\nside="BUY"\nnotional="322.45"\n')[0]
    assert isinstance(order.notional, Decimal)
    assert order.notional == Decimal("322.45")


def test_a_toml_float_notional_is_refused():
    """TOML parses 322.45 as a Python float, and Decimal(float) is banned.
    Refusing is better than silently absorbing the representation error."""
    with pytest.raises(ValueError, match="quoted string"):
        parse_orders('[[order]]\nsymbol="TIP"\nside="BUY"\nnotional=322.45\n')


def test_an_integer_notional_is_accepted():
    """An int carries no representation error, so it needs no quoting."""
    order = parse_orders(
        '[[order]]\nsymbol="TIP"\nside="BUY"\nnotional=9000\n')[0]
    assert order.notional == Decimal("9000")


def test_optional_explicit_limit_is_parsed():
    order = parse_orders(
        '[[order]]\nsymbol="VSGX"\nside="BUY"\nnotional="9000"\nlimit="54.20"\n'
    )[0]
    assert order.limit == Decimal("54.20")


def test_limit_defaults_to_none_meaning_marketable():
    order = parse_orders(
        '[[order]]\nsymbol="VSGX"\nside="BUY"\nnotional="9000"\n')[0]
    assert order.limit is None


def test_a_float_limit_is_refused():
    with pytest.raises(ValueError, match="quoted string"):
        parse_orders(
            '[[order]]\nsymbol="V"\nside="BUY"\nnotional="1"\nlimit=54.20\n')


@pytest.mark.parametrize("side", ["buy", "Buy", "SHORT", "SELL_SHORT", ""])
def test_an_unrecognized_side_is_refused(side):
    """Case included: a lowercase 'buy' reaching the wire is a rejected
    order at best. Normalising it silently hides a typo in a file whose
    whole purpose is to be read carefully."""
    with pytest.raises(ValueError, match="side"):
        parse_orders(
            f'[[order]]\nsymbol="V"\nside="{side}"\nnotional="1"\n')


def test_an_unknown_key_is_refused():
    """A misspelled key would otherwise be silently ignored, and the order
    placed without the constraint the author thought they had written."""
    with pytest.raises(ValueError, match="unknown"):
        parse_orders(
            '[[order]]\nsymbol="V"\nside="BUY"\nnotional="1"\nlimt="54"\n')


@pytest.mark.parametrize("notional", ['"0"', '"-100"'])
def test_a_non_positive_notional_is_refused(notional):
    with pytest.raises(ValueError, match="positive"):
        parse_orders(
            f'[[order]]\nsymbol="V"\nside="BUY"\nnotional={notional}\n')


def test_a_non_positive_limit_is_refused():
    with pytest.raises(ValueError, match="positive"):
        parse_orders(
            '[[order]]\nsymbol="V"\nside="BUY"\nnotional="1"\nlimit="0"\n')


def test_a_missing_notional_is_refused():
    with pytest.raises(ValueError, match="notional"):
        parse_orders('[[order]]\nsymbol="V"\nside="BUY"\n')


def test_a_missing_symbol_is_refused():
    with pytest.raises(ValueError, match="symbol"):
        parse_orders('[[order]]\nside="BUY"\nnotional="1"\n')


def test_asset_type_defaults_to_equity():
    """Matches rebalance.propose, and the Schwab spec sends EQUITY for
    every listed instrument including ETFs."""
    order = parse_orders(
        '[[order]]\nsymbol="V"\nside="BUY"\nnotional="1"\n')[0]
    assert order.asset_type == "EQUITY"


def test_asset_type_can_be_declared_for_a_mutual_fund():
    """A mutual fund has no limit price and executes at next NAV. Declaring
    it routes the order to 'manual' instead of pricing it like an ETF."""
    order = parse_orders(
        '[[order]]\nsymbol="SWVXX"\nside="BUY"\nnotional="1"\n'
        'asset_type="MUTUAL_FUND"\n')[0]
    assert order.asset_type == "MUTUAL_FUND"


def test_reason_is_carried_through():
    """The file is a record of intent, not just instructions."""
    order = parse_orders(
        '[[order]]\nsymbol="V"\nside="BUY"\nnotional="1"\nreason="seed intl"\n')[0]
    assert order.reason == "seed intl"


def test_order_sequence_is_preserved():
    """--max-orders 1 places the FIRST order in the file, so file order is
    how the smallest proof-of-path order is chosen."""
    orders = parse_orders(
        '[[order]]\nsymbol="TIP"\nside="BUY"\nnotional="322"\n'
        '[[order]]\nsymbol="VSGX"\nside="BUY"\nnotional="9000"\n'
    )
    assert [o.symbol for o in orders] == ["TIP", "VSGX"]


def test_an_empty_file_yields_no_orders():
    assert parse_orders("") == []


def test_a_file_with_no_order_table_is_refused():
    """A file that parses but declares nothing is far more likely to be a
    typo'd key than a deliberate no-op."""
    with pytest.raises(ValueError, match="order"):
        parse_orders('symbol="V"\nside="BUY"\nnotional="1"\n')


def test_load_orders_reads_a_file(tmp_path):
    path = tmp_path / "orders.toml"
    path.write_text('[[order]]\nsymbol="VSGX"\nside="BUY"\nnotional="9000"\n')
    assert load_orders(path)[0].symbol == "VSGX"


# --- removing a table once its order has settled --------------------------

from investbot.orderfile import remove, remove_nearest  # noqa: E402

TWO = '''# header comment
[[order]]
symbol   = "TIP"
side     = "BUY"
notional = "322.45"
reason   = "proof"

# between
[[order]]
symbol   = "VSGX"
side     = "BUY"
notional = "9000"
# trailing
'''


def test_remove_deletes_only_the_matching_table(tmp_path):
    p = tmp_path / "o.toml"
    p.write_text(TWO)
    assert remove(p, symbol="TIP", side="BUY", notional=Decimal("322.45"))
    text = p.read_text()
    assert "# header comment" in text and "# between" in text and "# trailing" in text
    assert "TIP" not in text
    assert [o.symbol for o in parse_orders(text)] == ["VSGX"]


def test_remove_returns_false_when_nothing_matches(tmp_path):
    p = tmp_path / "o.toml"
    p.write_text(TWO)
    assert remove(p, symbol="GLDM", side="BUY", notional=Decimal("1")) is False
    assert p.read_text() == TWO


def test_remove_matches_on_all_three_fields(tmp_path):
    """Two TIP buys of different size are different orders."""
    p = tmp_path / "o.toml"
    p.write_text(TWO)
    assert remove(p, symbol="TIP", side="BUY", notional=Decimal("999")) is False
    assert remove(p, symbol="TIP", side="SELL", notional=Decimal("322.45")) is False


def test_remove_the_last_table_leaves_a_parseable_file(tmp_path):
    p = tmp_path / "o.toml"
    p.write_text(TWO)
    assert remove(p, symbol="VSGX", side="BUY", notional=Decimal("9000"))
    assert [o.symbol for o in parse_orders(p.read_text())] == ["TIP"]
    assert "# trailing" in p.read_text()


def test_remove_nearest_matches_the_notional_the_author_wrote(tmp_path):
    """The author wrote 9000; 108 shares at 82.85 is 8,947.80. One more
    share would have cost 82.85, so anything under that gap is this order."""
    p = tmp_path / "o.toml"
    p.write_text(TWO)
    assert remove_nearest(p, symbol="VSGX", side="BUY",
                          at_least=Decimal("8947.80"), within=Decimal("82.85"))
    assert [o.symbol for o in parse_orders(p.read_text())] == ["TIP"]


def test_remove_nearest_refuses_a_fill_too_small_for_the_table(tmp_path):
    """100 shares at 82.85 is 8,285; the 9000 table is not that order."""
    p = tmp_path / "o.toml"
    p.write_text(TWO)
    assert remove_nearest(p, symbol="VSGX", side="BUY",
                          at_least=Decimal("8285.00"), within=Decimal("82.85")) is False
    assert p.read_text() == TWO


def test_remove_nearest_refuses_a_notional_below_the_fill(tmp_path):
    """A table smaller than what was placed cannot be the one that placed it."""
    p = tmp_path / "o.toml"
    p.write_text(TWO)
    assert remove_nearest(p, symbol="TIP", side="BUY",
                          at_least=Decimal("400"), within=Decimal("106.83")) is False


# --- routing to an account -------------------------------------------------


def test_an_order_may_name_its_account_by_last_four():
    (order,) = parse_orders('[[order]]\nsymbol="SUSL"\nside="BUY"\nnotional="500"\naccount="4321"\n')
    assert order.account == "4321"


def test_account_defaults_to_none_meaning_the_default_account():
    assert parse_orders('[[order]]\nsymbol="SUSL"\nside="BUY"\nnotional="500"\n')[0].account is None


@pytest.mark.parametrize("value", ['"432"', '"43210"', '"12345678"', "4321", '"ROTH"'])
def test_an_account_that_is_not_four_digits_is_refused(value):
    """A full account number here would land in a file that gets read into
    transcripts; a name would route to nothing."""
    with pytest.raises(ValueError, match="account"):
        parse_orders(f'[[order]]\nsymbol="SUSL"\nside="BUY"\nnotional="500"\naccount={value}\n')
