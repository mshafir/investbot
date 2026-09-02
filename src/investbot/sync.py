"""Keep the ledger current from the API, and notice when it is not.

The exports establish history the API cannot reach. The API covers the last
60 days with exact fills and fees, which is enough to keep the ledger
current between exports -- and, more importantly, to notice that a trade
happened at all. A tax figure computed from a ledger that silently missed a
sale is the failure this module exists to prevent.
"""
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from .brokers.protocol import Trade
from .errors import ParseError
from .ledger import Lot, RealizedLot, TransactionRow
from .tlh import resolve_basis

ZERO = Decimal("0")

#: Legs that are money rather than a holding.
_CURRENCY = "CURRENCY"


def _trade_date(raw: str) -> date:
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date()
    except ValueError as exc:
        raise ParseError(f"unparseable transaction time {raw!r}") from exc


def rows_from_trades(trades: list[Trade], *, account: str) -> list[TransactionRow]:
    """Ledger rows for the fills a broker reported. One-to-one; the
    connector already decided direction, fees and identity."""
    return [
        TransactionRow(
            account=account,
            trade_date=t.trade_date,
            action=t.side,
            symbol=t.symbol,
            description=t.description,
            quantity=t.quantity,
            price=t.price,
            fees=t.fees,
            amount=t.amount,
            external_id=t.external_id,
        )
        for t in trades
    ]


def trades_from_transactions(
    payload: list[dict], *, account: str
) -> list[TransactionRow]:
    """Convert Schwab's transaction JSON into ledger rows.

    Direction comes from the sign of the security leg, never from a label:
    Schwab reports a sale as a negative amount and does not name the side.
    """
    rows: list[TransactionRow] = []
    for txn in payload:
        if txn.get("type") != "TRADE" or txn.get("status") != "VALID":
            continue
        items = txn.get("transferItems") or []
        fees = sum(
            (Decimal(str(i.get("amount", "0"))) for i in items if i.get("feeType")),
            ZERO,
        )
        for item in items:
            instrument = item.get("instrument") or {}
            if instrument.get("assetType") == _CURRENCY or item.get("feeType"):
                continue
            symbol = instrument.get("symbol")
            amount = Decimal(str(item.get("amount", "0")))
            if not symbol or amount == ZERO:
                continue
            price = item.get("price")
            rows.append(
                TransactionRow(
                    account=account,
                    trade_date=_trade_date(txn.get("tradeDate") or txn.get("time")),
                    action="Buy" if amount > ZERO else "Sell",
                    symbol=symbol,
                    description=instrument.get("description") or "",
                    quantity=abs(amount),
                    price=Decimal(str(price)) if price is not None else None,
                    fees=fees or None,
                    amount=Decimal(str(txn["netAmount"]))
                    if txn.get("netAmount") is not None else None,
                    external_id=str(txn["activityId"])
                    if txn.get("activityId") is not None else None,
                )
            )
    return rows


def realize_sale(
    *,
    lots: list[Lot],
    symbol: str,
    quantity: Decimal,
    proceeds: Decimal,
    closed: date,
    account: str,
) -> list[RealizedLot]:
    """Match a sale against held lots, FIFO, and return the closed lots.

    `proceeds` is net of fees, which is what the gain is measured against.
    Proceeds are apportioned across lots by share count.

    FIFO is Schwab's default when no lot is specified at the time of sale.
    If lots were specified, Schwab's own realized export is authoritative and
    should be imported over this.
    """
    available = sorted(
        (lo for lo in lots if lo.symbol == symbol), key=lambda lo: lo.open_date or date.min
    )
    held = sum((lo.quantity for lo in available), ZERO)
    if held < quantity:
        raise ParseError(
            f"cannot realize {quantity} {symbol}: the ledger holds basis for "
            f"only {held}. Import lot details before computing a gain."
        )

    per_share = proceeds / quantity
    remaining = quantity
    closed_lots: list[RealizedLot] = []
    for lot in available:
        if remaining <= ZERO:
            break
        take = min(remaining, lot.quantity)
        remaining -= take
        basis = take * lot.cost_per_share
        gross = take * per_share
        long_term = lot.open_date is not None and (
            closed > _one_year_after(lot.open_date)
        )
        closed_lots.append(
            RealizedLot(
                symbol=symbol,
                closed_date=closed,
                opened_date=lot.open_date,
                quantity=take,
                proceeds=gross,
                cost_basis=basis,
                gain_loss=gross - basis,
                term="long" if long_term else "short",
                wash_sale=False,
                disallowed=None,
            )
        )
    return closed_lots


def _one_year_after(day: date) -> date:
    try:
        return day.replace(year=day.year + 1)
    except ValueError:
        return day.replace(year=day.year + 1, month=3, day=1)


@dataclass(frozen=True)
class LotDrift:
    symbol: str
    ledger: Decimal
    live: Decimal

    @property
    def detail(self) -> str:
        if self.live == ZERO:
            return (
                f"{self.symbol}: the ledger holds basis for {self.ledger} shares "
                f"but the position is gone. It was sold outside investbot; "
                f"realize the sale so the tax figures are right."
            )
        return (
            f"{self.symbol}: ledger has {self.ledger} shares, Schwab reports "
            f"{self.live}. Basis is stale."
        )


