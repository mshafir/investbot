from datetime import date
from decimal import Decimal

import pytest

from investbot.errors import ParseError
from investbot.brokers.schwab.exports import (
    parse_positions_csv,
    parse_realized_csv,
    position_lots,
)
from investbot.tlh import realized_summary
from investbot.ledger import CONFIDENCE_EXACT, GRANULARITY_POSITION, LotCoverage

PRE = '"Positions for account Individual ...789 as of 03:12 PM ET, 2026/08/23"'
HDR = ('"Symbol","Description","% of Acct (% of Account)","Price",'
       '"Qty (Quantity)","Mkt Val (Market Value)","Cost Basis",'
       '"Day Chng $ (Day Change $)","Gain % (Gain/Loss %)","Gain $ (Gain/Loss $)",'
       '"Ratings","Reinvest?","Reinvest Capital Gains?","Asset Type",')
# Synthetic rows in the export's exact column layout. The numbers are round
# on purpose: real rows were here once, and a positions export's Total line
# is a whole portfolio in one row.
ICLN = ('"ICLN","ISHARES GLOBAL CLEAN ENERGY ETF","1.76%","17.59","1,000",'
        '"$17,590.00","$20,000.00","-$40.00","-12.05%","-$2,410.00","--","No",'
        '"N/A","ETFs & Closed End Funds",')
BGRN = ('"BGRN","ISHARES USD GREEN BOND ETF","4.69%","46.88","1,000.1234",'
        '"$46,885.79","$49,000.00","-$10.00","-4.31%","-$2,114.21","--","Yes",'
        '"N/A","ETFs & Closed End Funds",')
TOTAL = ('"Positions Total","","--","--","--","$1,000,000.00","$900,000.00",'
         '"$0.00","11.11%","$100,000.00","--","--","--","--",')
CASH = ('"Cash & Cash Investments","--","5.00%","--","--","$50,000.00","--",'
        '"$0.00","--","--","--","--","--","Cash and Money Market",')


def write(tmp_path, *lines):
    path = tmp_path / "positions.csv"
    path.write_text("\n".join((PRE, "", HDR, *lines)) + "\n")
    return path


def test_parses_a_position(tmp_path):
    (row,) = parse_positions_csv(write(tmp_path, ICLN))
    assert row.symbol == "ICLN"
    assert row.quantity == Decimal("1000")
    assert row.cost_basis == Decimal("20000.00")
    assert row.market_value == Decimal("17590.00")
    assert row.reinvesting is False


def test_reinvest_column_is_authoritative(tmp_path):
    """Better than inferring DRIP from transaction history: it reports the
    setting itself, including for holdings that have not distributed yet."""
    rows = {r.symbol: r for r in parse_positions_csv(write(tmp_path, ICLN, BGRN))}
    assert rows["BGRN"].reinvesting is True
    assert rows["ICLN"].reinvesting is False


def test_summary_rows_are_skipped(tmp_path):
    """'Positions Total' and 'Cash & Cash Investments' are not holdings."""
    rows = parse_positions_csv(write(tmp_path, ICLN, CASH, TOTAL))
    assert [r.symbol for r in rows] == ["ICLN"]


def test_unrecognised_columns_raise(tmp_path):
    path = tmp_path / "odd.csv"
    path.write_text('"Symbol","Qty (Quantity)"\n"ICLN","1"\n')
    with pytest.raises(ParseError, match="column"):
        parse_positions_csv(path)


def test_position_lots_carry_position_granularity(tmp_path):
    """Exact basis, but for the whole position: no open date, so no
    holding period and no specific-lot selection."""
    rows = parse_positions_csv(write(tmp_path, ICLN))
    (lot,) = position_lots(rows, account="6789")
    assert lot.confidence == CONFIDENCE_EXACT
    assert lot.granularity == GRANULARITY_POSITION
    assert lot.open_date is None
    assert lot.cost_per_share == Decimal("20000.00") / Decimal("1000")


def test_position_lots_skip_zero_quantity(tmp_path):
    line = ('"XX","NOTHING","0%","1.00","0","$0.00","$0.00","$0.00","0%",'
            '"$0.00","--","No","N/A","ETFs & Closed End Funds",')
    assert position_lots(parse_positions_csv(write(tmp_path, line)),
                         account="6789") == []


# -- realized gain/loss -------------------------------------------------

RPRE = ('"Realized Gain/Loss - Lot Details for ...789 as of Sun Aug 23 2026 '
        'from 01/01/2026 to 08/23/2026","",""')
RHDR = ('"Symbol","Name","Closed Date","Opened Date","Quantity",'
        '"Proceeds Per Share","Cost Per Share","Proceeds","Cost Basis (CB)",'
        '"Gain/Loss ($)","Gain/Loss (%)","Long Term Gain/Loss",'
        '"Short Term Gain/Loss","Term","Unadjusted Cost Basis","Wash Sale?",'
        '"Disallowed Loss"')
