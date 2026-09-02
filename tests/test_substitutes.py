import pandas as pd
import pytest

from investbot.funds import FundProfile
from investbot.substitutes import find

IDX = pd.date_range("2024-01-01", periods=400, freq="B")

# Correlation is measured on RETURNS, not prices. Two linear ramps have
# prices correlated at -1.0 but returns correlated at +0.98, because a rising
# ramp's percentage returns decay while a falling ramp's grow. So OPPOSITE is
# built by inverting each period's return, which is what actually matters.
_MOVES = [0.01 if i % 3 else -0.008 for i in range(399)]


def _compound(start, moves):
    prices, value = [start], start
    for move in moves:
        value *= 1 + move
        prices.append(value)
    return prices


BASE = _compound(100.0, _MOVES)
SAME = _compound(50.0, _MOVES)                      # identical returns
OPPOSITE = _compound(100.0, [-m for m in _MOVES])   # inverted returns


def closes(spec):
    return pd.DataFrame({k: pd.Series(v, index=IDX, dtype=float) for k, v in spec.items()})


def prof(symbol, expense, fossil):
    return FundProfile(symbol, expense, "Large Blend",
                       {"energy": fossil} if fossil is not None else {}, fossil)


def test_finds_a_cheaper_correlated_substitute():
    result = find("EXPENSIVE", closes=closes({"EXPENSIVE": BASE, "CHEAP": SAME}),
                  profiles_=[prof("EXPENSIVE", 0.95, 0.03), prof("CHEAP", 0.10, 0.02)],
                  position_value=10000.0, registration="roth")
    assert [s.symbol for s in result] == ["CHEAP"]
    assert result[0].correlation == pytest.approx(1.0, abs=1e-6)


def test_expense_delta_is_negative_when_cheaper():
    result = find("EXPENSIVE", closes=closes({"EXPENSIVE": BASE, "CHEAP": SAME}),
                  profiles_=[prof("EXPENSIVE", 0.95, 0.03), prof("CHEAP", 0.10, 0.02)],
                  position_value=10000.0, registration="roth")
    assert result[0].expense_delta == pytest.approx(-0.85)


def test_annual_saving_is_position_value_times_expense_delta():
    result = find("EXPENSIVE", closes=closes({"EXPENSIVE": BASE, "CHEAP": SAME}),
                  profiles_=[prof("EXPENSIVE", 0.95, 0.03), prof("CHEAP", 0.10, 0.02)],
                  position_value=10000.0, registration="roth")
    assert result[0].annual_saving == pytest.approx(85.0)


def test_anticorrelated_candidates_are_excluded():
    assert find("BASE", closes=closes({"BASE": BASE, "OPP": OPPOSITE}),
                profiles_=[prof("BASE", 0.95, 0.03), prof("OPP", 0.05, 0.0)],
                position_value=10000.0, registration="roth") == []


def test_more_expensive_candidates_are_excluded():
    assert find("CHEAP", closes=closes({"CHEAP": BASE, "PRICEY": SAME}),
                profiles_=[prof("CHEAP", 0.05, 0.03), prof("PRICEY", 0.80, 0.01)],
                position_value=10000.0, registration="roth") == []


def test_the_holding_itself_is_never_a_substitute():
    assert find("BASE", closes=closes({"BASE": BASE}),
                profiles_=[prof("BASE", 0.95, 0.03)],
                position_value=10000.0, registration="roth") == []


def test_insufficient_overlap_excludes_the_candidate():
    short = pd.date_range("2024-01-01", periods=30, freq="B")
    frame = pd.DataFrame({"BASE": pd.Series(BASE[:30], index=short, dtype=float),
                          "NEW": pd.Series(SAME[:30], index=short, dtype=float)})
    assert find("BASE", closes=frame,
                profiles_=[prof("BASE", 0.95, 0.03), prof("NEW", 0.05, 0.0)],
                position_value=10000.0, registration="roth") == []


def test_roth_reports_the_switch_as_free():
    result = find("EXPENSIVE", closes=closes({"EXPENSIVE": BASE, "CHEAP": SAME}),
                  profiles_=[prof("EXPENSIVE", 0.95, 0.03), prof("CHEAP", 0.10, 0.02)],
                  position_value=10000.0, registration="roth")
    assert "no taxable gain" in result[0].tax_note


