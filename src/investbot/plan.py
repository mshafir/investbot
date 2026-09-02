"""Sequence harvesting, rebalancing and cash deployment into one safe plan.

Pure: no I/O, no clock reads. `as_of` is the only notion of "now".

Harvesting and rebalancing were built independently and each is correct on
its own. Run together they are not: the rebalancer will happily buy back a
symbol the harvester just sold at a loss, which is a wash sale and silently
converts a realised loss into basis. This module is the referee.

It suppresses rather than reorders: a conflicting buy is kept, dated, and
explained, because the alternative -- dropping it -- looks identical to the
plan simply not wanting it.
"""
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from .risk import ProposedOrder
from .washsale import WASH_SALE_DAYS

ZERO = Decimal("0")

#: A repurchase is safe the day after the window closes: 30 days after the
#: sale is still inside it, so the first clear day is day 31.
WASH_SALE_QUARANTINE_DAYS = WASH_SALE_DAYS + 1

#: Sequence groups. Sells settle before buys can spend their proceeds, and
#: quarantined buys wait out the window.
SEQ_SELL = 0
SEQ_BUY = 1
SEQ_DEFERRED = 2


@dataclass(frozen=True)
class HarvestIntent:
    """A position being sold at a loss, and how much of it.

    `whole_position` is the consequential flag: with only position-level
    basis a harvest is all-or-nothing, which can remove far more from a
    sleeve than rebalancing ever asked for.
    """

    symbol: str
    notional: Decimal
    whole_position: bool = True
    #: True when per-lot basis is known, so a partial sale could be sized
    #: exactly. False means only position-level basis exists and the sale is
    #: genuinely all-or-nothing.
    lot_level: bool = False


@dataclass(frozen=True)
class Conflict:
    symbol: str
    detail: str


@dataclass(frozen=True)
class PlannedTrade:
    sequence: int
    side: str
    symbol: str
    quantity: Decimal
    notional: Decimal
    #: Why this trade is in the plan: harvest, rebalance, or both.
    reason: str
    #: Earliest date this may be placed without creating a wash sale.
    not_before: date
    blockers: tuple[str, ...] = ()

    @property
    def is_ready(self) -> bool:
        return not self.blockers


@dataclass(frozen=True)
class Plan:
    trades: tuple[PlannedTrade, ...]
    conflicts: tuple[Conflict, ...]

    @property
    def ready(self) -> tuple[PlannedTrade, ...]:
        return tuple(t for t in self.trades if t.is_ready)

    @property
    def deferred(self) -> tuple[PlannedTrade, ...]:
        return tuple(t for t in self.trades if not t.is_ready)


def _notional(order: ProposedOrder) -> Decimal:
    return order.quantity * order.estimated_price


