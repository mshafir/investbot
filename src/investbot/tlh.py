"""Tax-loss harvest analysis. Pure: no I/O, no clock reads.

Reporting only. Nothing here places or previews an order; `execute.py`
remains the only module that may POST, and this one never calls it.

The governing rule is that a candidate must have verified basis. A lot
whose cost investbot merely inferred is reported as a gap, never as a
trade, because a wrong basis is a wrong tax return.
"""
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from .ledger import CONFIDENCE_EXACT, GRANULARITY_LOT, Lot, RealizedLot
from .washsale import Acquisition, WashSaleResult, evaluate

ZERO = Decimal("0")

SHORT_TERM = "short"
LONG_TERM = "long"
MIXED_TERM = "mixed"
#: Position-level basis carries no open date, so no holding period.
UNKNOWN_TERM = "unknown"

#: Two reinvestments inside this lookback establish an active schedule, as
#: opposed to a one-off distribution years ago.
_DRIP_LOOKBACK_DAYS = 120
_MIN_DRIPS_FOR_SCHEDULE = 2


def _one_year_after(day: date) -> date:
    """Feb 29 has no anniversary; the IRS treats Mar 1 as the next day."""
    try:
        return day.replace(year=day.year + 1)
    except ValueError:
        return day.replace(year=day.year + 1, month=3, day=1)


def _holding_period(opened: date, as_of: date) -> str:
    """Long-term requires *more* than a year, so the anniversary itself is
    still short-term."""
    return LONG_TERM if as_of > _one_year_after(opened) else SHORT_TERM


def _drip_warnings(
    symbol: str,
    as_of: date,
    acquisitions: list[Acquisition],
    reinvesting: frozenset[str] = frozenset(),
) -> tuple[str, ...]:
    """Flag an active reinvestment schedule before a sale, not after.

    Selling into one leaves the loss partly disallowed and, worse, leaves a
    stub position bought back automatically. Switching the holding to cash
    dividends first costs nothing and removes the problem.
    """
    cutoff = as_of - timedelta(days=_DRIP_LOOKBACK_DAYS)
    recent = [
        a for a in acquisitions
        if a.symbol == symbol and a.is_reinvestment and a.date >= cutoff
    ]
    declared = symbol in reinvesting
    if not declared and len(recent) < _MIN_DRIPS_FOR_SCHEDULE:
        return ()
    evidence = (
        "Schwab reports reinvestment ON for this holding"
        if declared
        else f"{len(recent)} reinvestments since {cutoff}"
    )
    return (
        f"dividend reinvestment is active ({evidence}). The next one will "
        f"land inside the 30 days after a sale and create a fresh wash sale. "
        f"Switch {symbol} to cash dividends before selling.",
    )


def resolve_basis(lots: list[Lot]) -> tuple[list[Lot], dict[str, str]]:
    """Pick the best available basis for each (account, symbol).

    Lot-level supersedes position-level: it supports specific-lot selection
    and a holding period, where position-level supports neither. Mixing the
    two for one holding would double-count the same shares.
    """
    verified: dict[tuple[str, str], list[Lot]] = {}
    gaps: dict[str, str] = {}
    for lot in lots:
        if lot.confidence != CONFIDENCE_EXACT:
            gaps.setdefault(
                lot.symbol,
                "basis is {}: the imported history does not account for "
                "every share held".format(lot.confidence),
            )
            continue
        verified.setdefault((lot.account, lot.symbol), []).append(lot)

    resolved: list[Lot] = []
    for key, group in verified.items():
        gaps.pop(key[1], None)
        # Every verified record counts. Preferring lot-level over
        # position-level was wrong once lot records could be partial: a buy
        # adds lot basis for the new shares only, and superseding on that
        # discarded basis for everything held before it. Redundant records
        # are prevented at import time, and any that survive show up as an
        # overshoot in reconcile_lots rather than being hidden here.
        resolved.extend(group)
    return resolved, gaps


@dataclass(frozen=True)
class InsufficientBasis:
    symbol: str
    reason: str


