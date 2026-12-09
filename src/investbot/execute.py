"""Order execution: the pipeline between a proposal and a broker.

Every stage may only refuse. The broker is the only thing that can place,
and it is reached through the Broker protocol alone -- this module never
names a connector. Two rules govern everything here:

  1. One call to broker.place_order per proposal. The connector attempts
     exactly once; nothing here retries it.
  2. An outcome that is not a clean success or a clean rejection is
     AMBIGUOUS, and an ambiguous outcome aborts the entire run.
"""
import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from .brokers.protocol import Broker
from .errors import (
    AmbiguousOutcomeError,
    MarketClosedError,
    OrderRejectedError,
    StaleQuoteError,
)
from .market import assert_market_open, validate_quote
from .models import Account, AccountRef
from .orders import MUTUAL_FUND_TYPES, build, is_placeable_asset_type
from .reconcile import is_duplicate, placed_today
from .risk import RiskGate

ZERO = Decimal("0")


def is_armed(limits, live: bool) -> bool:
    """Both flags are required. Neither alone may arm execution."""
    return bool(getattr(limits, "execution_enabled", False)) and bool(live)


@dataclass(frozen=True)
class Outcome:
    symbol: str
    side: str
    #: would_place | placed | refused | duplicate | manual | capped
    status: str
    detail: str = ""
    order_id: int | None = None
    notional: Decimal | None = None
    #: Set on would_place and placed, so the caller can record exactly what
    #: was sent without re-deriving it from the detail string.
    shares: int | None = None
    limit_price: Decimal | None = None


@dataclass(frozen=True)
class ExecutionReport:
    outcomes: tuple[Outcome, ...] = ()
    aborted: bool = False
    abort_reason: str | None = None
    armed: bool = False

    @property
    def placed(self) -> tuple[Outcome, ...]:
        return tuple(o for o in self.outcomes if o.status == "placed")

    @property
    def refused(self) -> tuple[Outcome, ...]:
        return tuple(o for o in self.outcomes if o.status == "refused")

    @property
    def manual(self) -> tuple[Outcome, ...]:
        return tuple(o for o in self.outcomes if o.status == "manual")


def _position_value(account, symbol: str) -> Decimal:
    for position in account.positions:
        if position.symbol == symbol:
            return position.market_value
    return ZERO


def execute_orders(
    proposals,
    *,
    broker: Broker,
    account: Account,
    account_ref: AccountRef,
    limits,
    live: bool,
    max_orders: int,
    audit,
    now: dt.datetime | None = None,
) -> ExecutionReport:
    """Run proposals through the pipeline. Every stage may only refuse.

    The broker is the only dependency; quotes, hours and open orders are
    fetched from it up front so no decision is made on a half-fetched
    picture, and a FakeBroker makes the whole pipeline testable offline.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    today = now.date()
    armed = is_armed(limits, live)

    audit.record("run_start", account=account.account_number, armed=armed,
                 proposals=len(proposals), max_orders=max_orders)

    try:
        assert_market_open(broker.market_hours(today), now=now)
    except MarketClosedError as exc:
        audit.record("aborted", reason=str(exc))
        return ExecutionReport(aborted=True, abort_reason=str(exc), armed=armed)

    quotes = broker.quotes(sorted({p.symbol for p in proposals}))
    open_orders = broker.orders(account_ref, since=today)
    gate = RiskGate(limits)
    outcomes: list[Outcome] = []
    orders_today = len(placed_today(open_orders, today))
    accepted = 0
    # Trade-date cash balance not yet spoken for by an earlier buy in this
    # run. It already includes sales that filled before the run (they settle
    # on the same T+1 cycle as these buys); sells in THIS run are not added
    # back, so a run never spends proceeds it has not yet realised.
    cash_left = account.balances.cash_balance

    for proposal in proposals:
        symbol, side = proposal.symbol, proposal.side

        def note(status: str, detail: str = "", **extra) -> None:
            outcomes.append(Outcome(symbol=symbol, side=side, status=status,
                                    detail=detail, **extra))
            audit.record(status, symbol=symbol, side=side, detail=detail, **extra)

        if accepted >= max_orders:
            note("capped", f"run limit of {max_orders} orders reached")
            continue

        if proposal.asset_type in MUTUAL_FUND_TYPES:
            note("manual", "mutual fund: place manually, executes at next NAV")
            continue

        if not is_placeable_asset_type(proposal.asset_type):
            note("refused", f"asset type {proposal.asset_type} is not placeable")
            continue

        quote = quotes.get(symbol)
        if quote is None:
            note("refused", "no quote available")
            continue

        try:
            quote = validate_quote(
                quote, now=now, max_age=dt.timedelta(seconds=limits.max_quote_age_s),
            )
        except StaleQuoteError as exc:
            note("refused", str(exc))
            continue

        if quote.spread_bp > Decimal(limits.max_spread_bp):
            note("refused", f"spread {quote.spread_bp:.1f}bp exceeds "
                            f"{limits.max_spread_bp}bp guard")
            continue

        try:
            placeable = build(proposal, quote, limit=proposal.limit)
        except ValueError as exc:
            note("refused", str(exc))
            continue

        decision = gate.evaluate(
            proposal,
            portfolio_value=account.balances.liquidation_value,
            existing_position_value=_position_value(account, symbol),
            orders_today=orders_today,
            cash_available=cash_left,
        )
        if not decision.allowed:
            note("refused", "; ".join(decision.reasons))
            continue

        if is_duplicate(symbol, side, open_orders, today):
            note("duplicate", "an order for this symbol and side exists today")
            continue

        try:
            broker.preview_order(account_ref, placeable)
        except OrderRejectedError as exc:
            note("refused", f"preview rejected: {exc}")
            continue
        except AmbiguousOutcomeError as exc:
            # A preview cannot place an order, but an ambiguous response means
            # we no longer understand the connection. Stop rather than guess.
            audit.record("aborted", reason=str(exc))
            return ExecutionReport(tuple(outcomes), True, str(exc), armed)

        if side == "BUY":
            cash_left -= placeable.notional

        if not armed:
            note("would_place", f"{side} {placeable.shares} @ {placeable.limit_price}",
                 notional=placeable.notional, shares=placeable.shares,
                 limit_price=placeable.limit_price)
            accepted += 1
            orders_today += 1
            continue

        audit.record("placing", symbol=symbol, side=side, shares=placeable.shares,
                     limit_price=placeable.limit_price)
        try:
            placement = broker.place_order(account_ref, placeable)
        except OrderRejectedError as exc:
            note("refused", f"rejected: {exc}")
            continue
        except AmbiguousOutcomeError as exc:
            audit.record("aborted", reason=str(exc))
            return ExecutionReport(tuple(outcomes), True, str(exc), armed)

        note("placed", f"{side} {placeable.shares} @ {placeable.limit_price}",
             order_id=placement.order_id, notional=placeable.notional,
             shares=placeable.shares, limit_price=placeable.limit_price)
        accepted += 1
        orders_today += 1

    audit.record("run_end", placed=sum(1 for o in outcomes if o.status == "placed"),
                 outcomes=len(outcomes))
    return ExecutionReport(tuple(outcomes), False, None, armed)