RLONG = ('"TLT","ISHARES 20+","05/04/2026","10/04/2022","200","$85.00",'
         '"$105.00","$17,000.00","$21,000.00","-$4,000.00","-19.0%",'
         '"-$4,000.00","","Long Term","$21,000.00","No",""')
RSHORT = ('"TLT","ISHARES 20+","05/04/2026","04/07/2026","2.5","$85.00",'
          '"$86.00","$212.50","$215.00","-$2.50","-1.2%","","-$2.50",'
          '"Short Term","$215.00","No",""')
RGAIN = ('"XYZ","SOMETHING","03/01/2026","01/04/2020","10","$50.00","$40.00",'
         '"$500.00","$400.00","$100.00","25%","$100.00","","Long Term",'
         '"$400.00","No",""')


def rwrite(tmp_path, *lines):
    path = tmp_path / "realized.csv"
    path.write_text("\n".join((RPRE, RHDR, *lines)) + "\n")
    return path


def test_parses_a_realized_lot(tmp_path):
    (row,) = parse_realized_csv(rwrite(tmp_path, RLONG))
    assert row.symbol == "TLT"
    assert row.closed_date == date(2026, 5, 4)
    assert row.opened_date == date(2022, 10, 4)
    assert row.gain_loss == Decimal("-4000.00")
    assert row.term == "long"


def test_realized_summary_splits_by_term(tmp_path):
    rows = parse_realized_csv(rwrite(tmp_path, RLONG, RSHORT, RGAIN))
    summary = realized_summary(rows)
    assert summary.long_term == Decimal("-3900.00")
    assert summary.short_term == Decimal("-2.50")
    assert summary.net == Decimal("-3902.50")


def test_realized_summary_reports_the_deductible_slice(tmp_path):
    """Net capital losses deduct against ordinary income at $3,000/year;
    the rest carries forward."""
    rows = parse_realized_csv(rwrite(tmp_path, RLONG))
    summary = realized_summary(rows)
    assert summary.deductible_this_year == Decimal("3000")
    assert summary.carryforward == Decimal("1000.00")


def test_a_net_gain_has_no_carryforward(tmp_path):
    rows = parse_realized_csv(rwrite(tmp_path, RGAIN))
    summary = realized_summary(rows)
    assert summary.net == Decimal("100.00")
    assert summary.deductible_this_year == Decimal("0")
    assert summary.carryforward == Decimal("0")


def test_position_lots_skip_symbols_already_covered_by_lot_detail(tmp_path):
    """A positions export restates the whole holding. Creating a
    position-level record for a symbol whose lots are already known would
    double its share count."""
    rows = parse_positions_csv(write(tmp_path, ICLN, BGRN))
    lots = position_lots(rows, account="6789",
                         covered={"ICLN": LotCoverage(Decimal("1000"), Decimal("20000"))})
    assert [lot.symbol for lot in lots] == ["BGRN"]


def test_partial_lot_coverage_emits_only_the_remainder(tmp_path):
    """200 of 1,000 shares is not coverage -- the other 800 still need
    basis, and only they do: the export's $20,000 less the lots' $3,000."""
    rows = parse_positions_csv(write(tmp_path, ICLN))
    (lot,) = position_lots(rows, account="6789",
                           covered={"ICLN": LotCoverage(Decimal("200"), Decimal("3000"))})
    assert lot.quantity == Decimal("800")
    assert lot.quantity * lot.cost_per_share == Decimal("17000")


def test_no_coverage_map_behaves_as_before(tmp_path):
    rows = parse_positions_csv(write(tmp_path, ICLN, BGRN))
    assert len(position_lots(rows, account="6789")) == 2


# Schwab splits a holding into sub-rows (e.g. a recent buy shown as "Non
# Marginable") and prints the basis of each as N/A. Seen on ETHO and SWVXX in
# a real export; the whole file used to be refused.
ETHO_A = ('"ETHO","AMPLIFY ETHO CLIMATE LEADERSHIP U.S. ETF","N/A","80.00","100",'
          '"$8,000.00","N/A","$0.00","30.00%","$3,000.00","--","No","N/A",'
          '"ETFs & Closed End Funds",')
ETHO_B = ('"ETHO","AMPLIFY ETHO CLIMATE LEADERSHIP U.S. ETF","N/A","80.00","900",'
          '"$72,000.00","$50,000.00","$0.00","30.00%","$3,000.00","--","No","N/A",'
          '"ETFs & Closed End Funds",')


def test_an_unknown_basis_skips_the_symbol_instead_of_refusing_the_file(tmp_path):
    rows = parse_positions_csv(write(tmp_path, ICLN, ETHO_A))
    assert [r.symbol for r in rows] == ["ICLN"]


def test_one_unknown_sub_row_drops_every_row_of_that_symbol(tmp_path):
    """Keeping the sub-row that has a basis would record 900 shares as the
    whole holding: a confidently wrong count. Unknown is never partial."""
    rows = parse_positions_csv(write(tmp_path, ETHO_B, ICLN, ETHO_A))
    assert [r.symbol for r in rows] == ["ICLN"]
