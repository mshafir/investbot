from decimal import Decimal

import pandas as pd
import pytest

from investbot.errors import InvestbotError
from investbot.history import build_history, synthesize_cash_equivalent
from investbot.policy import AllocationPolicy, AssetClass


def policy(cash_equivalents=()):
    return AllocationPolicy(
        classes=(
            AssetClass("equity", Decimal("0.5"), ("AAA",)),
            AssetClass("cash", Decimal("0.5"), ("MMF",)),
        ),
        registrations={},
        cash_equivalents=frozenset(cash_equivalents),
        cash_yields={"MMF": 0.04} if cash_equivalents else {},
        candidates=(),
        min_order_value=Decimal("50"),
    )


def frame(spec):
    out = {}
    for symbol, (start, values) in spec.items():
        index = pd.date_range(start, periods=len(values), freq="B")
        out[symbol] = pd.Series(values, index=index, dtype=float)
    return pd.DataFrame(out)


def test_full_overlap_keeps_every_date():
    closes = frame({"AAA": ("2026-01-01", [1, 2, 3]), "BBB": ("2026-01-01", [4, 5, 6])})
    df, report = build_history(["AAA", "BBB"], policy=policy(), cash_yields={}, closes=closes)
    assert len(df) == 3
    assert report.truncated_by == ()


def test_short_history_truncates_to_common_window_and_reports_it():
    """NUKZ-style: one symbol starts late and must not silently distort."""
    closes = frame({"AAA": ("2026-01-01", [1, 2, 3, 4, 5]),
                    "LATE": ("2026-01-05", [9, 9, 9])})
    df, report = build_history(["AAA", "LATE"], policy=policy(), cash_yields={}, closes=closes)
    assert report.truncated_by == ("LATE",)
    assert df.index[0] == pd.Timestamp("2026-01-05")


def test_symbol_with_no_data_is_excluded_not_zero_filled():
    """Treasury CUSIPs return nothing. Zero return would be a lie."""
    closes = frame({"AAA": ("2026-01-01", [1.0, 2.0, 3.0])})
    closes["912810QY7"] = float("nan")
    df, report = build_history(["AAA", "912810QY7"], policy=policy(),
                               cash_yields={}, closes=closes)
    assert report.excluded == ("912810QY7",)
    assert "912810QY7" not in df.columns
    assert (df["AAA"] != 0).all()


def test_no_overlapping_window_at_all_raises():
    closes = frame({"AAA": ("2026-01-01", [1, 2]), "BBB": ("2027-01-01", [3, 4])})
    with pytest.raises(InvestbotError, match="overlap"):
        build_history(["AAA", "BBB"], policy=policy(), cash_yields={}, closes=closes)


def test_every_symbol_excluded_raises():
    closes = frame({"AAA": ("2026-01-01", [1.0, 2.0])})
    closes["AAA"] = float("nan")
    with pytest.raises(InvestbotError):
        build_history(["AAA"], policy=policy(), cash_yields={}, closes=closes)


def test_cash_equivalent_is_synthesized_not_taken_from_price():
    """SWVXX price is pinned at 1.00; its return is entirely distributions."""
    closes = frame({"AAA": ("2026-01-01", [1.0] * 10), "MMF": ("2026-01-01", [1.0] * 10)})
    df, _ = build_history(["AAA", "MMF"], policy=policy(cash_equivalents=["MMF"]),
                          cash_yields={"MMF": 0.04}, closes=closes)
    assert df["MMF"].iloc[-1] > df["MMF"].iloc[0]


def test_cash_equivalent_without_a_declared_yield_raises():
    closes = frame({"AAA": ("2026-01-01", [1.0] * 3), "MMF": ("2026-01-01", [1.0] * 3)})
    with pytest.raises(InvestbotError, match="yield"):
        build_history(["AAA", "MMF"], policy=policy(cash_equivalents=["MMF"]),
                      cash_yields={}, closes=closes)


def test_synthesized_cash_compounds_to_the_annual_yield():
    index = pd.date_range("2026-01-01", periods=253, freq="B")
    series = synthesize_cash_equivalent(index, 0.05)
    assert series.iloc[-1] / series.iloc[0] - 1 == pytest.approx(0.05, rel=0.02)


def test_synthesized_cash_never_declines():
    index = pd.date_range("2026-01-01", periods=50, freq="B")
    assert (synthesize_cash_equivalent(index, 0.04).diff().dropna() >= 0).all()


def test_history_is_sorted_ascending_by_date():
    closes = frame({"AAA": ("2026-01-01", [1, 2, 3])}).iloc[::-1]
    df, _ = build_history(["AAA"], policy=policy(), cash_yields={}, closes=closes)
    assert df.index.is_monotonic_increasing


def test_coverage_describe_mentions_exclusions():
    closes = frame({"AAA": ("2026-01-01", [1.0, 2.0, 3.0])})
    closes["GONE"] = float("nan")
    _, report = build_history(["AAA", "GONE"], policy=policy(), cash_yields={}, closes=closes)
    assert "GONE" in report.describe()
