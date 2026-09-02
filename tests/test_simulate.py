from decimal import Decimal

import pandas as pd
import pytest

from investbot.errors import InvestbotError
from investbot.policy import AllocationPolicy, AssetClass
from investbot.rebalance import ALL_TRIGGERS, ANNUAL, NEVER, band
from investbot.simulate import compare, run

TWO_CLASS = AllocationPolicy(
    classes=(
        AssetClass("equity", Decimal("0.5"), ("AAA",)),
        AssetClass("bonds", Decimal("0.5"), ("BBB",)),
    ),
    registrations={}, cash_equivalents=frozenset(), cash_yields={},
    candidates=(), min_order_value=Decimal("1"),
)

ONE_CLASS = AllocationPolicy(
    classes=(AssetClass("equity", Decimal("1"), ("AAA",)),),
    registrations={}, cash_equivalents=frozenset(), cash_yields={},
    candidates=(), min_order_value=Decimal("1"),
)


def history(spec, start="2020-01-01"):
    n = len(next(iter(spec.values())))
    index = pd.date_range(start, periods=n, freq="B")
    return pd.DataFrame({k: pd.Series(v, index=index, dtype=float)
                         for k, v in spec.items()})


def test_flat_market_preserves_capital():
    h = history({"AAA": [10.0] * 50, "BBB": [10.0] * 50})
    result = run(h, TWO_CLASS, NEVER, initial_cash=Decimal("10000"))
    assert result.equity.iloc[-1] == pytest.approx(10000, rel=1e-6)


def test_single_fund_return_equals_its_adjusted_close_return_exactly():
    """THE expense-ratio guard.

    Yahoo adjusted close is already net of fees. If the simulator subtracts an
    expense ratio anywhere, or loses a fractional share, this drifts.
    """
    prices = [10.0 * (1.0003**i) for i in range(1000)]
    result = run(history({"AAA": prices}), ONE_CLASS, NEVER,
                 initial_cash=Decimal("10000"))
    assert result.equity.iloc[-1] / result.equity.iloc[0] == pytest.approx(
        prices[-1] / prices[0], rel=1e-9)


def test_no_lookahead_future_prices_cannot_change_past_equity():
    """THE point-in-time guard."""
    base = [10.0 + i * 0.1 for i in range(60)]
    calm = history({"AAA": base + [16.0] * 40, "BBB": [10.0] * 100})
    spike = history({"AAA": base + [999.0] * 40, "BBB": [10.0] * 100})
    a = run(calm, TWO_CLASS, band(Decimal("0.05")), initial_cash=Decimal("10000"))
    b = run(spike, TWO_CLASS, band(Decimal("0.05")), initial_cash=Decimal("10000"))
    shared = a.equity.index[:60]
    pd.testing.assert_series_equal(a.equity.loc[shared], b.equity.loc[shared],
                                   check_exact=False, rtol=1e-9)


def test_never_trigger_produces_no_fills_after_the_initial_investment():
    h = history({"AAA": [10.0, 20.0, 30.0] * 20, "BBB": [10.0] * 60})
    result = run(h, TWO_CLASS, NEVER, initial_cash=Decimal("10000"))
    assert [f for f in result.fills if f.date > result.equity.index[0].date()] == []


def test_rebalancing_produces_fills():
    h = history({"AAA": [10.0 * (1.01**i) for i in range(300)], "BBB": [10.0] * 300})
    assert len(run(h, TWO_CLASS, ANNUAL, initial_cash=Decimal("10000")).fills) > 1


def test_rebalancing_trades_more_than_buy_and_hold():
    h = history({"AAA": [10.0 * (1.01**i) for i in range(300)], "BBB": [10.0] * 300})
    never = run(h, TWO_CLASS, NEVER, initial_cash=Decimal("10000"))
    annual = run(h, TWO_CLASS, ANNUAL, initial_cash=Decimal("10000"))
    assert annual.traded_notional > never.traded_notional


def test_equity_curve_covers_every_history_date():
    h = history({"AAA": [10.0] * 40, "BBB": [10.0] * 40})
    assert len(run(h, TWO_CLASS, NEVER, initial_cash=Decimal("10000")).equity) == 40


def test_compare_runs_every_trigger():
    h = history({"AAA": [10.0 + i * 0.05 for i in range(300)], "BBB": [10.0] * 300})
    results = compare(h, TWO_CLASS, initial_cash=Decimal("10000"))
    assert {r.label for r in results} == set(ALL_TRIGGERS)


def test_compare_results_carry_metrics():
    h = history({"AAA": [10.0 + i * 0.05 for i in range(300)], "BBB": [10.0] * 300})
    for result in compare(h, TWO_CLASS, initial_cash=Decimal("10000")):
        assert "total_return" in result.metrics and "max_drawdown" in result.metrics


def test_falling_market_produces_a_drawdown():
    h = history({"AAA": [100.0 - i for i in range(60)], "BBB": [10.0] * 60})
    assert run(h, TWO_CLASS, NEVER, initial_cash=Decimal("10000")).metrics["max_drawdown"] < 0


def test_empty_history_raises():
    with pytest.raises(InvestbotError):
        run(pd.DataFrame(), TWO_CLASS, NEVER, initial_cash=Decimal("10000"))


def test_fills_use_decimal_quantities():
    h = history({"AAA": [10.0 * (1.01**i) for i in range(300)], "BBB": [10.0] * 300})
    for fill in run(h, TWO_CLASS, ANNUAL, initial_cash=Decimal("10000")).fills:
        assert isinstance(fill.quantity, Decimal)


def test_cash_is_never_negative():
    """A buy must never spend money the portfolio does not have."""
    h = history({"AAA": [10.0 * (1.02**i) for i in range(200)], "BBB": [10.0] * 200})
    result = run(h, TWO_CLASS, ALL_TRIGGERS["band_3"], initial_cash=Decimal("10000"))
    assert (result.equity >= 0).all()


def test_buy_and_hold_reports_zero_turnover():
    """Turnover must measure REBALANCING, not the initial deployment.

    Counting the initial investment makes buy-and-hold look like it trades,
    which defeats the comparison the backtest exists to make.
    """
    h = history({"AAA": [10.0 * (1.01**i) for i in range(300)], "BBB": [10.0] * 300})
    result = run(h, TWO_CLASS, NEVER, initial_cash=Decimal("10000"))
    assert result.metrics["turnover"] == pytest.approx(0.0)


def test_rebalancing_reports_nonzero_turnover():
    h = history({"AAA": [10.0 * (1.01**i) for i in range(300)], "BBB": [10.0] * 300})
    result = run(h, TWO_CLASS, ANNUAL, initial_cash=Decimal("10000"))
    assert result.metrics["turnover"] > 0


def test_traded_notional_still_includes_the_initial_deployment():
    """The total is still reported; only turnover excludes the setup trade."""
    h = history({"AAA": [10.0] * 50, "BBB": [10.0] * 50})
    result = run(h, TWO_CLASS, NEVER, initial_cash=Decimal("10000"))
    assert result.traded_notional == pytest.approx(10000, rel=1e-6)
    assert result.rebalance_notional == pytest.approx(0.0)
