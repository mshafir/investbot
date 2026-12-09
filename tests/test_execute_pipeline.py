import datetime as dt
from decimal import Decimal

from investbot.audit import AuditLog
from investbot.brokers.fake import FakeBroker
from investbot.brokers.protocol import MarketHours, OrderRecord, TradableQuote
from investbot.execute import execute_orders
from investbot.models import Account, AccountRef, Balances, Instrument, Position
from investbot.risk import ProposedOrder, RiskLimits

NOW = dt.datetime(2026, 8, 21, 15, 0, tzinfo=dt.timezone.utc)
REF = AccountRef(accountNumber="123456789", hashValue="HASH")


def quotes(symbol="VTI", bid="100.00", ask="100.10", age=1):
    return {symbol: TradableQuote(symbol, Decimal(bid), Decimal(ask),
                                  NOW - dt.timedelta(seconds=age))}


def broker(quote_map=None, **kw):
    return FakeBroker(quotes=quotes() if quote_map is None else quote_map, now=NOW, **kw)


def limits(**overrides):
    base = dict(
        allowed_symbols=frozenset({"VTI"}),
        allowed_asset_types=frozenset({"EQUITY", "COLLECTIVE_INVESTMENT"}),
        max_order_value=Decimal("50000"), max_position_pct=Decimal("1"),
        max_orders_per_day=5, allow_options=False, allow_margin=False,
        allow_short=False, execution_enabled=False, max_spread_bp=25,
    )
    base.update(overrides)
    return RiskLimits(**base)


def account(cash="100000", liquidation="1000000", positions=None):
    return Account(
        account_number="123456789", account_type="MARGIN",
        balances=Balances(cashBalance=Decimal(cash),
                          liquidationValue=Decimal(liquidation)),
        positions=positions or [],
    )


def order(symbol="VTI", side="BUY", quantity="10", asset_type="EQUITY"):
    return ProposedOrder(symbol=symbol, side=side, quantity=Decimal(quantity),
                         estimated_price=Decimal("100"), asset_type=asset_type)


def run(proposals, *, tmp_path, brk=None, live=False, lim=None, acct=None,
        max_orders=10, quote_map=None):
    return execute_orders(
        proposals,
        broker=brk if brk is not None else broker(quote_map),
        account=acct or account(),
        account_ref=REF,
        limits=lim or limits(),
        live=live, max_orders=max_orders,
        audit=AuditLog(tmp_path / "audit.jsonl"),
        now=NOW,
    )


def test_dry_run_never_places(tmp_path):
    b = broker()
    report = run([order()], tmp_path=tmp_path, brk=b)
    assert b.placements == []
    assert not report.armed


def test_dry_run_does_preview(tmp_path):
    """Preview is how an order is validated without executing it."""
    b = broker()
    run([order()], tmp_path=tmp_path, brk=b)
    assert len(b.previews) == 1


def test_config_enabled_alone_never_places(tmp_path):
    b = broker()
    run([order()], tmp_path=tmp_path, brk=b,
        lim=limits(execution_enabled=True), live=False)
    assert b.placements == []


def test_live_flag_alone_never_places(tmp_path):
    b = broker()
    run([order()], tmp_path=tmp_path, brk=b,
        lim=limits(execution_enabled=False), live=True)
    assert b.placements == []


def test_both_flags_together_do_place(tmp_path):
    """The positive case: without it, the other three prove nothing."""
    b = broker()
    report = run([order()], tmp_path=tmp_path, brk=b,
                 lim=limits(execution_enabled=True), live=True)
    assert len(b.placements) == 1
    assert b.placements[0][0] == REF
    assert report.armed
    assert report.outcomes[0].status == "placed"
    assert report.outcomes[0].order_id == 1


def test_a_rejected_placement_is_refused_and_the_run_continues(tmp_path):
    b = broker(place_outcome="rejected")
    report = run([order()], tmp_path=tmp_path, brk=b,
                 lim=limits(execution_enabled=True), live=True)
    assert not report.aborted
    assert report.outcomes[0].status == "refused"