def test_taxable_reports_that_tax_cost_is_not_modeled():
    result = find("EXPENSIVE", closes=closes({"EXPENSIVE": BASE, "CHEAP": SAME}),
                  profiles_=[prof("EXPENSIVE", 0.95, 0.03), prof("CHEAP", 0.10, 0.02)],
                  position_value=10000.0, registration="taxable")
    assert "not modeled" in result[0].tax_note.lower()


def test_results_are_ranked_by_annual_saving():
    mid = _compound(25.0, _MOVES)   # same returns, different price level
    result = find("EXPENSIVE",
                  closes=closes({"EXPENSIVE": BASE, "CHEAP": SAME, "MID": mid}),
                  profiles_=[prof("EXPENSIVE", 0.95, 0.03), prof("CHEAP", 0.10, 0.02),
                             prof("MID", 0.50, 0.02)],
                  position_value=10000.0, registration="roth")
    assert [s.symbol for s in result] == ["CHEAP", "MID"]


def test_unknown_expense_ratio_candidate_is_excluded():
    assert find("EXPENSIVE", closes=closes({"EXPENSIVE": BASE, "MYSTERY": SAME}),
                profiles_=[prof("EXPENSIVE", 0.95, 0.03),
                           FundProfile("MYSTERY", None, "", {}, None)],
                position_value=10000.0, registration="roth") == []


def test_fossil_delta_is_none_when_either_side_is_unknown():
    result = find("EXPENSIVE", closes=closes({"EXPENSIVE": BASE, "CHEAP": SAME}),
                  profiles_=[prof("EXPENSIVE", 0.95, None), prof("CHEAP", 0.10, 0.02)],
                  position_value=10000.0, registration="roth")
    assert result[0].fossil_delta is None


# --- holdings overlap -------------------------------------------------------
# Correlation says two funds BEHAVE alike. Overlap says whether they HOLD the
# same things, which is the question the wash-sale rule actually asks. A
# candidate can correlate at 1.0 and be a safe substitute or a wash sale, and
# only overlap tells those apart.
import datetime as dt

from investbot.edgar import FundHoldings, Holding


def _h(cusip, pct):
    return Holding(
        name=f"Issuer {cusip}", cusip=cusip, isin=None, lei=None,
        value_usd=100.0, pct_value=pct, asset_cat="EC", issuer_cat="CORP",
        country="US",
    )


def _fund(symbol, pairs):
    return FundHoldings(
        symbol=symbol, series_id=f"S_{symbol}",
        report_period=dt.date(2026, 6, 30),
        holdings=tuple(_h(c, p) for c, p in pairs),
    )


def _pair():
    return (
        closes({"EXPENSIVE": BASE, "CHEAP": SAME}),
        [prof("EXPENSIVE", 0.95, 0.03), prof("CHEAP", 0.10, 0.02)],
    )


def test_identical_holdings_report_full_overlap():
    frame, profiles_ = _pair()
    result = find(
        "EXPENSIVE", closes=frame, profiles_=profiles_,
        position_value=10000.0, registration="taxable",
        holdings={"EXPENSIVE": _fund("EXPENSIVE", [("111111101", 100.0)]),
                  "CHEAP": _fund("CHEAP", [("111111101", 100.0)])},
    )
    assert result[0].overlap == 1.0


def test_disjoint_holdings_report_no_overlap_despite_perfect_correlation():
    """The case correlation cannot see: same behaviour, different companies."""
    frame, profiles_ = _pair()
    result = find(
        "EXPENSIVE", closes=frame, profiles_=profiles_,
        position_value=10000.0, registration="taxable",
        holdings={"EXPENSIVE": _fund("EXPENSIVE", [("111111101", 100.0)]),
                  "CHEAP": _fund("CHEAP", [("222222101", 100.0)])},
    )
    assert result[0].correlation == pytest.approx(1.0, abs=1e-6)
    assert result[0].overlap == 0.0


def test_overlap_is_none_when_holdings_are_missing():
    """Unknown overlap is never presented as low overlap."""
    frame, profiles_ = _pair()
    result = find(
        "EXPENSIVE", closes=frame, profiles_=profiles_,
        position_value=10000.0, registration="taxable",
    )
    assert result[0].overlap is None


def test_overlap_is_none_when_only_one_side_resolves():
    frame, profiles_ = _pair()
    result = find(
        "EXPENSIVE", closes=frame, profiles_=profiles_,
        position_value=10000.0, registration="taxable",
        holdings={"EXPENSIVE": _fund("EXPENSIVE", [("111111101", 100.0)])},
    )
    assert result[0].overlap is None
