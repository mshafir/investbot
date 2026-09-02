import pytest

from investbot.funds import (
    FOSSIL_PROXY_CAVEAT, profile, profiles, weighted_expense_ratio, weighted_fossil_proxy,
)

META = {
    "SUSL": {"symbol": "SUSL", "expense_ratio": 0.10, "category": "Large Blend",
             "sector_weights": {"energy": 0.0211, "utilities": 0.0096}},
    "XLK": {"symbol": "XLK", "expense_ratio": 0.08, "category": "Technology",
            "sector_weights": {"energy": 0.0, "utilities": 0.0}},
    "SWVXX": {"symbol": "SWVXX", "expense_ratio": None, "category": "Money Market",
              "sector_weights": {}},
}


def fake_fetch(symbol, **kwargs):
    return META[symbol]


def test_profile_carries_expense_and_category(tmp_path):
    p = profile("SUSL", cache_dir=tmp_path, fetch=fake_fetch)
    assert p.expense_ratio == 0.10 and p.category == "Large Blend"


def test_fossil_proxy_is_the_energy_sector_weight(tmp_path):
    assert profile("SUSL", cache_dir=tmp_path,
                   fetch=fake_fetch).fossil_proxy == pytest.approx(0.0211)


def test_fossil_proxy_is_none_when_no_sector_data(tmp_path):
    """None means unknown. Zero would claim a fossil-free fund."""
    assert profile("SWVXX", cache_dir=tmp_path, fetch=fake_fetch).fossil_proxy is None


def test_zero_energy_weight_is_zero_not_none(tmp_path):
    assert profile("XLK", cache_dir=tmp_path, fetch=fake_fetch).fossil_proxy == 0.0


def test_missing_expense_ratio_stays_none(tmp_path):
    assert profile("SWVXX", cache_dir=tmp_path, fetch=fake_fetch).expense_ratio is None


def test_profiles_returns_one_per_symbol(tmp_path):
    result = profiles(["SUSL", "XLK"], cache_dir=tmp_path, fetch=fake_fetch)
    assert [p.symbol for p in result] == ["SUSL", "XLK"]


def test_weighted_expense_ratio(tmp_path):
    ps = profiles(["SUSL", "XLK"], cache_dir=tmp_path, fetch=fake_fetch)
    assert weighted_expense_ratio({"SUSL": 0.5, "XLK": 0.5}, ps) == pytest.approx(0.09)


def test_weighted_expense_ignores_unknown_and_renormalizes(tmp_path):
    """SWVXX has no expense ratio; it must not be counted as free."""
    ps = profiles(["SUSL", "SWVXX"], cache_dir=tmp_path, fetch=fake_fetch)
    assert weighted_expense_ratio({"SUSL": 0.5, "SWVXX": 0.5}, ps) == pytest.approx(0.10)


def test_weighted_expense_of_all_unknown_is_none(tmp_path):
    ps = profiles(["SWVXX"], cache_dir=tmp_path, fetch=fake_fetch)
    assert weighted_expense_ratio({"SWVXX": 1.0}, ps) is None


def test_weighted_fossil_proxy(tmp_path):
    ps = profiles(["SUSL", "XLK"], cache_dir=tmp_path, fetch=fake_fetch)
    assert weighted_fossil_proxy({"SUSL": 0.5, "XLK": 0.5}, ps) == pytest.approx(0.01055)


def test_caveat_names_its_three_limitations():
    text = FOSSIL_PROXY_CAVEAT.lower()
    assert "proxy" in text and "utilities" in text and "reserves" in text


def test_sector_exposure_weights_each_fund(tmp_path):
    from investbot.funds import sector_exposure

    ps = profiles(["SUSL", "XLK"], cache_dir=tmp_path, fetch=fake_fetch)
    result = sector_exposure({"SUSL": 0.5, "XLK": 0.5}, ps)
    # SUSL energy 2.11% at half weight; XLK energy 0% at half weight.
    assert result.sectors["energy"] == pytest.approx(0.01055)


def test_sector_exposure_reports_coverage(tmp_path):
    """A number computed over 62% of a portfolio must say so."""
    from investbot.funds import sector_exposure

    ps = profiles(["SUSL", "SWVXX"], cache_dir=tmp_path, fetch=fake_fetch)
    result = sector_exposure({"SUSL": 0.6, "SWVXX": 0.4}, ps)
    assert result.coverage == pytest.approx(0.6)
    assert result.uncovered == ("SWVXX",)


def test_sector_exposure_of_fully_uncovered_portfolio(tmp_path):
    from investbot.funds import sector_exposure

    ps = profiles(["SWVXX"], cache_dir=tmp_path, fetch=fake_fetch)
    result = sector_exposure({"SWVXX": 1.0}, ps)
    assert result.sectors == {}
    assert result.coverage == pytest.approx(0.0)


def test_sector_exposure_share_of_covered_renormalizes(tmp_path):
    """Tech as a share of the equity sleeve, not of the whole portfolio."""
    from investbot.funds import sector_exposure

    ps = profiles(["SUSL", "SWVXX"], cache_dir=tmp_path, fetch=fake_fetch)
    result = sector_exposure({"SUSL": 0.5, "SWVXX": 0.5}, ps)
    # energy is 2.11% of SUSL, SUSL is half the portfolio -> 1.055% of total,
    # but 2.11% of the covered half.
    assert result.sectors["energy"] == pytest.approx(0.01055)
    assert result.share_of_covered("energy") == pytest.approx(0.0211)


def test_share_of_covered_with_no_coverage_is_zero(tmp_path):
    from investbot.funds import sector_exposure

    ps = profiles(["SWVXX"], cache_dir=tmp_path, fetch=fake_fetch)
    assert sector_exposure({"SWVXX": 1.0}, ps).share_of_covered("energy") == 0.0


def test_sector_exposure_ignores_symbols_with_no_profile(tmp_path):
    """An unmapped symbol must not silently count as zero-everything."""
    from investbot.funds import sector_exposure

    ps = profiles(["SUSL"], cache_dir=tmp_path, fetch=fake_fetch)
    result = sector_exposure({"SUSL": 0.5, "MYSTERY": 0.5}, ps)
    assert "MYSTERY" in result.uncovered
    assert result.coverage == pytest.approx(0.5)


def test_sectors_are_sorted_largest_first(tmp_path):
    from investbot.funds import sector_exposure

    ps = profiles(["SUSL"], cache_dir=tmp_path, fetch=fake_fetch)
    values = list(sector_exposure({"SUSL": 1.0}, ps).sectors.values())
    assert values == sorted(values, reverse=True)
