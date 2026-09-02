from datetime import date
from decimal import Decimal

import pytest

from investbot.errors import ParseError
from investbot.brokers.schwab.exports import (
    derive_lots,
    infer_account,
    infer_account_from_file,
    parse_transactions_csv,
)
from investbot.ledger import CONFIDENCE_EXACT, CONFIDENCE_UNKNOWN

HEADER = '"Date","Action","Symbol","Description","Quantity","Price","Fees & Comm","Amount"'


def write(tmp_path, *lines, name="txns.csv"):
    path = tmp_path / name
    path.write_text("\n".join((HEADER, *lines)) + "\n")
    return path


BUY = '"05/05/2026","Buy","ICLN","ISHARES GLOBAL CLEAN ENERGY ETF","1,000","$20.00","","-$20000.00"'


def test_parses_a_buy(tmp_path):
    (row,) = parse_transactions_csv(write(tmp_path, BUY), account="6789")
    assert row.symbol == "ICLN"
    assert row.trade_date == date(2026, 5, 5)
    assert row.quantity == Decimal("1000")
    assert row.price == Decimal("20.00")
    assert row.amount == Decimal("-20000.00")
    assert row.account == "6789"


def test_as_of_dates_use_the_trade_date(tmp_path):
    line = ('"08/17/2026 as of 08/15/2026","Bond Interest","91282CMM0",'
            '"US TREASU NT","","","","$2500.00"')
    (row,) = parse_transactions_csv(write(tmp_path, line), account="6789")
    assert row.trade_date == date(2026, 8, 15)


def test_commas_and_currency_symbols_are_stripped(tmp_path):
    line = ('"05/15/2026","Full Redemption","91282CHB0","MATURED",'
            '"-10,000","","","$10000.00"')
    (row,) = parse_transactions_csv(write(tmp_path, line), account="6789")
    assert row.quantity == Decimal("-10000")
    assert row.amount == Decimal("10000.00")


def test_blank_money_fields_are_none_not_zero(tmp_path):
    """Zero would claim a $0 price was reported. None says nothing was."""
    line = ('"08/06/2026","Cash Dividend","TIP","ISHARES TIPS BOND ETF","","","","$235.32"')
    (row,) = parse_transactions_csv(write(tmp_path, line), account="6789")
    assert row.quantity is None and row.price is None
    assert row.amount == Decimal("235.32")


def test_money_is_never_parsed_through_float(tmp_path):
    line = ('"05/04/2026","Sell","TLT","ISHARES 20+ YEAR","500.5","$85.00","$1.21","$42541.29"')
    (row,) = parse_transactions_csv(write(tmp_path, line), account="6789")
    assert row.quantity == Decimal("500.5")
    assert row.fees == Decimal("1.21")


def test_unrecognised_columns_raise(tmp_path):
    """A silently mis-parsed cost basis is a wrong tax return."""
    path = tmp_path / "odd.csv"
    path.write_text('"Date","Action","Symbol","Cost"\n"05/05/2026","Buy","ICLN","$1"\n')
    with pytest.raises(ParseError, match="column"):
        parse_transactions_csv(path, account="6789")


def test_preamble_before_the_header_is_tolerated(tmp_path):
    path = tmp_path / "pre.csv"
    path.write_text('"Transactions for account XXX789"\n' + HEADER + "\n" + BUY + "\n")
    assert len(parse_transactions_csv(path, account="6789")) == 1


def test_a_file_with_no_header_raises(tmp_path):
    path = tmp_path / "junk.csv"
    path.write_text("hello\nworld\n")
    with pytest.raises(ParseError, match="header"):
        parse_transactions_csv(path, account="6789")


def test_infer_account_matches_a_masked_filename():
    assert infer_account("Individual_XXX789_Transactions.csv", {"6789", "4321"}) == "6789"


def test_infer_account_refuses_when_ambiguous():
    with pytest.raises(ParseError, match="ambiguous"):
        infer_account("Individual_XXX789_Transactions.csv", {"6789", "9789"})


def test_infer_account_refuses_when_nothing_matches():
    with pytest.raises(ParseError, match="no account"):
        infer_account("Individual_XXX111_Transactions.csv", {"6789"})


# -- lot derivation ----------------------------------------------------


def rows(tmp_path, *lines):
    return parse_transactions_csv(write(tmp_path, *lines), account="6789")


