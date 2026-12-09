from decimal import Decimal
from pathlib import Path

import pytest

from investbot.risk import ProposedOrder, RiskGate, RiskLimits, load_limits

LIMITS = RiskLimits(
    allowed_symbols=frozenset({"VTI", "BND"}),
    allowed_asset_types=frozenset({"EQUITY", "COLLECTIVE_INVESTMENT", "MUTUAL_FUND"}),
    max_order_value=Decimal("5000"),
    max_position_pct=Decimal("0.03"),
    max_orders_per_day=5,
    allow_options=False,
    allow_margin=False,
    allow_short=False,
)


def order(symbol="VTI", side="BUY", quantity="10", price="100", asset_type="EQUITY"):
    return ProposedOrder(
        symbol=symbol,
        side=side,
        quantity=Decimal(quantity),
        estimated_price=Decimal(price),
        asset_type=asset_type,
    )


def evaluate(o, portfolio_value="1000000", existing="0", orders_today=0, limits=LIMITS):
    return RiskGate(limits).evaluate(
        o,
        portfolio_value=Decimal(portfolio_value),
        existing_position_value=Decimal(existing),
        orders_today=orders_today,
    )


def test_compliant_order_is_allowed():
    assert evaluate(order()).allowed


def test_decision_is_falsy_when_refused():
    assert not evaluate(order(symbol="TSLA"))


def test_symbol_not_on_allowlist_is_refused():
    decision = evaluate(order(symbol="TSLA"))
    assert not decision.allowed
    assert any("allowlist" in r for r in decision.reasons)


def test_empty_allowlist_permits_nothing():
    limits = RiskLimits(
        allowed_symbols=frozenset(),
        allowed_asset_types=frozenset({"EQUITY"}),
        max_order_value=Decimal("5000"),
        max_position_pct=Decimal("1"),
        max_orders_per_day=5,
        allow_options=False,
        allow_margin=False,
        allow_short=False,
    )
    assert not evaluate(order(), limits=limits).allowed


def test_etf_reports_as_collective_investment_and_is_allowed():
    """Schwab reports ETFs as COLLECTIVE_INVESTMENT, not EQUITY or ETF."""
    assert evaluate(order(asset_type="COLLECTIVE_INVESTMENT")).allowed


def test_fixed_income_refused_when_not_in_allowed_asset_types():
    decision = evaluate(order(asset_type="FIXED_INCOME"))
    assert not decision.allowed
    assert any("asset type" in r for r in decision.reasons)


def test_order_value_over_cap_is_refused():
    decision = evaluate(order(quantity="100", price="100"))
    assert not decision.allowed
    assert any("order value" in r for r in decision.reasons)


def test_order_value_exactly_at_cap_is_allowed():
    assert evaluate(order(quantity="50", price="100")).allowed


def test_resulting_position_over_pct_cap_is_refused():
    decision = evaluate(order(quantity="10", price="100"), existing="29500")
    assert not decision.allowed
    assert any("position" in r for r in decision.reasons)


def test_position_cap_counts_existing_holdings():
    """A small order is refused if the position is already near the cap."""
    assert evaluate(order(quantity="1", price="100"), existing="29950").allowed is False


def test_daily_order_cap_is_enforced():
    decision = evaluate(order(), orders_today=5)
    assert not decision.allowed
    assert any("daily" in r for r in decision.reasons)


def test_options_refused_when_disabled():
    limits = RiskLimits(
        allowed_symbols=frozenset({"VTI"}),
        allowed_asset_types=frozenset({"EQUITY", "OPTION"}),
        max_order_value=Decimal("5000"),
        max_position_pct=Decimal("1"),
        max_orders_per_day=5,
        allow_options=False,
        allow_margin=False,
        allow_short=False,
    )
    decision = evaluate(order(asset_type="OPTION"), limits=limits)
    assert not decision.allowed
    assert any("option" in r.lower() for r in decision.reasons)


def test_short_sale_refused_when_disabled():
    decision = evaluate(order(side="SELL_SHORT"))
    assert not decision.allowed
    assert any("short" in r.lower() for r in decision.reasons)


def test_unknown_asset_type_fails_closed():
    assert not evaluate(order(asset_type="CRYPTO_FUTURE")).allowed


def test_unknown_side_fails_closed():
    assert not evaluate(order(side="TELEPORT")).allowed


def test_zero_portfolio_value_fails_closed():
    assert not evaluate(order(), portfolio_value="0").allowed


def test_negative_portfolio_value_fails_closed():
    assert not evaluate(order(), portfolio_value="-100").allowed


def test_non_positive_quantity_is_refused():
    assert not evaluate(order(quantity="0")).allowed
    assert not evaluate(order(quantity="-5")).allowed


def test_all_violations_are_reported_not_just_the_first():
    decision = evaluate(
        order(symbol="TSLA", quantity="1000", price="100"), orders_today=99
    )
    assert not decision.allowed
    assert len(decision.reasons) >= 3


