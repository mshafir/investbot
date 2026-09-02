"""Wash-sale arithmetic. Pure: no I/O, no clock reads.

The caller supplies the sale date; there is no notion of "now" here, so the
same inputs always produce the same answer -- which is what makes this
testable against the 30-day boundaries that actually matter.

Scope limit: this sees only the accounts it is given. A replacement bought
in an account investbot cannot read is invisible to it, and callers must
report the scope they checked rather than implying completeness.
"""
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

#: IRS Pub 550: "within 30 days before or after". Both endpoints are inside
#: the window, which makes the full span 61 days.
WASH_SALE_DAYS = 30

ZERO = Decimal("0")
_CENTS = Decimal("0.01")


@dataclass(frozen=True)
class Acquisition:
    """A share-acquiring event: a purchase, or a dividend reinvestment.

    Reinvestments count. They are the most common way a wash sale happens by
    accident, because nobody thinks of them as buying.
    """

    #: Last-4 only. Full account numbers never reach this module.
    account: str
    symbol: str
    date: date
    quantity: Decimal
    #: True for IRA and Roth accounts, where the disallowance is permanent.
    is_tax_advantaged: bool = False
    #: Automatic dividend reinvestment rather than a deliberate purchase.
    #: These recur on a schedule, so one landing inside a future window is
    #: predictable -- and preventable -- before a sale is placed.
    is_reinvestment: bool = False


@dataclass(frozen=True)
class WashSaleResult:
    disallowed_quantity: Decimal
    disallowed_loss: Decimal
    allowed_loss: Decimal
    #: Rev. Rul. 2008-5. The loss is destroyed outright rather than deferred
    #: into the replacement's basis, because an IRA has no basis to adjust.
    permanently_disallowed: bool
    triggering: tuple[Acquisition, ...]

    @property
    def is_wash_sale(self) -> bool:
        return self.disallowed_quantity > ZERO


def window(sale_date: date) -> tuple[date, date]:
    """The 61-day window, inclusive of both endpoints."""
    delta = timedelta(days=WASH_SALE_DAYS)
    return sale_date - delta, sale_date + delta


def evaluate(
    *,
    symbol: str,
    sale_date: date,
    sale_quantity: Decimal,
    loss: Decimal,
    acquisitions: list[Acquisition],
) -> WashSaleResult:
    """Disallowance for selling `sale_quantity` of `symbol` at `loss`.

    `loss` is negative for an actual loss, matching the sign convention on
    unrealized P/L. A non-negative `loss` is a gain, which the rule never
    touches.
    """
    clean = WashSaleResult(
        disallowed_quantity=ZERO,
        disallowed_loss=ZERO,
        allowed_loss=loss,
        permanently_disallowed=False,
        triggering=(),
    )
    if loss >= ZERO or sale_quantity <= ZERO:
        return clean

    start, end = window(sale_date)
    triggering = tuple(
        a
        for a in acquisitions
        if a.symbol == symbol and start <= a.date <= end and a.quantity > ZERO
    )
    if not triggering:
        return clean

    # Replacement shares beyond the number sold cannot disallow a loss that
    # was never realised on them.
    replaced = min(sum(a.quantity for a in triggering), sale_quantity)
    disallowed = (loss * (replaced / sale_quantity)).quantize(
        _CENTS, rounding=ROUND_HALF_UP
    )
    return WashSaleResult(
        disallowed_quantity=replaced,
        disallowed_loss=disallowed,
        allowed_loss=loss - disallowed,
        permanently_disallowed=any(a.is_tax_advantaged for a in triggering),
        triggering=triggering,
    )