def reconcile_lots(
    *,
    lots: list[Lot],
    live: dict[str, Decimal],
    skip: set[str] | frozenset[str] = frozenset(),
) -> tuple[LotDrift, ...]:
    """Report where recorded basis disagrees with the live position.

    Counts only the basis that would actually be used: resolved the same way
    `harvest` resolves it, so position-level and lot-level records for one
    holding are not summed into a phantom doubling, and unverified rows are
    excluded rather than treated as a claim about the whole position.

    A holding with no lots at all is not drift -- that is a basis gap, which
    `harvest` already reports. Drift is the ledger claiming something the
    account contradicts.
    """
    resolved, _ = resolve_basis(list(lots))
    totals: dict[str, Decimal] = {}
    for lot in resolved:
        if lot.symbol in skip:
            continue
        totals[lot.symbol] = totals.get(lot.symbol, ZERO) + lot.quantity
    return tuple(
        LotDrift(symbol=symbol, ledger=total, live=live.get(symbol, ZERO))
        for symbol, total in sorted(totals.items())
        if live.get(symbol, ZERO) != total
    )


def apply_trade(
    *, lots: list[Lot], row: TransactionRow
) -> tuple[list[Lot], list[RealizedLot]]:
    """Apply one filled trade to the lot ledger.

    Returns the new lot list for that symbol's account plus any lots the
    trade closed. A buy opens a lot at the fill price; a sell consumes lots
    FIFO and realises the slice it takes.

    Partial trades are the reason this exists. Reconciling only when a
    position disappears misses every trim, and a trimmed position leaves the
    ledger quietly overstating both the shares held and the loss still
    available.
    """
    from .ledger import CONFIDENCE_EXACT, GRANULARITY_LOT

    quantity = row.quantity or ZERO
    if quantity <= ZERO or row.price is None:
        return list(lots), []

    others = [lo for lo in lots if lo.symbol != row.symbol]
    mine = sorted(
        (lo for lo in lots if lo.symbol == row.symbol),
        key=lambda lo: lo.open_date or date.min,
    )

    if row.action == "Buy":
        # One order fills in many executions. Same day at the same price is
        # one tax lot, so they merge -- recorded separately they collide on
        # the ledger's natural key and shares vanish without an error.
        merged: list[Lot] = []
        landed = False
        for lot in mine:
            if (
                not landed
                and lot.open_date == row.trade_date
                and lot.cost_per_share == row.price
                and lot.granularity == GRANULARITY_LOT
            ):
                merged.append(
                    Lot(
                        account=lot.account, symbol=lot.symbol,
                        open_date=lot.open_date,
                        quantity=lot.quantity + quantity,
                        cost_per_share=lot.cost_per_share,
                        confidence=lot.confidence, source=lot.source,
                        granularity=lot.granularity,
                    )
                )
                landed = True
            else:
                merged.append(lot)
        if not landed:
            merged.append(
                Lot(
                    account=row.account,
                    symbol=row.symbol,
                    open_date=row.trade_date,
                    quantity=quantity,
                    cost_per_share=row.price,
                    confidence=CONFIDENCE_EXACT,
                    source="sync",
                )
            )
        return others + merged, []

    if row.action != "Sell":
        return list(lots), []

    held = sum((lo.quantity for lo in mine), ZERO)
    if held < quantity:
        raise ParseError(
            f"cannot apply a sale of {quantity} {row.symbol}: the ledger holds "
            f"basis for only {held}. Import lot details first."
        )

    # netAmount is already net of fees, which is what the gain measures
    # against. Fall back to the gross only when it is missing.
    proceeds = (
        row.amount.copy_abs()
        if row.amount is not None
        else quantity * row.price - (row.fees or ZERO)
    )
    per_share = proceeds / quantity

    remaining = quantity
    kept: list[Lot] = []
    closed: list[RealizedLot] = []
    for lot in mine:
        if remaining <= ZERO:
            kept.append(lot)
            continue
        take = min(remaining, lot.quantity)
        remaining -= take
        basis = take * lot.cost_per_share
        gross = take * per_share
        long_term = lot.open_date is not None and (
            row.trade_date > _one_year_after(lot.open_date)
        )
        closed.append(
            RealizedLot(
                symbol=row.symbol,
                closed_date=row.trade_date,
                opened_date=lot.open_date,
                quantity=take,
                proceeds=gross,
                cost_basis=basis,
                gain_loss=gross - basis,
                term="long" if long_term else "short",
                wash_sale=False,
                disallowed=None,
            )
        )
        if lot.quantity > take:
            kept.append(
                Lot(
                    account=lot.account, symbol=lot.symbol,
                    open_date=lot.open_date, quantity=lot.quantity - take,
                    cost_per_share=lot.cost_per_share,
                    confidence=lot.confidence, source=lot.source,
                    granularity=lot.granularity,
                )
            )
    return others + kept, closed