@dataclass(frozen=True)
class HarvestCandidate:
    account: str
    symbol: str
    quantity: Decimal
    cost_basis: Decimal
    market_value: Decimal
    loss: Decimal
    holding_period: str
    wash_sale: WashSaleResult
    lots: tuple[Lot, ...]
    #: Conditions that would create a *new* wash sale after the sale date.
    #: Unlike blockers these are preventable, which is the point of saying
    #: them before the order rather than after.
    warnings: tuple[str, ...] = ()

    @property
    def net_loss(self) -> Decimal:
        """The loss actually usable after any wash-sale disallowance."""
        return self.wash_sale.allowed_loss

    @property
    def blockers(self) -> tuple[str, ...]:
        if not self.wash_sale.is_wash_sale:
            return ()
        dates = ", ".join(
            f"{a.date} ({a.quantity} sh in ****{a.account})"
            for a in self.wash_sale.triggering
        )
        if self.wash_sale.permanently_disallowed:
            return (
                f"wash sale, PERMANENTLY disallowed: replacement bought in a "
                f"tax-advantaged account [{dates}]. Rev. Rul. 2008-5 allows no "
                f"basis adjustment, so the loss is destroyed outright.",
            )
        return (
            f"wash sale: {self.wash_sale.disallowed_loss} of the loss is "
            f"deferred into the replacement's basis [{dates}]",
        )


@dataclass(frozen=True)
class HarvestReport:
    candidates: tuple[HarvestCandidate, ...]
    insufficient: tuple[InsufficientBasis, ...]
    #: Accounts actually examined. A replacement bought anywhere else --
    #: a spouse's account, another broker -- is invisible here.
    scope: tuple[str, ...]

    @property
    def total_harvestable(self) -> Decimal:
        return sum(
            (c.net_loss for c in self.candidates
             if not c.wash_sale.permanently_disallowed),
            ZERO,
        )


def harvest_candidates(
    *,
    lots: list[Lot],
    prices: dict[str, Decimal],
    as_of: date,
    acquisitions: list[Acquisition] | None = None,
    min_loss: Decimal = ZERO,
    scope: tuple[str, ...] | None = None,
    reinvesting: frozenset[str] = frozenset(),
    hold_only: frozenset[str] = frozenset(),
) -> HarvestReport:
    acquisitions = list(acquisitions or [])
    resolved, gaps = resolve_basis(lots)
    grouped: dict[tuple[str, str], list[Lot]] = {}
    for lot in resolved:
        if lot.symbol not in prices:
            gaps.setdefault(lot.symbol, "no current price available")
            continue
        grouped.setdefault((lot.account, lot.symbol), []).append(lot)

    candidates: list[HarvestCandidate] = []
    for (account, symbol), symbol_lots in grouped.items():
        price = prices[symbol]
        # Specific-lot selection: only the lots that are actually down.
        losing = [lo for lo in symbol_lots if price < lo.cost_per_share]
        if not losing:
            continue

        quantity = sum((lo.quantity for lo in losing), ZERO)
        cost_basis = sum((lo.cost_basis for lo in losing), ZERO)
        market_value = quantity * price
        loss = market_value - cost_basis
        if loss.copy_abs() < min_loss:
            continue

        terms = {
            _holding_period(lo.open_date, as_of) if lo.open_date else UNKNOWN_TERM
            for lo in losing
        }
        notes = _drip_warnings(symbol, as_of, acquisitions, reinvesting)
        if symbol in hold_only:
            notes += (
                f"{symbol} is hold_only in the allocation policy: held for "
                f"measurement, never traded. The loss is real but harvesting "
                f"it contradicts that policy.",
            )
        if any(lo.granularity != GRANULARITY_LOT for lo in losing):
            notes += (
                "basis is known only at position level, so this is a whole "
                "position sale: individual lots cannot be selected and the "
                "holding period is unknown. Export lot details for finer "
                "control.",
            )
        candidates.append(
            HarvestCandidate(
                account=account,
                symbol=symbol,
                quantity=quantity,
                cost_basis=cost_basis,
                market_value=market_value,
                loss=loss,
                holding_period=terms.pop() if len(terms) == 1 else MIXED_TERM,
                wash_sale=evaluate(
                    symbol=symbol,
                    sale_date=as_of,
                    sale_quantity=quantity,
                    loss=loss,
                    acquisitions=acquisitions,
                ),
                # Position-level lots carry no open date, and they can now
                # sit alongside dated ones in a single candidate.
                lots=tuple(sorted(losing, key=lambda lo: lo.open_date or date.min)),
                warnings=notes,
            )
        )

    candidates.sort(key=lambda c: c.net_loss)
    if scope is None:
        scope = tuple(sorted({lo.account for lo in lots}))
    return HarvestReport(
        candidates=tuple(candidates),
        insufficient=tuple(
            InsufficientBasis(symbol=s, reason=r) for s, r in sorted(gaps.items())
        ),
        scope=scope,
    )


