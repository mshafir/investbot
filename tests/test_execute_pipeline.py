import datetime as dt
from decimal import Decimal

from investbot.audit import AuditLog
from investbot.execute import execute_orders
from investbot.models import Account, Balances, Instrument, Position
from investbot.risk import ProposedOrder, RiskLimits

NOW = dt.datetime(2026, 8, 21, 15, 0, tzinfo=dt.timezone.utc)

OPEN_HOURS = {"equity": {"EQ": {"isOpen": True, "sessionHours": {"regularMarket": [
    {"start": "2026-08-21T09:30:00-04:00", "end": "2026-08-21T16:00:00-04:00"}]}}}}
CLOSED_HOURS = {"equity": {"EQ": {"isOpen": False, "sessionHours": {"regularMarket": [
    {"start": "2026-08-21T09:30:00-04:00", "end": "2026-08-21T16:00:00-04:00"}]}}}}


def quotes(symbol="VTI", bid="100.00", ask="100.10", age=1):
    ts = int((NOW - dt.timedelta(seconds=age)).timestamp() * 1000)
    return {symbol: {"quote": {"bidPrice": Decimal(bid), "askPrice": Decimal(ask),
                               "quoteTime": ts}}}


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


class Response:
    def __init__(self, status_code=200, headers=None):
        self.status_code = status_code
        self.headers = headers or {}


class Session:
    """Accepts previews; records order placements separately.

    Dry-run DOES post to previewOrder -- that is how an order is validated
    without executing. What dry-run must never do is post to /orders.
    """

    def __init__(self, order_response=None):
        self.previews = []
        self.placements = []
        self._order_response = order_response or Response(
            201, {"Location": "https://api.schwabapi.com/trader/v1"
                              "/accounts/HASH/orders/55555"})

    def post(self, url, json=None, timeout=None):
        if "previewOrder" in url:
            self.previews.append((url, json))
            return Response(200)
        self.placements.append((url, json))
        return self._order_response


def run(proposals, *, tmp_path, session=None, live=False, lim=None,
        open_orders=None, hours=None, acct=None, max_orders=10, quote_map=None):
    return execute_orders(
        proposals,
        session=session or Session(),
        account=acct or account(),
        account_hash="HASH",
        limits=lim or limits(),
        quotes=quote_map if quote_map is not None else quotes(),
        market_hours=hours or OPEN_HOURS,
        open_orders=open_orders or [],
        live=live, max_orders=max_orders,
        audit=AuditLog(tmp_path / "audit.jsonl"),
        now=NOW,
    )


def test_dry_run_never_posts_to_the_orders_endpoint(tmp_path):
    session = Session()
    report = run([order()], tmp_path=tmp_path, session=session)
    assert session.placements == []
    assert not report.armed


def test_dry_run_does_preview(tmp_path):
    """Preview is how an order is validated without executing it."""
    session = Session()
    run([order()], tmp_path=tmp_path, session=session)
    assert len(session.previews) == 1


def test_config_enabled_alone_never_places(tmp_path):
    session = Session()
    run([order()], tmp_path=tmp_path, session=session,
        lim=limits(execution_enabled=True), live=False)
    assert session.placements == []


def test_live_flag_alone_never_places(tmp_path):
    session = Session()
    run([order()], tmp_path=tmp_path, session=session,
        lim=limits(execution_enabled=False), live=True)
    assert session.placements == []


def test_both_flags_together_do_place(tmp_path):
    """The positive case: without it, the other three prove nothing."""
    session = Session()
    report = run([order()], tmp_path=tmp_path, session=session,
                 lim=limits(execution_enabled=True), live=True)
    assert len(session.placements) == 1
    assert report.armed
    assert report.outcomes[0].status == "placed"
    assert report.outcomes[0].order_id == 55555


def test_dry_run_reports_what_it_would_place(tmp_path):
    report = run([order()], tmp_path=tmp_path)
    assert [o.status for o in report.outcomes] == ["would_place"]
    assert report.outcomes[0].notional == Decimal("1001.00")


def test_market_closed_aborts_everything(tmp_path):
    report = run([order()], tmp_path=tmp_path, hours=CLOSED_HOURS)
    assert report.aborted
    assert "trading day" in report.abort_reason.lower()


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
    existing = [{"status": "WORKING", "enteredTime": "2026-08-21T10:00:00+0000",
                 "orderLegCollection": [
                     {"instruction": "BUY", "instrument": {"symbol": "VTI"}}]}]
    report = run([order()], tmp_path=tmp_path, open_orders=existing)
    assert report.outcomes[0].status == "duplicate"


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
