"""The cross-file invariants that lived in tests marked local_only -- which
skip for every user but one. A user's config needs a validator, not a test."""
import datetime as dt
from decimal import Decimal

from investbot.brokers.fake import FakeBroker
from investbot.brokers.protocol import TokenStatus
from investbot.doctor import (
    check_allowlist_in_policy,
    check_armed_with_pending_orders,
    check_code_goals_name_their_enforcement,
    check_expired_quarantines,
    check_no_hold_only_on_allowlist,
    check_order_cap_not_example_default,
    check_position_cap_clears_largest_class,
    check_positions_export_age,
    check_token_life,
    check_unsettled_placements,
    run_checks,
)
from investbot.ledger import Ledger, PlacementRow, PositionBasis, TransactionRow
from investbot.policy import AllocationPolicy, AssetClass, Goal
from investbot.risk import RiskLimits

UTC = dt.timezone.utc
TODAY = dt.date(2026, 9, 2)


def policy(**kw):
    base = dict(
        classes=(AssetClass("equity", Decimal("0.60"), ("VTI", "VXUS")),
                 AssetClass("bonds", Decimal("0.40"), ("BND", "912810QY7"))),
        registrations={}, cash_equivalents=frozenset(), cash_yields={},
        candidates=(), min_order_value=Decimal("50"), hold_only=frozenset({"912810QY7"}),
    )
    base.update(kw)
    return AllocationPolicy(**base)


def limits(**kw):
    base = dict(
        allowed_symbols=frozenset({"VTI", "BND"}),
        allowed_asset_types=frozenset({"EQUITY", "COLLECTIVE_INVESTMENT"}),
        max_order_value=Decimal("20000"), max_position_pct=Decimal("0.65"),
        max_orders_per_day=5, allow_options=False, allow_margin=False,
        allow_short=False, execution_enabled=False,
    )
    base.update(kw)
    return RiskLimits(**base)


def test_allowlist_in_policy():
    assert check_allowlist_in_policy(policy(), limits()).level == "ok"
    f = check_allowlist_in_policy(policy(), limits(allowed_symbols=frozenset({"VTI", "TSLA"})))
    assert f.level == "fail" and "TSLA" in f.message and f.check == "allowlist_in_policy"


def test_no_hold_only_on_allowlist():
    assert check_no_hold_only_on_allowlist(policy(), limits()).level == "ok"
    f = check_no_hold_only_on_allowlist(
        policy(), limits(allowed_symbols=frozenset({"VTI", "912810QY7"})))
    assert f.level == "fail" and "912810QY7" in f.message


def test_position_cap_clears_largest_class():
    assert check_position_cap_clears_largest_class(policy(), limits()).level == "ok"
    f = check_position_cap_clears_largest_class(policy(), limits(max_position_pct=Decimal("0.03")))
    assert f.level == "fail" and "0.60" in f.message


def test_order_cap_not_example_default():
    assert check_order_cap_not_example_default(limits()).level == "ok"
    assert check_order_cap_not_example_default(
        limits(max_order_value=Decimal("5000"), allowed_symbols=frozenset())).level == "ok"
    f = check_order_cap_not_example_default(limits(max_order_value=Decimal("5000")))
    assert f.level == "warn"


def test_code_goals_name_their_enforcement():
    good = policy(goals=(Goal("g", "s", enforced_by="code", enforced_in="risk.py"),))
    assert check_code_goals_name_their_enforcement(good).level == "ok"
    bad = policy(goals=(Goal("g", "s", enforced_by="code", enforced_in=""),))
    f = check_code_goals_name_their_enforcement(bad)
    assert f.level == "fail" and "g" in f.message


def test_expired_quarantines():
    text = (
        '# NUKZ off until 2026-09-24 (wash-sale window)\n'
        '# ICLN quarantined until 2026-08-30\n'
        'allowed_symbols = []\n'
    )
    f = check_expired_quarantines(text, today=TODAY)
    assert f.level == "warn" and "2026-08-30" in f.message and "2026-09-24" not in f.message
    assert check_expired_quarantines(text, today=dt.date(2026, 8, 1)).level == "ok"
    assert check_expired_quarantines("", today=TODAY).level == "ok"


def test_token_life():
    now = dt.datetime(2026, 9, 2, 15, tzinfo=UTC)
    assert check_token_life(FakeBroker(now=now)).level == "ok"

    class Short:
        def token_status(self):
            return TokenStatus(dt.timedelta(days=6), now + dt.timedelta(hours=5),
                               dt.timedelta(hours=5))

    class Dead:
        def token_status(self):
            return TokenStatus(dt.timedelta(days=8), now - dt.timedelta(days=1),
                               dt.timedelta(days=-1))

    assert check_token_life(Short()).level == "warn"
    assert check_token_life(Dead()).level == "fail"
    f = check_token_life(None)
    assert f.level == "warn" and "authoris" in f.message


def test_positions_export_age(tmp_path):
    with Ledger(tmp_path / "l.db") as led:
        assert check_positions_export_age(led).level == "ok"
        led.record_holdings([PositionBasis("VTI", Decimal("1"), Decimal("1"), Decimal("1"),
                                           False, "EQUITY")], account="6789",
                            as_of=dt.date(2026, 8, 24))
        led.record_transactions([TransactionRow("6789", TODAY, "Buy", "VTI", "", Decimal("1"),
                                                Decimal("1"), None, None, "x")])
        f = check_positions_export_age(led)
    assert f.level == "fail" and "import-positions" in f.message
    assert check_positions_export_age(None).level == "ok"


def test_armed_with_pending_orders(tmp_path):
    orders = tmp_path / "orders.toml"
    orders.write_text('[[order]]\nsymbol="VTI"\nside="BUY"\nnotional="100"\n')
    assert check_armed_with_pending_orders(limits(), orders).level == "ok"
    f = check_armed_with_pending_orders(limits(execution_enabled=True), orders)
    assert f.level == "warn" and "1 order" in f.message
    orders.write_text("")
    assert check_armed_with_pending_orders(limits(execution_enabled=True), orders).level == "ok"
    assert check_armed_with_pending_orders(limits(execution_enabled=True),
                                           tmp_path / "nope.toml").level == "ok"
    orders.write_text("not toml at all [[[")
    assert check_armed_with_pending_orders(limits(execution_enabled=True), orders).level == "fail"


def test_unsettled_placements(tmp_path):
    with Ledger(tmp_path / "l.db") as led:
        assert check_unsettled_placements(led).level == "ok"
        led.record_placement(PlacementRow("r", "6789", "VSGX", "BUY", 1, Decimal("1"), 7,
                                          dt.datetime(2026, 9, 1, tzinfo=UTC), "PLACED", None))
        f = check_unsettled_placements(led)
    assert f.level == "warn" and "VSGX" in f.message and "investbot sync" in f.message


def test_run_checks_on_a_healthy_install_is_all_ok(tmp_path):
    with Ledger(tmp_path / "l.db") as led:
        findings = run_checks(
            policy=policy(), limits=limits(), ledger=led,
            broker=FakeBroker(now=dt.datetime(2026, 9, 2, 15, tzinfo=UTC)),
            orders_path=tmp_path / "orders.toml", today=TODAY, risk_text="",
        )
    assert findings and all(f.level == "ok" for f in findings)
    assert len({f.check for f in findings}) == len(findings) == 10
