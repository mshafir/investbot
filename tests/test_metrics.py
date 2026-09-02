import numpy as np
import pandas as pd
import pytest

from investbot.metrics import (
    annualized_return, max_drawdown, summarize, total_return, turnover, volatility,
)


def curve(values, start="2026-01-01"):
    return pd.Series(values, index=pd.date_range(start, periods=len(values), freq="B"),
                     dtype=float)


def test_total_return_of_a_doubling():
    assert total_return(curve([100, 200])) == pytest.approx(1.0)


def test_total_return_of_a_flat_curve_is_zero():
    assert total_return(curve([100] * 10)) == pytest.approx(0.0)


def test_total_return_of_a_halving_is_negative():
    assert total_return(curve([100, 50])) == pytest.approx(-0.5)


def test_annualized_return_over_about_one_year():
    values = [100 * (1.10 ** (i / 251)) for i in range(252)]
    assert annualized_return(curve(values)) == pytest.approx(0.10, rel=0.05)


def test_flat_curve_has_zero_volatility():
    assert volatility(curve([100] * 50)) == pytest.approx(0.0)


def test_volatility_is_annualized():
    rng = np.random.default_rng(42)
    daily = rng.normal(0, 0.01, 2520)
    assert volatility(curve(100 * np.cumprod(1 + daily))) == pytest.approx(
        0.01 * np.sqrt(252), rel=0.1)


def test_max_drawdown_of_a_monotonic_rise_is_zero():
    assert max_drawdown(curve([100, 110, 120])) == pytest.approx(0.0)


def test_max_drawdown_is_the_worst_peak_to_trough():
    assert max_drawdown(curve([100, 200, 100, 150])) == pytest.approx(-0.5)


def test_max_drawdown_is_never_positive():
    assert max_drawdown(curve([100, 90, 95, 80, 120])) <= 0


def test_drawdown_measures_from_peak_not_from_start():
    assert max_drawdown(curve([100, 200, 150])) == pytest.approx(-0.25)


def test_zero_turnover_when_nothing_traded():
    assert turnover(0.0, curve([100] * 252)) == pytest.approx(0.0)


def test_turnover_is_notional_over_average_equity_per_year():
    assert turnover(100.0, curve([100] * 252)) == pytest.approx(1.0, rel=0.05)


def test_summarize_reports_every_metric():
    result = summarize(curve([100, 110, 105, 130]), traded_notional=50.0)
    assert set(result) >= {"total_return", "annualized_return", "volatility",
                           "max_drawdown", "turnover"}


def test_single_point_curve_does_not_crash():
    assert summarize(curve([100]), traded_notional=0.0)["total_return"] == pytest.approx(0.0)


def test_empty_curve_does_not_crash():
    assert summarize(pd.Series([], dtype=float), traded_notional=0.0)["total_return"] == 0.0
