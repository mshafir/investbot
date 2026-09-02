from datetime import date
from decimal import Decimal

import pytest

from investbot.errors import ParseError
from investbot.brokers.schwab.exports import parse_lot_details_csv
from investbot.ledger import CONFIDENCE_EXACT, GRANULARITY_LOT

TITLE = '"XLK Lot Details for  ...789 as of 03:24 PM ET, 08/23/2026","",""'
HDR = ('"Open Date","Quantity","Price","Cost/Share","Market Value",'
       '"Cost Basis","Gain/Loss ($)","Gain/Loss (%)","Holding Period"')
# Synthetic lots in the export's exact layout; real ones were here once.
SHORT = ('"05/05/2026","250","$183.00","$165.00","$45750.00","$41250.00",'
         '"$4500.00","10.91%","Short Term"')
LONG = ('"08/04/2025","200","$183.00","$130.00","$36600.00","$26000.00",'
        '"$10600.00","40.77%","Long Term"')
TOTAL = ('"Total","450","--","$149.444444444444","$82350.00","$67250.00",'
         '"$15100.00","22.45%","--"')


def write(tmp_path, *lines, title=TITLE):
    path = tmp_path / "Lot-Details.csv"
    path.write_text("\n".join((title, "", HDR, *lines)) + "\n")
    return path


def test_parses_a_lot(tmp_path):
    (lot,) = parse_lot_details_csv(write(tmp_path, SHORT), account="6789")
    assert lot.symbol == "XLK"
    assert lot.open_date == date(2026, 5, 5)
    assert lot.quantity == Decimal("250")
    assert lot.cost_per_share == Decimal("165.00")
    assert lot.confidence == CONFIDENCE_EXACT
    assert lot.granularity == GRANULARITY_LOT


def test_the_symbol_comes_from_the_title(tmp_path):
    """This export has no Symbol column at all -- the only place the ticker
    appears is the title line, so a generic filename tells you nothing."""
    (lot,) = parse_lot_details_csv(
        write(tmp_path, SHORT, title='"ICLN Lot Details for  ...789 as of x"'),
        account="6789",
    )
    assert lot.symbol == "ICLN"


def test_an_unreadable_title_raises_rather_than_guessing(tmp_path):
    """Mislabelling a lot with the wrong ticker would corrupt basis for two
    holdings at once."""
    with pytest.raises(ParseError, match="symbol"):
        parse_lot_details_csv(
            write(tmp_path, SHORT, title='"Lot Details","",""'), account="6789"
        )


def test_an_explicit_symbol_overrides_the_title(tmp_path):
    (lot,) = parse_lot_details_csv(
        write(tmp_path, SHORT), account="6789", symbol="VTI"
    )
    assert lot.symbol == "VTI"


def test_the_total_row_is_skipped(tmp_path):
    lots = parse_lot_details_csv(write(tmp_path, SHORT, LONG, TOTAL),
                                 account="6789")
    assert len(lots) == 2
    assert sum(lot.quantity for lot in lots) == Decimal("450")


def test_cost_per_share_keeps_full_precision(tmp_path):
    """Schwab prints 10 decimal places; rounding them re-introduces the
    error Decimal exists to avoid."""
    line = ('"08/20/2025","160","$183.00","$127.1234375","$29280.00",'
            '"$20339.75","$8940.25","43.95%","Long Term"')
    (lot,) = parse_lot_details_csv(write(tmp_path, line), account="6789")
    assert lot.cost_per_share == Decimal("127.1234375")
    assert lot.cost_basis == Decimal("20339.75")


def test_unrecognised_columns_raise(tmp_path):
    path = tmp_path / "odd.csv"
    path.write_text('"XLK Lot Details"\n\n"Open Date","Quantity"\n"05/05/2026","1"\n')
    with pytest.raises(ParseError, match="column"):
        parse_lot_details_csv(path, account="6789")


def test_the_stated_holding_period_agrees_with_the_open_date(tmp_path):
    """Cross-check against Schwab's own Term column: a disagreement would
    mean the date parsing is wrong."""
    from investbot.tlh import _holding_period

    lots = parse_lot_details_csv(write(tmp_path, SHORT, LONG), account="6789")
    as_of = date(2026, 8, 23)
    assert _holding_period(lots[0].open_date, as_of) == "short"
    assert _holding_period(lots[1].open_date, as_of) == "long"
