"""N-PORT parsing. The fixture is a trimmed real filing: public data."""
import datetime as dt
from pathlib import Path

import pytest

from investbot.edgar import parse_nport
from investbot.errors import ParseError

FIXTURE = Path(__file__).parent / "fixtures" / "nport_sample.xml"


def _parse():
    return parse_nport(FIXTURE.read_text())


def test_parses_series_and_report_period():
    series_id, period, _ = _parse()
    assert series_id == "S000065418"
    assert period == dt.date(2026, 6, 30)


def test_extracts_every_holding():
    _, _, holdings = _parse()
    assert len(holdings) == 3
    assert [h.name for h in holdings] == [
        "Alpha Industries, Inc.",
        "Beta Holdings PLC",
        "Cash Collateral Sweep",
    ]


def test_extracts_identifiers_and_weights():
    _, _, holdings = _parse()
    alpha = holdings[0]
    assert alpha.lei == "54930005OUP720S5U385"
    assert alpha.cusip == "750236101"
    assert alpha.isin == "US7502361014"
    assert alpha.value_usd == 60000.0
    assert alpha.country == "US"
    assert alpha.asset_cat == "EC"
    assert alpha.issuer_cat == "CORP"


def test_pct_value_is_a_percentage_not_a_fraction():
    """Verified against a live filing: 1,426 holdings summed to 104.89.

    Dividing by 100 here, or assuming the column sums to 1, is wrong by
    two orders of magnitude.
    """
    _, _, holdings = _parse()
    assert holdings[0].pct_value == pytest.approx(6.3157894, rel=1e-6)


def test_missing_identifiers_are_none_never_empty_string():
    """A holding with no LEI must be distinguishable from one with a blank."""
    _, _, holdings = _parse()
    sweep = holdings[2]
    assert sweep.lei is None
    assert sweep.cusip is None
    assert sweep.country is None


def test_unparseable_document_raises():
    with pytest.raises(ParseError):
        parse_nport("<not-xml")


def test_document_without_holdings_raises():
    """An empty holdings list would read as a fund holding nothing."""
    with pytest.raises(ParseError):
        parse_nport(
            '<edgarSubmission xmlns="http://www.sec.gov/edgar/nport">'
            "<formData><genInfo><seriesId>S1</seriesId>"
            "<repPdDate>2026-06-30</repPdDate></genInfo></formData>"
            "</edgarSubmission>"
        )


PLACEHOLDER = """<edgarSubmission xmlns="http://www.sec.gov/edgar/nport">
<formData><genInfo><seriesId>S1</seriesId><repPdDate>2026-06-30</repPdDate></genInfo>
<invstOrSecs>
  <invstOrSec>
    <name>Oklo Inc</name><lei>N/A</lei><cusip>02156V109</cusip>
    <valUSD>100.00</valUSD><pctVal>1.0</pctVal>
  </invstOrSec>
  <invstOrSec>
    <name>Axon Enterprise, Inc.</name><lei>N/A</lei><cusip>05464C101</cusip>
    <valUSD>100.00</valUSD><pctVal>1.0</pctVal>
  </invstOrSec>
  <invstOrSec>
    <name>Placeholder Cusip Co</name><lei>N/A</lei><cusip>000000000</cusip>
    <valUSD>100.00</valUSD><pctVal>1.0</pctVal>
  </invstOrSec>
</invstOrSecs></formData></edgarSubmission>"""


def test_na_placeholder_identifiers_parse_as_missing():
    """N-PORT writes the literal string "N/A" for a missing LEI rather than
    omitting the element. Taken at face value, every issuer without an LEI
    collapses into one -- 42 unrelated companies did exactly that in a live
    SUSL filing, inflating its overlap with SUSC to 24%.
    """
    _, _, holdings = parse_nport(PLACEHOLDER)
    assert [h.lei for h in holdings] == [None, None, None]


def test_all_zero_cusip_parses_as_missing():
    """An all-zero CUSIP is a placeholder, not an issuer prefix."""
    _, _, holdings = parse_nport(PLACEHOLDER)
    assert holdings[2].cusip is None
    assert holdings[0].cusip == "02156V109"