def test_load_limits_reads_the_shipped_risk_toml():
    """The committed risk.toml must parse and be restrictive by default.

    This asserted an empty allowlist until 2026-09-02, which conflated two
    things: that the file is restrictive, and that it is unconfigured. An
    allowlist naming twelve symbols is still a brake -- what makes it one is
    that it is a closed set and that execution stays disarmed, both covered
    below. The narrower guards (hold_only, policy membership) are with the
    shipped-config tests at the bottom of this file.
    """
    limits = load_limits(Path(__file__).parent.parent / "risk.example.toml")
    assert not limits.allow_options
    assert not limits.allow_short
    assert not limits.allow_margin
    assert isinstance(limits.max_order_value, Decimal)


def test_load_limits_keeps_money_exact(tmp_path):
    path = tmp_path / "risk.toml"
    path.write_text(
        'allowed_symbols = ["VTI"]\n'
        'allowed_asset_types = ["EQUITY"]\n'
        'max_order_value = "1000.10"\n'
        'max_position_pct = "0.05"\n'
        "max_orders_per_day = 2\n"
        "allow_options = false\n"
        "allow_margin = false\n"
        "allow_short = false\n"
    )
    limits = load_limits(path)
    assert limits.max_order_value == Decimal("1000.10")
    assert isinstance(limits.max_position_pct, Decimal)


def test_execution_is_disabled_in_the_shipped_risk_toml():
    """The committed config must never arrive armed.

    Deliberately NOT asserted on the local risk.toml: that file is armed on
    purpose while trading, so checking it here would fail the suite during
    every deployment and train the reader to ignore a red bar.
    """
    root = Path(__file__).parent.parent
    assert load_limits(root / "risk.example.toml").execution_enabled is False


def test_shipped_risk_toml_declares_a_spread_guard():
    limits = load_limits(Path(__file__).parent.parent / "risk.example.toml")
    assert limits.max_spread_bp == 25


def test_execution_enabled_defaults_to_false_when_absent(tmp_path):
    """A config that forgets the key must not arm execution."""
    path = tmp_path / "risk.toml"
    path.write_text(
        'allowed_symbols = ["VTI"]\n'
        'allowed_asset_types = ["EQUITY"]\n'
        'max_order_value = "1000"\n'
        'max_position_pct = "0.05"\n'
        "max_orders_per_day = 2\n"
        "allow_options = false\n"
        "allow_margin = false\n"
        "allow_short = false\n"
    )
    limits = load_limits(path)
    assert limits.execution_enabled is False
    assert limits.max_spread_bp == 25


# --- the shipped config against the portfolio it actually governs ---------
#
# risk.toml shipped with placeholder numbers, set while nothing read the
# file. Reconciling them against portfolio.toml is what these cover.

ROOT = Path(__file__).parent.parent

#: risk.toml and portfolio.toml are gitignored -- they name real holdings.
#: These guards are about one user's real pair, so they skip on a checkout
#: that has none rather than assert against the examples.
local_only = pytest.mark.skipif(
    not ((ROOT / "risk.toml").exists() and (ROOT / "portfolio.toml").exists()),
    reason="needs the local risk.toml and portfolio.toml",
)


def shipped():
    return load_limits(ROOT / "risk.toml")


@local_only
def test_allowlist_never_contains_a_hold_only_symbol():
    """hold_only symbols are counted toward a class weight and never traded.
    The Treasury CUSIPs have no quote and no price history in any source, so
    an order routed to one cannot even be priced, let alone filled."""
    from investbot.policy import load_policy

    policy = load_policy(ROOT / "portfolio.toml")
    assert not (shipped().allowed_symbols & set(policy.hold_only))


@local_only
def test_allowlist_contains_only_symbols_the_policy_maps():
    """A symbol the policy does not map has no class, so the rebalancer can
    never size a trade for it. Its presence means the two files drifted."""
    from investbot.policy import load_policy

    policy = load_policy(ROOT / "portfolio.toml")
    assert shipped().allowed_symbols <= set(policy.symbols())


def _largest_class_target(policy) -> Decimal:
    return max(policy.target_of(c) for c in policy.class_names())


@local_only
def test_position_cap_admits_the_largest_position_the_policy_targets():
    """max_position_pct is a fat-finger brake, not an allocation policy.

    At 0.03 it contradicted portfolio.toml outright. A class expressed
    mostly through one fund makes that fund a position roughly the size of
    the class, so a cap below the largest class target refuses every buy
    into the biggest sleeve -- which is exactly what it did.

    Derived from the policy rather than pinned to a number so it stays true
    as the targets move, and so this file records no real balance.
    """
    from investbot.policy import load_policy

    policy = load_policy(ROOT / "portfolio.toml")
    assert shipped().max_position_pct >= _largest_class_target(policy)


