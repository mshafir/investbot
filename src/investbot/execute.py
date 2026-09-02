"""Order execution. The only module permitted to POST.

Two rules govern everything here:

  1. Exactly one POST attempt, ever. Schwab provides no idempotency key, so a
     retry can double-execute. transport.get_json's retry loop must never be
     reused for placement.
  2. An outcome that is not a clean success or a clean rejection is
     AMBIGUOUS, and an ambiguous outcome aborts the entire run.
"""
import re

from .errors import AmbiguousOutcomeError, OrderRejectedError
from .brokers.schwab.transport import BASE_URL, safe_path

#: Timeouts are the dangerous case -- the order may already exist.
_AMBIGUOUS_CLIENT_STATUSES = frozenset({408, 425})

_ORDER_LOCATION = re.compile(r"/accounts/\w+/orders/(\d+)")


def is_armed(limits, live: bool) -> bool:
    """Both flags are required. Neither alone may arm execution."""
    return bool(getattr(limits, "execution_enabled", False)) and bool(live)


def post_once(session, path: str, payload: dict, *, timeout: float = 30.0):
    """POST exactly once. Never retried, under any circumstance.

    Raises OrderRejectedError when Schwab cleanly refused (nothing placed) and
    AmbiguousOutcomeError when the outcome cannot be determined.
    """
    try:
        response = session.post(BASE_URL + path, json=payload, timeout=timeout)
    except Exception as exc:
        raise AmbiguousOutcomeError(
            f"Order POST to {safe_path(path)} failed without a response "
            f"({type(exc).__name__}: {exc}). The order MAY have been placed. "
            "Not retrying; reconcile against Schwab before acting."
        ) from exc

    status = response.status_code

    if status in (200, 201):
        return response

    if status in _AMBIGUOUS_CLIENT_STATUSES or status >= 500:
        raise AmbiguousOutcomeError(
            f"Order POST to {safe_path(path)} returned {status}. The order MAY "
            "have been placed. Not retrying; reconcile against Schwab."
        )

    if 400 <= status < 500:
        raise OrderRejectedError(
            f"Schwab refused the order at {safe_path(path)} with {status}. "
            "Nothing was placed."
        )

    raise AmbiguousOutcomeError(
        f"Order POST to {safe_path(path)} returned unexpected status {status}."
    )


def extract_order_id(response) -> int | None:
    """Read the order id from the Location header.

    A successful placement carries no JSON body; the id is only in the header.
    """
    location = (getattr(response, "headers", None) or {}).get("Location")
    if not location:
        return None
    match = _ORDER_LOCATION.search(location)
    return int(match.group(1)) if match else None


import datetime as dt  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from decimal import Decimal  # noqa: E402

from .errors import MarketClosedError, StaleQuoteError  # noqa: E402
from .market import assert_market_open, tradable_quote  # noqa: E402
from .orders import MUTUAL_FUND_TYPES, build, is_placeable_asset_type  # noqa: E402
from .reconcile import is_duplicate, placed_today  # noqa: E402
from .risk import RiskGate  # noqa: E402

PREVIEW_PATH = "/trader/v1/accounts/{}/previewOrder"
ORDERS_PATH = "/trader/v1/accounts/{}/orders"

ZERO = Decimal("0")


@dataclass(frozen=True)
class Outcome:
    symbol: str
    side: str
    #: would_place | placed | refused | duplicate | manual | capped
    status: str
    detail: str = ""
    order_id: int | None = None
    notional: Decimal | None = None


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
    session,
    account,
    account_hash: str,
    limits,
    quotes: dict,
    market_hours: dict,
    open_orders,
    live: bool,
    max_orders: int,
    audit,
    now: dt.datetime | None = None,
) -> ExecutionReport:
    """Run proposals through the pipeline. Every stage may only refuse.

    Dependencies are injected rather than fetched so the whole pipeline is
    testable without a network.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    today = now.date()
    armed = is_armed(limits, live)

    audit.record("run_start", account=account.account_number, armed=armed,
                 proposals=len(proposals), max_orders=max_orders)

    try:
        assert_market_open(market_hours, now=now)
    except MarketClosedError as exc:
        audit.record("aborted", reason=str(exc))
        return ExecutionReport(aborted=True, abort_reason=str(exc), armed=armed)

    gate = RiskGate(limits)
    outcomes: list[Outcome] = []
    orders_today = len(placed_today(open_orders, today))
    accepted = 0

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

        entry = quotes.get(symbol)
        if entry is None:
            note("refused", "no quote available")
            continue

        try:
            quote = tradable_quote(
                symbol, entry, now=now,
                max_age=dt.timedelta(seconds=limits.max_quote_age_s),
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
        )
        if not decision.allowed:
            note("refused", "; ".join(decision.reasons))
            continue

        if is_duplicate(symbol, side, open_orders, today):
            note("duplicate", "an order for this symbol and side exists today")
            continue

        try:
            post_once(session, PREVIEW_PATH.format(account_hash), placeable.spec)
        except OrderRejectedError as exc:
            note("refused", f"preview rejected: {exc}")
            continue
        except AmbiguousOutcomeError as exc:
            # A preview cannot place an order, but an ambiguous response means
            # we no longer understand the connection. Stop rather than guess.
            audit.record("aborted", reason=str(exc))
            return ExecutionReport(tuple(outcomes), True, str(exc), armed)

        if not armed:
            note("would_place", f"{side} {placeable.shares} @ {placeable.limit_price}",
                 notional=placeable.notional)
            accepted += 1
            orders_today += 1
            continue

        audit.record("placing", symbol=symbol, side=side, shares=placeable.shares,
                     limit_price=placeable.limit_price)
        try:
            response = post_once(session, ORDERS_PATH.format(account_hash),
                                 placeable.spec)
        except OrderRejectedError as exc:
            note("refused", f"rejected: {exc}")
            continue
        except AmbiguousOutcomeError as exc:
            audit.record("aborted", reason=str(exc))
            return ExecutionReport(tuple(outcomes), True, str(exc), armed)

        note("placed", f"{side} {placeable.shares} @ {placeable.limit_price}",
             order_id=extract_order_id(response), notional=placeable.notional)
        accepted += 1
        orders_today += 1

    audit.record("run_end", placed=sum(1 for o in outcomes if o.status == "placed"),
                 outcomes=len(outcomes))
    return ExecutionReport(tuple(outcomes), False, None, armed)
