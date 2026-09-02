import datetime as dt
from decimal import Decimal

from investbot.policy import AllocationPolicy, AssetClass
from investbot.rebalance import (
    ALL_TRIGGERS, ANNUAL, NEVER, QUARTERLY, band, drift, propose, should_rebalance,
)
from investbot.state import PortfolioState

POLICY = AllocationPolicy(
    classes=(
        AssetClass("equity", Decimal("0.6"), ("VTI", "SUSL")),
        AssetClass("bonds", Decimal("0.4"), ("BND",)),
    ),
    registrations={},
    cash_equivalents=frozenset(),
    cash_yields={},
    candidates=(),
    min_order_value=Decimal("50"),
)


def state(holdings, prices, cash="0", as_of=dt.date(2026, 6, 15)):
    return PortfolioState(
        as_of=as_of,
        holdings={k: Decimal(v) for k, v in holdings.items()},
        prices={k: Decimal(v) for k, v in prices.items()},
        cash=Decimal(cash),
    )


def test_on_target_portfolio_has_no_drift():
    d = drift(state({"VTI": "60", "BND": "40"}, {"VTI": "10", "BND": "10"}), POLICY)
    assert d["equity"] == Decimal("0") and d["bonds"] == Decimal("0")


def test_drift_is_signed_current_minus_target():
    d = drift(state({"VTI": "80", "BND": "20"}, {"VTI": "10", "BND": "10"}), POLICY)
    assert d["equity"] == Decimal("0.2")
    assert d["bonds"] == Decimal("-0.2")


def test_on_target_portfolio_proposes_nothing():
    assert propose(state({"VTI": "60", "BND": "40"}, {"VTI": "10", "BND": "10"}), POLICY) == []


def test_golden_case_one_asset_doubles():
    """60/40 of $1000. Equity doubles to $1200; total $1600.
    Targets: equity $960, bonds $640. Sell $240 equity, buy $240 bonds."""
    s = state({"VTI": "60", "BND": "40"}, {"VTI": "20", "BND": "10"})
    orders = {o.symbol: o for o in propose(s, POLICY)}
    assert orders["VTI"].side == "SELL"
    assert orders["VTI"].quantity * orders["VTI"].estimated_price == Decimal("240")
    assert orders["BND"].side == "BUY"
    assert orders["BND"].quantity * orders["BND"].estimated_price == Decimal("240")


def test_trades_within_a_class_are_pro_rata_to_existing_weights():
    """Equity is 75% VTI / 25% SUSL; a $240 sale splits 180/60."""
    s = state({"VTI": "45", "SUSL": "15", "BND": "40"},
              {"VTI": "20", "SUSL": "20", "BND": "10"})
    orders = {o.symbol: o for o in propose(s, POLICY)}
    assert orders["VTI"].quantity * orders["VTI"].estimated_price == Decimal("180")
    assert orders["SUSL"].quantity * orders["SUSL"].estimated_price == Decimal("60")


def test_empty_class_buys_its_primary_symbol():
    """Pro rata is undefined with no holdings, so the primary takes it all."""
    s = state({"BND": "100"}, {"BND": "10", "VTI": "50", "SUSL": "50"})
    orders = {o.symbol: o for o in propose(s, POLICY)}
    assert "VTI" in orders and "SUSL" not in orders
    assert orders["VTI"].side == "BUY"


def test_orders_below_min_value_are_dropped():
    s = state({"VTI": "6001", "BND": "4000"}, {"VTI": "1", "BND": "1"})
    assert all(o.quantity * o.estimated_price >= POLICY.min_order_value
               for o in propose(s, POLICY))


def test_cash_counts_toward_total_value():
    """$1000 equity + $1000 cash means equity is 50%, under its 60% target."""
    assert drift(state({"VTI": "100"}, {"VTI": "10"}, cash="1000"), POLICY)["equity"] == Decimal("-0.1")


def test_proposals_are_decimal_not_float():
    s = state({"VTI": "60", "BND": "40"}, {"VTI": "20", "BND": "10"})
    for order in propose(s, POLICY):
        assert isinstance(order.quantity, Decimal)
        assert isinstance(order.estimated_price, Decimal)


def test_empty_portfolio_proposes_nothing():
    assert propose(state({}, {}, cash="0"), POLICY) == []


def test_never_trigger_never_fires():
    assert not should_rebalance(state({"VTI": "100"}, {"VTI": "10"}), POLICY, NEVER, None)


def test_annual_fires_on_first_run():
    assert should_rebalance(state({"VTI": "100"}, {"VTI": "10"}), POLICY, ANNUAL, None)


def test_annual_does_not_fire_twice_in_one_year():
    s = state({"VTI": "100"}, {"VTI": "10"}, as_of=dt.date(2026, 6, 15))
    assert not should_rebalance(s, POLICY, ANNUAL, dt.date(2026, 1, 2))


def test_annual_fires_in_a_new_year():
    s = state({"VTI": "100"}, {"VTI": "10"}, as_of=dt.date(2027, 1, 4))
    assert should_rebalance(s, POLICY, ANNUAL, dt.date(2026, 1, 2))