@local_only
def test_a_buy_into_a_position_at_that_size_is_admitted():
    """The behavioural half of the above, on a round synthetic portfolio."""
    from investbot.policy import load_policy

    limits = shipped()
    if not limits.allowed_symbols:
        pytest.skip("allowlist is empty; nothing is tradable yet")
    policy = load_policy(ROOT / "portfolio.toml")
    portfolio = Decimal("1000000")
    decision = RiskGate(limits).evaluate(
        order(symbol=sorted(limits.allowed_symbols)[0], quantity="1",
              price="100", asset_type="COLLECTIVE_INVESTMENT"),
        portfolio_value=portfolio,
        existing_position_value=_largest_class_target(policy) * portfolio,
        orders_today=0,
    )
    assert decision.allowed, decision.reasons


def test_the_example_risk_toml_admits_the_example_portfolio():
    """Always runs: the two example files must agree with each other.

    They did not. risk.example.toml capped positions at 0.30 while
    portfolio.example.toml's largest class was 0.45, so a user who copied
    both and left the cap alone had every buy into their biggest sleeve
    refused -- the exact bug the real config shipped with, packaged for
    everyone. Found by running the suite on a fresh clone after `init`.
    """
    from investbot.policy import load_policy

    limits = load_limits(ROOT / "risk.example.toml")
    policy = load_policy(ROOT / "portfolio.example.toml")
    assert limits.max_position_pct >= _largest_class_target(policy)


# --- quote age lives in config, beside its sibling max_spread_bp ---------


def test_load_limits_reads_max_quote_age(tmp_path):
    path = tmp_path / "risk.toml"
    path.write_text(
        'allowed_symbols = ["VTI"]\n'
        'allowed_asset_types = ["EQUITY"]\n'
        'max_order_value = "1000"\n'
        'max_position_pct = "0.05"\n'
        "max_orders_per_day = 2\n"
        "max_quote_age_s = 120\n"
    )
    assert load_limits(path).max_quote_age_s == 120


def test_max_quote_age_defaults_when_absent(tmp_path):
    """The 600s that was measured against the live feed on 2026-09-02."""
    path = tmp_path / "risk.toml"
    path.write_text(
        'allowed_symbols = ["VTI"]\n'
        'allowed_asset_types = ["EQUITY"]\n'
        'max_order_value = "1000"\n'
        'max_position_pct = "0.05"\n'
        "max_orders_per_day = 2\n"
    )
    assert load_limits(path).max_quote_age_s == 600


def test_example_risk_toml_declares_the_quote_age():
    """Both quote guards sit together in the file a user actually edits.
    One in code and one in config was how the wrong one got tuned."""
    limits = load_limits(Path(__file__).parent.parent / "risk.example.toml")
    assert limits.max_quote_age_s == 600


# --- cash balance -------------------------------------------------------------


def test_a_buy_beyond_the_cash_balance_is_refused_when_margin_is_disallowed():
    """The gate had no cash check. On a margin account a deployment armed
    before the wire landed would have filled as a debit; allow_margin was
    parsed and never read.

    The figure is the trade-date cash balance, not settled cash: Schwab
    reports no settled-cash figure for a margin account, and today's sale
    proceeds settle on the same T+1 cycle as today's buy. The reason must
    say which number it compared, or a reader trusts a guarantee the
    check does not make."""
    decision = RiskGate(LIMITS).evaluate(
        order(quantity="10", price="100"), portfolio_value=Decimal("1000000"),
        existing_position_value=Decimal("0"), orders_today=0,
        cash_available=Decimal("999.99"),
    )
    assert not decision.allowed
    assert any("exceeds cash balance" in r for r in decision.reasons)
    assert not any("settled" in r for r in decision.reasons)


def test_a_buy_within_the_cash_balance_is_allowed():
    decision = RiskGate(LIMITS).evaluate(
        order(quantity="10", price="100"), portfolio_value=Decimal("1000000"),
        existing_position_value=Decimal("0"), orders_today=0,
        cash_available=Decimal("1000"),
    )
    assert decision.allowed


def test_allow_margin_true_lifts_the_cash_check():
    limits = RiskLimits(**{**LIMITS.__dict__, "allow_margin": True})
    decision = RiskGate(limits).evaluate(
        order(quantity="10", price="100"), portfolio_value=Decimal("1000000"),
        existing_position_value=Decimal("0"), orders_today=0,
        cash_available=Decimal("0"),
    )
    assert decision.allowed


def test_a_sell_is_never_checked_against_cash():
    decision = RiskGate(LIMITS).evaluate(
        order(side="SELL", quantity="10", price="100"), portfolio_value=Decimal("1000000"),
        existing_position_value=Decimal("5000"), orders_today=0,
        cash_available=Decimal("0"),
    )
    assert decision.allowed


def test_unknown_cash_skips_the_check():
    """None means the caller could not say; the other guards still apply,
    and callers that can know the cash are expected to pass it."""
    assert evaluate(order()).allowed