def build_plan(
    *,
    harvest: list[HarvestIntent | str],
    proposals: list[ProposedOrder],
    as_of: date,
    sold_at_loss: dict[str, date] | None = None,
    available_cash: Decimal = ZERO,
    harvest_proceeds: Decimal = ZERO,
    unrealized_losses: set[str] | frozenset[str] = frozenset(),
) -> Plan:
    """Merge harvest sales and rebalance orders into a dated sequence.

    `harvest` names symbols being sold at a loss now; `sold_at_loss` names
    symbols sold at a loss earlier, with the date, so a repurchase inside a
    window opened last week is caught too.
    """
    intents = [
        h if isinstance(h, HarvestIntent) else HarvestIntent(h, ZERO)
        for h in harvest
    ]
    by_symbol = {h.symbol: h for h in intents}
    sold_at_loss = dict(sold_at_loss or {})
    for intent in intents:
        sold_at_loss.setdefault(intent.symbol, as_of)

    trades: list[PlannedTrade] = []
    conflicts: list[Conflict] = []

    harvested = set(by_symbol)
    # A rebalance sell of a symbol already being harvested is the same order --
    # but only if they are asking for the same size.
    rebalance_sells = {
        o.symbol: _notional(o)
        for o in proposals
        if o.side == "SELL" and o.symbol in harvested
    }
    for symbol, wanted in rebalance_sells.items():
        intent = by_symbol[symbol]
        # Gated on the size mismatch alone: a harvest that empties 96%
        # of a sleeve is just as disruptive as one that empties 100%.
        if intent.notional > wanted * 2:
            remedy = (
                "That is deliberate: the sale is sized to the loss target, "
                "and the class band caps how far it can draw the sleeve down."
                if intent.lot_level
                else f"Import {symbol} lot details to sell only the losing "
                     f"lots and keep the rest of the sleeve."
            )
            scope = "the whole position" if intent.whole_position else "most of it"
            conflicts.append(
                Conflict(
                    symbol=symbol,
                    detail=(
                        f"harvesting {symbol} sells {scope} "
                        f"({intent.notional:,.2f}) but rebalancing wanted to "
                        f"trim {wanted:,.2f}. {remedy}"
                    ),
                )
            )
        else:
            conflicts.append(
                Conflict(
                    symbol=symbol,
                    detail=(
                        f"{symbol} is both a harvest candidate and a rebalance "
                        f"sell; merged into one order rather than sold twice."
                    ),
                )
            )

    for intent in sorted(intents, key=lambda h: h.symbol):
        trades.append(
            PlannedTrade(
                sequence=SEQ_SELL, side="SELL", symbol=intent.symbol,
                quantity=ZERO, notional=intent.notional,
                reason=(
                    "harvest (whole position)" if intent.whole_position
                    else "harvest"
                ),
                not_before=as_of,
            )
        )

    budget = available_cash + harvest_proceeds
    for order in proposals:
        if order.side == "SELL":
            if order.symbol in harvested:
                continue
            trades.append(
                PlannedTrade(
                    sequence=SEQ_SELL, side="SELL", symbol=order.symbol,
                    quantity=order.quantity, notional=_notional(order),
                    reason="rebalance", not_before=as_of,
                )
            )
            budget += _notional(order)
            continue

        blockers: list[str] = []
        release = as_of
        sold = sold_at_loss.get(order.symbol)
        if sold is not None:
            candidate = sold + timedelta(days=WASH_SALE_QUARANTINE_DAYS)
            if candidate > as_of:
                release = candidate
                blockers.append(
                    f"wash sale: {order.symbol} was sold at a loss on {sold}. "
                    f"Buying before {candidate} disallows that loss."
                )
                conflicts.append(
                    Conflict(
                        symbol=order.symbol,
                        detail=(
                            f"rebalance wants to buy {order.symbol} while it is "
                            f"being harvested at a loss -- that is a wash sale. "
                            f"Deferred to {candidate}, or substitute a "
                            f"non-substantially-identical fund to hold the "
                            f"exposure through the window."
                        ),
                    )
                )

        if (
            not blockers
            and order.symbol in unrealized_losses
            and order.symbol not in harvested
        ):
            conflicts.append(
                Conflict(
                    symbol=order.symbol,
                    detail=(
                        f"buying {order.symbol} while it sits on an unrealised "
                        f"loss is legal today, but it starts a 30-day clock: "
                        f"harvesting {order.symbol} before "
                        f"{as_of + timedelta(days=WASH_SALE_QUARANTINE_DAYS)} "
                        f"would disallow the loss on these shares. It prices a "
                        f"future harvest, not this one."
                    ),
                )
            )

        notional = _notional(order)
        if not blockers and notional > budget:
            blockers.append(
                f"insufficient cash: needs {notional:,.2f}, {budget:,.2f} available"
            )
            conflicts.append(
                Conflict(
                    symbol=order.symbol,
                    detail=(
                        f"{order.symbol} buy of {notional:,.2f} exceeds the "
                        f"{budget:,.2f} of cash the plan has raised by then."
                    ),
                )
            )
        elif not blockers:
            budget -= notional

        trades.append(
            PlannedTrade(
                sequence=SEQ_DEFERRED if blockers else SEQ_BUY,
                side="BUY", symbol=order.symbol, quantity=order.quantity,
                notional=notional, reason="rebalance", not_before=release,
                blockers=tuple(blockers),
            )
        )

    trades.sort(key=lambda t: (t.sequence, t.symbol))
    return Plan(trades=tuple(trades), conflicts=tuple(conflicts))