def test_quarterly_fires_in_a_new_quarter():
    s = state({"VTI": "100"}, {"VTI": "10"}, as_of=dt.date(2026, 4, 1))
    assert should_rebalance(s, POLICY, QUARTERLY, dt.date(2026, 2, 1))


def test_quarterly_does_not_fire_within_a_quarter():
    s = state({"VTI": "100"}, {"VTI": "10"}, as_of=dt.date(2026, 3, 31))
    assert not should_rebalance(s, POLICY, QUARTERLY, dt.date(2026, 2, 1))


def test_band_fires_only_past_the_threshold():
    on_target = state({"VTI": "60", "BND": "40"}, {"VTI": "10", "BND": "10"})
    drifted = state({"VTI": "80", "BND": "20"}, {"VTI": "10", "BND": "10"})
    assert not should_rebalance(on_target, POLICY, band(Decimal("0.05")), None)
    assert should_rebalance(drifted, POLICY, band(Decimal("0.05")), None)


def test_band_uses_absolute_drift_in_either_direction():
    under = state({"VTI": "40", "BND": "60"}, {"VTI": "10", "BND": "10"})
    assert should_rebalance(under, POLICY, band(Decimal("0.05")), None)


def test_all_triggers_has_the_six_fixed_policies():
    assert set(ALL_TRIGGERS) == {"never", "annual", "quarterly", "band_3", "band_5", "band_10"}


def test_trigger_labels_are_stable():
    assert ALL_TRIGGERS["band_5"].label == "band_5"
    assert ALL_TRIGGERS["annual"].label == "annual"


CASH_POLICY = AllocationPolicy(
    classes=(
        AssetClass("equity", Decimal("0.8"), ("VTI",)),
        AssetClass("cash", Decimal("0.2"), ("MMF",)),
    ),
    registrations={},
    cash_equivalents=frozenset({"MMF"}),
    cash_yields={"MMF": 0.04},
    candidates=(),
    min_order_value=Decimal("50"),
)


def test_excess_cash_is_spent_before_selling_the_money_market_fund():
    """Settled cash already reduces cash exposure when spent on the buys;
    selling MMF as well would be an unnecessary round trip."""
    s = state({"VTI": "60", "MMF": "100"}, {"VTI": "10", "MMF": "1"}, cash="300")
    orders = {o.symbol: o for o in propose(s, CASH_POLICY)}
    assert "MMF" not in orders
    assert orders["VTI"].side == "BUY"


def test_money_market_is_sold_when_settled_cash_cannot_cover_the_excess():
    s = state({"VTI": "10", "MMF": "900"}, {"VTI": "10", "MMF": "1"}, cash="0")
    orders = {o.symbol: o for o in propose(s, CASH_POLICY)}
    assert orders["MMF"].side == "SELL"


def test_underweight_cash_still_buys_the_money_market_fund():
    s = state({"VTI": "100"}, {"VTI": "10", "MMF": "1"}, cash="0")
    orders = {o.symbol: o for o in propose(s, CASH_POLICY)}
    assert orders["MMF"].side == "BUY"


HOLD_ONLY_POLICY = AllocationPolicy(
    classes=(
        AssetClass("equity", Decimal("0.5"), ("VTI",)),
        AssetClass("bonds", Decimal("0.5"), ("TIP", "912810QY7")),
    ),
    registrations={},
    cash_equivalents=frozenset(),
    hold_only=frozenset({"912810QY7"}),
    cash_yields={},
    candidates=(),
    min_order_value=Decimal("50"),
)


def test_hold_only_symbols_never_receive_trades():
    """The whole sleeve trade routes to the tradable member."""
    s = state({"VTI": "100", "TIP": "10", "912810QY7": "30"},
              {"VTI": "10", "TIP": "10", "912810QY7": "10"})
    orders = {o.symbol: o for o in propose(s, HOLD_ONLY_POLICY)}
    assert "912810QY7" not in orders


def test_hold_only_symbols_still_count_toward_class_weight():
    """Measurement is unaffected: bonds is 400/1400, not 100/1400."""
    s = state({"VTI": "100", "TIP": "10", "912810QY7": "30"},
              {"VTI": "10", "TIP": "10", "912810QY7": "10"})
    assert s.class_values(HOLD_ONLY_POLICY)["bonds"] == Decimal("400")


def test_the_full_sleeve_trade_goes_to_the_tradable_member():
    """Equity 1000, bonds 400, total 1400. Bonds target 700, so buy 300 of TIP."""
    s = state({"VTI": "100", "TIP": "10", "912810QY7": "30"},
              {"VTI": "10", "TIP": "10", "912810QY7": "10"})
    orders = {o.symbol: o for o in propose(s, HOLD_ONLY_POLICY)}
    assert orders["TIP"].side == "BUY"
    assert orders["TIP"].quantity * orders["TIP"].estimated_price == Decimal("300")


def test_a_class_holding_only_hold_only_symbols_buys_its_primary():
    s = state({"VTI": "100", "912810QY7": "10"},
              {"VTI": "10", "912810QY7": "10", "TIP": "10"})
    orders = {o.symbol: o for o in propose(s, HOLD_ONLY_POLICY)}
    assert "TIP" in orders and "912810QY7" not in orders