def test_an_ambiguous_placement_aborts_the_whole_run(tmp_path):
    """Never place another order after one whose result is unknown."""
    b = FakeBroker(quotes={**quotes(), **quotes(symbol="BND")}, now=NOW,
                   place_outcome="ambiguous")
    report = run([order(), order(symbol="BND")], tmp_path=tmp_path, brk=b,
                 lim=limits(execution_enabled=True,
                            allowed_symbols=frozenset({"VTI", "BND"})), live=True)
    assert report.aborted
    assert "MAY have been placed" in report.abort_reason or "ambiguous" in report.abort_reason
    events = [r["event"] for r in AuditLog(tmp_path / "audit.jsonl").read()]
    assert events.count("placing") == 1 and "aborted" in events


def test_an_ambiguous_preview_aborts_too(tmp_path):
    """A dry run is not exempt: an ambiguous preview means the connection
    is no longer understood."""
    b = broker(place_outcome="ambiguous")
    b.preview_order = lambda ref, o: (_ for _ in ()).throw(
        __import__("investbot.errors", fromlist=["AmbiguousOutcomeError"]).AmbiguousOutcomeError("x"))
    report = run([order()], tmp_path=tmp_path, brk=b)
    assert report.aborted


def test_dry_run_reports_what_it_would_place(tmp_path):
    report = run([order()], tmp_path=tmp_path)
    assert [o.status for o in report.outcomes] == ["would_place"]
    assert report.outcomes[0].notional == Decimal("1001.00")


def test_a_non_trading_day_aborts_everything(tmp_path):
    report = run([order()], tmp_path=tmp_path, brk=broker(closed_day=True))
    assert report.aborted
    assert "trading day" in report.abort_reason.lower()


def test_outside_the_session_aborts_everything(tmp_path):
    later = MarketHours(NOW + dt.timedelta(hours=1), NOW + dt.timedelta(hours=2))
    report = run([order()], tmp_path=tmp_path, brk=broker(hours=later))
    assert report.aborted
    assert "session" in report.abort_reason.lower()


def test_wide_spread_is_refused(tmp_path):
    """NUKZ at 59bp against a 25bp guard."""
    report = run([order()], tmp_path=tmp_path,
                 quote_map=quotes(bid="100.00", ask="100.60"))
    assert report.outcomes[0].status == "refused"
    assert "spread" in report.outcomes[0].detail.lower()


def test_stale_quote_is_refused(tmp_path):
    report = run([order()], tmp_path=tmp_path, quote_map=quotes(age=900))
    assert report.outcomes[0].status == "refused"


def test_a_merely_quiet_quote_still_prices_an_order(tmp_path):
    """120s was refused until 2026-09-02 and is now accepted: it is what a
    thinly traded fund looks like between prints, not a broken feed. See
    MAX_QUOTE_AGE."""
    report = run([order()], tmp_path=tmp_path, quote_map=quotes(age=120))
    assert report.outcomes[0].status == "would_place"


def test_missing_quote_is_refused(tmp_path):
    report = run([order()], tmp_path=tmp_path, quote_map={})
    assert report.outcomes[0].status == "refused"


def test_mutual_fund_is_reported_for_manual_handling(tmp_path):
    report = run([order(symbol="CBAIX", asset_type="MUTUAL_FUND")],
                 tmp_path=tmp_path, quote_map=quotes(symbol="CBAIX"),
                 lim=limits(allowed_symbols=frozenset({"CBAIX"})))
    assert report.outcomes[0].status == "manual"
    assert report.manual


def test_symbol_off_the_allowlist_is_refused_by_the_risk_gate(tmp_path):
    report = run([order(symbol="TSLA")], tmp_path=tmp_path,
                 quote_map=quotes(symbol="TSLA"))
    assert report.outcomes[0].status == "refused"
    assert "allowlist" in report.outcomes[0].detail