@dataclass(frozen=True)
class GainLot:
    """A lot sitting on a gain, and what selling it would cost in tax."""

    account: str
    symbol: str
    open_date: date | None
    quantity: Decimal
    cost_per_share: Decimal
    cost_basis: Decimal
    market_value: Decimal
    gain: Decimal
    holding_period: str
    fits_in_budget: bool

    @property
    def gain_ratio(self) -> Decimal:
        """Gain as a fraction of proceeds: the tax cost of freeing a dollar."""
        if self.market_value <= ZERO:
            return ZERO
        return self.gain / self.market_value


@dataclass(frozen=True)
class OffsetPlan:
    """Which gains a loss budget can absorb.

    Harvested losses are worth little as a deduction once the annual
    ordinary-income cap is used up. Their real value is permission to
    realise gains -- to leave a concentrated position without a tax bill.
    """

    budget: Decimal
    lots: tuple[GainLot, ...]

    @property
    def absorbed(self) -> Decimal:
        return sum((lo.gain for lo in self.lots if lo.fits_in_budget), ZERO)

    @property
    def remaining_budget(self) -> Decimal:
        return self.budget - self.absorbed

    @property
    def proceeds_freed(self) -> Decimal:
        """Capital that can be moved, which is the point of the exercise."""
        return sum(
            (lo.market_value for lo in self.lots if lo.fits_in_budget), ZERO
        )


def offset_plan(
    *,
    lots: list[Lot],
    prices: dict[str, Decimal],
    as_of: date,
    budget: Decimal,
) -> OffsetPlan:
    """Rank gain lots by how much capital each frees per dollar of gain.

    Highest-basis lots come first: they move the most money for the least
    taxable gain, which is what makes a rebalance cheap.
    """
    resolved, _ = resolve_basis(lots)
    rows: list[tuple[Decimal, Lot, Decimal, Decimal]] = []
    for lot in resolved:
        price = prices.get(lot.symbol)
        if price is None or price <= lot.cost_per_share:
            continue
        market_value = lot.quantity * price
        gain = market_value - lot.cost_basis
        ratio = gain / market_value if market_value > ZERO else ZERO
        rows.append((ratio, lot, market_value, gain))

    rows.sort(key=lambda r: r[0])
    ranked: list[GainLot] = []
    running = ZERO
    for ratio, lot, market_value, gain in rows:
        fits = running + gain <= budget
        if fits:
            running += gain
        ranked.append(
            GainLot(
                account=lot.account,
                symbol=lot.symbol,
                open_date=lot.open_date,
                quantity=lot.quantity,
                cost_per_share=lot.cost_per_share,
                cost_basis=lot.cost_basis,
                market_value=market_value,
                gain=gain,
                holding_period=(
                    _holding_period(lot.open_date, as_of)
                    if lot.open_date else UNKNOWN_TERM
                ),
                fits_in_budget=fits,
            )
        )
    return OffsetPlan(budget=budget, lots=tuple(ranked))


#: Ordering weight for holding period. Short-term losses offset gains taxed
#: at ordinary rates, so a dollar of short-term loss is worth more.
_TERM_RANK = {SHORT_TERM: 0, MIXED_TERM: 1, UNKNOWN_TERM: 2, LONG_TERM: 3}

LIMITED_BY_TARGET = "loss target"
LIMITED_BY_ROOM = "class room"


@dataclass(frozen=True)
class SizedHarvest:
    symbol: str
    quantity: Decimal
    notional: Decimal
    loss: Decimal
    holding_period: str
    #: Share of the position being sold, 1 meaning all of it.
    fraction: Decimal
    #: What stopped this sale growing: the loss target, the class's room, or
    #: None when the whole losing position was taken.
    limited_by: str | None


@dataclass(frozen=True)
class HarvestSizing:
    sales: tuple[SizedHarvest, ...]
    loss_target: Decimal
    loss_captured: Decimal

    @property
    def unreachable(self) -> Decimal:
        """Loss the constraints left on the table, as a positive number."""
        shortfall = -self.loss_target - -self.loss_captured
        return max(shortfall, ZERO)


