"""Portfolio-level aggregation. Weights are synthetic, never the real book."""
import datetime as dt

import pytest

from investbot.edgar import FundHoldings, Holding
from investbot.lookthrough import build


def holding(name, *, cusip=None, pct=1.0, country="US"):
    return Holding(
        name=name, cusip=cusip, isin=None, lei=None, value_usd=100.0,
        pct_value=pct, asset_cat="EC", issuer_cat="CORP", country=country,
    )


def fund(symbol, holdings, period=dt.date(2026, 6, 30)):
    return FundHoldings(
        symbol=symbol, series_id=f"S_{symbol}", report_period=period,
        holdings=tuple(holdings),
    )


def test_issuer_weight_multiplies_fund_weight_by_holding_weight():
    result = build(
        {"A": 0.5, "B": 0.5},
        {
            "A": fund("A", [holding("Alpha", cusip="111111101", pct=100.0)]),
            "B": fund("B", [holding("Alpha", cusip="111111101", pct=50.0),
                            holding("Beta", cusip="222222101", pct=50.0)]),
        },
    )
    assert result.issuers["CUSIP6:111111"] == pytest.approx(0.75)
    assert result.issuers["CUSIP6:222222"] == pytest.approx(0.25)


def test_issuers_are_ordered_largest_first():
    result = build(
        {"A": 1.0},
        {"A": fund("A", [holding("Small", cusip="111111101", pct=10.0),
                         holding("Big", cusip="222222101", pct=90.0)])},
    )
    assert list(result.issuers) == ["CUSIP6:222222", "CUSIP6:111111"]


def test_contributors_name_every_fund_holding_an_issuer():
    result = build(
        {"A": 0.5, "B": 0.5},
        {
            "A": fund("A", [holding("Alpha", cusip="111111101", pct=100.0)]),
            "B": fund("B", [holding("Alpha", cusip="111111101", pct=100.0)]),
        },
    )
    assert result.contributors["CUSIP6:111111"] == ("A", "B")


def test_labels_carry_a_human_readable_issuer_name():
    result = build(
        {"A": 1.0},
        {"A": fund("A", [holding("Alpha Industries, Inc.", cusip="111111101")])},
    )
    assert result.labels["CUSIP6:111111"] == "Alpha Industries, Inc."


def test_effective_n_of_an_equal_weighted_book_is_the_issuer_count():
    result = build(
        {"A": 1.0},
        {"A": fund("A", [holding("A1", cusip="111111101", pct=25.0),
                         holding("A2", cusip="222222101", pct=25.0),
                         holding("A3", cusip="333333101", pct=25.0),
                         holding("A4", cusip="444444101", pct=25.0)])},
    )
    assert result.effective_n() == pytest.approx(4.0)


def test_unresolved_symbol_lowers_coverage_and_is_named_with_its_reason():
    result = build(
        {"A": 0.6, "ETHO": 0.4},
        {"A": fund("A", [holding("Alpha", cusip="111111101", pct=100.0)])},
        reasons={"ETHO": "not listed in the SEC fund ticker index"},
    )
    assert result.report.resolved_fraction == pytest.approx(0.6)
    assert result.report.unresolved == (
        ("ETHO", "not listed in the SEC fund ticker index"),
    )


def test_unresolved_symbol_without_a_stated_reason_still_reports_one():
    result = build({"A": 1.0}, {})
    assert result.report.unresolved[0][0] == "A"
    assert result.report.unresolved[0][1]


def test_single_asset_trusts_are_resolved_not_gaps():
    """GLDM holds gold. That is a fact about the instrument, not an estimate."""
    result = build(
        {"A": 0.5, "GLDM": 0.5},
        {"A": fund("A", [holding("Alpha", cusip="111111101", pct=100.0)])},
        single_asset={"GLDM": "Gold bullion"},
    )
    assert result.report.resolved_fraction == pytest.approx(1.0)
    assert result.report.unresolved == ()
    assert result.issuers["ASSET:Gold bullion"] == pytest.approx(0.5)


def test_oldest_period_is_the_earliest_contributing_filing():
    """Blending a Q2 filing with a Q1 filing must be disclosed."""
    result = build(
        {"A": 0.5, "B": 0.5},
        {
            "A": fund("A", [holding("Alpha", cusip="111111101")],
                      period=dt.date(2026, 6, 30)),
            "B": fund("B", [holding("Beta", cusip="222222101")],
                      period=dt.date(2026, 3, 31)),
        },
    )
    assert result.report.oldest_period == dt.date(2026, 3, 31)


def test_weight_sums_report_the_raw_pct_val_total():
    """Real filings sum above 100; reporting it beats assuming it."""
    result = build(
        {"A": 1.0},
        {"A": fund("A", [holding("Alpha", cusip="111111101", pct=60.0),
                         holding("Beta", cusip="222222101", pct=45.0)])},
    )
    assert result.report.weight_sums["A"] == pytest.approx(105.0)


def test_unidentifiable_holdings_are_counted_not_silently_dropped():
    blank = Holding(
        name="", cusip=None, isin=None, lei=None, value_usd=1.0,
        pct_value=5.0, asset_cat=None, issuer_cat=None, country=None,
    )
    result = build(
        {"A": 1.0},
        {"A": fund("A", [holding("Alpha", cusip="111111101", pct=95.0), blank])},
    )
    assert result.report.unidentified["A"] == 1


def test_country_exposure_weights_by_portfolio_share():
    result = build(
        {"A": 1.0},
        {"A": fund("A", [holding("Alpha", cusip="111111101", pct=70.0,
                                 country="US"),
                         holding("Beta", cusip="222222101", pct=30.0,
                                 country="IE")])},
    )
    assert result.countries["US"] == pytest.approx(0.7)
    assert result.countries["IE"] == pytest.approx(0.3)


def test_country_coverage_excludes_holdings_with_no_country():
    result = build(
        {"A": 1.0},
        {"A": fund("A", [holding("Alpha", cusip="111111101", pct=60.0,
                                 country="US"),
                         holding("Beta", cusip="222222101", pct=40.0,
                                 country=None)])},
    )
    assert result.country_coverage == pytest.approx(0.6)