def test_risk_gate_receives_the_existing_position_value(tmp_path):
    """A position already at the cap must be refused."""
    held = Position(
        instrument=Instrument(symbol="VTI", assetType="EQUITY"),
        longQuantity=Decimal("1000"), shortQuantity=Decimal("0"),
        averagePrice=Decimal("100"), marketValue=Decimal("100000"),
        currentDayProfitLoss=Decimal("0"), longOpenProfitLoss=Decimal("0"),
    )
    report = run([order()], tmp_path=tmp_path, acct=account(positions=[held]),
                 lim=limits(max_position_pct=Decimal("0.01")))
    assert report.outcomes[0].status == "refused"
    assert "position" in report.outcomes[0].detail


def test_duplicate_order_is_skipped(tmp_path):
    existing = [OrderRecord(9, "VTI", "BUY", Decimal("10"), "WORKING", NOW.date())]
    report = run([order()], tmp_path=tmp_path, brk=broker(orders=existing))
    assert report.outcomes[0].status == "duplicate"


def test_open_orders_count_toward_the_daily_cap(tmp_path):
    """Two live orders already at the broker plus a cap of two: refused."""
    existing = [OrderRecord(1, "BND", "BUY", Decimal("1"), "WORKING", NOW.date()),
                OrderRecord(2, "GLDM", "SELL", Decimal("1"), "FILLED", NOW.date())]
    report = run([order()], tmp_path=tmp_path, brk=broker(orders=existing),
                 lim=limits(max_orders_per_day=2))
    assert report.outcomes[0].status == "refused"


def test_max_orders_caps_a_single_run(tmp_path):
    report = run([order(), order(side="SELL")], tmp_path=tmp_path, max_orders=1)
    statuses = [o.status for o in report.outcomes]
    assert statuses.count("would_place") == 1
    assert "capped" in statuses


def test_every_outcome_is_audited(tmp_path):
    run([order()], tmp_path=tmp_path)
    events = {r["event"] for r in AuditLog(tmp_path / "audit.jsonl").read()}
    assert {"run_start", "would_place", "run_end"} <= events


def test_audit_never_contains_the_account_number(tmp_path):
    run([order()], tmp_path=tmp_path)
    assert "123456789" not in (tmp_path / "audit.jsonl").read_text()


def test_empty_proposal_list_is_a_successful_no_op(tmp_path):
    report = run([], tmp_path=tmp_path)
    assert report.outcomes == ()
    assert not report.aborted


def test_quote_age_limit_comes_from_risk_limits(tmp_path):
    """A 120s quote passes at the default and is refused when the config
    tightens the guard. The constant in market.py is only the default."""
    report = run([order()], tmp_path=tmp_path, quote_map=quotes(age=120),
                 lim=limits(max_quote_age_s=60))
    assert report.outcomes[0].status == "refused"
    assert "old" in report.outcomes[0].detail


# --- cash balance across a run -----------------------------------------------


def test_buys_beyond_the_cash_balance_are_refused_on_a_cash_only_run(tmp_path):
    """$1,500 of cash, two $1,001 buys: the second one is what would have
    become a margin debit."""
    b = FakeBroker(quotes={**quotes(), **quotes(symbol="BND")}, now=NOW)
    report = run([order(), order(symbol="BND")], tmp_path=tmp_path, brk=b,
                 acct=account(cash="1500"),
                 lim=limits(allowed_symbols=frozenset({"VTI", "BND"})))
    statuses = [(o.symbol, o.status) for o in report.outcomes]
    assert statuses == [("VTI", "would_place"), ("BND", "refused")]
    assert "exceeds cash balance" in report.outcomes[1].detail


def test_allow_margin_permits_buys_beyond_the_cash_balance(tmp_path):
    report = run([order()], tmp_path=tmp_path, acct=account(cash="0"),
                 lim=limits(allow_margin=True))
    assert report.outcomes[0].status == "would_place"


def test_sells_do_not_need_cash(tmp_path):
    report = run([order(side="SELL")], tmp_path=tmp_path, acct=account(cash="0"))
    assert report.outcomes[0].status == "would_place"