def size_harvest(
    *,
    candidates: tuple[HarvestCandidate, ...] | list[HarvestCandidate],
    prices: dict[str, Decimal],
    loss_target: Decimal,
    class_of: dict[str, str] | None = None,
    class_room: dict[str, Decimal] | None = None,
) -> HarvestSizing:
    """Sell only as much as the loss target and the sleeves can bear.

    Harvesting the maximum available loss is rarely right: past the point
    where losses offset gains and the annual ordinary-income allowance, the
    remainder only carries forward -- while the sale has already emptied an
    asset class that then has to be rebought, possibly through a wash-sale
    quarantine.

    Two orderings do the work. Candidates are taken short-term first, since
    those losses offset ordinary-rate gains. Within a candidate, the
    highest-basis lots go first, which realises the most loss per dollar of
    position liquidated and so disturbs the allocation least.

    `loss_target` is negative, matching the sign convention on losses.
    """
    class_of = class_of or {}
    room = dict(class_room or {})
    ordered = sorted(
        candidates,
        key=lambda c: (
            _TERM_RANK.get(c.holding_period, 2),
            # Most loss per dollar sold first.
            c.loss / c.market_value if c.market_value > ZERO else ZERO,
        ),
    )

    sales: list[SizedHarvest] = []
    captured = ZERO
    for candidate in ordered:
        remaining = loss_target - captured
        if remaining >= ZERO:
            break
        price = prices.get(candidate.symbol)
        if price is None:
            continue

        cls = class_of.get(candidate.symbol)
        available = room.get(cls) if cls in room else None
        if available is not None and available <= ZERO:
            continue

        # Worst lots first: the largest per-share loss realises the target
        # while liquidating the least.
        lots = sorted(candidate.lots, key=lambda lo: lo.cost_per_share, reverse=True)
        quantity = ZERO
        notional = ZERO
        loss = ZERO
        limited_by: str | None = None
        for lot in lots:
            per_share = price - lot.cost_per_share
            if per_share >= ZERO:
                continue
            take = lot.quantity
            if loss + take * per_share < remaining:
                take = (remaining - loss) / per_share
                limited_by = LIMITED_BY_TARGET
            if available is not None and notional + take * price > available:
                take = (available - notional) / price
                limited_by = LIMITED_BY_ROOM
            if take <= ZERO:
                break
            quantity += take
            notional += take * price
            loss += take * per_share
            if limited_by:
                break

        if quantity <= ZERO:
            continue
        if cls in room:
            room[cls] -= notional
        captured += loss
        sales.append(
            SizedHarvest(
                symbol=candidate.symbol,
                quantity=quantity,
                notional=notional,
                loss=loss,
                holding_period=candidate.holding_period,
                fraction=quantity / candidate.quantity
                if candidate.quantity > ZERO else ZERO,
                limited_by=limited_by,
            )
        )

    return HarvestSizing(
        sales=tuple(sales), loss_target=loss_target, loss_captured=captured
    )


# -- what a realised figure is worth ------------------------------------------
# Tax arithmetic, not export format: it moved here from the Schwab CSV
# importers when those went under the connector.

ANNUAL_CAPITAL_LOSS_DEDUCTION = Decimal("3000")


def loss_target_for(realized: Decimal) -> Decimal:
    """How much *more* loss is worth realising, given what is already banked.

    The goal is a net capital loss equal to the annual ordinary-income
    allowance: every gain offset, and no more loss than the year can use.
    Loss beyond that only carries forward, while the sale has already
    emptied a sleeve.

    Returns a negative number, or zero once the allowance is used up.
    """
    return min(-ANNUAL_CAPITAL_LOSS_DEDUCTION - realized, Decimal("0"))


@dataclass(frozen=True)
class RealizedSummary:
    long_term: Decimal
    short_term: Decimal

    @property
    def net(self) -> Decimal:
        return self.long_term + self.short_term

    @property
    def deductible_this_year(self) -> Decimal:
        """Only a net *loss* is deductible, and only up to the annual cap."""
        if self.net >= 0:
            return Decimal("0")
        return min(-self.net, ANNUAL_CAPITAL_LOSS_DEDUCTION)

    @property
    def carryforward(self) -> Decimal:
        if self.net >= 0:
            return Decimal("0")
        return max(-self.net - ANNUAL_CAPITAL_LOSS_DEDUCTION, Decimal("0"))


def realized_summary(rows: list[RealizedLot]) -> RealizedSummary:
    return RealizedSummary(
        long_term=sum((r.gain_loss for r in rows if r.term == "long"), Decimal("0")),
        short_term=sum((r.gain_loss for r in rows if r.term == "short"), Decimal("0")),
    )