def test_a_single_buy_matching_the_live_position_is_exact(tmp_path):
    """This is the ICLN case: one lot, share count agrees with Schwab, so
    the basis is verified rather than guessed."""
    lots = derive_lots(rows(tmp_path, BUY), symbol="ICLN",
                       live_quantity=Decimal("1000"), account="6789")
    assert len(lots) == 1
    assert lots[0].confidence == CONFIDENCE_EXACT
    assert lots[0].cost_per_share == Decimal("20.00")
    assert lots[0].open_date == date(2026, 5, 5)


def test_partial_history_is_marked_unknown_not_estimated(tmp_path):
    """The file explains 250 of 450 XLK shares. Reporting a basis here
    would be confidently wrong."""
    line = '"05/05/2026","Buy","XLK","SPDR","250","$165.00","","-$41250.00"'
    lots = derive_lots(rows(tmp_path, line), symbol="XLK",
                       live_quantity=Decimal("450"), account="6789")
    assert all(lot.confidence == CONFIDENCE_UNKNOWN for lot in lots)


def test_reinvestments_become_their_own_lots(tmp_path):
    a = '"03/05/2026","Buy","BGRN","GREEN","1,000","$47.00","","-$47000.00"'
    b = '"08/06/2026","Reinvest Shares","BGRN","GREEN","5.0","$47.00","","-$235.00"'
    lots = derive_lots(rows(tmp_path, a, b), symbol="BGRN",
                       live_quantity=Decimal("1005.0"), account="6789")
    assert [lot.quantity for lot in lots] == [Decimal("1000"), Decimal("5.0")]
    assert all(lot.confidence == CONFIDENCE_EXACT for lot in lots)


def test_sells_consume_lots_fifo(tmp_path):
    a = '"03/05/2026","Buy","TLT","ISHARES","100","$90.00","","-$9000.00"'
    b = '"04/05/2026","Buy","TLT","ISHARES","100","$80.00","","-$8000.00"'
    c = '"05/04/2026","Sell","TLT","ISHARES","-150","$84.00","","$12600.00"'
    lots = derive_lots(rows(tmp_path, a, b, c), symbol="TLT",
                       live_quantity=Decimal("50"), account="6789")
    assert len(lots) == 1
    assert lots[0].quantity == Decimal("50")
    assert lots[0].cost_per_share == Decimal("80.00")
    assert lots[0].confidence == CONFIDENCE_EXACT


def test_a_symbol_with_no_acquisitions_yields_nothing(tmp_path):
    """TIP is held but never bought inside the window."""
    line = '"08/06/2026","Cash Dividend","TIP","TIPS","","","","$235.32"'
    assert derive_lots(rows(tmp_path, line), symbol="TIP",
                       live_quantity=Decimal("300"), account="6789") == []


def test_selling_more_than_the_file_explains_does_not_go_negative(tmp_path):
    a = '"03/05/2026","Buy","TLT","ISHARES","100","$90.00","","-$9000.00"'
    c = '"05/04/2026","Sell","TLT","ISHARES","-500.5","$85.00","","$42542.50"'
    lots = derive_lots(rows(tmp_path, a, c), symbol="TLT",
                       live_quantity=Decimal("0"), account="6789")
    assert lots == []


def test_infer_account_reads_a_dotted_mask():
    """Schwab masks inside file *contents* with dots ("...789") and inside
    filenames with X's. Both are the same fact."""
    assert infer_account("XLK Lot Details for  ...789 as of x", {"6789"}) == "6789"


def test_infer_account_ignores_ordinary_digit_runs():
    """A timestamp in a filename is not an account fragment."""
    with pytest.raises(ParseError, match="no masked account"):
        infer_account("Individual-Positions-2026-08-23-151233.csv", {"6789"})


def test_infer_account_from_file_falls_back_to_the_contents(tmp_path):
    path = tmp_path / "Lot-Details.csv"
    path.write_text('"XLK Lot Details for  ...789 as of x","",""\n')
    assert infer_account_from_file(path, {"6789", "4321"}) == "6789"


def test_infer_account_from_file_prefers_the_filename(tmp_path):
    path = tmp_path / "XXXX4321_export.csv"
    path.write_text('"XLK Lot Details for  ...789 as of x","",""\n')
    assert infer_account_from_file(path, {"6789", "4321"}) == "4321"


def test_infer_account_survives_slashes_in_a_title_line():
    """The lot-details title ends with a date, so basename-ing the text
    would cut the mask off the front."""
    title = '"XLK Lot Details for  ...789 as of 03:24 PM ET, 08/23/2026","",""'
    assert infer_account(title, {"6789"}) == "6789"
