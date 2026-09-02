"""Issuer identity and fund overlap. Pure functions, synthetic inputs."""
import datetime as dt

from investbot.edgar import FundHoldings, Holding
from investbot.lookthrough import (
    issuer_key,
    normalized_weights,
    overlap,
    overlap_matrix,
)


def holding(name, *, lei=None, cusip=None, pct=1.0, value=100.0, country="US"):
    return Holding(
        name=name, cusip=cusip, isin=None, lei=lei, value_usd=value,
        pct_value=pct, asset_cat="EC", issuer_cat="CORP", country=country,
    )


def fund(symbol, holdings):
    return FundHoldings(
        symbol=symbol, series_id=f"S_{symbol}",
        report_period=dt.date(2026, 6, 30), holdings=tuple(holdings),
    )


def test_lei_is_preferred_over_cusip():
    key = issuer_key(holding("Alpha", lei="LEI123", cusip="750236101"))
    assert key == "LEI:LEI123"


def test_cusip_falls_back_to_the_six_digit_issuer_prefix():
    """CUSIP's first six digits are the issuer; the rest is issue and check."""
    assert issuer_key(holding("Alpha", cusip="750236101")) == "CUSIP6:750236"


def test_two_issues_of_one_issuer_collapse_to_one_key():
    common = holding("Alpha Cl A", cusip="750236101")
    other = holding("Alpha Cl B", cusip="750236200")
    assert issuer_key(common) == issuer_key(other)


def test_name_is_the_last_resort_and_is_normalized():
    a = issuer_key(holding("Alpha Industries, Inc."))
    b = issuer_key(holding("ALPHA INDUSTRIES INC"))
    assert a == b == "NAME:ALPHA INDUSTRIES"


def test_holding_with_no_identifier_at_all_has_no_key():
    unnamed = Holding(
        name="", cusip=None, isin=None, lei=None, value_usd=1.0,
        pct_value=1.0, asset_cat=None, issuer_cat=None, country=None,
    )
    assert issuer_key(unnamed) is None


def test_weights_are_normalized_within_the_fund():
    """pctVal sums to ~105 in real filings, so normalize rather than trust it."""
    f = fund("A", [holding("Alpha", cusip="111111101", pct=60.0),
                   holding("Beta", cusip="222222101", pct=45.0)])
    weights = normalized_weights(f)
    assert sum(weights.values()) == 1.0
    assert weights["CUSIP6:111111"] == 60.0 / 105.0


def test_overlap_with_itself_is_one():
    f = fund("A", [holding("Alpha", cusip="111111101", pct=50.0),
                   holding("Beta", cusip="222222101", pct=50.0)])
    assert overlap(f, f) == 1.0


def test_overlap_with_a_disjoint_fund_is_zero():
    a = fund("A", [holding("Alpha", cusip="111111101", pct=100.0)])
    b = fund("B", [holding("Beta", cusip="222222101", pct=100.0)])
    assert overlap(a, b) == 0.0


def test_overlap_is_the_sum_of_the_smaller_weight():
    a = fund("A", [holding("Alpha", cusip="111111101", pct=80.0),
                   holding("Beta", cusip="222222101", pct=20.0)])
    b = fund("B", [holding("Alpha", cusip="111111101", pct=30.0),
                   holding("Gamma", cusip="333333101", pct=70.0)])
    assert overlap(a, b) == 0.3


def test_overlap_is_symmetric():
    """min() is symmetric, so an asymmetric result means the join differs
    by direction -- which is a bug, not a property of the metric."""
    a = fund("A", [holding("Alpha", cusip="111111101", pct=80.0),
                   holding("Beta", cusip="222222101", pct=20.0)])
    b = fund("B", [holding("Alpha", cusip="111111101", pct=30.0),
                   holding("Gamma", cusip="333333101", pct=70.0)])
    assert overlap(a, b) == overlap(b, a)


def test_matrix_covers_every_unordered_pair_and_omits_self_pairs():
    funds = {
        "A": fund("A", [holding("Alpha", cusip="111111101", pct=100.0)]),
        "B": fund("B", [holding("Alpha", cusip="111111101", pct=100.0)]),
        "C": fund("C", [holding("Gamma", cusip="333333101", pct=100.0)]),
    }
    matrix = overlap_matrix(funds)
    assert set(matrix) == {("A", "B"), ("A", "C"), ("B", "C")}
    assert matrix[("A", "B")] == 1.0
    assert matrix[("A", "C")] == 0.0


def test_missing_identifiers_do_not_collapse_unrelated_issuers():
    """The regression that mattered: a placeholder LEI shared by 42
    companies made them one issuer and inflated every overlap using them."""
    a = holding("Oklo Inc", lei=None, cusip="02156V109")
    b = holding("Axon Enterprise, Inc.", lei=None, cusip="05464C101")
    assert issuer_key(a) != issuer_key(b)
